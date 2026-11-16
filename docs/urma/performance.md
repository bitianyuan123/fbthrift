# fbthrift on URMA：综合性能分析

本文固定可复算的性能结果、计量边界和剩余问题。当前源代码基于 fbthrift
`d375dd87a3867676c4c903404e80bfdc895cc8b6`，使用独立 urmalib
`ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec`。源码分析日期为 2026-11-16；
本文硬件性能数据采于 2026-10-26—27。库化后的制品只有本地软件回归，尚无新的双机硬件性能结果。

**首版性能交付已完成，质量为“保留已知缺陷”；“相比 TCP 不存在显著 URMA 附加瓶颈”的严格目标未通过。**
工作线程执行的小包场景吞吐优于 TCP，单位 CPU 成本却更高；事件线程执行同一短业务时，
URMA 吞吐低于 TCP，且 RTT、P99 和单位 CPU 成本均较差。以下数值支持这些判断，不能据库化成功改写结论。

- [架构与原生流程](architecture.md)、[URMA 详细设计](transport-design.md)、[源码修改分析](change-analysis.md)解释实现。
- [开发者指南](developer-guide.md)、[配置](configuration.md)、[测试与采样](testing.md)给出执行方法。
- [综合性能数据表](performance-data.csv)保留 27 个有效 control 运行的必要数值；不包含原始执行日志。

## 1. 测量对象与版本身份

这里使用 AA、AB、YZ、L、N 作为**数据集标识**，不是协议版本或建议执行顺序。
性能结论同时绑定二进制、负载和配置；相同 Git checkout 不足以证明已安装 ELF 来自该源码。

| 数据集 | 用途 | 可使用的结论 | 限制 |
|---|---|---|---|
| AA | 首版选定制品；12 次 control | 小包 C64/K4 两种执行位置的吞吐、RTT、CPU、内存 | 没有该制品的新 app 六段或完整 record 符号分账 |
| AB | 同一新制品上派发预算 16/1 对照；15 次 control、2 次 app | 事件循环返回边界对提交、完成观察和尾延迟的影响 | 候选失败，未替换 AA；不能将其阶段数填入 AA RTT |
| YZ | 描述符池改造前制品；C256 工作线程及 C64 事件线程 app/record | 线程交接、flush、用户态/内核热点的位置 | 旧热点比例不能换算 AA、AB 或库化制品的 CPU 时间 |
| L | 较早制品；四负载点 × 四传输 × 三重复 | 小包低并发与中大包的模式差异 | 轮询参数及代码不同，不是当前制品的性能矩阵 |
| N | 较早 TCP 编码池的单次 record 对照 | 缺页下降与复制成本之间的区别 | 有仪表且每臂一次，不是稳定性或最终版本结论 |
| 当前独立库消费 | 本地 static/shared、安装消费者、TCP-only、构建工具回归 | 接口、链接、生命周期和工具路径可运行 | FakeProvider/native ABI shim 不证明真实 DMA 或性能无回退 |

精确二进制 SHA-256：

```text
AA.server = 353e45756a82359474f6a63867733a6d53562c3da79bb249b3ba46b8b3331b96
AA.client = 05486757b6d4f3f3cc49d8ee3c20b73cd7448bf33b0f5a2936dffd681360e45f
AB.server = a81ac92245cba813f8d9c5de58ed6555cd422c02af15b92989620a39b90e05a0
AB.client = 47bfa860461046f23119d8932474c94c9ff54d91fdf6220e795ead782c091e9d
YZ.server = 68037ade8026fbb16af971ba73ce701fcbb90851ea192b47fbed0035d9b3ea1e
YZ.client = 40dfffbbd18d21c3aa0b3edad3cb09998b82efd2e04467096d5c69cf39854af2
L.server  = 354ef35236910143432c350b33374f7ee7cd27d195f465d410818d846ef4368d
L.client  = a1ad5cdb5cf864e3b3dda55d9cbdd02ce6b04f908bb666efde9055febea3b04e
N.server  = 99d196e7c26d57d1d1520e985224a0083fba2b8947d06ba98c6e1a3dc65dba95
N.client  = 2e8fe1b2bac1f262939ba39a6b060920ea963e0cc5e2c0c77381666cb841b7e2
```

AA 现场 checkout 是 `167b8c8033781ab501fb8dd63c250a202bc066d6`，AB 是
`f58072cb653bd3ffa0e0b3eae3f16294a87f071e`；这些是采集时工作树信息，**不是独立验证的构建源身份**。
末次观测安装的是 AB，AA 仅保留了备份；选定 AA 不表示已回滚安装，更不表示当前目标机仍保有这些文件。
本地库化验证的独立源库 static/shared 各 10 项、安装消费者各 13 项、TCP-only 9 项、
构建工具 107 项通过；共享组为 shared Core/native 加 static Folly，不应写成验证了 shared Folly。

## 2. 负载模型及性能分母

### 2.1 选定基线的固定条件

| 维度 | AA 条件 | 解释 |
|---|---|---|
| 请求/响应 | 64 B/64 B，`serialize_cpu` 或 `serialize_evb`，`work_iterations=0` | 有真实 Compact/Rocket 编解码及业务字段构造；64 B 不是线上帧长 |
| 负载产生 | 闭环、异步，C=64 为全局在途上限，K=4 持久连接，轮转选择 | 不是 64 个阻塞线程；不含每个 RPC 建链；没有每连接固定 16 的约束 |
| 客户端 | 1 个 EventBase 线程，CPU 集合 0–3，NUMA 节点 0 | 集合约束不等于独占核或逐线程绑定 |
| 服务端 | 1 个 EventBase，配置 3 个 CPU worker，CPU 集合 48–51，NUMA 节点 1 | `serialize_evb` 在事件线程执行；配置的 worker 仍存在 |
| 两端平台 | aarch64；AA/AB 记录内核 `6.6.0-666.0.7.138.oe2403sp3.aarch64+` | 未将所有固件、设备动态状态或环境竞争证明为一致 |
| URMA 模式 | SEND，adaptive/timer，active/min spin=8 µs，`polls_per_turn=1`，turn 时间预算 25 µs | 有界忙轮询与定时继续推进，非专用线程永久自旋 |
| timer | shared timer 开启，idle min/max 均为 10 µs，派发预算 16 | 是实测显式配置，不能等同源码全部默认值 |
| 提交 | gather=8，batch=16，signal_every=16，CQ moderation 使用 provider 默认 | 这些是策略上限，实际批量、CQE 数和硬件 IRQ 需分别统计 |
| 容量 | slot=8192 B，TX/RX/maxParts=1040，maxWrites=512 | 有界资源；失败须显式报告，不能由隐式注册或扩容掩盖 |
| 内存 | 每连接私有 arena；实际 2 MiB HugeTLB，映射 14 MiB/连接 | K4 每端映射 56 MiB；本结果未验收进程池的大规模连接性能 |
| 统计 | warmup=2 s、measure=15 s、drain 上限=5 s；每条件三次交错重复 | 三次中位不是置信区间；不证明长期尾部概率或设备极限 |

基准源代码：[IDL](../../thrift/benchmark/transport_lab/TransportLab.thrift)、
[服务实现](../../thrift/benchmark/transport_lab/server.cpp)、
[客户端 issue/complete](../../thrift/benchmark/transport_lab/client.cpp)。简化控制流：

```cpp
// 每个客户端 EventBase；启动时将全局 C/K 分配给各 IO 线程。
for (slot : idle_slots) {
  slot.start = monotonic_now();                 // RTT 起点，含随后编码
  client[next_connection++ % K].async_rpc(slot);
}
on_complete(slot) {
  record_status_and_latency(monotonic_now() - slot.start);
  pending.push(slot);
  event_base.runInLoop(refill);                 // 闭环补发也要等待事件循环
}
```

对工作线程方法，响应经过 `CPU worker → server EventBase` 交接；事件线程方法用
`@cpp.ProcessInEbThreadUnsafe` 在 EventBase 内执行同一短 handler。
切换方法同时改变执行调度、上下文管理、IO 竞争和批处理，净差值不是“纯线程切换耗时”。
长计算或阻塞 handler 不能依据本实验直接改到 EventBase。

### 2.2 指标定义

```text
QPS                = measurement_window.success / 15 s
mean_RTT           = mean(end - issue_start) over successful measured cohort
client_CPU_per_RPC = delta(getrusage.user + getrusage.system)
                     / measurement_window.success
WR_per_post        = submitted_WRs / successful_posts  // 同一传输计数窗
owners_per_dispatch = dispatches / first_owner_dispatches
```

| 数据 | 总体/窗口 | 必须保留的限制 |
|---|---|---|
| QPS | 15 s 完成窗口 | 和按发起时间选取的 RTT cohort 在边界上可能不同；CSV 单列 `latency_count` |
| RTT、P99 | 测量 cohort，允许 drain 完成 | P99 是直方图桶上界；失败、超时、取消单列，不以成功 RTT 覆盖 |
| client CPU/RPC | 本机 getrusage 近似业务窗 | 起止读取与业务边界偏移保存在 CSV；不是 CPU 忙时长等于 RTT |
| server CPU | `/proc` 首末采样的生命周期 | 包含预热/排空；没有可靠同业务窗分母，不能套 client 时间计算 server CPU/RPC |
| app 六段 | 同一服务端请求的有序时间戳样本 | 进程内样本 ID，不与 client request ID 或独立 executor 样本直接对应 |
| transport counter | 连接生命周期 | 含预热、排空和控制帧；不能除以业务窗 RPC 声称精确 WR/RPC |
| perf self/children | 单独 record 运行的采样事件权重 | self 与 children 分开；children 含子调用，不能求和 |

闭环中 `平均实际在途 ≈ QPS × mean_RTT` 只在兼容总体和稳态假设下作一致性检查。
C 是上限，补发轮次、边界 cohort 和独立中位使该乘积不必等于 C。
开放环需同时报告计划到达、生成器延迟、在途满导致的丢弃和 `scheduled→complete`，不能沿用闭环指标掩盖过载。

## 3. 当前选定制品：表现与未关闭差距

AA 的每列为三次独立中位。百分比按表内未舍入值计算；完整精度与每次读数见 CSV。

| 执行位置/传输 | QPS | 平均 RTT µs | P99 µs | client CPU µs/RPC |
|---|---:|---:|---:|---:|
| 工作线程 / TCP | 167400 | 351.658 | 434.175 | 1.997166 |
| 工作线程 / URMA | 181309 | 311.124 | 397.311 | 3.146551 |
| 事件线程 / TCP | 345018 | 171.727 | 274.431 | 2.251291 |
| 事件线程 / URMA | 266320 | 202.223 | 307.199 | 2.687793 |

| URMA 相对同方法 TCP | QPS | 平均 RTT | P99 | client CPU/RPC |
|---|---:|---:|---:|---:|
| 工作线程 | +8.31% | −11.53% | −8.49% | **+57.55%** |
| 事件线程 | **−22.81%** | **+17.76%** | **+11.94%** | **+19.39%** |

事件线程单位 CPU 分量约为 TCP user/system=1.608/0.643 µs，URMA=2.212/0.458 µs。
因此剩余额外成本主要表现于用户态；继续减少 timer 系统调用不能单独解释或关闭差距。
这些是各自满速闭环的 client 成本，不是同吞吐双端总成本；不能由吞吐优于 TCP 推导 URMA 更节省 CPU。

### 3.1 已验证的内存收敛

| 方法/端 | 改造前 URMA RSS MiB | AA URMA RSS MiB | AA TCP RSS MiB |
|---|---:|---:|---:|
| 工作线程/client | 285.95 | 27.45 | 10.49 |
| 工作线程/server | 385.59 | 128.85 | 110.61 |
| 事件线程/client | 286.18 | 29.98 | 10.48 |
| 事件线程/server | 301.43 | 43.90 | 28.68 |

这些是进程采样峰值的三次中位，非准确峰值物理内存。每端约 256 MiB 的下降来自去除
`maxWrites × maxParts` 描述符矩阵；不是缩减 TX/RX 容量或注册 arena。
当前库仍保持总 Part 池和有界 staging 链，见
[Core.h](https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.h)、
[FollyTransport.cpp](https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/FollyTransport.cpp)。

```cpp
// 说明容量关系；实际类型和回收顺序以源代码为准。
Part part_storage[tx_slots];        // 每连接 TX 租约额度先形成硬上限
Operation operations[max_writes]; // 保存区间/状态，不再各有 max_parts 数组
LeaseNode staging[tx_slots];       // 支持重入，不共享会被内层覆盖的临时 scratch
```

RSS、HugeTLB 映射、锁页/注册范围和 provider 资源分账，不能把 RSS 与 HugeTLB 简单相加。
AA client 业务窗 minor fault 仅 2–3、major=0；不支持把这一场景稳态差距归因于缺页，
也不证明整个 RPC 没有对象分配、编码写入或缓存代价。

## 4. 处理流程、线程与时延拆解

### 4.1 返回事件循环是可测的性能边界

```mermaid
sequenceDiagram
    participant CI as Client EventBase
    participant SI as Server EventBase
    participant W as CPU worker
    participant U as URMA provider / device
    CI->>CI: issue → Compact encode → registered TX IOBuf
    CI->>U: writeChain → post（非阻塞提交）
    U-->>SI: CQE 被 poll 观察 → RX lease → Rocket parse
    alt serialize_cpu
      SI-->>W: 请求入工作队列
      W->>W: decode / handler / response encode
      W-->>SI: replyReady → reply queue
    else serialize_evb
      SI->>SI: decode / handler / response encode
    end
    SI->>SI: enqueueWrite：writeBegin
    Note over SI: 当前 owner、Core 和 timer 回调先返回；flush 才能执行
    SI->>SI: flushWrites：writeSubmitted
    SI->>U: writeChain → post
    U-->>SI: CQE观察 / lease安全 → writeEnd
    U-->>CI: RX → decode → complete → 下一轮补发
```

源码对应：
[RocketServerConnection::flushWrites/writeSuccess](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp)、
[HandlerCallbackBase::sendReply](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp)、
[ServerStageProfile](../../thrift/benchmark/transport_lab/ServerStageProfile.h)、
[库 FollyTransport::drive 与 SharedPollTimer](https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/FollyTransport.cpp)。

| 输入 → 处理 → 输出（IPO） | 执行者 | 时间/资源边界 |
|---|---|---|
| 应用参数 → 编码到注册 TX IOBuf → 有序字节链 | client EventBase / server worker 或 EventBase | 编码是 CPU 写入；消除 staging 不等于消除编码 |
| 字节链 → 验证租约/容量、构造并提交 WR → 在途操作 | owner EventBase、Core/provider | 接受提交不代表 DMA 完成；资源不足返回明确失败 |
| CQE → 记账、回收、RX 数据交付 → Rocket 请求或完成回调 | owner EventBase | CQE 已产生与软件观察是两件事；一次 progress 可处理多个 RPC |
| 完整请求 → worker/内联处理、编码 → 回复队列/WriteBatcher | worker 或 EventBase | `replyReady→processEnd` 可包含跨线程交接；不是 handler CPU |
| 已排队回复 → loop callback flush → write callback | server EventBase | `writeBegin→writeSubmitted` 包含等待本轮回调返回；后段包含完成语义 |

### 4.2 服务端六段的意义

```text
readEnd -> processBegin -> replyReady -> processEnd
        -> writeBegin -> writeSubmitted -> writeEnd
```

`replyReady` 在响应 payload 编码后、交给 IO 前记录；`writeSubmitted` 在 `flushWrites`
调用 `transport.writeChain` 前记录，**不是设备已接受 WR 的时间戳**。
TCP 的写完成通常对应全部数据被内核接受，URMA SEND 的完成包含 CQ 观察和源租约寿命。
两者的 `writeSubmitted→writeEnd` 不等价于同一层的网络延迟。

YZ 旧制品工作线程、C256/K4、64 B 的独立 app 运行，TCP/URMA 有效同请求样本分别 3765/3456：

| 连续区间均值 µs | TCP | URMA | 解释 |
|---|---:|---:|---|
| readEnd→processBegin | 2.957 | 2.930 | 请求交付后处理入口 |
| processBegin→replyReady | 1.076 | 1.284 | 处理/编码范围，不是单独 handler |
| replyReady→processEnd | **275.200** | **345.931** | worker 回复交接及 IO 消费 |
| processEnd→writeBegin | 0.701 | 0.681 | 到发送排队观察点 |
| writeBegin→writeSubmitted | **177.254** | **186.535** | flush 前的调度与聚集 |
| writeSubmitted→writeEnd | 10.065 | 61.705 | transport 完成观察范围 |
| 本地六段合计 | 467.252 | 599.065 | 由未舍入值计算 |

独立 executor 采样 wait 仅 0.879/0.738 µs、run 1.861/2.114 µs；它不能解释为上述请求的再次分解，
但足以否定“数百微秒全部在 worker 入队等待”的简单解释。回复队列和 flush 是不同边界。

同一旧制品 C64/K4 **事件线程** app，TCP/URMA 有效样本 5529/4187：

| 区间均值 µs | TCP | URMA |
|---|---:|---:|
| replyReady→processEnd | 0.0482 | 0.0530 |
| writeBegin→writeSubmitted | 39.9378 | 61.7134 |
| writeSubmitted→writeEnd | 4.3226 | 15.5072 |
| 全部六段合计 | 46.3138 | 79.4759 |

移除 worker 交接后，长区间仍在 flush 前和完成观察阶段。`polls_per_turn=1` 只限制外层
progress 调用次数，不限制内层 CQE 数或解析 RPC 数；turn 时间预算在整次 progress 后检查，
也不是可抢占的硬时限。缩小单个批参数是否有效，必须先确认实际命中及返回点。

### 4.3 已做因果对照：派发预算不应单看均值

AB 在同一新制品上只改变 server shared timer 每次 callback 推进 owner 上限 16→1，client 保持 16。
原实际每个非空 callback 约推进 2.349–2.433 个 owner；候选实际为 1，修改确实命中。

```cpp
for (unsigned n = 0; n < dispatch_limit && owner_due(cutoff); ++n) {
  owner.drive();  // progress → RX → parse → handler → enqueueWrite，均可同步发生
}
// 返回 EventBase 后，已有 WriteBatcher loop callback 才有机会执行。
// 未处理的到期 owner 沿 next-turn 路径继续；不会中断一个 owner 内部工作。
```

| AB control 三次中位 | 预算 16 | 预算 1 | 变化 |
|---|---:|---:|---:|
| QPS | 269982.333 | 314264.800 | +16.40% |
| 平均 RTT µs | 199.340 | 177.134 | −11.14% |
| P99 µs | 311.295 | 380.927 | **+22.37%** |
| client CPU µs/RPC | 2.669155 | 2.633855 | −1.32% |
| max RTT ms | 0.399491 | 0.498431 | +24.77% |

事先门槛为 QPS 至少 +5%、平均 RTT 至少 −5%、CPU/RPC 回退不超过 3%、P99 回退不超过 5%，
且配对方向一致。三次 P99 分别回退 22.37%、25.33%、22.37%，因此**拒绝预算 1，保留默认 16**。
AB TCP 事件线程的一次 QPS 为 227043，另两次为 341688/343315；低值完整保留在 CSV，未据此放大候选收益。

独立 app 每臂一次，预算 16/1 的同请求有效样本为 4369/5195：

| 服务端连续区间均值 µs | 预算 16 | 预算 1 |
|---|---:|---:|
| readEnd→processBegin | 1.166 | 1.181 |
| processBegin→replyReady | 0.517 | 0.519 |
| replyReady→processEnd | 0.052 | 0.054 |
| processEnd→writeBegin | 0.599 | 0.595 |
| writeBegin→writeSubmitted | **56.544** | **37.947** |
| writeSubmitted→writeEnd | **19.713** | **29.989** |
| 六段合计 | 78.591 | 70.286 |

前四段近似不变，提交前减少 18.597 µs，提交后增加 10.276 µs。
更早返回改善提交机会，同时改变聚集、完成观察和尾部；不能命名为“网络慢了 10 µs”。
该 app 候选的 max 6.633960 ms（对照 0.402050 ms）也不能省略；仅一次，不能估计长期概率。

**算术限制：** 同请求、相同有效样本集的连续六段均值可加；各段 P99 不可加。
独立列中位数不必相加等于总量。两台机器单调时钟不可直接相减。
不能用 control RTT 减独立 app 均值制造“网络残差”，也不能把 executor/processor 独立样本叠加进六段。

## 5. OS 与组件压力：证据及可推导范围

### 5.1 CPU 与采样调用关系

YZ C64 事件线程的四端 record 共 17961 样本，均解码有效。表内为各端原始 self 事件权重：

| client self 分组 | TCP | URMA |
|---|---:|---:|
| kernel DSO | 28.19% | 15.50% |
| `urmalab` 字面符号 | — | 10.44% |
| SDK DSO 合计 | — | 4.12% |
| `timerfd` 字面符号 | — | 2.81% |
| `malloc` | 4.25% | 2.96% |

URMA server 中 `urmalab`=8.26%、SDK=3.03%、timerfd=1.57%、RequestContext=7.81%。
`CPUThreadPool/ThrottledLifoSem` 字面权重为 0，与事件线程方法绕过业务 worker 一致。
URMA client 匿名地址权重仍为 24.37%，不能自动命名为 `malloc`、`memcpy` 或时钟读取。

`drive` 的 children=72.90%、`progressWithCompletions` children=72.21%，对应 self 仅 0.37%/0.31%；
这些父函数同步调用 Rocket 解析、handler、编码，所以不能宣布“URMA 自身占 72% CPU”。
TCP `processNormalRead` children=71.76% 同理。WriteBatcher self 仅 0.04%/0.21%，
不否定数十微秒 flush 前等待：**排队墙钟时间不会成为该函数的 self CPU**。

YZ C256 工作线程 record 的事件为 `cycles:P`，请求 499 Hz/10 s，四端共 29841 样本，原表 lost=0，
解码 1.36–2.17 s。URMA client kernel=21.78%、timerfd=5.46%、urmalab=8.58%、SDK=2.40%；
TCP kernel=8.69%。URMA client 主 IO 线程占本端 self 99.72%，TCP 99.93%。
其 client total/system CPU 为 3.128625/0.947351 µs/RPC，TCP 为 1.862970/0.171041；
自愿切换 1136432 对 13962 次。该场景确有系统调用和唤醒压力，**不能搬到 C64 事件线程解释全部成本**。

有限 caller 样本还确认 `timerfd_settime ← SharedPollTimer::continueOrArm` 242 次、
`malloc ← operator new` 222 次、`malloc ← IOBuf::cloneOneImpl` 8 次；476 空栈保留为缺口。
调用边 inclusive，不能求和或据部分栈重新归一化出完整成本。

### 5.2 调度、提交与 CQ

AB 预算 16→1 的附加计数将“唤醒更少”与“代价更低”区分开：

| 指标 | 预算 16→1 | 意义/限制 |
|---|---|---|
| client user/system µs/RPC | 2.201919→2.326968 / 0.467236→0.316630 | user +5.68%，system −32.23%；独立中位，不相加重建 total |
| client 平均用核 | 约 0.723→0.829 | 吞吐增加时总 CPU 上升，与单位成本略降可以同时成立 |
| timer settime/read 生命周期计数中位 | server 597755→298838；client 711526→389057 | 调用/唤醒减少，不等于相同比例 CPU 节省 |
| client 实际 WR/post | 约 1.390→1.219 | 每次提交聚集量下降；server 该比值基本不变 |
| client Part/write | 约 8.423→6.370 | 提交与完成次数随聚集变化；不等于每 RPC Part 数 |
| client post/CQE、WR 总量 | 约 +53.59%、+34.85% | 同生命周期统计；与用户态工作增加相符，非尾延迟唯一因果证明 |
| client 自愿/非自愿切换中位 | 588606→294678 / 10→16 | 次数不能换算等待时长或证明 runqueue 饱和 |

当前是 EventBase 包装 URMA CQ 的推进，不是把 CQ fd 当普通 socket 的可读/可写语义。
CQ 通知、CQE 和 timerfd 是不同对象；event 模式须按 provider 约定 wait/ack、arm 后重查。
busy/adaptive 减少 CQ fd 订阅也不证明设备没有硬件中断。未测 IRQ、runqueue、内存带宽时不能给出相关饱和结论。

### 5.3 内存、复制、网络与 IO

| 子系统 | 已知事实 | 分析边界 |
|---|---|---|
| 注册内存 | 预分配、预触页、注册；TX/RX 租约有界；AA 描述符 RSS 已下降 | `copiedTxBytes/copiedRxBytes=0` 仅覆盖适配器；普通对象反序列化仍可分配/复制 |
| CPU cache/NUMA | 放置和页型已记录，实际 HugeTLB 单列 | 没有同版内存带宽或 cache-miss 因果对照，不能宣布 NUMA/大页就是收益来源 |
| CQ/post | 批量 post、选择性 CQE、同写 gather 已实现 | 配置16不等于实际16；post/CQE不能代替 IRQ，平均 CPU 不到一核不排除串行 callback 限制 |
| 网络/设备 | 两端业务与传输校验有效；SEND/WRITE/READ 有功能及历史性能证据 | 静态最大 SGE/消息长度不是已测带宽或 IOPS 极限；SDK 原语和 RPC 完成语义不同 |
| 磁盘/块 IO | `work=0`，业务无持久化 | perf.data/日志写盘属于仪表；不能将本负载称为存储系统负载 |
| 关闭/回收 | 连接关闭后仍等待设备安全与最后引用，再后台退役 | 不在稳态 RTT 内；短连接须单独衡量建立、排空、退役与容量恢复 |

PMU、BPF、perf-stat 的历史采集已帮助定位路径，但没有与当前安装制品匹配的完整 PMU/IRQ/两端业务窗数据。
本报告不输出当前 IPC、缓存未命中成本、设备占用率或精确纯 off-CPU 分账，避免把不同版本和窗口拼接成系统总账。

## 6. 负载扩展：低并发和大包说明什么

以下为 **L 较早制品** 的三次中位，不属于 AA 或当前独立库制品。
同为工作线程方法、client1 IO/server1 IO+3 CPU、2/15/5 s；URMA adaptive/timer active=50 µs、
min=8 µs、turn 最多8次/25 µs、idle=10 µs–1 ms，未显式启用 shared timer。
实际 2 MiB HugeTLB；表中配置组合并非只改变“TCP/URMA”一个底层参数。

| payload / C / K | 模式 | QPS | 平均 RTT µs | client CPU µs/RPC |
|---|---|---:|---:|---:|
| 64 B / 1 / 1 | TCP | 17591.9 | 56.491 | 7.117 |
| 同上 | SEND | 47633.3 | 19.722 | 20.901 |
| 同上 | WRITE_IMM | 37853.7 | 24.444 | 22.587 |
| 同上 | READ | 38320.3 | 24.181 | 25.984 |
| 64 KiB / 4 / 1 | TCP | 13953.2 | 283.499 | 44.174 |
| 同上 | SEND | 26936.9 | 136.984 | 24.899 |
| 同上 | WRITE_IMM | 52682.3 | 64.392 | 18.137 |
| 同上 | READ | 59097.2 | 60.173 | 16.409 |
| 2 MiB / 1 / 1 | TCP | 185.47 | 5391.713 | 1372.128 |
| 同上 | SEND | 681.07 | 1422.936 | 529.627 |
| 同上 | WRITE_IMM | 1364.47 | 730.606 | 345.205 |
| 同上 | READ | 1345.07 | 741.325 | 365.281 |

C1 SEND 的平均 RTT 显著下降，但 CPU/RPC 为 TCP 的约 2.94 倍、client 接近一个核。
不存在更多就绪操作时，增加 batch 上限不会自然形成批量；等待凑批反而改变低负载时延。
2 MiB 的 WRITE/READ 吞吐约 TCP 的 7.36/7.25 倍，CPU/RPC 下降约 75%/73%；
但 WRITE/READ 的 P99 桶约 1024/827 µs，不宜按均值选全局模式。
当前模式建链时固定，未实现按消息大小自动切换；READ 的 offer/ACK 与源寿命、WRITE 的目标窗口/信用仍须计入。

TCP 64 KiB 的 minor fault 为 766636、819304、823272/业务窗，约 3.66–4.05 次/RPC，
system CPU 为 35.21–42.25 µs/RPC；其他已打印负载通常仅 1–3 次 minor、major=0。
minor fault 不是磁盘 IO，也不能据数量指定某一个 allocator/IOBuf 为唯一原因。

N 的 TCP 编码池单次 record 对照采用 `cycles:P`、99 Hz/10 s、DWARF 8192 B 栈采样；
它把 minor fault 从 806022 降到 1262，QPS 却为
13956.600→13817.867，CPU/RPC 45.623→47.030 µs，未显示业务收益。
同次 client `__arch_copy_to_user` self 34.69%→27.38%、`__arch_copy_from_user_opt` 4.44%→3.87%；
server 两种 copy self 合计 23.85%→22.65%。这定位了内核复制路径，但不能将通用 copy 的全部成本独占归给某个调用者。
**机制计数改善不自动转化为端到端收益**；TCP TX 池仍为显式实验开关，不因缺页减少而扩大默认池。

## 7. 瓶颈、优化决策与定向验证

### 7.1 已落实、拒绝和保留问题

| 项目 | 当前工程处理 | 收益/未采用原因 |
|---|---|---|
| `retainedWriteBytes` 重复扫描 | 精确增量计数，保留租约寿命 | 已实现；不再以旧热点百分比代表当前代价 |
| 空提交扫描、临时 scratch | 游标、常驻 scratch、有界描述符 | 已实现；减少无效工作，不保证全部负载的净收益 |
| 描述符矩阵 | TX 总 Part 池、staging 链 | AA 每端 RSS 约降 256 MiB，容量保持；已完成目标机对照验证 |
| SEND 同写 gather | 合并已就绪注册 Part，不跨写等待凑批 | AA 显式8；不是任意业务对象 scatter-gather，不能扩大零拷贝承诺 |
| worker 交接 | 已有事件线程方法适合本短 handler | 业务换执行位置是负载约定改变；不能全局把长业务迁到 IO |
| shared timer 派发16→1 | 保留显式选项，默认16 | 机制命中但 P99 连续回退，拒绝为本版推荐策略 |
| timer/通知减少 | 已按模式限制订阅、有界 wait/ACK、next-turn继续 | 仍须保持不漏唤醒、IO公平性、关闭与退役；不能删除安全路径换表面低计数 |
| 当前 C64 事件线程差距 | 作为已知缺陷交付 | 已定位提交与完成周围、用户态额外工作；尚未精确分账，不能声称不可优化 |
| C1、大包、短连接、连接规模、同吞吐双端成本 | 明确为当前制品未覆盖范围 | 不以历史数据替代，不追加为已完成首版的前置条件 |

### 7.2 下一项实验只回答一个假设

新独立库制品必须先有自己的 SHA/库依赖/功能证据，再作下列选择；不重新启动全景 record/BPF 矩阵。
这些是后续开发的有限任务，不改变首版已经交付的状态。

| 假设 | 最小实验与新增观察点 | 接受/否决依据 |
|---|---|---|
| 库化改变了调度或复制路径 | 同配置的迁移前后制品，C64/K4 两种方法，TCP/SEND 交错对照；先无插桩，再只对差异臂采样 | 功能/字节/资源恢复先通过；单独比较 QPS、P99、CPU，不借旧 AA 数字证明新版本 |
| 一个 owner 内同步解析推迟 flush | 记录每次 progress 的 CQE 数、RPC 数、callback 时长、budget 命中及 flush 入出点，再选择实际命中的边界做单变量试验 | 收益须在 control 验证；同时限制 P99/CPU 回退，不再次盲扫未命中的参数 |
| 完成观察拖长租约与尾部 | 同一操作记录 post 接受、CQE 软件观察、write callback；观察 pending 和租约驻留分布 | 保持选择性 CQE 与错误路径寿命；无设备时间戳时不能把 post→观察拆成纯设备与排队 |
| 额外用户态 CPU 在小包簿记/回调 | 仅 C64 事件线程的匹配 ELF/build-ID record；按独占 self 与有限 caller 区分 Core、provider、IOBuf、Rocket | 同运行 CPU 窗口分账；匿名或空栈明确保留，不能靠 children 累加制造结论 |
| 满速结果掩盖资源成本 | 两端分别同步自己的业务窗计量；开放环固定同一可达 QPS，报告生成器丢弃、端到端 P99、双端 CPU | 不跨主机相减时钟；同时观察过载，不以低平均用核宣布不存在串行限速 |
| 短连接冷路径占主导 | 分离 prepare、hello、import/bind、RX prepost、首 RPC、drain/retire；对比已有预备资源命中与未命中 | Prepared 池只是未绑定资源，命中仍需建链；真正活连接复用需应用会话/隔离/健康与租约设计 |

建议每项预先固定 SLO 与 CPU/内存上限、重复次数、是否采用的门槛。已有预算候选的 5% P99 上限是一次选优约定，
不应宣传成所有负载通用的“显著性”标准。设备极限需要同一语义、包长、队列、NUMA/CPU预算和 SLO 下的容量拐点；
本报告没有该证明，SDK 原语速率也不能直接当 RPC 极限。

## 8. 证据保存与复算

此分支仅保存本文和整理后的 CSV；旧逐轮文档、终端日志及机器证据不再放在当前工作树。
其 Git 对象固定在归档提交 **`d375dd87a3867676c4c903404e80bfdc895cc8b6`**，
以下定位均依赖该固定对象，不依赖当前目录存在旧文件。
它是**证据归档提交**，不是所有历史二进制的构建源提交。

| 本文数据 | 归档中的路径（相对 `docs/fbthrift-analysis/`） | SHA-256 |
|---|---|---|
| AA 逐运行/口径 | `evidence/20261027-aa-results.json` | `55ce42517d43183a5bb4b9d9cb004e197fc21c548c71b898c92c1cb91efa1a90` |
| AB 逐运行/阶段/计数 | `evidence/20261027-ab-closeout-results.json` | `f11251ae6688d06599866cd053e16e0f27035c579eb0d49066d3223b2a7a786c` |
| 工作线程/C256/旧record | `evidence/20261027-y-results.json` | `f3bc33dbc2e7fca59f60ae79dfac8ef6e840bbab454809ca2e673b0f05363970` |
| 事件线程/旧record | `evidence/20261027-z-results.json` | `b47751f8c8d4923ce652b9d5c4fa408de9c4cf81398fc895686f03cada0f4905` |
| 低并发/大包完整表 | `evidence/20261026-l-complete.json` | `c5ae3f6c74b9621cd24a0b354e851178861ee7a91fe31a23b44e44b51db19b9f` |
| TCP编码池/内核复制 | `evidence/20261026-o-readout-results.json` | `2effdab8971fd85069e2ac1f9551fed9bebb46945ecae0ff215543321f40bd72` |
| 最终选择与制品边界 | `baselines/fbthrift-urma-rpc-v1-final.json` | `e506ba15218dea45c9a16328f6df945c4c17af7beffe8ebeb5f85cdd24a9392e` |
| 库化本地软件验证 | `validation/urmalib-mechanisms/validation.json` | `42c187f76e21f4ca33d8a7d93a333fb58948ec6b76ea8e7578b06480c51ff733` |

固定远端入口：[归档树](https://gitcode.com/m0_55516326/fbthrift/tree/d375dd87a3867676c4c903404e80bfdc895cc8b6/docs/fbthrift-analysis)、
[AA证据](https://gitcode.com/m0_55516326/fbthrift/blob/d375dd87a3867676c4c903404e80bfdc895cc8b6/docs/fbthrift-analysis/evidence/20261027-aa-results.json)、
[AB证据](https://gitcode.com/m0_55516326/fbthrift/blob/d375dd87a3867676c4c903404e80bfdc895cc8b6/docs/fbthrift-analysis/evidence/20261027-ab-closeout-results.json)。

CSV 中 `source_line` 是对应终端原件的行号：AA 为归档路径 `tmp_log/20261027/1235-005`
（SHA-256 `f939274f92c75ef272df7c83aebef13314f0835f5eac3927e1d1e43d6191a4cc`），
AB 为 `tmp_log/20261027/1325-007`
（`6789acc16d6130b10adf69cf2c23f023837c2917df4815716f90b5b21ec1945c`）。
CSV 的 12/15 条分别投影上述 AA `groups[*].runs`、AB `control[*].runs`，未筛除慢运行。
错误、超时、取消均为0；原始结果存在于目标机这一历史观察不能视为现在重新访问过目标机。

复算中位、同比和成功数分母，不生成或恢复旧日志：

```bash
python3 - <<'PY'
import csv, statistics
from collections import defaultdict
from pathlib import Path
rows = list(csv.DictReader(Path('docs/urma/performance-data.csv').open()))
assert len(rows) == 27
by = defaultdict(list)
for r in rows:
    assert all(int(r[k]) == 0 for k in ('error', 'timeout', 'cancelled'))
    assert abs(float(r['qps']) - int(r['success_window']) * 1e9 / int(r['elapsed_ns'])) < 1e-7
    by[(r['dataset'], r['method'], r['transport'], r['server_dispatch_limit'])].append(r)
for key, group in sorted(by.items()):
    assert len(group) == 3
    metrics = [statistics.median(float(r[k]) for r in group)
               for k in ('qps', 'rtt_mean_us', 'p99_bucket_upper_us', 'client_cpu_us_per_success')]
    print(key, *(f'{x:.6f}' for x in metrics))
PY
```

若需审计原证据而本地有完整 Git 历史，可直接读取对象，不恢复到工作树：

```bash
git show d375dd87a3867676c4c903404e80bfdc895cc8b6:docs/fbthrift-analysis/evidence/20261027-aa-results.json | sha256sum
```

对旧符号比例的引用保留原分母；对当前代码的引用使用已核对的库提交。
后续新结果应更新本文和同一结构的数据表，先建立新的制品/负载身份，不用新读数覆盖旧制品而保留旧标签。
