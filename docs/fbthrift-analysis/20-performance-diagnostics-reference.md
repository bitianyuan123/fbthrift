# TCP / URMA 性能诊断：观测能力、实验设计与优化依据

本文面向开发者和性能工程师，解释“测到了什么、怎样比较、下一项实验能排除什么”。全局矩阵和分析交付见[全景实验设计](21-performance-panorama.md)，执行命令见[性能诊断操作指南](19-performance-diagnostics-workflow.md)，环境恢复与功能验收见[双机操作指南](16-two-host-workflow.md)。已经取得的硬件结果见[2026-10-21 结果](18-two-host-results-20261021.md)。

当前工程已经具备 RPC 统计、连接统计、应用阶段采样、URMA 传输计数、进程/系统快照，以及独立的 perf stat、perf record、BPF 采集入口。**冷路径各阶段耗时、与 RPC 测量窗口严格对齐的 URMA 计数、每笔 WR 的 post→CQE 稀疏计时尚未实现。** 本文不会把现有计数解释成这些缺失的计时。

## 1. 先建立全局画像，再验证机制

性能分析首先在不同传输、消息大小、并发、连接数、方法和轮询方式上建立相同口径的整体认识，包含快点、慢点和普通点。以下每一层均覆盖选定的全景条件并保留独立运行目录；观察到差异后再做机制和参数实验，而不是只采一个慢点：

| 层次 | 回答的问题 | 当前入口与输出 | 使用限制 |
| --- | --- | --- | --- |
| 无诊断基线 | 同一负载下哪种传输更快，重复是否稳定 | `baseline`；客户端 summary、transport summary、结果表 | 不混入应用采样或外部 profiler 的数值 |
| 同时长无采样对照 | 诊断工具本身改变了多少性能 | 选择诊断层时先自动执行 `diagnostic-control`，负载点和时长与诊断相同 | 它也包含必要的 RPC 统计与资源采集，不是完全没有测量成本 |
| 应用采样 | 延迟主要落在排队、编解码、处理还是响应写出 | `app`；request / processor / scheduler samples、server stages | 采样有开销；不同采样器不是同一组请求 |
| CPU 计数 | 哪端消耗 CPU，指令、切换、缺页等怎样变化 | `perf-stat`；两端 perf 计数及运行比例 | 使用 profiler 自己的窗口；不直接算“每测量 RPC 的 cycles” |
| CPU 热点 | 哪个线程、函数、调用链消耗在 CPU 上的时间 | `perf-record`；两端 data、self / children / TID 报告 | 栈质量、符号匹配、样本数和丢失情况都影响结论 |
| 系统调用 | syscall 次数、错误返回及调用经过的墙钟时间 | `bpf-syscalls`；按 TID / syscall ID 聚合 | 不能观察用户态直接投递的全部 URMA 操作 |
| 调度与等待 | 线程离开 CPU 多久，唤醒后何时运行 | `bpf-offcpu`；offcpu / runqueue 直方图及格式核验 | offcpu 不是全都阻塞；运行队列归因需核验内核字段 |

默认全景入口为 `--diagnostic-points overview`：78 种受控条件涵盖 TCP、SEND、WRITE_IMM、READ，64 B 至 2 MiB、总在途 C1 至 C64、连接 K1/K4、CPU/EVB 与 noop/echo/serialize，以及不同轮询方式。它将同一条件集用于自动无采样对照和 app/perf/BPF，具体矩阵和后续尚未自动执行的轴见[全景设计](21-performance-panorama.md#2-本轮已自动生成的全景矩阵)。全景主命令还包含现有 pool 生命周期套件；其中详细 SDK 冷路径耗时与 profiler 仍有缺口。设备容量跳过项须单列，不能当通过。

`--diagnostic-points 65536:4` 保留为补采/复验入口；`baseline` 选择 `(64,1)、(64,4)、(65536,1)、(65536,4)`，均 K1。这里 `inflight` / C 是**整个客户端的在途请求上限**，不是每连接上限。该参数选择 app/perf/BPF 及其无采样对照的条件，不改变基础功能或独立 baseline 矩阵；非 overview 的显式 size:inflight 列表仍限制在已有四点。见[计划生成源码](../../tools/fbthrift-lab/v2_plans.py)。

每轮外部 profiler 只运行一种，应用采样关闭；`app` 才开启应用采样。不要同时开启全部 profiler 后，把结果作为正式吞吐排名。`diagnostic-control` 与诊断层均预热 2 秒、测量 15 秒；外部工具请求采集 10 秒。overview 的 app/profile/scheduler 每 100 次抽样，其他已有诊断点仍每 1000 次；低吞吐点须检查实际样本数及相对 control 的扰动。单一 size:inflight 选点每次重复增加四传输对照；overview 每次重复增加 78 组对照。仍需查看实际生成的 plan 和展开后的端点 argv，不能从指南默认值反推旧运行。见[采集隔离与时长](../../tools/fbthrift-lab/v2_plans.py)。

新版分析器从 effective plan 的 profile、应用采样开关、collector 和测量时长派生分组，不仅依赖 suite 名。旧记录缺少这些信息时保留 unknown，不把它当作无采样基线。见[measurement_signature](../../tools/fbthrift-lab/analyze.py#L14)。

## 2. 已实现的观测与源码入口

下表中的“计数”表示次数或字节累计，不表示相应操作已经有耗时分布。

### 2.1 RPC、连接和应用阶段

| 观测 | 记录及启用方式 | 实现入口 | 含义与边界 |
| --- | --- | --- | --- |
| RPC 成功、错误、超时、QPS、avg / P99 | 客户端 `record_type=summary`，始终记录；直方图始终累计 | [完成分类](../../thrift/benchmark/transport_lab/client.cpp#L757)、[summary](../../thrift/benchmark/transport_lab/client.cpp#L909) | QPS 用 window 成功数；时延用 cohort 成功请求。P99 是桶上界 |
| 连接建立、关闭、轮次 | `connection_sample`；每轮每连接 | [连接创建](../../thrift/benchmark/transport_lab/client.cpp#L254)、[连接输出](../../thrift/benchmark/transport_lab/client.cpp#L835) | 建链终点是 transport 建立并构造 Rocket channel；不包含首笔 Rocket SETUP / RPC 的完整成本 |
| 请求原始样本 | `--sample_every=N`；0 关闭；`--max_samples` 限制容量 | [issue](../../thrift/benchmark/transport_lab/client.cpp#L703)、[输出](../../thrift/benchmark/transport_lab/client.cpp#L893) | start、requestSent、complete、scheduled；含解码与必要结果检查，不能称为纯网卡 RTT |
| 服务端健康计数及阶段 | `--enable_observer`；`--sample_every` 控制阶段采样 | [Observer](../../thrift/benchmark/transport_lab/server.cpp#L227) | received、admitted、reply、timeout、overload；readEnd→processBegin→processEnd→writeBegin→writeEnd |
| 编解码采样 | `--profile_every=N`；0 关闭；预分配 contexts / records | [StageProfile](../../thrift/benchmark/transport_lab/StageProfile.h#L19) | preRead→postRead、preWrite→postWrite；另外保留中间区间及线程/root ID |
| CPU executor 与 EventBase | `--scheduler_sample_every=N`；0 关闭 | [TaskObserver](../../thrift/benchmark/transport_lab/SchedulingProfile.h#L53)、[安装](../../thrift/benchmark/transport_lab/SchedulingProfile.h#L126) | task 等待/执行墙钟、IO loop 忙闲；不替换业务 executor 配置 |
| 客户端 CPU、切换、缺页 | `resource_window`，`getrusage(RUSAGE_SELF)` | [快照](../../thrift/benchmark/transport_lab/client.cpp#L144)、[输出](../../thrift/benchmark/transport_lab/client.cpp#L973) | 全进程，包括 IO / setup 等线程；保存实际读取起止，不能假定与目标 measureBegin/End 完全一致 |
| 请求调试正文留存策略 | `server_summary.request_debug_payload` | [统一策略](../../thrift/benchmark/transport_lab/ServerConfig.h#L8)、[输出](../../thrift/benchmark/transport_lab/server.cpp#L274) | lab 对 TCP/URMA 均关闭正文留存，保留请求元数据；避免有限 RX lease 被已完成请求调试缓存长期占用 |

三个容易误读的区间：

1. `postRead→preWrite` 包括处理、调度、响应构造及部分序列化准备，不是纯 handler CPU。当前生成代码在 `preWrite` 之前进行 size pass 和初始输出缓冲分配，因此 `preWrite→postWrite` 也不是完整“响应编码全部成本”。精确边界见[测量参考](../../thrift/benchmark/transport_lab/measurement-reference.md)。
2. executor 的 task wait 从提交到该 executor 开始，不能覆盖此前全部 RequestPile 排队。task run 是墙钟区间，可能含被抢占时间，不是线程 CPU 时间。
3. observer 关闭时，零健康计数表示没有启用这项观测；不能据此声称没有错误。真正验收仍看端点退出、client summary、transport/feature validation 和清理结果。

### 2.2 URMA 数据面、内存和进程池

| 观测 | 已输出的主要字段 | 实现入口 | 不应推导的结论 |
| --- | --- | --- | --- |
| 实际 transport 与覆盖 | `transport_summary`，客户端关闭前、服务端连接销毁时；server coverage | [客户端捕获](../../thrift/benchmark/transport_lab/client.cpp#L501)、[服务端捕获](../../thrift/benchmark/transport_lab/ServerTransportProfile.h#L22) | 配置写了 URMA 不等于实际使用；缺少服务端记录不能当成 0 字节 |
| 投递、CQ 与拷贝 | post / send WR / receive post / CQE、batch / signaled / unsignaled、copied bytes、write errors | [统一字段](../../thrift/benchmark/transport_lab/UrmaMetrics.h#L59)、[Core 计数](../../thrift/transport/urmalab/Core.h#L135) | CQE 次数不是 WR 次数；严格模式只约束适配层 staging copy，不能称整个 RPC 没有拷贝 |
| 轮询与唤醒 | `poll_calls`、`empty_polls`、arm / event、timer wakes / late ns；嵌套 `poll_policy` | [Core progress](../../thrift/transport/urmalab/Core.cpp#L1063)、[Async drive](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp#L641)、[策略字段](../../thrift/benchmark/transport_lab/UrmaMetrics.h#L113) | 顶层 poll 是 provider poll；嵌套 policy poll 是 Core progress，不能混算；event 不等于硬件 IRQ 数 |
| 槽位与接收扫描 | `rx_held_slots`、`rx_ready_slots`、`tx_held_slots`、`rx_scan_steps`、release wakes / drains | [接收检查](../../thrift/transport/urmalab/Core.cpp#L1124)、[deliver](../../thrift/transport/urmalab/Core.cpp#L1179) | held 是快照占用，不是峰值时间序列；scan steps 不能直接换算耗时 |
| WRITE_IMM / READ 协议 | write/read WR 与 bytes、control WR、notification、credit、offer/ack、credit stalls | [指标输出](../../thrift/benchmark/transport_lab/UrmaMetrics.h#L101) | 控制交互不是业务 RPC 数；stalls 次数不是累计等待时长 |
| 实际内存 | requested/actual mode、logical/mapped bytes、requested/actual hugepage bytes、fallback errno/reason | [内存字段](../../thrift/benchmark/transport_lab/UrmaMetrics.h#L15)、[Arena 分配](../../thrift/transport/urmalab/ArenaMemory.cpp) | `prefer_hugetlb` 是请求；只有 actual `hugetlb` 才是大页样本 |
| 进程池 | `process_pool_snapshot`：阶段、active connections、TX/RX 占用/高水位、miss、quarantine；native register/import/cache 与 prepared pool | [snapshot](../../thrift/benchmark/transport_lab/TransportConfig.h#L225)、[池指标](../../thrift/transport/urmalab/ProcessMemoryPool.h#L22) | 池开启不等于缓存命中；每连接 summary 可能重复报告同一个整池 allocation，不能逐连接相加 |
| Native 注册/导入 | 阶段错误、成功注册计数、导入调用与缓存统计 | [注册调用](../../thrift/transport/urmalab/NativeProvider.cpp#L127)、[导入缓存](../../thrift/transport/urmalab/NativeProvider.cpp#L340) | 没有 registration/import 耗时直方图；`importFailures` 也可能含缓存容量/清理失败 |

`Core.registration_calls` 是按成功 prepare 路径估算的逻辑次数（共享池为 0，私有 SEND 为 1，bulk 为 2），不是围绕每个 SDK 函数计数的探针。具体实现见[Core prepare](../../thrift/transport/urmalab/Core.cpp#L254)。分析真实 Native 注册复用时，结合 native pool 统计和实际 mode；不要把两个字段的差异判成漏注册。

### 2.3 采集自身的成本

应用阶段采样会读时钟、获取线程 ID，并对预分配记录池加锁；容量用尽会报告 miss/drop，而不会无限扩容。[StageProfile](../../thrift/benchmark/transport_lab/StageProfile.h#L36) 和 [SchedulingProfile](../../thrift/benchmark/transport_lab/SchedulingProfile.h#L53) 都能看到这些成本。关闭原始样本后，客户端仍有每 RPC 直方图累计、callback 对象分配、必要时钟读取和正确性检查；并非“完全无观测”。见[requestSent](../../thrift/benchmark/transport_lab/client.cpp#L429)、[issue callback 分配](../../thrift/benchmark/transport_lab/client.cpp#L726)、[Histogram](../../thrift/benchmark/transport_lab/Histogram.h#L32)。

URMA Core 多数指标是所属线程上的整数累计；轮询策略本身不进行系统调用、动态分配或读时钟，读时钟在 Async 驱动层。不要未经测量就认定计数器是主要成本。逐包格式化、输出和全栈追踪则应留在独立诊断运行。

## 3. 建链、冷启动、稳态和退役必须分开

```mermaid
sequenceDiagram
    participant Main as 进程启动线程
    participant Setup as setup executor
    participant IO as EventBase
    participant Peer as 对端
    participant Retire as RetirementService 后台线程
    Main->>Main: 配置 / 模板 / 进程池 / 预热资源
    Main->>IO: 启动工作线程与连接
    IO->>Setup: 提交 prepare
    Setup->>Setup: 内存申请和预触页 / context、队列、注册
    Setup-->>IO: prepare 完成
    IO->>Peer: 控制连接和握手
    IO->>Setup: 导入远端资源 / bind
    Setup-->>IO: transport ready
    IO->>Peer: Rocket SETUP + 预热 RPC
    IO->>Peer: 测量窗口内 RPC
    IO->>Peer: 停止新请求，排空在途请求
    IO->>Peer: 优雅关闭 / FIN
    IO->>Retire: 资源进入退役，等待安全释放
```

图是职责与阶段关系，不声称客户端/服务端执行次序完全对称。实际 prepare 与 bind 在 setup executor 上完成，再回到 EventBase；客户端 transport 建立还包含控制连接步骤。见[TransportFactory prepare/bind](../../thrift/transport/urma_rpc/TransportFactory.cpp#L195)。

| 成本 | 当前能看到什么 | 如何设计实验 | 当前仍缺什么 |
| --- | --- | --- | --- |
| 进程启动、模板、池 prewarm | 进程/host 快照、`after_prewarm` process_pool_snapshot | 每次全新进程，单列启动到 ready；不能用后续连接统计代替 | prewarm 内部分配、注册、队列创建分别耗时 |
| 首次连接 | connection attempt→ready | 私有/池、首次/同进程后续轮次分开；同一线程数/NUMA/资源预算 | setup 排队、alloc/prefault、create、register、握手、import/bind 子项计时 |
| 首次请求与预热 | warmup 成功/错误/超时 | 单列首 RPC，控制预热策略；不把预热失败删去后继续声称完整成功 | 首次 Rocket SETUP 与首 RPC 各子步骤计时 |
| 长连接稳态 | window QPS、cohort 时延、采样、传输累计计数 | 足够长的测量与多次重复；同配置不同诊断层单独运行 | 严格同窗 URMA counter 增量 |
| 关闭/重连 | per-connection close、shutdown 成功/超时、跨轮 pool snapshot | 固定每连接工作量，比较同进程多轮；另算完整轮次 wall time | FIN、driver retire、最后 RX/TX lease 释放分别耗时 |

关闭成功与注册内存可立即归还不是同一事件。Core 退役需要 provider 确认安全，并等待剩余 lease；后台退役服务可能继续执行。见[retire](../../thrift/transport/urmalab/Core.cpp#L1285)、[退役服务](../../thrift/transport/urmalab/Core.cpp#L1378)。池快照可辅助观察是否归还，当前未在普通 JSON 中完整导出私有 Core 的全局退役队列。因此不能只凭 close 很快声称“资源释放已完成”。

当前 performance baseline 衡量长连接 RPC，不包含建链收益。短连接收益必须同时报告：建链、RPC、关闭、完整轮次 wall time、注册/导入复用和资源峰值。共享池把成本前移到 prewarm 时，不能仅比较后续 connect，然后声称全部启动更快。

## 4. TCP 与三种 URMA 方式怎样公平比较

固定同一组业务参数：方法、请求/响应字节、CPU work、IO / CPU 线程、连接数、全客户端 inflight 上限、闭环/开环、编码协议、IOBuf 模式、超时、预热/测量/排空时间、校验策略、应用采样策略。固定同一机器、绑核、NUMA、编译产物、依赖库、CPU 频率策略及后台负载。

三种 URMA 方式各自记录必要的传输资源：slot bytes、TX/RX slots、max parts/writes、CQ 容量、chunk、batch、signal、polling、memory 实际模式、池配置。SEND 与 bulk 对资源的需求不同；公平比较要求业务相同和资源透明，不要求强行使用不满足协议需要的同一 RX 深度。

建议分成四类结果：

1. **应用可获得的总体收益**：当前可用的 TCP 配置对比指定 URMA 配置，明确包含大页/池/轮询选择的综合影响。
2. **单一传输方式影响**：业务完全相同，三种 URMA mode 保持其他共同参数；各自必要资源差异逐项列出。
3. **单项优化收益**：同一种 URMA 模式，仅改变 batch、signal、poll、memory 或 pool 中一项。
4. **容量与可靠性**：连接规模、并发、长时间和关闭回收；不是仅看最高 QPS。

使用 `system` / strict `hugetlb` 做大页对照。`prefer_hugetlb` 可能回退，必须按两端实际内存归类；一端 huge、一端 system 应单独成组。映射大小按实际 `arena_mapped_bytes` 计算资源占用；逻辑注册范围按 logical/registered 字段核对。大页不是每个 message slot 都按大页切分，详见[内存方案](17-memory-allocation.md)。

对池模式，分别保存 `after_prewarm`、每轮连接前、连接关闭后和 worker 销毁后的 snapshot，核对 active、held、register/import 增量和 cache hit。全新进程、同进程重复连接、持续长连接是三种不同测试。不得把进程池“已开启”作为“已复用并获益”的替代证据。

闭环的 offered load 由响应速度决定，适合比较饱和前后的服务能力；开环需同时报告发送计划、generator lag、inflight drop、late drop、成功和超时，避免以低实际发送量制造好看的尾延迟。现有开环实现见[客户端 arrival 调度](../../thrift/benchmark/transport_lab/client.cpp#L663)。

## 5. 指标的分母与窗口

### 5.1 RPC 内部的两个人群

`window` 统计测量开始到结束之间完成的请求，可能包含预热期间发起但在测量窗口内完成的请求；`cohort` 统计测量窗口内发起/接受的请求，允许其在 drain 阶段结束。

- `success_rps = window.success / (window.end_ns - window.begin_ns)`。
- avg / P99 来自成功 cohort 的 start→complete；error / timeout 另有分布。
- 业务吞吐按对应窗口成功数 × 请求/响应字节计算，注明单向还是双向。
- 不把 window QPS 与 cohort latency 强行套入精确 Little 定律校验；边界在途、补发调度、请求分布和样本口径可能不同。
- 失败项不能混进成功项均值，也不能只保留成功请求的 P99 而隐藏超时率。
- 不用客户端 P99 减服务端 P99 得到网络 P99；两个分位数不是同一个请求，也不具有可直接相减的关系。

对应实现与字段见[complete 分类](../../thrift/benchmark/transport_lab/client.cpp#L757)、[summary 窗口](../../thrift/benchmark/transport_lab/client.cpp#L936)。

### 5.2 不同来源不能随意相除或相减

| 来源 | 时间/人群 | 可以做 | 不可以做 |
| --- | --- | --- | --- |
| RPC window | client 本机 monotonic 目标区间 | 同业务窗口 QPS、成功字节吞吐 | 与远端 monotonic 时间戳相减求单向时延 |
| client resource window | `getrusage` 实际读取区间、全进程 | CPU 秒 / 实际区间秒 = 平均占用核数；披露和 RPC 窗口偏差 | 假定与目标窗口完全同步、直接当纯 RPC worker CPU |
| client transport summary | 连接生命周期至 RPC drain 后、transport close 前 | 同一 summary 内 WR、CQE、batch、copy、mode 核查 | lifetime WR / measure cohort.success 得到精确每 RPC WR |
| server summary / transport | serve 生命周期；连接销毁时捕获 | 服务端覆盖、生命周期字节/错误、最终资源状态 | 用 client 窗口长度作为全部服务端计数的分母 |
| `/proc` 两次快照 | 明确读取起止，可能跨采样成本 | 同 PID/start_ticks 的增量和实际间隔 | 进程退出缺记录当 0；新 PID 复用接到旧曲线上 |
| perf / BPF | profiler attach 到停止，两个端点起止也不完全相同 | 同一次采集内 IPC、事件比例、每秒事件、热点 | profiler lifetime cycles / 测量窗口成功 RPC 数 |

runner 在自身计时到预热时长后发起 profiler attach，并不是从应用读取 measureBegin 后同步启用；建链快慢也影响重叠程度。host agent 显式写入 `profiler_lifetime; not_exact_application_measure_window`。见[runner attach](../../tools/fbthrift-lab/run.py#L553)、[host agent](../../tools/fbthrift-lab/host_agent.py#L426)。延长稳态能减少边界相对影响，但不会自动建立严格同窗证据。

平均批量 `send_wrs/post_calls`、signaled 比例、空轮询比例可用于同一连接生命周期的线索；先核对字段包含何种数据/控制 WR、零分母、阶段和采集完整性。多个连接合并应先求分子分母之和，再求比值，不能平均各连接的比例。两端实际内存是进程共享池时尤其不能重复加总。

## 6. 从系统到代码定位瓶颈

### 6.1 CPU、微架构和栈

先看客户端、服务端各自 CPU 占用和各 TID 的分布，再看热点。一个 IO 线程满核与整机 CPU 利用率低可以同时成立；增加 CPU handler 线程也不能自动缓解单 IO 线程的 post/poll/parse 成本。

`perf-stat` 从 task-clock、cycles、instructions、context switches、migrations、faults 开始。IPC 必须来自同一窗口、相同 scope 的 instructions/cycles；更低 IPC 只说明需要进一步检查，不能单独证明内存瓶颈。cache / TLB / stalled-cycle / 内存带宽事件需要目标 CPU 的实际 `perf list` 和厂商定义；不能把 x86 原始编码套到 ARM。事件与分组语法、权限和计数范围见 [perf-list](https://man7.org/linux/man-pages/man1/perf-list.1.html) 与 [perf_event_open](https://man7.org/linux/man-pages/man2/perf_event_open.2.html)。

本轮 `--perf-events` 原样保留事件/组表达式，不会悄悄删掉不支持的事件。检查 `<not supported>`、`<not counted>`、time running / enabled 或 running percent。事件过多发生 multiplex 时，perf 可能缩放值；不要再手工缩放一次，也不要比较严重不同的运行覆盖。精简事件组重新测量通常比堆叠所有事件更有效。[perf-stat 文档](https://www.man7.org/linux/man-pages/man1/perf-stat.1.html)

`profile_report.py` 的小摘要保留事件值、单位、runtime ns、running percent 与 multiplexed 状态，并报告缺失/无法解析；它不把计数归一化成 RPC。collector 同时保存有界 sysfs PMU 清单（设备数和事件文件名数均有上限，遗漏显式记录），只表示目标机公开了这些条目，不证明权限、事件可用或计数覆盖。Uncore/内存控制器事件通常还需要核对其 CPU/设备级 scope，不可自动归属目标 PID。[摘要工具](../../tools/fbthrift-lab/profile_report.py)、[PMU inventory](../../tools/fbthrift-lab/collect.py#L69)

`perf-record` 当前按 PID 采样，默认 99 Hz、`dwarf,8192`，保存时间、CPU、period，生成 self、children 与 TID 报告。self 是函数本体样本，children 包含子调用，不应逐行累加 children 百分比。先检查真实 build ID、符号库、unknown 栈、有效样本与采集错误。DWARF 抓用户栈有成本；改 frame-pointer 方案前必须确保被测二进制和关键依赖保留 frame pointer，不能只改 perf 参数。[采集/解码实现](../../tools/fbthrift-lab/host_agent.py#L441)、[perf-record 文档](https://man7.org/linux/man-pages/man1/perf-record.1.html)

热点优先按职责归类：业务/编解码、IOBuf/分配、Rocket parse/dispatch、URMA post/poll/slot scan、provider、libc、内核网络、调度。没有样本的线程不代表没有工作；只有 3 秒或少量样本时，不据几个百分点决定重构。

### 6.2 内存、NUMA、注册与大页

区分四种量：业务字节、用户态 arena、provider/驱动资源、整个进程/系统内存。arena 大小不能代表 RSS，更不能代表驱动所有锁定内存。

当前 collector 保存 `/proc/PID/{stat,status,io,sched,schedstat}`、线程快照，并按配置间隔保存 smaps_rollup、numa_maps、maps。它们可以观察 CPU/缺页/驻留与 NUMA 分布，但 snapshot 的读取有时间跨度，已退出线程可能缺失。[采集代码](../../tools/fbthrift-lab/collect.py#L138)；字段含义见 [Linux proc 文档](https://docs.kernel.org/filesystems/proc.html)。

system / hugetlb 对照检查：两端 actual mode、映射/逻辑大小、NUMA 归属、faults、TLB 事件（若支持）、CPU、QPS/P99、预热到 ready 的成本。当前 HugeTLB 路径包含显式分配、预触页和清零；这些成本属于冷路径，不能仅凭稳态缺页减少断言总成本更低。失败回退需保留 errno/reason，不能与 strict huge 结果混组。

注册与 import 的 CPU 热点可从采样看到，但热点百分比不是调用次数或单次耗时。在 Native `registerSegment`、create context/JFC、import/bind 前后补低频计时，是后续明确的工程项。注册缓存节约与大页节约也要分别实验，不能一次同时改变。

### 6.3 网络、设备与 IO

系统 `/proc/net/dev`、SNMP/netstat、softirq 和设备统计帮助识别 TCP 重传、丢包、队列及内核 CPU 工作。它们通常共享 host 或 network namespace，包含其他业务；应保存阶段增量并核对背景流量。本轮另补 `/proc/interrupts`，可辅助判断中断在 CPU 上的分布，但不能据累计 IRQ 次数直接推导当前 RPC 的中断成本。Linux 的通用接口、协议与驱动统计口径不同，`/proc/net/dev` 还会合并部分字段，不能把不同来源直接等同。[Linux 网络统计](https://docs.kernel.org/networking/statistics.html)

URMA 的数据面可能不经过普通 socket 网络栈；普通网口计数、TCP syscall 或 softirq 没增加，不能证明 URMA 没有传输。必须结合两端 actual URMA summary、有效收发和特性验证；需要设备带宽/拥塞结论时，再采集目标 URMA 设备/驱动公开计数及其版本定义。现有 raw transport bytes 也不是包含全部链路头部与重传的物理线速。

磁盘方面，lab 业务 payload 来自内存；观察到 IO 时先核对日志、perf.data、core、系统后台任务与换页。进程 `io` 与系统 `diskstats` 是不同范围，本轮系统快照补采 `/proc/diskstats` 用于设备级前后对照。diskstats 大多是累计计数，需处理重启/设备重置；不重复累加同一块盘和它的分区；busy 时间、累计 IO 耗时不能当作每个 RPC 的磁盘等待。[Linux IO 统计](https://docs.kernel.org/admin-guide/iostats.html)

新增 diskstats/interrupts 每文件最多保留 1 MiB，截断明确标记 partial；不存在/权限拒绝也保留状态。host snapshot 的 end 时间在全部读取完成后记录，增量计算需使用实际边界。[系统快照](../../tools/fbthrift-lab/collect.py#L198)

### 6.4 调度、阻塞与异步归因

CPU、内存、IO PSI 表示资源压力造成的停顿；关注同窗口 `total` 增量，并区分 some 与 full。系统 CPU full 没有与 memory/IO full 相同的可用语义，不用该字段推导“所有 CPU 已阻塞”。系统压力不能直接归属某个 RPC。[Linux PSI](https://docs.kernel.org/accounting/psi.html)

`bpf-syscalls` 按 TID / syscall ID 聚合次数、负返回与 enter→exit 墙钟。长 futex/epoll 等可能是正常空闲，也可能是等待关键资源；要与吞吐、线程职责、offcpu 和应用队列一起看。该时间含调度影响，不能直接当内核实际执行 CPU 时间。

`bpf-offcpu` 记录 switch-out→switch-in，保留离开时状态；只有核验目标 `sched_switch` 格式后才区分 runnable/preempt 并生成 runqueue 估计。睡眠到唤醒与唤醒到运行是两段；不能把所有离开 CPU 的时间称为调度器排队。当前脚本是聚合直方图，**没有通用 off-CPU 栈采集**，也没有完整锁竞争对象归因。[格式核验](../../tools/fbthrift-lab/host_agent.py#L486)、[脚本生成](../../tools/fbthrift-lab/host_agent.py#L608)

BPF 工具正常退出或只打印 `target_pid` 不足以证明采到了目标事件。当前入口要求存在相应的实际聚合记录；只有表头、脚本编译信息或没有聚合数据应视为缺少采集证据，而不是“没有 syscall / 没有等待”。[聚合证据核验](../../tools/fbthrift-lab/host_agent.py#L548)

进一步加 uprobe/kprobe 时，先枚举目标实际 probe/符号，限定 PID/TID、采集时间和聚合容量；优先已有稳定 tracepoint。bpftrace 语法与版本有关，当前部署版本和生成脚本应随结果保留。其 tracepoint/用户态探针及聚合用法参见 [bpftrace 官方教程](https://github.com/bpftrace/bpftrace/blob/master/docs/tutorial_one_liners.md?plain=1)。新增探针是专项实验，不能声称现有入口已经自动覆盖所有锁、注册函数或硬件提交。

异步路径尤其要避免以下错误：

- IO 线程调用 post 返回快，只说明提交 CPU 路径快，后续设备/CQ/调度等待不在该调用栈内。
- `requestSent` / write callback 是各 transport 定义的发送完成边界，不等价于对端应用已经处理。
- 软件观察到 CQE 的时刻晚于硬件产生 CQE；两者差值可能来自轮询/事件/抢占，现有计数不能分解。
- processor root ID 可在同进程内关联部分调度记录，不是客户端 sequence 或 Rocket stream ID；不能按样本序号跨机拼成单个请求。
- read/write 回调、handler、序列化与 transport 生命周期可能跨线程，函数采样的 inclusive 时间不能直接相加为端到端 RTT。

## 7. 64 KiB / C4 SEND 劣化：待验证假设与证伪方法

首轮相同业务下，64 KiB / C4 的 SEND QPS 约为 TCP 的 0.768 倍；64 KiB / C1 的 SEND 却更快。数值来自一次短运行，支持“负载相关”的观察，**没有直接证明某个瓶颈**。详细数值和证据边界见[结果第 3 节](18-two-host-results-20261021.md#3-首轮性能数值)。

后续上传的 [more.log](../../tmp_log/20261021/1600-002/more.log) 回显又确认：`baseline-WlxbhkFp/run` 的功能 31/31 完成，性能 16 点各 3 次、共 48/48 完成且传输验证 valid。命令指定预热 2 秒、测量 5 秒，未展开实际时间窗口原件。64 KiB / C4 汇总如下（avg/P99 是分析器合并后的时延统计，不是三次 P99 的平均）：

| 传输 | QPS | avg µs | P99 µs |
| --- | ---: | ---: | ---: |
| TCP | 13,507.07 | 292.147 | 380.927 |
| SEND | 10,364.33 | 354.535 | 401.407 |
| WRITE_IMM | 37,917.20 | 85.857 | 111.615 |
| READ | 34,344.47 | 101.433 | 119.807 |

SEND 三次 QPS（10386.4、10357.6、10349.0）均低于 TCP 三次中的最小值 13256.8，汇总低约 23.3%，因此劣化有重复证据。URMA 性能分组记录两端实际均为 2 MiB HugeTLB，不能把差异归因于本组基础页回退；也不能据此推断所有功能项的实际页模式。日志没有运行 commit/二进制哈希，上传日志的 Git 提交不能替代被测构建身份。这些结果仍未定位热点或等待来源。

该慢点纳入全景矩阵，与其他大小、压力、执行方式和轮询方式一起观察；它不是全景采集的唯一目的。完成全局工作组成与资源效率对比后，再用 `--diagnostic-points 65536:4` 或定制受控计划复验如下假设。既检查此点能否改善，也检查低并发、大消息和其他传输是否回归：

| 假设 | 现有源码/计数依据 | 最小实验与预期观测 | 什么结果会削弱该假设 |
| --- | --- | --- | --- |
| SEND 分片与 TX 容量限制流水线 | chunk=4072，64KiB 仅业务负载就至少 17 个分片；4 笔至少 68 个，当前该点 TX slots=32，Core 的 flight 跟踪也按此容量；真实还含协议和 IOBuf 分段 | 保存实际 WR / post / CQE 与 held；固定 mode/slot/batch，仅将 TX 容量按可承受预算增大，重复测量；看是否吞吐升、排队降 | 调整容量没有可重复收益，held 不高，CPU 热点也不在相关路径 |
| 批量/选择性 CQE 未达到预期 | 配置 batch16 / signal16 只是上限/策略；批次末尾仍需 signaled | 对比 `(16,16)、(1,16)、(16,1)`，核对实际 batch / post / signal 比例与 CPU；三种 URMA 各做自身对照 | 比例确实显著改变，但 QPS/CPU/尾延迟不随之改善 |
| 单 EventBase 在 post/poll/状态管理耗尽预算 | 改前 Core 线性扫描 RX；本轮已改 resident 索引、精确释放及直接 CQE 查找。Async 仍按 turn 限制 poll 次数和时间 | 先复测本轮优化，再按 TID 看 Core/Native/MetadataPool 热点；同时看索引访问、empty polls、time/count budget yields；后续只改一项 poll budget | 热点在业务 handler/codec 或线程大量 offcpu；scan/poll 占比很低 |
| adaptive timer/事件或线程抢占延迟 | timer wake late、policy yields/transitions 已输出 | 同样负载比较 busy / adaptive timer / adaptive event；看 CPU、tail、timer late、runqueue，而不是只看 QPS | busy 只加 CPU 不改善时延；迟到和调度等待很低 |
| 编解码/分配掩盖网络优势 | serialize_cpu 是普通 binary 路径；client callback 有分配，服务端响应需要构造/编码 | app profile + perf hotspots；同业务字节对照 serialize/echo 与 CPU/EVB 调度；保证不是同时改变负载 | 三种 URMA/TCP 相同编解码占比且不构成主要时间，transport 改动有独立收益 |
| NUMA/内存带宽或 TLB | 实际 huge、绑核/内存位置可核验，但 huge 本身不是瓶颈证据 | 固定 CPU/NUMA，system/strict huge 独立对照；必要时目标 PMU 事件 | 定位相同且相关计数无变化，改变页策略无重复收益 |
| 测量长度或背景干扰 | 后续 3 次短窗口已重现；仍缺长窗口与背景计数 | 相同二进制更长窗口、多次、随机/交错顺序；对照 host pressure 与后台流量 | SEND 劣化在独立重复中稳定，背景干扰无对应变化 |

TX 容量推理不是要求一次容纳所有请求全部分片；实现可以等待 CQE 逐步继续发送。`tx_held_slots` 是内存 lease 占用，也不等于活动 WR/flight 数。只有容量与进度效率实验能判断增加容量是否有效。SEND 数据路径见[pump](../../thrift/transport/urmalab/Core.cpp#L505)，批量参数见[计划生成](../../tools/fbthrift-lab/v2_plans.py#L337)。

不要用“把超时调大”作为性能修复；不要根据高 held 一项释放仍被上层引用的 IOBuf。已修复的请求调试正文留存有独立根因与回归，当前应先确认实际策略字段，再判断是不是同一问题。

## 8. 优化顺序、收益和回归代价

| 优化候选 | 进入条件 | 正向验证 | 必须同时验证 |
| --- | --- | --- | --- |
| 减少热路径日志/诊断 | profile 或系统 IO 显示格式化/输出成本 | 相同 workload 关闭可选采样后 CPU/QPS 改善 | 必要错误、实际传输、模式/内存身份和退出结果仍保留 |
| 调整 batch / signal | post/CQE 成本占比高，实际批量偏小 | 单变量对照减少调用/CQE 且性能改善 | 低负载 tail、批尾完成、TX lease、FIN/关闭安全 |
| RX/TX/metadata 索引优化 | scan 热点与规模共同增长 | 指令/扫描步数下降，规模扩展改善 | 乱序完成、重用、跨线程 lease release、错误退役；不是只跑 ping |
| polling / 调度调整 | timer/预算/线程等待已有证据 | 同一资源下延迟或吞吐改善 | busy CPU 成本、公平性、空闲唤醒、停止与超时、有界工作量 |
| 大页/NUMA | TLB/缺页/位置成本显著 | actual mode 已确认的独立对照 | prewarm 成本、mapped 预算、缺页失败与回退、远端页配置 |
| 注册/连接池 | 冷路径 register/import 成本或重连压力明显 | 首轮/后续轮次成本降低、真实 cache hit | 完整启动成本、容量耗尽、并发回收、quarantine、长期资源上界 |
| 编解码/分配 | CPU 栈和 app 阶段一致指向 codec/allocation | 业务相同、减少指令/分配、RPC 指标改善 | 内容/错误语义、IOBuf 所有权、strict staging copy 边界 |
| handler 线程/CPU work | CPU executor 饱和或排队明显 | task wait/CPU 与吞吐共同改善 | IO 线程是否转为瓶颈、NUMA、过量线程调度和 P99 |

### 发布构建与诊断构建

正式性能使用相同优化等级的二进制；保留可追溯 build ID 和单独符号，不以“Release”标签代替实际 CMake/编译参数。调试构建、ASan/UBSan、全量校验与高频 profile 用于正确性/诊断，不与正式吞吐直接混排。

目前已有运行时开关关闭原始请求、processor、scheduler 和 observer 采样，v2 无诊断基线会设置这些开关。没有实现“Release 自动删除所有计数器/日志”的统一编译开关；也没有证明这样做一定显著提升性能。

若要进一步工程化，优先把高成本可选追踪与必要统计分开：稳定的最终 summary 和错误状态保留；细粒度时钟/trace 采样默认关闭、预分配有界存储、退出后格式化；用同一优化构建比较开启/关闭的测量扰动。只有确认分支/整数累计仍是显著热点后，再考虑编译时裁剪，并维持字段 schema 与“不可用”标识。不能让缺失统计被解释成零错误或零拷贝。

## 9. 当前缺口与最小工程增补计划

以下为**尚未实现**的能力，不属于本轮已有验收：

| 优先级 | 增补内容 | 最小设计 | 为什么需要 |
| --- | --- | --- | --- |
| P1 | 冷路径分项计时 | 每连接/每 pool 的 setup 队列等待、alloc/prefault、context/queue、register、hello、import/bind、返回 IO；只在阶段边界读时钟 | 判断建链成本和池收益来自哪里，避免以 connect 总耗时猜注册瓶颈 |
| P1 | 同窗 URMA 计数 | 在所属 EventBase 采集 begin/end counters，记录实际采集起止；与 client window 显式对应，server 另需协同边界 | 才能可靠计算每测量 RPC WR/post/CQE、每成功字节指令等组合指标 |
| P1 | SDK 注册语义细分 | 保留旧逻辑字段，新增实际 attempt/success/failure/duration，pool/prepared 分开 | 区别模型计数、缓存命中和实际 SDK 工作 |
| P2 | post→CQE 稀疏软件时延 | 默认关闭；每连接固定有界采样；记录 post accepted 与 observe CQE；标明 selective-signaling 分组、丢样与覆盖 | 区分提交和观察完成的间隔；它仍不是设备本体或纯链路时延 |
| P2 | 退役可观测 | 导出既有 pending/quarantine，并增加 submit→driver retire→最后 lease release 时间 | close 成功后是否及时释放、池是否存在资源拖尾 |
| P2 | 诊断窗口严格同步 | 由应用阶段事件控制或记录 perf enable/disable 的实际对应关系 | 将当前“重叠稳态”提升为可计算每 RPC 开销的同窗采集 |

这些项目是全局观测建设的明确任务，不以某个慢点出现为唯一启动条件。按冷路径、稳态、退役阶段分别建设，并在各传输和不同负载上验证。逐 WR 计时、全栈和日志应提供可关闭的有界采样，测量自身扰动；新字段必须定义容量、丢样、时钟域和样本人群，测试覆盖成功、错误、超时、关闭与复用。

## 10. 每轮结论应怎样写

每项结论附以下信息，足够复核即可，无需默认转移整个结果目录：

1. 运行身份：两端 commit、编译/依赖身份、机器/boot、工作负载、NUMA、实际 mode/pool/memory、采集配置。
2. 有效性：端点退出、传输/特性验证、清理；profile 是否真正采集、事件是否支持、栈/样本覆盖。
3. 基线：每点重复次数、各次 QPS/avg/P99、CPU、离散程度；剔除项及理由公开保留。
4. 线索：哪端哪线程、哪个阶段/函数/计数变化；声明测量窗口和分母。
5. 假设与实验：每次只改什么、预期怎样、什么观测会反驳。
6. 结论边界：已证明、支持但未证明、仍缺的证据；未采集字段不是零。

第一轮先按[操作指南](19-performance-diagnostics-workflow.md)完成全景采集，交付[全景设计](21-performance-panorama.md#4-分析顺序与需要交付的结果)中的覆盖、性能/资源、工作组成和扰动对比，再安排机制实验及观测工程增补。参考中的未实现能力不得标成已采集，也不应因已有单点解释而省略其他传输和负载。

## 11. perf-record 解码与故障恢复

`diag2.log` 的停止点来自解码工程：旧控制端 RPC 等待上限 120 秒，而 worker 会串行执行多个 perf 报告，再为每个线程重新扫描整个采样文件，累计允许时间远大于 120 秒。旧流程又在解码后才回收业务文件，导致两端已经正常退出，控制端却没有业务汇总可验收。该轮保留 unverified，不补判通过。

当前流程在两端停止后，先回收原始文件并把端点退出状态、验收与 `artifact_retrieval` 写入 `run.json`，再解码。读取文件先落 `.part`，完整后替换，失败不会覆盖已有完整证据。每端 `profile.decode_timeout_seconds` 默认 300 秒、上限 3600 秒；RPC 等待另留 60 秒余量。超时的解码进程组会被停止，后续指令不能消费此前迟到的 RPC 回应。

10 月 22 日的第二次故障说明“固定五条命令”还不够：`panorama-uh0KtPd9` 首项业务有效，但 self/children 仍输出零阈值、不限行调用树，children 用尽共用的 300 秒预算，script 没有启动。线程清单和报告核验放在全部命令之后，连已完成的 self 都未核验。随后收到的 children stderr 末 20 行均为 `addr2line ... could not read first record`，路径对应采样服务端 Build ID `832221c032f87c3feaccdeb2815ea195d93fee57`。[本次现场证据](validation/20261022-perf-record-decode-failure.json)

当前解码配置与执行顺序如下；完整源码是 [decode_perf_file()](../../tools/fbthrift-lab/host_agent.py)，伪代码中的核验会立刻完成，不等后面的重解析结束：

```python
profile = dict(mode="perf-record", frequency=99, call_graph="dwarf,8192",
               decode=True, decode_timeout_seconds=300,
               detail="summary", inline=False, per_thread=True)

# 每端先保全 .data、业务 JSONL、退出状态；全部负载已停止。
script = perf_script(hide_call_graph=True, fields="pid,tid")
sampled_tids = validate_inventory(script)  # 先取得线程集合，不做 DWARF/符号展开
header = perf_header()
buildids = perf_buildid_list()
self_report = perf_report(children=False, call_graph="none", inline=False)
validate_report_tids(self_report, sampled_tids)
children_report = perf_report(children=True, call_graph="none", inline=False)
validate_report_tids(children_report, sampled_tids)
```

self/children 仍按 `pid,dso,symbol` 分组，零百分比阈值保留有样本的线程和符号，但不再逐符号打印调用树。self 是本体热点；children 仍做调用链累计，因此仍需要 DWARF 展开。关闭 inline 指关闭内联函数的源码级展开，不等于关闭物理调用链回溯。children 百分比不能相加解释为总 CPU。summary 的 `script.txt` 是无栈 PID/TID 清单；调用链原件始终保存在 `.data`。[perf report 选项](https://man7.org/linux/man-pages/man1/perf-report.1.html)

`detail="full"` 先生成独立 `inventory.txt`，再执行上述平面报告，最后只生成一份带符号的完整采样调用链 `script.txt`。它使用采集文件中已有的用户栈，不改变采样频率或重新执行 RPC。`inline=True` 是额外的内联展开选择，会显式传 `--inline`；默认 `--no-inline`。full 也受总预算限制。这里的“完整”指请求导出采样中已有的链，不保证 8192 字节用户栈没有截断、每帧都可展开或依赖符号齐全。

`*.decode.json` 记录 `detail/inline/representation`、步骤顺序、每步用时、输出字节、返回码、失败原因及有界 stderr。总预算中留出核验时间；后续 children/full 超时不会清空已经完成的线程清单和 self 核验。`thread_coverage` 仅证明采样 TID 在报告中出现；`symbol_quality` 单独标记已观测到的解析警告，没有告警仍是 `not_assessed`。没有样本的线程不等于没有工作。

上游 perf 在读取 addr2line 子进程第一条响应失败时会输出上述 warning；原因可能在读取等待、子进程失败或工具/输出格式，不能仅凭这句话判断缓存 ELF 损坏。[perf 源码](https://raw.githubusercontent.com/torvalds/linux/v6.6/tools/perf/util/srcline.c) 操作者后续检查确认：perf 是该机发行版的 6.6 构建，`libdw-dwarf-unwind=on`、`libbfd=OFF`、`libunwind=OFF`；使用 `/usr/bin/addr2line`，GNU Binutils 2.41。缓存是带 debug_info、未 strip 的 AArch64 ELF，file/readelf 都给出与采样一致的 Build ID。因此不能把 libunwind 关闭解释成没有 DWARF 回溯，也不能再把“缓存不存在/架构不符/Build ID 不同”列为本例已成立的原因。仍需核对地址解析响应时间、具体调试节和工具交互。检查命令保留如下：

```bash
LAB_ELF=/root/.debug/.build-id/83/2221c032f87c3feaccdeb2815ea195d93fee57/elf
perf version --build-options
command -v addr2line
addr2line --version
file -L "$LAB_ELF"
readelf -n "$LAB_ELF" | sed -n '/Build ID/p'
readelf -SW "$LAB_ELF" | grep -E 'debug_info|debug_line|symtab'
LAB_ADDR=$(nm -n --defined-only "$LAB_ELF" | awk '$3=="main" {address="0x"$1} END {print address}')
if [ -n "$LAB_ADDR" ]; then
  time timeout 10 addr2line -e "$LAB_ELF" -a -i -f "$LAB_ADDR"
fi
```

最后一项只验证 `main` 的一次地址解析及耗时，不代表所有采样地址或 perf 的持续请求协议都正确。若 ELF 的 Build ID 不符、文件缺失或读取失败，先保留证据并恢复对应版本；若独立 addr2line 正常但 perf 内联仍报错，再核对该机 perf/binutils 组合。不要未经检查删除整个 build-ID 缓存、重编二进制或用屏蔽 warning 代替修复。

已有 `.data` 用 [decode_profile.py](../../tools/fbthrift-lab/decode_profile.py) 在新目录重解码，命令见[操作指南第 0.2 节](19-performance-diagnostics-workflow.md#02-只修复已有-perfdata-的解码)。输出包含输入文件和解码器哈希，原始 run.json 和失败状态保持不变；重解码成功不等于原采样运行成为无采样基线。控制端对原件回收、解码和报告回收输出阶段开始/结束和 15 秒进度；两端解码目前仍按顺序执行，进度记录可区分文件传输与解析等待。

`workload_status=completed` 表示业务证据独立完成；整体 `status=failed` 仍可能来自 `profile_decode` / `profile_retrieval`。只有两端退出成功、原始证据已回收、传输/特性验收通过且没有业务/清理错误时，显式 `--continue-diagnostics` 才能继续其他组；最终工作流仍报告诊断不完整。正式性能分析不会把这些失败的采样运行自动补成有效基线。

这次改造缩短解码工作量并保全证据，不改变 profiled RPC 的工作负载，也不能用“解码更快”作为 URMA 数据路径性能提升。

## 12. 已完成 stat 后的补采合同

更新后的完整日志已确认 stat 与 73 项 record 补采完成；当前读取 control/app/stat/proc/record，补两层 BPF。原五组失败仍按原件离线恢复，不重新跑同一 record 清单。[操作指南第 0 节](19-performance-diagnostics-workflow.md#0-从已完成-stat-和-record-的阶段继续)给出完整块。`run-server1.sh --suites perf-record` 仍会追加功能和 control；它用于新实验，不能当作精确补采命令。

`profile_recovery.py` 只读某一层原始结果和原计划，按 `(matrix_index, repeat_index, parameters)` 匹配执行证据。只将没有任何 run 记录/目录的项写入 `retry-indices.json`；原件齐全的解码失败列为 `redecode_existing`，业务/清理/collector 失败或原件缺失列为 `review_required`。记录损坏、不匹配、重复或仍在运行会拒绝生成筛选结果。补采只改变报告展示配置，不改变事件、频率、DWARF 栈大小、负载、端点或用户的解码预算。

`run.py --indices-file` 保留原 matrix 顺序、repeat 和 index，保存筛选来源及哈希，在新目录执行；它不会推断索引是否安全，须使用已核对的 recovery 清单。空、重复、非整数或越界索引被拒绝，不会解释成“全部”。工具目前不自动合并原结果、离线重解码和多个补采批次；不能反复使用旧清单而把重复执行称为新缺口。

重新分析旧 workflow 时，analysis-only 在新目录写报告而不复制原件；`system_report --artifact-root OLD_RUN` 明确分开分析目录和原件目录。原始 `.data` 与新解码 manifest、原 run 与补采 selection 都要保留关联。具体实现见 [profile_recovery.py](../../tools/fbthrift-lab/profile_recovery.py)、[run.py](../../tools/fbthrift-lab/run.py)、[system_report.py](../../tools/fbthrift-lab/system_report.py)。

Redis 的采集经验用于选择工具和验证统计口径，不将 Redis 数字迁移为 fbthrift 的性能结论：stat/proc 先判断哪个线程运行/等待，应用 PROF 给阶段，record 补 on-CPU 路径，BPF 补系统调用/睡眠/调度；已有原件优先离线解码，已取得页统计时只补缺少的 VMA 关联。历史提交、来源路径和本地回归见[工程验证](validation/20261022-perf-record-recovery.json)。

## 13. 数值报告的覆盖与导出状态

10 月 22 日 [1123-001 核对](23-profile-coverage-and-recovery-20261022.md)确认 app/stat 各 78 项双端已记录，
但指南在 `set -e` 下遇到 overview 的缺项退出码 2，未执行后面的数值报告。
随后又将原件目录当作新 review 目录，报告得到 0 条件。两种情况都不能解释成“所有系统数据未采集”。
修正后的操作显式保存各报告返回码，并分别指定分析目录和原件根。

[`system_report.py`](../../tools/fbthrift-lab/system_report.py) 读取 control/app/stat 的分析及 stat 原件。
分页模式仍通过 `next_offset` 继续；`--output NEWFILE` 则遍历全部条件，终端只给导出摘要。
每条件超过 1 MiB 或无法解析时，文件记录 `system_condition_error(index, condition_id, reason)` 并继续其他条件，最终返回 2。
`processed_conditions` 是尝试读取数、`printed_conditions` 是成功写出数、`failed_conditions` 是失败数；
`omitted_conditions` 包含失败及未访问项，`remaining_unvisited_conditions` 只含未访问项。
导出时 `next_offset=null` 不代表没有失败，须看错误计数及 `export_complete`。

线程明细来自 `proc_deltas`，以 `tid:start_ticks` 区分 TID 复用，保留线程名、采样数、CPU 和调度计数。
排序使用已观察区间内 user+system 秒数，默认输出前 16 个生命周期，范围可用 `--thread-limit` 调整；
缺任一 CPU 成分时不计算总秒数，排到末尾。总计仍包含所有已观察生命周期，明细省略量单列。
各线程观察区间可以不同，不能直接将这个排序当成测量窗口的 CPU 占比。

`export_complete=true` 只证明报告遍历完成。`perf_stat.status=missing`、不支持的事件、
应用阶段覆盖不足、线程省略等仍保留在记录中；报告不会补零或把原失败改为通过。
整机网络/IRQ/I/O 差分、设备端口计数、record 热点和 BPF 聚合不在该报告输出范围。
现有采集代码有主机及进程快照，不等于每份目标原件已完整或可全部归因给 RPC；须继续核对实际文件与时间窗。


## 14. 终端数值证据与分析边界

完整日志更新至 11:46:40，73 项补采/146 端点解码均有效，直接 record runner 没有自动启动 BPF。[现场证据](validation/20261022-terminal-evidence.json)保留旧快照、最新完成数和命令行。环境只允许文件进入，证据必须通过终端打印返回；第 13 节的文件导出不是当前交付步骤。

[`next_step.py`](../../tools/fbthrift-lab/next_step.py) 将已有数值打印、仅补 BPF、打印 BPF 分为三个前台操作。报告工具在独立目录，原 runner/agent/二进制保持原版。BPF 恢复根据原计划和已有记录筛选，计划参数和哈希校验，不会把旧失败重标为完成；新状态文件避免同一入口重复执行。完整扫描会消耗资源，应在采集间隙进行。实际命令、目录、时长和失败后操作见[第 19 章](19-performance-diagnostics-workflow.md#0-从已完成-stat-和-record-的阶段继续)。

| 来源 | 终端中应保留的证据 | 不能推出什么 |
|---|---|---|
| capture-time host metadata | role/机器/kernel、binary SHA256、源码 HEAD/dirty/diff、perf/BPF 版本，身份组总数/省略 | 源码 HEAD 不是编译 commit；ldd 路径不是库内容一致性 |
| [`system_terminal.py`](../../tools/fbthrift-lab/system_terminal.py) | 全条件业务、窗口、进程 CPU、PMU count/unit/runtime/fraction/status、阶段覆盖、传输计数、TID 生命周期 | 不混合 10 秒 profiler 和 15 秒 RPC 分母，不补缺测为零 |
| [`profile_terminal.py`](../../tools/fbthrift-lab/profile_terminal.py) | self/children 的实际符号行及事件、TID self 份额；BPF calls/errors/微秒直方图 | children 不相加；self 份额不是线程 wall-clock CPU%；BPF 桶不能恢复精确总时长 |
| [`os_terminal.py`](../../tools/fbthrift-lab/os_terminal.py) | CPU tick、RSS/PSS/HugeTLB、NUMA 各页大小、缺页/回收/swap、进程 I/O、netdev/Tcp/TcpExt、磁盘/IRQ、PSI | 主机共享计数不能全部归因 RPC；netdev 不能代替 UB 设备端口流量；sector 不擅自换算物理页 |

OS 指标分别附采样窗。按主机/boot、PID/start_ticks 和时钟身份分段；缺身份、途中计数回退、文件截断和设备身份变化阻止差分。退出后的主机样本不延长进程观察窗。CPU guest 计数与 user/nice 存在重叠，不能全部相加；RSS 和 HugeTLB 也按各自定义列出，不伪造总物理占用。

终端输出遍历全部条件；默认 record 每端选 self 份额最高的 4 个 TID、每 TID 前 3 个符号，另给全 TID 份额。BPF 按调用数/直方图样本数选线程，不作为等待总时长排名。磁盘/IRQ 各前 16；所有截取均保留省略数。重点条件再增加明细和函数名长度，必要时从原 perf.data 离线输出完整调用链。报告页只有在完整条件/轮次能放下时才前进，不输出半条再跳过。

这些证据可支持全条件筛选及按线程/阶段/传输/OS 交叉验证；仍不能替代未采集的 SDK 冷路径分项、严格同窗每 RPC/WR 时延和设备计数。新工具本地验证证明可读取和保留口径，目标数值返回后才能判定瓶颈排序。优化收益需要相同制品/环境和无采样对照的重复实验。
