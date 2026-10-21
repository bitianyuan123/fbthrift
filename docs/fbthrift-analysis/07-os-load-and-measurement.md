# fbthrift 的 OS／内核负载模型与测量设计

日期：2026-10-20（Asia/Shanghai）。本篇延伸 [组件内性能分析](02-internal-performance.md)，以本地 `fbthrift` 快照 `ed498f3ec3500706322fe761a69513d72a8e9a70` 及其工作区状态为源码边界；普通 C++2 Rocket、异步 ResourcePool、Parallel controller 是主分析路径。EVB、Header、legacy ThreadManager、stream/sink、TLS 和未来 URMA 后端分别标记，不能混成同一个样本。

**这是用于指导实测的负载模型、因果假设与采集规格，没有新增压测、PROF、perf 或 BPF 实测结果。** 文中数值是建议实验档位或明确标记的演算示例，不是 fbthrift 的性能指标。当前环境的基准和工具缺口见 [已有检查](02-internal-performance.md)；本篇没有安装工具、修改内核参数或运行采样。

## 1. 分析目标与两本账

后续测量需要同时回答两个问题：**一个业务请求为何变慢；为完成这批业务，整机究竟花掉哪些资源。** 第一问需要请求关键路径，第二问需要按线程、CPU、NUMA、设备和时间窗统计的资源账本。

| 账本 | 计量对象 | 典型单位 | 可以回答 | 单独不能回答 |
|---|---|---|---|---|
| 逻辑请求账本 | 一次用户操作、RPC attempt、stream 元素、阶段 span | ns、请求数、失败类型 | 等待发生在哪个阶段、尾请求走哪条路径 | 每个阶段实际消耗多少 CPU；整机 softirq 成本 |
| 资源账本 | 线程运行片段、CPU、分配、socket、队列、设备 | CPU-s、bytes、次、队列深度 | 资源消耗、饱和、争用和容量 | 异步等待属于哪个请求；多个并行分支的关键路径 |

跨线程异步 RPC 的 CPU 成本应累加它的**实际运行片段**；不能用开始线程与结束线程的 CPU 时钟相减。请求等待下游时，没有必须与之对应的专属 off-CPU 线程。反过来，某个 EventBase 在 `epoll_wait` 内停留很久，可能只是正常空闲，不能据此判定它造成请求慢。

应交付四条主曲线：成功且满足 SLO 的 goodput、业务端到端延迟分布、每成功业务操作的总 CPU 成本、峰值及稳态内存；再用下面的分阶段证据解释曲线。仅有 CPU 火焰图或最高 QPS 无法完成该判断。

## 2. 从业务诉求定义负载，而不是从压测参数反推业务

### 2.1 负载向量

每个 `scenario_id` 固定一份负载契约，至少包含下表。参数未知时填“未测／未提供”，不要填零。

| 维度 | 必须固定或记录的内容 | 与 OS 压力的联系 |
|---|---|---|
| 业务成功条件 | 方法、结果校验、错误容忍、deadline、P50/P99/P99.9、goodput 口径 | 拒绝请求提高表面吞吐不能算满足业务 |
| 到达过程 | offered rate、实际发出率、实际到达率、平稳／突发、突发时长、间隔分布 | 同均值、不同方差产生不同排队与尾延迟 |
| 请求内容 | 逻辑与线上的请求／响应字节分布、字段数、整数分布、容器长度、压缩率 | 编解码指令、分支、复制、分配与网络字节 |
| 执行语义 | EVB／CPU、sync／Future／coro、纯 CPU 时间、同步等待、异步依赖 | 占用 I/O 或 worker；挂起保留请求资源 |
| 连接与并发 | 连接数、每连接在途、客户端／服务端 I/O 数、pool 数、许可、connection churn | 单连接串行点、RSS 分布、FD、握手与每连接内存 |
| 流式负载 | 活跃流、首响应、元素率、大小、credit、消费者停顿、流寿命 | 长寿命缓冲、bridge 唤醒、回压、与 unary 的共享资源 |
| 拓扑 | 单机 loopback／跨机、NIC、交换机、MTU、CPU／内存／IRQ 亲和性、NUMA | loopback 无真实 NIC 路径，不能代表 URMA 收益 |
| 业务组合 | 方法占比、热点 key／interaction、扇出、串行／并行依赖 | 热点与相关尾延迟，隔离是否有效 |
| 失败行为 | 超时、取消传播、重试、hedge、退避、慢消费者 | 放大工作量，出现超时后仍执行的资源消耗 |
| 运行环境 | 二进制 build ID、全套 SHA、编译器、allocator、内核、固件、CPU 配额、频率 | 可复现性；避免把硬件或版本变化归因补丁 |

负载至少拆为五类：小包高 RPC/s、批量整数／结构体、大块双向传输、等待下游的高并发业务、长流与慢消费者。还应有连接建立／TLS 握手场景；它与长连接稳态的成本摊销完全不同。

本地 perf/cpp2 的 `noop/sum` 标注 EVB，因此其结果不能代表 CPU pool 的线程交接成本；[IDL 注解](../../thrift/perf/cpp2/if/Api.thrift#L22) 与 [Handler 实现](../../thrift/perf/cpp2/server/BenchmarkHandler.h#L56) 是这一约束的源码证据。普通 CPU noop、开环驱动、受控异步等待等场景需先获得相应 harness，不能假定现有 CLI 已支持。

### 2.2 开环、闭环与尾延迟

- **闭环**固定在途数量，完成后再发起下一次。稳定状态、固定并发 `N`、平均响应时间 `R`、平均思考时间 `Z` 时，`X ≈ N / (R + Z)`。服务变慢会降低发出率，适合找并发需求和吞吐拐点，但会掩盖独立于完成事件的业务到达压力。
- **开环**按预定时间发出请求。必须记录 `scheduled_at`、`actual_send_at`、`client_complete_at`，同时报告“从计划时刻算的响应时间”和“实际发送后的 RPC 延迟”；若发压机跟不上，单独报告 scheduling lag、未发出数量，不能让它们静默消失。
- **突发与回放**保持均值之外的时间相关性。先做平稳实验定位，再引入短突发和生产分布。两种驱动均报告所有 offered／sent／admitted／completed／success／timeout／rejected 计数与时间窗边界。

对并行扇出 `k`、全部返回才完成的业务，关键路径近似是最慢分支再加汇聚开销。在分支独立同分布且没有额外共享瓶颈的假设下，`P(max(T1…Tk) ≤ t) = F(t)^k`。例如每个分支在 `t` 内完成的概率是 0.99，`k=100` 时整体约为 `0.99^100≈0.366`；这是概率演算，不是 fbthrift 结果。真实共享 EventBase、CPU pool、NUMA 和下游使分支相关，不能直接套独立公式。

将业务操作与 RPC attempt 分开：若业务率是 `λ_business`，平均每次业务实际产生 `a` 次 RPC attempt，则 `λ_attempt = λ_business × a`。`a` 包含扇出、重试和 hedge；不要再重复乘入同一批重试。超时但仍运行的任务保留 CPU／内存账，不能只计算成功返回的样本。

## 3. 将请求时序展开到内核与设备

下图是常规 TCP、非阻塞 socket、CPU pool 路径的概念时序。NIC 合并中断、NAPI、busy polling、线程化 NAPI、读写批量均可能改变对应关系；图中不意味着“一包一次 IRQ、一次 RPC 一次 syscall”。

```mermaid
sequenceDiagram
    autonumber
    participant NIC as NIC与RX队列
    participant K as 内核TCP与就绪通知
    participant IO as 服务端I/O EventBase
    participant Q as RequestPile与Executor
    participant CPU as CPU worker
    participant D as 业务依赖
    NIC->>K: DMA到接收缓冲，IRQ或轮询，NAPI处理
    K->>K: 协议处理，socket接收队列
    K-->>IO: 可读通知；若睡眠则唤醒并等待调度
    IO->>K: 非阻塞read/recv路径，具体接口看Folly构建
    K-->>IO: 字节；可能只是部分帧或包含多个帧
    IO->>IO: parser、metadata、准入、选池
    IO->>Q: 请求入pile，投递取请求任务
    Note over Q,CPU: 许可不足、executor未执行、worker未获CPU是不同条件
    Q-->>CPU: task运行后dequeue，请求与task此时关联
    CPU->>CPU: 解压、解码、Handler活跃片段
    opt 真实异步依赖
        CPU-->>D: 发起操作并挂起逻辑任务
        Note over CPU,D: worker可做其他请求；原请求仍保留状态
        D-->>Q: completion使continuation可运行
        Q-->>CPU: 恢复后继续计算
    end
    CPU->>CPU: 编码、可选压缩
    CPU-->>IO: reply queue；可能批量通知
    IO->>IO: 消费回复与Rocket写批处理
    IO->>K: writeChain落入实际transport写路径
    K-->>NIC: TCP发送、排队、驱动与设备发送
    Note over IO,NIC: 本地写完成、ACK、对端读取、业务完成是不同边界
```

源码锚点：完整帧进入 [handleFrame](../../thrift/lib/cpp2/transport/rocket/framing/parser/FrameLengthParserStrategy.h#L143)，共同分派在 [Cpp2Worker](../../thrift/lib/cpp2/server/Cpp2Worker.cpp#L587)，controller 投递的 lambda 在运行时才 [dequeue](../../thrift/lib/cpp2/server/ParallelConcurrencyController.cpp#L142)，结果经 [reply queue 分支](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp#L213)，写批次交给 [writeChain](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp#L200)。

Folly EventBase 的实际 backend、等待 syscall、TLS 包装和 socket 类型必须从构建及栈确认。本文用 `epoll` 表示常见 Linux 就绪路径，没有证明所有部署都使用 epoll；也没有把 BoostKit Folly 的特定分支当成本快照事实。NAPI 可运行在 softirq、独立线程或轮询上下文，因此“网络 CPU 全在 ksoftirqd”不成立。[Linux NAPI 文档](https://docs.kernel.org/networking/napi.html)

## 4. 沿阶段建立“输入—实现—压力—证据—结论”映射

下表的压力均为**待测机制**，不是已经确认的瓶颈。应用 PROF 可以沿用前期 Redis 的阶段计时、次数和字节采集方法；若采用外部 profiler 产品，则另记产品、版本、采集模式、CPU／时间口径与符号质量。两者都不天然覆盖全部调度、内存或设备事件，具体可复用接口见 [PROF 与 benchmark 能力](09-profiling-and-benchmark-readiness.md)。

| 业务输入／阶段 | 用户态位置 | 内核／硬件路径与可见压力 | 首选证据 | 可证明与不可证明的边界 |
|---|---|---|---|---|
| 新连接、握手 | acceptor、TLS 接入 | accept 队列、FD、握手 CPU、随机数／证书处理、连接状态内存 | 连接率、失败、acceptor TID 栈、listen counters、TLS span | 能区别连接建立与稳态；不能把每连接成本当每 RPC 固定成本 |
| 请求字节进入 | socket read、parser | IRQ/NAPI、TCP、skb、read copy、socket buffer、可读唤醒 | NIC/队列 counters、softirq CPU、TCP socket 信息、read 返回字节、parser span | 能看接收压力；一次 read 与 RPC 数不存在固定换算 |
| 拼帧、metadata、准入 | parser、Rocket handler | 用户 CPU、分支、buffer 分配、cache/TLB | PROF/perf 按 I/O TID 栈、帧大小、分配、reject 原因 | 能区分准入与 body 解码；拒绝仍消耗入口资源 |
| 请求入队 | ResourcePool、RequestPile | 原子争用、cacheline 转移、通知与潜在唤醒 | 入队／出队 span、原子热点、CPU 拓扑、调度事件 | 申请许可等待不等于 mutex；无锁不等于无 cache 争用 |
| Executor 执行 | controller、CPU pool | runnable 排队、抢占、迁移、cgroup throttle | task submit/start、sched trace、cpu.stat、各核利用率 | 请求 pile 时间可能已含 executor 等待；不能重复相加 |
| 解码、业务计算 | 生成 Processor、Handler | instructions、cycles、branch、cache/TLB、SIMD、分配 | 方法与 payload 分桶的栈、PMU、反汇编、ProtocolBench | IPC 下降是线索；单指标不能确认内存带宽或分支原因 |
| 同步业务等待 | Handler 内锁／文件／下游同步 API | futex、阻塞 syscall、调度、潜在块设备 I/O | off-CPU 栈、syscall 类型及耗时、文件／块层事件 | futex wait 不自动等于某 mutex 的持锁时长 |
| 异步业务等待 | Future/coro、continuation | 请求状态留存；恢复可能唤醒 worker | request await/resume、下游 span、continuation task、live bytes | 逻辑等待可以很长而对应线程 off-CPU 很少 |
| 结果编码与压缩 | callback、serializer | 指令／向量化、写内存、额外分配、可选再投递 | CPU/byte、压缩率、分配、压缩 executor span | 减少网络字节可能增加 CPU 和峰值内存 |
| CPU→I/O 交接 | ReplyQueue | 通知、跨核 cacheline、I/O runqueue、事件循环积压 | 回复入队/消费、batch ID、I/O 栈、调度延迟 | 一个回复不固定对应一次 eventfd/write 或 context switch |
| 写出与慢消费者 | Rocket batch、socket/TLS | send buffer、TCP cwnd/rwnd、qdisc/NIC 队列、TLS CPU | 写提交/完成、socket backlog、TCP_INFO、NIC、egress/credit | 本地完成不证明对端应用处理完成；credit 与 TCP 窗口不同 |
| 释放与超时后清理 | callback、IOBuf、request release | allocator cache、跨线程 free、页回收、仍存活任务 | allocation/free 配对、超时后 span、RSS/live 差、清理 TID | RSS 不回落不能独自证明泄漏；超时不自动取消业务 |

解压／解码的准确位置看 [生成 executeRequest](../../thrift/compiler/generate/templates/cpp2/service_tcc/process_and_return.whisker#L146)；返回值编码看 [doResult](../../thrift/lib/cpp2/async/processor/HandlerCallback.h#L545)。非 I/O 线程释放请求时会通过 [releaseRequest](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp#L61) 回到所属 EventBase，因此分配和释放成本可能落在不同线程。

## 5. CPU：先找独占瓶颈，再解释每条指令

### 5.1 分层采集

1. **整机与隔离域**：各逻辑 CPU 的 user/system/irq/softirq/idle、CPU pressure、cgroup 配额与 throttle、同机其他负载、频率与温度。整机平均 30% 不能排除一个 I/O 线程或一个 RX queue 所在核满载。
2. **线程角色**：client caller/client I/O、acceptor、server I/O、CPU pool、compression、URMA poller、日志线程。保存 TID 的生存期，防止 TID 复用错误关联。比较各角色 CPU-s/attempt、CPU-s/success 与负载增加时的曲线。
3. **函数与活跃片段**：PROF/perf 栈定位 parser、serializer、allocator、CAS、业务、TLS、transport，分别保留用户态与内核态；按方法/大小分层，避免大包高 CPU 盖住小包尾延迟。
4. **微架构**：在热点范围验证 instructions/cycles、IPC、branch misses、L1/L2/LLC refill、TLB refill/page walk、内存控制器流量、cache coherence。事件名称、单位、覆盖范围由目标 PMU 文档与 `perf list` 决定。

低 IPC 可能来自 cache miss、数据依赖、分支、前端或其他 stall；高 IPC 也可能是在快速复制大量不必要数据。`cache-misses` 不跨架构统一表示“DRAM 读取次数”。不要直接把 x86 的 Top-down、HITM 或 `perf c2c` 结论套到 Kunpeng；只有 PMU／采样后端支持时才使用对应分析。

对于支持相应 PMU 的 Kunpeng 平台，可在控制同机负载后研究 L3C/HHA/DDRC、远端数据来源与互联压力。**本地 HiSilicon uncore 文档明确说明这些 uncore PMU 不支持按 task 绑定或 `perf record` 采样**；其 cpumask 是打开计数器的代表 CPU，不是“只统计这个核”。因此不能把 socket/SCCL 总量直接写成某 RPC 的精确成本。具体机型拓扑和事件编码以实机为准。[HiSilicon PMU 说明](/root/redis_dev/kernel/Documentation/admin-guide/perf/hisi-pmu.rst:18)、[不支持 task/sampling 的限制](/root/redis_dev/kernel/Documentation/admin-guide/perf/hisi-pmu.rst:172)

ARM 的 host/guest、user/kernel 过滤也需统一；不同过滤条件得到的 cycles 不可相除形成 IPC。[ARM64 perf 文档](https://docs.kernel.org/arch/arm64/perf.html)。SVE/SVE2 是否可执行、向量长度、编译目标、运行时分派与生成指令需单独证明，不能从“ARM 服务器”或补丁文件名推出已使用 SIMD 优化。

### 5.2 CPU 账本与容量

对固定场景和稳态窗口 `Δt`：

```text
CPU_app = Σ(所覆盖应用线程的实际运行CPU时间)
CPU_host_attributed = CPU_app + 经独立归因且未重复计入的内核/设备工作
c_attempt = CPU_host_attributed / N_attempt
c_success = CPU_host_attributed / N_business_success
u_i = CPU_time_i / Δt
```

`CPU_app` 中可能已包含线程上下文执行的内核工作；softirq 也可能在不同上下文运行。不能把 `/proc/stat` 的整机 system+softirq 与进程 CPU 时间直接相加；需要互斥分类，无法做到时分栏报告“进程 CPU”和“整机增量 CPU”，不强行合成精确总量。

在同一配置下，业务吞吐近似受以下上界约束：

```text
λ_business ≤ min(
  每个CPU资源域的 可用CPU-s/s / 每业务操作在该域的CPU-s,
  可用RX字节/s / 每业务操作入站线速字节,
  可用TX字节/s / 每业务操作出站线速字节,
  稳态许可数 / 每业务操作累计消耗的平均permit-seconds,
  后端容量及其他串行资源上界
)
```

各 I/O shard 要单算：一个 worker 满载时，其他 I/O 核空闲不能自动补齐该 shard 容量。CPU pool、NIC softirq、poller 共享核时，其预算必须一起放入同一域。平均成本在低负载估算出的理论上界不保证 P99 SLO；争用、批量与频率变化会改变服务需求。

许可需求按资源累加：一次业务的多个并行、重试或 hedge attempt 各自占有许可，都计入该业务的 permit-seconds；它不是业务墙钟或单个 attempt 的平均时长。不同资源池的许可分别建账。

**纯演算示例：** 假设某 I/O shard 的 CPU 服务需求是 2 μs/attempt、某 CPU pool 为 6 μs/attempt，分别分配 1 核与 4 核，则理想上界是 50 万与约 66.7 万 attempt/s，首先受该 I/O shard 限制；这不包括网络、下游及尾延迟约束。增加 CPU pool 核数不会改变这个 I/O 上界。若 URMA poller 又占用同一个核，不能按“原 1 核仍全部可用”计算。

不要在 URMA 相对 TCP 的 CPU 比较中把必须常驻的空轮询成本作为“空闲基线”全部扣掉。应同时报告实际保留核数、总 CPU-s/s 和每成功操作成本，保证低负载收益与高负载收益都可见。

## 6. 内存：容量、带宽、局部性与注册不是同一个问题

### 6.1 互不重复的容量账

```text
M_process_resident =
  唯一驻留页集合(代码/栈/活跃对象/缓冲池空闲块/allocator保留页/其他映射)

M_live_logical ≈
  Nconn × 每连接状态
  + Nqueued × 排队期平均保留对象字节
  + Nactive × 执行及异步等待期平均保留对象字节
  + Nstream × 流状态与应用缓冲
  + 尚未纳入上项的共享读写缓冲

M_host_extra =
  未计入用户驻留页的socket/skb、驱动队列及其他宿主物理内存
```

`M_live_logical` 是对象层模型，不是 RSS 的另一项加数。共享 IOBuf 底层块只计一次；有引用的小切片可能保留整块大分配。注册页通常是上述用户页的属性，**注册字节与 RSS／pool capacity 可能高度重叠，不能再无条件相加**。cgroup `memory.current` 还可能包含计费的 socket、文件缓存等，应与 `memory.stat` 对齐边界。[cgroup 内存接口](https://docs.kernel.org/admin-guide/cgroup-v2.html)

用户态映射的驱动 ring／注册队列也可能已经计入用户驻留页，不能在 `M_host_extra` 再加一次。设备本地 SRAM／显存与宿主 RAM 分栏报告。

稳定边界上，`N ≈ λW` 给出平均在途量，但无法直接给出瞬时峰值或 P99 内存。对排队期、业务等待期、发送积压期分别估算，避免一次请求在多个重叠状态中重复计数。还应测超时后残留任务及旧连接关闭过程中保留的缓冲。

### 6.2 复制与带宽账

记录四种字节：业务逻辑字节、序列化/压缩后字节、transport 提交字节、网卡线速字节。分阶段复制量为：

```text
copy_bytes_per_attempt =
  接收侧实际CPU复制 + parser合并/复制 + 参数实体化复制
  + 序列化输出复制 + 压缩/TLS及适配暂存复制 + 其他已观测复制

copy_amplification = copy_bytes_per_attempt / 同口径的逻辑输入输出字节
```

分子应按实现和探针实证，不能只采 `memcpy`：编译器可内联复制，codec/TLS 可能循环写新缓冲，DMA 也不是 CPU `memcpy`。逻辑复制字节不等于 DRAM 流量；cache 命中、写分配、回写、预取、DMA 与 coherence 可能放大或减少内存控制器实际流量。

本地 parser 的 [copyFrames 分支](../../thrift/lib/cpp2/transport/rocket/framing/parser/FrameLengthParserStrategy.h#L127) 显式分配并复制；[Binary IOBuf 写入](../../thrift/lib/cpp2/protocol/BinaryProtocol-inl.h#L230) 受共享与 pack 条件影响。这些是可测复制候选，不构成所有场景的固定复制次数。

### 6.3 NUMA、分配器、缺页与大页

| 问题 | 机制假设 | 实测证据与对照 |
|---|---|---|
| I/O 分配、CPU 使用、I/O 释放跨节点 | payload 和对象生命周期横跨线程；队列控制字跨核迁移 | CPU/内存/IRQ/设备拓扑、numa maps、远端访问 PMU、分配/free TID；同节点与跨节点只改变一种绑定 |
| allocator 或 TLS pool 保留过多 | per-thread cache 随线程数增加；跨线程释放与回收策略不同 | live/allocated/resident/retained 分开；各大小分桶、峰值后恢复、线程扩缩容实验 |
| 冷启动缺页 | 懒分配、代码与数据首次触碰、栈增长 | minor/major fault、fault 栈、预热前后；minor fault 不是磁盘读 |
| 内存压力下慢请求 | reclaim、compaction、swap、cgroup memory.high | PSI memory、memory.events、vmstat、回收/压缩事件与请求慢时窗关联 |
| THP 降低 TLB 压力但增加分配抖动 | 大页减少映射数量；缺页清零/整理策略可能影响尾延迟 | 保存 THP、页大小与 allocator 行为，测 TLB、fault、compaction、P99；不预设必须关闭或开启 |
| 注册内存降低每次注册成本但扩大保留池 | 注册缓存/常驻池将控制面开销移到启动或扩容 | 注册命中/失配、注册耗时、唯一注册页、池高水位、NUMA、失败回退 |

NUMA 内存策略受 cpuset 限制，绑 CPU 不保证历史分配页已迁移；应检查实际页分布。[NUMA policy 文档](https://docs.kernel.org/admin-guide/mm/numa_memory_policy.html)。THP 的 TLB 收益和缺页／整理行为存在取舍，不是一条通用调优开关。[THP 文档](https://docs.kernel.org/admin-guide/mm/transhuge.html)

DMA 长期 pin 的内核约束应与具体 URMA 驱动实现核对；Linux 提供 `FOLL_PIN/FOLL_LONGTERM` 语义，但不能据此宣称所有 URMA 注册都以同一种方式实现。`VmLck` 也不能被当成所有设备 DMA pin 的完整计数器。[pin_user_pages 文档](https://docs.kernel.org/core-api/pin_user_pages.html)

本地 `kernel` 快照 `b4dd2fe430c3639bee54ae12d50b7db124211a04` 中，URMA `ubcore_umem` 的 [umem_pin_pages](/root/redis_dev/kernel/drivers/ub/urma/ubcore/ubcore_umem.c:62) 确实以 `FOLL_LONGTERM` 调用 `pin_user_pages_fast`，随后有 [DMA scatter-gather 映射](/root/redis_dev/kernel/drivers/ub/urma/ubcore/ubcore_umem.c:160)，并维护 [pinned_vm 计数](/root/redis_dev/kernel/drivers/ub/urma/ubcore/ubcore_umem.c:75)。这提供了可定位的注册冷路径：触页／pin、页数与SG构建、DMA映射、设备注册与解除。注册缓存的收益应在这些位置验证，长期保留页和映射资源则纳入容量预算。源码存在不等于后续测量设备运行了这个驱动版本，仍需记录实际驱动、provider、内核与配置。

本工作区 [parser memory_resource 接口](../../thrift/lib/cpp2/transport/rocket/framing/Parser.h#L48) 能把 allocating parser 缓冲放入定制内存，要求进程生命周期与线程安全；它只覆盖该分配边界。结果序列化、其他 parser、TLS 缓冲与设备 WR 生命周期仍需逐项建账。

## 7. 调度、阻塞、异步：请求状态与 OS 线程状态分开

```mermaid
flowchart TB
    R["请求已入pile：保留内存"] --> A["许可及executor条件满足"]
    A --> T["取请求task可运行"]
    T --> RUN["OS调度worker运行，dequeue并开始请求"]
    RUN --> SYNC["同步阻塞：worker等待"]
    RUN --> ASYNC["异步挂起：请求等待，worker可做其他任务"]
    RUN --> CPU["CPU活跃片段"]
    SYNC --> WAKE["线程被唤醒"]
    ASYNC --> READY["依赖完成，continuation可运行"]
    READY --> WAKE
    WAKE --> RQ["可能等待OS runqueue或executor"]
    RQ --> CPU
    CPU --> REPLY["结果就绪，回复交接"]
    REPLY --> IO["I/O消费，写出"]
```

图中的异步恢复不保证必然唤醒线程：目标 worker 可能正在执行；continuation 还可能 inline。每个实际分支由 executor 与 callback 语义确定。

调度分析分四种时间：

1. **应用队列等待**：请求留在 RequestPile，或 continuation 留在 executor。它们不是 OS runqueue。
2. **线程 runnable 等待**：任务已经可运行但未得到 CPU，包括抢占后的再次排队；结合 `sched_wakeup/sched_switch` 的状态、CPU、TID 重建。
3. **线程阻塞等待**：同步 I/O、futex、睡眠、空闲事件等待。先看栈、FD、业务阶段和唤醒者，再解释原因。
4. **逻辑异步等待**：下游、credit、timer、Future 等尚未完成。需要应用 span；只看 sched 事件无法还原。

`perf sched timehist` 的 wait（sched-out 到下次 sched-in）与 scheduling delay（wakeup 到实际运行）有包含关系，不能直接相加。[本地 perf sched 定义](/root/redis_dev/kernel/tools/perf/Documentation/perf-sched.txt:39)

当前 `queueBegin → requestExecutionBegin` 在 [ServerRequestData](../../thrift/lib/cpp2/async/ServerRequestData.cpp#L37) 定义为 queuedDuration；由于 [controller 在 executor 运行后才 dequeue](../../thrift/lib/cpp2/server/ParallelConcurrencyController.cpp#L142)，这个请求跨度可能已经包含 executor 和 OS 调度等待。`requestExecutionEnd` 则围绕一次调用设置，不能默认代表异步 Handler 最终响应。

需要特别区分：

- futex 热点可能是 mutex、条件变量、信号量或其他同步原语；短自旋／CAS 的争用可能全在 on-CPU，完全没有 futex 事件。
- EventBase 的长 off-CPU 必须结合期间是否有 pending I/O／reply；空闲 sleep 不是瓶颈。非阻塞 socket 返回 EAGAIN 是状态反馈，不是该 syscall 阻塞等待了整个间隔。
- cgroup `cpu.stat` 的 `throttled_usec` 是带宽限制统计，不能直接作为某 RPC 的排队时长，也不能与已测 wall span 相加。[CPU 控制接口](https://docs.kernel.org/admin-guide/cgroup-v2.html)
- PSI 衡量资源压力期间的任务停顿比例；系统级 CPU full 无定义，兼容字段为零，不能据此判断“CPU 无压力”。PSI io 也不是 socket 网络等待的总时长。[PSI 文档](https://docs.kernel.org/accounting/psi.html)

## 8. I/O 与网络：避免把所有等待都叫“I/O 瓶颈”

### 8.1 分开四层 I/O

| 层次 | fbthrift 场景 | 观测 | 常见误判 |
|---|---|---|---|
| Socket I/O | recv/send、握手、连接关闭、写不可完成 | syscall 次数和字节、TCP/socket buffers、read/write span | `read/write` 一定是磁盘；syscall 返回快就代表网络无等待 |
| 文件／VFS | 业务读文件、配置、证书、日志 | 文件操作、FD 类型、page cache、VFS 慢操作 | page cache 命中的文件读一定产生块 I/O |
| 块设备 | cache miss、writeback、fsync、swap | issue/complete、队列、设备 bytes/IOPS、延迟分布 | 所有 RPC 延迟都可用磁盘平均 await 解释 |
| 应用异步 I/O | 下游 RPC、异步日志、异步存储队列 | enqueue/submit/complete、队列积压、回压 | 调用返回快就意味着没有成本或无需等待 |

同步日志格式化、日志锁、stderr 管道背压可能阻塞 I/O 或业务线程；异步日志则可能把压力移给日志队列和后台线程。只有真实 Handler/日志配置出现这些操作，才把块设备纳入核心路径。测量输出本身应放到独立采集路径或记录其干扰，避免“开 perf 后磁盘变忙”被归因业务。

### 8.2 TCP 路径与队列边界

需要在同一时窗观察：NIC RX/TX 队列负载与 drops、IRQ affinity、RSS indirection、NAPI/softirq、RPS/RFS/XPS 配置、socket 接收与发送积压、RTT、重传、拥塞窗口／接收窗口及业务读取速度。上述对象不共享同一计数单位，设备 packets 与 skb、syscall、Rocket frame、RPC 不一一对应。

RSS 常按 flow 分布；单条高并发 Rocket 连接不会因为 stream 数增多就自然分散到所有 RX queues。增加连接可能改善硬件和 I/O 分布，也可能增加连接状态、握手及调度成本。RPS 会引入软件转发与潜在 IPI，RFS/XPS 改变局部性；不能在没有队列饱和证据时把“全部开启”当默认方案。[Linux 网络扩展文档](https://docs.kernel.org/networking/scaling.html)

吞吐受流控、拥塞和带宽共同约束；一条连接的有效在途数据容量若小于所需 bandwidth-delay product，可能无法填满链路。不能只把 `SO_SNDBUF` 设大：更大的缓冲也可能增加积压、内存和排队时延。Rocket 的 stream credit、连接 egress、TCP rwnd/cwnd 与设备队列分别记录；调整其中一个不能证明另一个已经解除。

TLS 需分别记录握手与稳态 record CPU、加密前后字节、缓冲及硬件 offload。fbthrift/Folly 的用户态 TLS 不应自动算成 kTLS；若启用 kTLS 或设备卸载，应提供构建与运行时证据。[Linux kTLS 文档](https://docs.kernel.org/networking/tls.html)

### 8.3 URMA 后端要改变的是成本分布，不只是“TCP 栈减少”

这是未来适配的观测对照，不表示当前 fbthrift 已接入 URMA。

| 维度 | 常规 TCP 基线 | URMA／ubsocket 候选路径必须补测 |
|---|---|---|
| 接收完成 | socket 可读、read/recv、TCP 接收队列 | 接收 WR／缓冲补充、JFC/CQ 轮询或通知、completion→EventBase |
| CPU 分布 | 应用、syscall、软中断／NAPI、驱动 | poller 空轮询与有效轮询、post、completion处理、通知与再次交接 |
| 数据移动 | 实际 socket/TLS/codec 复制 | 注册池、bounce copy、inline、scatter/gather、DMA；不能预设全链路零复制 |
| 内存 | socket/skb、IOBuf、allocator | 注册页与缓存、WR/CQE队列、buffer hold、注册失败及回退 |
| 排队 | TCP/设备队列与应用队列 | SQ/RQ、JFC/CQ、接收信用／可用缓冲、EventBase 消费、应用队列 |
| 错误／超时 | TCP错误、close、RPC deadline | WR错误、完成丢失／积压、断链排空、未完成buffer回收、回退后语义 |
| 完成含义 | 本地write callback不等于业务完成 | 传输完成／CQE也不等于对端反序列化、Handler或业务持久化完成 |

对设备术语同时保留实际 URMA API 名称与通用映射；本文用 CQE 表示完成记录类别，并不规定 URMA 的每个 WR 必须产生一个 CQE。signal 策略、批量、消息分段、控制报文和错误都会改变比例。

## 9. 每请求、每字节、每批次与每完成的成本模型

### 9.1 CPU 服务需求的可检验模型

先在固定协议、schema、线程、传输、安全、压缩与负载区间内拟合：

```text
C_attempt ≈ C_fixed
          + b_req × c_decode_byte + b_resp × c_encode_byte
          + n_field × c_field + n_int × c_integer
          + n_alloc × c_alloc + b_copy × c_copy_byte
          + n_handoff × c_handoff
          + C_handler + C_kernel_or_transport + C_cleanup
```

这是回归／分解思路，不保证线性可加：allocator size class、cache 容量、SIMD 阈值、压缩、批量、争用、TLS record 和大消息阈值会形成分段。保留残差和适用区间；低负载拟合不能直接预测饱和区。

作为成本分解时，各项必须采用互斥的 exclusive 成本：codec 中已单列的分配／复制不再计入 codec 本体，transport 内的复制也不重复计入 `b_copy`。作为回归时应联合拟合条件系数并检查共线性；不能把独立测得的多个 inclusive 总成本相加。

### 9.2 传输账本

```text
syscalls_per_attempt = 同一边界的syscall总次数 / attempt数
bytes_per_syscall = 成功移动字节 / 完成数据移动的syscall数
WR_per_attempt = 实际提交的WR数 / attempt数
CQE_per_attempt = 实际收割的完成记录数 / attempt数
WR_per_doorbell = 实际提交WR数 / 实际doorbell数
CQE_per_nonempty_poll = 收割CQE数 / 非空poll次数
empty_poll_ratio = 空poll次数 / 全部poll次数
```

控制面/数据面、发送/接收、成功/错误分别计数。将 polling 的循环次数、非空次数、一次收割数、运行 CPU 时间共同记录；仅报告“每 CQE 很快”会漏掉空轮询成本。`bytes_per_syscall` 不应把 EAGAIN 的次数放到成功移动次数中，但 EAGAIN 仍计入总 syscall CPU。

`post API 调用前 → 软件取出且验证对应 CQE` 的跨度包含提交开销、设备推进、完成发现与可能的调度等待，必须叫“提交到完成观察”，不能叫“裸 DMA 耗时”。同样，completion通知事件、poll调用次数与CQE数是不同指标。

批次与请求多对多：一个 RPC 可跨多个 frame／write／WR，一个 write 或 WR 也可能承载多个请求。需保存 `request→frame→write_batch→transport_operation` 的关联，未知就明确未知。把 batch CPU 按字节或数量分摊只能得到**归因估算**，应保存分摊规则，不能称作该请求的直接测量。

### 9.3 并发、带宽与资源预算

- 目标稳定吞吐 `λ` 和同边界平均在途时间 `W` 需要平均在途 `L=λW`。并发许可跨异步等待保留时，`K/E[每业务累计permit-seconds]` 是业务吞吐的许可容量上界，不是 CPU 核容量；所有占许可的并行／重试 attempt 都要累计。
- 网络入站／出站预算分别计算；压缩与重试、TLS、协议头、分帧、重传改变线上字节。设备报告的 wire bytes 是否包含 FCS／preamble 等以设备文档为准。
- 内存带宽预算使用实测可用带宽及真实流量；`b_copy×λ` 只能给软件复制量，不能作为完整 DDR 带宽。
- URMA 需同时约束 post 能力、完成处理能力、接收补充、队列深度、注册池和缓冲生存期。`λ×WR_per_attempt` 与 `λ×CQE_per_attempt` 是负载需求，不证明设备可达到相应速率。
- 有限窗口中的吞吐计数与 CPU 分母应对齐；窗口开始前已在途、窗口结束后才完成的请求要用 carry-in/carry-out 记录，稳态长窗可降低边界误差但不能隐藏它。

建议输出预算表：

| 资源域 | 可用预算 | 每成功操作需求 | 平均利用率 | 饱和证据 | 需要的余量 |
|---|---|---|---|---|---|
| 各 I/O shard | CPU-s/s | CPU-s/op | 实测 | 单核满载、loop lag、reply backlog | 由 P99 曲线确定 |
| 各业务 pool | CPU-s/s、许可 | CPU-s/op、permit-s/op | 实测 | queue 与runqueue分别观察 | 考虑业务突发与慢请求 |
| RX/TX 与设备队列 | bytes/s、packets/s | wire bytes/op | 实测 | drops／积压／有效带宽平台 | 不以链路标称速率代替 |
| NUMA/DDR | bytes/s、驻留容量 | 实际流量与保留bytes/op | 实测 | 远端比例、带宽与stall联合 | 包含同机服务 |
| URMA poller/队列 | CPU-s/s、WR/s、CQE/s、depth | post/complete/buffer需求 | 适配后实测 | 空转、积压、补充不足 | 低负载与高负载都评估 |

## 10. 跨层因果图与可证伪假设

```mermaid
flowchart LR
    L["业务到达率或突发增加"] --> Q["RequestPile与在途增加"]
    Q --> M["buffer与对象生存期增加"]
    M --> MC["cache/TLB压力或回收增加"]
    MC --> C["每请求CPU服务需求上升"]
    C --> IO["I/O或CPU worker处理率下降"]
    IO --> Q
    IO --> T["响应尾延迟与超时增加"]
    T --> R["若启用重试，attempt率增加"]
    R --> Q
    S["慢消费者或下游"] --> M
    S --> T
    N["IRQ/NUMA/配额或同机干扰"] --> C
    N --> D["runnable调度延迟增加"]
    D --> IO
```

这是候选反馈链。要确认因果，至少需要时间上对齐的观测、路径证据与只改变一个关键因素的对照；相关性图不能单独证明箭头方向。

| 待测假设 | 预测信号 | 排除／支持实验 |
|---|---|---|
| 小包先卡 I/O shard | 一个 I/O TID 满，CPU pool未满，入口／回复等待增长 | 固定总核预算，调整连接分布与 I/O shard；检查瓶颈是否随之移动 |
| 跨核交接比业务更贵 | CPU noop 较 EVB 多交接、原子/分配热点；同核/邻近核敏感 | 同 Handler、schema、payload，测 EVB/CPU noop，不能用不同业务代替 |
| NUMA 导致尾延迟 | 远端来源增加、低IPC、内存访问延迟和P99共同变化 | 保持线程数不变，仅改变内存与线程/设备局部性；检查实际页位置 |
| 同步等待耗尽 worker | worker阻塞、pile增长；CPU可能并不满 | 同等时长的同步等待与真实异步等待；同时记录许可数与内存 |
| TCP栈占主要可优化CPU | 网络内核/复制成本显著，业务与codec占比较小 | TCP vs URMA固定业务/安全/总核；纳入poller、控制面与失败成本 |
| URMA只是把瓶颈移到poller | 内核CPU下降但poller满核、CQ积压或reply lag增加 | 固定总核预算，比较poll模式、批量、completion到EventBase交接 |
| 大包瓶颈在codec而非transport | codec CPU/byte高，链路未满；网络替换作用有限 | 固定逻辑内容，协议/类型或codec微基准与端到端联合验证 |
| 压测端受限 | actual send跟不上scheduled、客户端CPU满而服务端空闲 | 增加独立发压端并保持服务端不变；查看吞吐是否增长 |

## 11. 采集规格：如何把 PROF、perf、BPF 与请求 span 对齐

统一模板见 [measurement-plan.json](measurement-plan.json)。它是测量计划与数据契约，**不是已完成实验的数据**。建议原始产物以 `run_id` 组织，manifest 指向原始 profiler、counter、trace、延迟 histogram、环境和日志文件。

### 11.1 身份与时间

- `run_id` 唯一标识一次实验；记录 scenario、variant、repeat、随机顺序、Git SHA、dirty diff hash、build ID、主机与 boot ID、开始结束 wall-clock 与 monotonic 时钟映射。
- `logical_request_id` 标识业务操作并跨扇出／重试；`attempt_id` 唯一标识实际一次 RPC；记录 parent、retry/hedge序号、method、payload bucket、结果分类。
- Rocket 的 stream ID 只在所属连接生命周期内解释；关联键至少含 host/process incarnation、connection generation、stream ID。不要把一个指针值、FD 或 TID 当跨生命周期全局 ID。
- `span_id` 和 parent/links 表达并行与交接；task ID、batch ID、buffer allocation ID、transport operation/WR user context另建映射。task 与 request 在 dequeue 后关联，不能按提交顺序猜。
- 单机 span 用同一单调时钟。跨机端到端优先使用客户端同一时钟；计算单向网络时间前必须给出时钟同步误差及适用区间。若误差与目标微秒级延迟相当，就不输出“精确单向耗时”。
- 同宿主也不代表所有工具时钟可直接混算：BPF `bpf_ktime_get_ns`、perf 的 clockid、PROF、`CLOCK_MONOTONIC/RAW/BOOTTIME` 及 C++ `steady_clock` 的实际实现要记录并校准。时间戳都以 ns 表示并不证明时钟原点和速率一致。保存 `clock_source`、校准误差与 `boundary_version`，后续更改埋点边界时升级版本。

### 11.2 最小事件集与边界

| 事件 | 关联字段 | 要解决的问题 |
|---|---|---|
| planned/send/receive/complete | business、attempt、method、size、outcome | 开环计划延迟、失败／成功与业务端到端 |
| frame_complete/admit/enqueue/dequeue | connection、stream、request、pool、I/O/CPU TID | 入口、排队、拒绝、超时 |
| executor_submit/start/end | task、executor、TID、CPU；实际取到request后补关联 | executor延迟与请求pile等待避免双计 |
| decode、handler active、await/resume、encode | request/span、segment、TID、CPU | CPU活跃与逻辑等待分开 |
| reply_enqueue/consume、write_submit/complete | request列表、batch、bytes、TID | 回复交接、batch等待、transport完成 |
| alloc/free、buffer hold/release | allocation generation、capacity、owner、NUMA、request links | 跨线程释放、峰值、共享底层块 |
| URMA post/poll/complete/refill | queue、WR序号、batch、status、bytes、buffer links | post到CQE、空轮询、回收与receive供给 |
| sched与系统counter | host、boot、CPU、TID、窗口、单位、scope | runqueue/offCPU、softirq、配额、网络与内存压力 |

优先给稳定函数边界或显式 tracepoint/USDT 加低成本事件；具体是否需要源码修改由后续实施决定。优化构建的内联、模板、符号重命名会使 uprobe 不完整，不能因探针没命中就声称函数没运行。allocator 与 `memcpy` 探针也不能完整覆盖内联、定制池和共享引用。

可复用 BoostKit 独立 benchmark 分支中的序列化／解码／压缩埋点位置，但不能直接把旧的全局直方图当作当前请求关键路径。旧统计的粒度、request/TID 关联缺失、时间截断以及采集开关外的测时开销，需要先修正并重新量化；各阶段直方图不能配成同一个请求后相加。版本与逐项问题见 [历史 benchmark 埋点审计](05-kunpeng-optimizations.md)。

### 11.3 时间窗、抽样与损耗

建议起步规格：预热到吞吐、连接数与内存趋稳后再量；每次稳态采集窗先取 30–60 秒、系统 counters 1 秒一个点；每个条件至少 5 次独立重复并交错 A/B 顺序。它们是起步值：若事件稀少、长流或 P99.9 样本不足，应延长窗口和给出置信区间，不能因“达到60秒”就认为统计充分。

采集强度分级：

1. `P0` 仅业务计数、延迟和低频系统快照，建立无高频探针基线。
2. `P1` 增加少量 PMU 与 CPU 栈；99 Hz 可作为初试频率，实际频率、丢样、符号缺失和开销必须测量。
3. `P2` 聚焦一项调度／网络／内存假设，采 BPF 聚合或受限时窗事件；不要第一轮同时采所有高频事件。
4. `P3` 少量请求完整关联，用确定性 trace hash 抽样并传播标志；对错误／慢请求另保留来源标签，不与随机样本直接合并成无偏总体。

对每级与 P0 做同负载对照，报告吞吐、P99、CPU、RSS 的改变及重复波动；开销超过预定误差预算就降低强度或拆分复测。没有一个通用“perf/BPF固定低于1%”保证。

保存 `time_enabled/time_running`、PMU multiplex 比率、ring buffer 丢事件、BPF map 满／eviction、stack unwind 失败、采样权重及实际采样率。事件缺失导致的未配对 span 不能写成零时长，应标 incomplete 并报告配对覆盖率；尾部样本更可能丢失时要说明偏差风险。PMU 的 scaling 可以估算计数，不能消除阶段变化时的 multiplex 偏差。[perf stat 输出与计数运行比例](/root/redis_dev/kernel/tools/perf/Documentation/perf-stat.txt:589)

按同一窗口做 counter 差分；设备重置、counter wrap、进程重启和连接重建使差分失效时标记样本。百分位应从原始 histogram 或事件重新合并，不能平均多个窗口 P99，也不能将分段 P99 相加得到端到端 P99。

### 11.4 有条件的工具模板

以下**只在目标测量机**已安装对应版本工具、具备 PMU/trace 权限、构建符号和 backend 支持后使用。本篇没有执行这些命令。先检查 `perf --version`、`perf list` 与相应帮助，核对内核权限和 tracepoint 格式；BPF 是否需要 BTF、内核头或特定能力由所选工具决定。

```bash
# 将12345替换为目标服务进程。先确认PID/TID覆盖与输出目录。
FB_PID=12345
perf stat -p "$FB_PID" \
  -e task-clock,context-switches,cpu-migrations,page-faults \
  -- sleep 30
```

这只覆盖目标进程范围的计数，不能替代 NIC、其他内核线程或整机的 CPU 账本。具体版本是否包含全部既有线程／新线程，应与 `/proc/<pid>/task` 清单和已知线程行为交叉检查；如需按角色用显式 TID 集合或对应 scope。

```bash
# 仅适用于构建保留frame pointers、栈可正确展开的目标。
# 没有frame pointers时先评估受支持的DWARF方式与开销，不能照抄fp。
FB_PID=12345
perf record -F 99 -p "$FB_PID" --call-graph fp \
  -o /absolute/path/to/run/perf.data -- sleep 30
```

[perf record 明确警告](/root/redis_dev/kernel/tools/perf/Documentation/perf-record.txt:295)，省略 frame pointer 的构建使用 fp 会得到错误调用图。PROF 若采用其他展开方式，同样保存成功率和原始 build ID。

BPF 工具可从 BCC 官方工具中选择 `runqlat`、`offcputime`、`profile`、`tcpretrans`、`biolatency` 等能力，但先核对所安装版本的范围、过滤语义和事件定义，不在此给未经目标环境验证的一键脚本。[BCC 官方教程](https://github.com/iovisor/bcc/blob/master/docs/tutorial.md)。调度唤醒者可能在目标进程之外，只过滤 `current PID` 会丢掉关键 wakeup；应按事件中的目标 TID 和所需因果链过滤。

## 12. 实验先后顺序与交付物

下列 `OS0–OS7` 表示本章的执行顺序；统一 JSON 中的 `E0–E6` 表示跨报告的实验族，两者不以数字直接对应。例如 JSON 的传输比较实验族 `E4` 在本章 `OS6` 阶段执行。

```mermaid
flowchart TB
    A["OS0 固定版本、环境、正确性与计数口径"] --> B["OS1 无高频探针的低负载基线"]
    B --> C["OS2 到达率/并发扫描，找SLO与饱和拐点"]
    C --> D["OS3 按线程、CPU、内存、网络确定资源域"]
    D --> E["OS4 只针对候选瓶颈增加PROF/perf/BPF"]
    E --> F["OS5 一个变量的对照或补丁消融"]
    F --> G["OS6 TCP/URMA等价业务与总核预算比较"]
    G --> H["OS7 突发、慢消费者、混合业务与失败恢复"]
    H --> I["交付可复算数据、因果结论与未解决问题"]
```

| 阶段 | 实验 | 固定条件 | 必须输出 |
|---|---|---|---|
| OS0 | 正确性、线程／路径确认、counter范围确认 | 同一build、依赖、协议与安全 | 环境manifest、TID角色、生成方法与路径证据、错误分类 |
| OS1 | EVB noop、CPU noop、低负载RPC | 同payload与业务语义；缺失harness先补齐 | 每阶段span、CPU/op、基础分配与探针损耗 |
| OS2 | 闭环并发扫描与独立开环扫描 | 相同请求分布；先验证客户端能力 | goodput/latency/CPU/内存曲线、发压滞后、SLO拐点 |
| OS3 | 小包、整数容器、大包、异步等待 | 一次改变一个负载维度 | 资源压力分型，方法／大小分桶模型 |
| OS4 | 选定CPU／调度／内存／网络假设采集 | 相同稳定负载和CPU配额 | 栈、PMU、span、sched及counter对齐证据，拒绝的假设 |
| OS5 | 单项BoostKit补丁／参数／NUMA对照 | 匹配基线与依赖；不能混跨年大版本差异 | 一次优化改变哪个阶段、效果区间、成本转移和回归 |
| OS6 | TCP vs ubsocket/URMA候选 | 相同IDL、payload、安全、业务、总核数、客户端能力 | CPU及poller全账、复制/WR/CQE、内存、SLO与失败正确性 |
| OS7 | 突发、慢接收、长流、扇出与超时重试 | 明确故障范围、有限时窗与恢复条件 | 过载/拒绝、内存上界、超时残留、恢复曲线、尾部来源 |

OS6 分两种问题分别做：固定 offered load 比较延迟与资源成本；固定总资源预算比较满足同一 SLO 的最大 goodput。不能拿“TCP 4核”与“URMA 4核加2个独占poller”宣称相同资源下提升。安全要求不一致、跨机与loopback混用、不同压缩率、不同成功口径均需拆成不同实验，不能直接相减。

每次实验应保存：原始数据、环境与配置、窗口及采样覆盖、分母、丢事件和探针开销；结论使用“在这个负载／版本／资源预算下，改变 X 使阶段 Y 的某指标变化，其他证据与之相符”的表述。无法从共享设备计数精确归因时保留“域级增量”或“估算”，不要伪装成单请求精度。

最终负载模型应能预测三个可检验结果：给定业务率与字节分布需要多少核及内存、首先饱和的资源域是什么、改变线程／传输／补丁后瓶颈会移到哪里。预测与下一组实测不符时，回到分阶段服务需求、批量、共享资源与非线性假设修正模型；不能只追加调优参数。
