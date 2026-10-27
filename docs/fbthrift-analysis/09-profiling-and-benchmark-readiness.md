# fbthrift 与 Folly 的性能观测及基准能力评估

2026-10-27基线文档校验：本章是初始能力盘点。当前benchmark、应用阶段、perf/BPF与终端证据工具的实际使用见[65章](65-developer-performance-manual.md)；vendor PROF仍须按现场版本配置，不能把初期工程缺口当作当前未实现项。

当前源码已经提供足以支撑性能优化和 URMA 研发的基础：组件微基准、RPC 压测样例、请求与执行器观测接口、静态探针，以及外部 perf 集成。要形成可复算的 TCP／URMA 性能结论，还需补齐可构建的统一负载驱动、应用 PROF 采集与关联、成功和延迟口径、URMA 专属指标。当前工作区尚未确认可直接运行的基准制品，也未安装 PATH 可见的 perf／bpftrace。

本章以 fbthrift `ed498f3ec3500706322fe761a69513d72a8e9a70`、Folly `ea41cb2f0b3c13a225a616ffef33cdfa85eb4aad` 为范围。“应用 PROF”沿用前期 Redis 的含义：在业务与传输边界记录阶段墙钟、次数、字节、采样和失配；它与 CPU 采样、PMU 和调度追踪分别记账。Redis 的 [ub_prof.h](/root/redis_dev/redis/src/urmatransport/ub_prof.h:8) 已明确这些区分，本次没有把那套实现当作 fbthrift 已有功能。

## 1 能力是否足够

| 目标 | 当前基础 | 判断与需要补齐的部分 |
| --- | --- | --- |
| 比较编解码、buffer、队列和同步算法 | fbthrift 协议／队列微基准；Folly Benchmark 与多类组件基准 | 基础充分；先固定构建、实际命中路径与正确性 |
| 定位服务线程的 CPU 热点 | 普通 C++ 二进制可用外部 profiler；Folly 微基准可调用 perf | 可支持；需要符号、工具、权限、目标 PMU 和正确线程范围 |
| 观察请求排队、处理和写出 | TServerObserver、CallTimestamps、ServerRequestData | 有主要边界；需要注册 observer、采样、导出并解释阶段含义 |
| 观察 executor 与 EventBase | TaskObserver、ExecutionObserver、USDT、loop／queue 观测接口 | 有可复用机制；默认状态和编译产物需核对，task 与 RPC 不天然一一对应 |
| 形成完整应用 PROF | 生成处理器事件钩子、任务 ID／RequestContext、Rocket 写批次 observer | 部分具备；需采集器和请求—task—batch—WR 关联，补错误与释放路径 |
| 做 RPC 吞吐／P99／过载比较 | cpp2 压测源码、旧 loadgen、部分 latency histogram | 有素材；当前 cpp2 驱动的构建、工作负载和统计口径不足以直接验收 |
| 验证 URMA 收益 | AsyncTransport 边界、现有 TCP 路径、历史项目方法 | 可以支撑研发；适配器、完成／信用／注册指标和故障验证需随实现补齐 |
| 在当前分析机立即出成绩 | 有源码与部分构建工具，没有已确认的 benchmark 二进制及采样工具 | 尚未就绪；源码检查不是构建成功或性能测试 |

建议分阶段达到可用性：先让同一个小型 RPC 驱动稳定产生 TCP 正确性、成功吞吐和延迟基线，再接少量现成 observer 做归因；URMA 接入后复用同一驱动和统计边界。

## 2 fbthrift 已有的应用观测能力

### 2.1 服务级事件和抽样时间

`TServerObserver` 暴露连接、请求接收／准入、队列超时、过载、活跃请求、回复和 `callCompleted` 等通知。`CallTimestamps` 包含 `readEnd`、`processBegin`、`processEnd`、`writeBegin`、`writeEnd`，能够计算处理前等待、处理、等待写出和本地写出的阶段墙钟。[接口与时间字段](../../thrift/lib/cpp/server/TServerObserver.h#L73)

它的虚函数默认为空，默认 `sampleRate=0`；服务通过 `setObserver` 或已安装的 factory 提供实现。因此看到接口不能推导已有 histogram、指标后端或仪表盘。[默认值](../../thrift/lib/cpp/server/TServerObserver.h#L37)、[安装入口](../../thrift/lib/cpp2/server/ThriftServer.h#L1133)

Rocket 当前以 `sampleRate > 0 && sample++ % sampleRate == 0` 选样；这里 N 表示间隔 N 取一，不是百分比 N%。部分 active／queued 回调也在采样分支，不能将通知调用次数直接当作请求总量。[采样实现](../../thrift/lib/cpp2/transport/rocket/server/ThriftRocketServerHandler.cpp#L150)

这些边界有明确限制：

- `totalLatencyUsec` 从服务端 `readEnd` 到 `writeEnd`，不包含客户端编码、请求传输、服务端读完整帧之前的时间、响应返回及客户端解码，不能作为客户端 RTT。
- `process`、`write` 是对应代码范围的墙钟，不是 CPU 时间或裸网络／DMA 时延。
- 当前 `processEnd` 位于 sendReply，源码明确不含后续 Rocket 响应压缩；stream 的相关时序针对首响应，不能代表整个流或每个元素。[响应边界](../../thrift/lib/cpp2/transport/core/ThriftRequest.cpp#L353)、[流首响应](../../thrift/lib/cpp2/transport/core/ThriftRequest.h#L188)
- 成功、拒绝、超时、取消和异常应分别统计；仅收集完成样本会漏掉过载成本。

### 2.2 解码和编码的事件钩子

`TProcessorEventHandler` 提供 `getContext/freeContext`、`preRead/postRead`、`preWrite/postWrite`、序列化数据与异常通知。可以利用每调用的 context 保存抽样选择、ID 和时间，作为低侵入应用 PROF 的入口。[事件接口](../../thrift/lib/cpp/TProcessorEventHandler.h#L41)

应验证目标生成路径实际调用这些钩子，以及所需 client／server 是否都安装了 handler。`postWrite` 在这里属于生成代码的编码边界，不能当作 socket／URMA 写完成；传输完成要在另一个边界采集。stream 后续元素、sink、异常及绕过路径也要逐项确认。

经典 cpp2 已核对的调用点见 [解码](../../thrift/lib/cpp2/async/processor/GeneratedAsyncProcessorBase.h#L233) 和 [编码](../../thrift/lib/cpp2/async/processor/GeneratedAsyncProcessorBase.h#L265)。其中计算 serialized size 和初始 IOBuf 分配发生在 `preWrite` 之前，单测 pre／postWrite 会漏掉这部分成本，需另有外层响应构造 span。可以通过 [实例事件 handler](../../thrift/lib/cpp/EventHandlerBase.h#L39) 或 [ServerModule](../../thrift/lib/cpp2/server/ServerModule.h#L36) 安装，优先避免新增对废弃全局 API 的依赖。

经典 `ContextStack` 本身也有 pre／post read／write USDT，带 service、method 和部分 bytes 字段。它可用于外部观测，但没有直接携带业务 request ID，仍需关联。[ContextStack 探针](../../thrift/lib/cpp/ContextStack.cpp#L296)

### 2.3 请求队列与 Rocket 写批次

`ServerRequestData` 有排队与执行开始／结束时间，适合支持 pool 级归因。Parallel controller 在 executor 任务运行后才从 pile 取请求；它的执行区间包住一次 `executeRequest` 调用，异步 handler 返回后继续存在的等待不会自动包含在这段时间中。[时间计算](../../thrift/lib/cpp2/async/ServerRequestData.cpp#L21)、[controller 边界](../../thrift/lib/cpp2/server/ParallelConcurrencyController.cpp#L142)

RequestPile 也会尝试使用 QueueObserverFactory，但所查开源默认工厂返回 nullptr；这提供接入点，不会自动产生队列报表。[默认工厂](/root/redis_dev/folly/folly/executors/QueueObserver.cpp:21)

Rocket 还提供有价值的批次观测：`RocketServerConnectionObserver::WriteEvent` 包含 `streamId`、`batchOffset`、`totalBytesInWrite`；成功回调可带批次原始字节范围。[写事件](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnectionObserver.h#L34) 这可减少请求到传输批次映射所需的新增埋点，但没有替代 WR／CQE 关联及完整失败轨迹。该功能开关源码默认 false，需要在连接创建前使能并注册 observer。[默认开关](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp#L55)

请求日志上下文还已有 client requestId、attemptId、method、timestamps、error 等字段。默认 registry 返回空 handler，默认 `shouldLog()` 也不输出；需要接实际采集实现。应复用这些局部关联，再显式连接 Folly root ID、stream、task 和 batch，而不是假定完全没有 ID，或假定已有完整分布式追踪。[请求日志上下文](../../thrift/lib/cpp2/server/LoggingEvent.h#L141)、[默认 registry](../../thrift/lib/cpp2/server/LoggingEvent.cpp#L26)

## 3 Folly 已有的性能观测能力

### 3.1 TaskObserver 与 USDT

线程池会建立 task ID 和入队时间，填充 RequestContext root ID，并在入队、取任务和处理后提供观测点。处理统计包括 `waitTime`、`runTime` 和过期状态；这些信息既可交给 TaskObserver，也有 `FOLLY_SDT` 静态探针。[任务观测与探针](/root/redis_dev/folly/folly/executors/ThreadPoolExecutor.cpp:103)

TaskObserver 默认未安装，需要对实际 executor 调用 `addTaskObserver`。当前接口支持添加，不支持运行时移除，observer 随 executor 销毁；需要动态控制采集时，可在 observer 内部实现轻量采样开关，不要反复注册新对象。[注册合同](/root/redis_dev/folly/folly/executors/ThreadPoolExecutor.h:229)

这提供了很好的 executor 观测基础，但有三项边界：

1. `runTime` 来自 `steady_clock`，包含实际执行区间内的阻塞、抢占及相关操作，不是线程 CPU 时间。
2. root request ID 是上下文关联线索，不能默认等于全局唯一 RPC attempt；controller task 还可能在执行时才决定取哪个请求。仍需实际 dequeue 处关联。
3. 静态探针是否存在于最终二进制，以及工具是否能附着，需通过构建与成品检查。探针参数的时钟 tick 以实现为准，不能全部未经校准就按 ns 解释。

Folly 还提供 `ExecutionObserver` 的 callback starting／stopped 接口和静态探针，适合观察回调占用。[执行观测](/root/redis_dev/folly/folly/executors/ExecutionObserver.cpp:23) 对 EventBase 的慢回调、loop lag 和跨线程通知，应结合 [Folly 唤醒专题](08-folly-boundary-and-wakeup.md) 与 OS 调度轨迹解释。

现有资源级接口还包括 executor 的线程／pending／processed 统计和累计 CPU 查询，以及 EventBase 的 loop busy／idle、队列深度、平均 loop 时间和延迟观察。[线程池统计](/root/redis_dev/folly/folly/executors/ThreadPoolExecutor.h:115)、[EventBase 观测](/root/redis_dev/folly/folly/io/async/EventBase.h:712) CPU 查询受线程时钟支持和开销限制；EventBase busy／idle 仍是墙钟区间。不能将不支持返回的零或空 observer 解释成“没有负载”。

EventBase 的时间测量默认开启，但应用可设 `skipTimeMeasurement=true`；关闭后 loop observer、平均 loop 时间及最大延迟等依赖项不可用。安装 observer 前必须核对实际 Options。[开关合同](/root/redis_dev/folly/folly/io/async/EventBase.h:278)

fbthrift 的 `enable_io_queue_lag_detection` 虽默认 true，当前创建 I/O pool 时实际打开的是 TID 收集；默认 IO observer factory 列表为空，需要安装 collector 才能形成 lag 数据。[I/O pool 配置](../../thrift/lib/cpp2/server/ThriftServer.cpp#L2433)、[factory 列表](../../thrift/lib/cpp2/server/ThriftServer.cpp#L174)

### 3.2 外部 perf 集成

Folly Benchmark 的 `--bm_perf_args` 可调用 perf 包围选定微基准。当前实现要求使用 `best-of` 模式并精确选中一个基准；`adaptive` 会交错采样多个对象，不能同时使用这个包围式 perf 模式。[参数与约束](/root/redis_dev/folly/folly/Benchmark.cpp:1012)

底层 `PerfScoped` 启动 `/usr/bin/perf`，通过 `--delay=-1` 与控制 FIFO／ACK 开关采集窗口；它依赖外部工具和采集权限，并非 Folly 内置一个完整 CPU profiler。[工具依赖](/root/redis_dev/folly/folly/detail/PerfScoped.h:26)、[窗口控制](/root/redis_dev/folly/folly/detail/PerfScoped.cpp:73)

RPC 服务本身也可以从外部用 perf／PROF 产品采样，不要求所有 handler 都改写为 Folly Benchmark。BPF 可利用已有 USDT 和系统 tracepoint，再对缺口使用有版本依据的 uprobe。优化构建中的内联和符号变化、PMU 支持、栈展开与事件丢失仍需验证。

### 3.3 内存与异步等待仍需补充关联

IOBuf 提供所有权和缓冲机制，不等于自动提供每 RPC 的分配／复制／持有统计。allocator 采样、IOBuf 路径计数和 backing allocation 的寿命记录需要组合使用。多个切片共享同一底层块时，容量只计一次；普通引用保活与 DMA 内容稳定也是两件事。

可利用现有 `IOBuf::SharedInfoObserver` 抽样观察共享后备缓冲的释放／转移，但它需要显式附加，附加本身也有分配和同步成本；不能不测开销就为每个小 buffer 全量安装。[后备缓冲观察接口](/root/redis_dev/folly/folly/io/IOBuf.h:1355)

Future／协程挂起期间的逻辑等待可能没有对应的专属睡眠线程。CPU profiler 看不到的时间，需要应用 await／resume 和完成事件解释；TaskObserver 也不能代替所有异步因果链。

## 4 benchmark 能力及适用范围

### 4.1 Folly 的组件基准基础较完整

Folly 提供 `BENCHMARK`、相对基准、排除准备工作的机制，以及结构化结果输出。当前源码还提供 adaptive 采样和 before／after 分析工具。[基准文档](/root/redis_dev/folly/folly/docs/Benchmark.md:1)、[adaptive 文档](/root/redis_dev/folly/folly/docs/BenchmarkAdaptive.md:1)

| 资产 | 可用于本项目的方向 | 已核对的构建／使用边界 |
| --- | --- | --- |
| IOBuf benchmark | create、共享、链、复制及容量策略 | 公开 CMake target `io_iobuf_benchmark` |
| EventBase benchmark | 回调与事件循环操作成本 | 公开 CMake target `io_async_event_base_benchmark` |
| LifoSem／Baton benchmark | 等待、唤醒及并发配置的局部成本 | 公开 CMake target `synchronization_lifo_sem_bench`、`synchronization_baton_benchmark` |
| Futures benchmark | 异步组合与执行器交接的组件成本 | 公开 CMake target `futures_benchmark` |
| NotificationQueue benchmark | 通知与生产消费成本 | 有源码；未发现当前公开 CMake 接入，不当作现成可执行 target |
| `benchmark_ab.py` | 固定两个 revision，保存制品、原始结果、多轮比较 | 当前围绕 Buck target 工作；不能直接等同于 CMake 运行器 |

构建入口见 [Folly benchmark 选项](/root/redis_dev/folly/CMakeLists.txt:421)、[IOBuf target](/root/redis_dev/folly/CMakeLists.txt:1194)、[EventBase target](/root/redis_dev/folly/CMakeLists.txt:1276)、[同步原语 target](/root/redis_dev/folly/CMakeLists.txt:1554)、[A/B 工具说明](/root/redis_dev/folly/folly/tool/benchmark_ab.py:19)。`BUILD_BENCHMARKS` 默认关闭；库 target `follybenchmark` 与各个 benchmark 可执行文件是不同产物。

微基准输出主要衡量每迭代成本。其采样分位数不是生产 RPC 的 P99；组件更快，也需要端到端验证是否命中瓶颈。多线程场景可以由 benchmark 自己组织，但框架不会自动生成连接／到达率／背压等 RPC 负载。

### 4.2 fbthrift 有基准素材，但必须选择正确的路径

| 资产 | 能做什么 | 对当前 Rocket／URMA 工作的限制 |
| --- | --- | --- |
| `ProtocolBench` | Binary／Compact 等协议的读取、写入及结构体成本 | 公开 CMake target；使用 Google Benchmark，不使用 Folly 的 `bm_*` 参数 |
| RequestPile／Rocket payload 微基准 | 队列组织与 payload 序列化 | 有源码，不能假定所有源码都接入公开 CMake |
| `thrift/perf/cpp2` | Rocket／Header 客户端素材、连接与在途控制、若干操作 | 缺该目录公开 CMake target；有依赖和功能分支需处理 |
| 经典 cpp2 `StreamBench` | 进程内真实 client／server、有限元素数、payload 和业务 work | 有源码但未找到公开 CMake target；不是跨主机负载发生器 |
| `thrift/perf/cpp` 旧 loadgen | 有速率参数、payload／业务操作及 latency histogram 素材 | 部分客户端固定 Header／framed 和 Binary，不能直接当作 Rocket／URMA 驱动 |
| BoostKit AccLibBenchmark 文档 | press 客户端／服务端及结果格式线索 | 当前没有核实完整外部源码、实际使能与可运行制品 |

`ProtocolBench` 的构建依赖和 target 见 [CMakeLists](../../thrift/lib/cpp2/test/CMakeLists.txt#L22)，cpp2 的具体能力与参数见 [已有基准审计](02-internal-performance.md)。

当前 cpp2 驱动有几项直接影响结论的限制：

- noop／sum 是 EVB 方法，不能代表普通 CPU pool 的交接成本。
- 定义了 `--sync`，但 Runner 仍有同步实现 TODO；参数存在不等于路径可用。
- upload／download／stream 的执行分支受 `STREAM_PERF_TEST` 控制；其中 upload／download 是 unary，不能当作 sink 基准。
- 驱动以 outstanding 上限形成闭环，不等于保真开环负载；现有 QPS 输出不提供完整的逐请求延迟与 SLO goodput。
- `TOTAL QPS` 汇总包含错误等计数；stream 的计数单位可以是元素，oneway 的完成点是 requestSent，不能统一解释为成功完成的双向 RPC。

直接证据见 [QPS 汇总](../../thrift/perf/cpp2/util/QPSStats.h#L31)、[counter](../../thrift/perf/cpp2/util/Counter.h#L41)、[闭环 Runner](../../thrift/perf/cpp2/util/Runner.h#L48)、[stream 元素计数](../../thrift/perf/cpp2/util/StreamOps.h#L183)。正式驱动应使用独立的 64 位计数和实际单调时钟窗口，分离线程数、连接数与在途数。

有限流可复用 [StreamBench](../../thrift/lib/cpp2/test/benchmarks/StreamBench.cpp#L54) 的结构。普通 perf/cpp2 服务端则生成无限流，退出又等待在途归零；后续应补有限长度或明确取消／停止协议，不能假定到达运行时长就自动完成 drain。本次仅做静态路径核对，没有运行复现退出行为。

因此可以复用生成接口、连接装配和操作代码，但正式 TCP／URMA A/B 应使用经过统计口径修正的同一个驱动。旧 loadgen 也有速率和延迟能力，不能泛称“整个 fbthrift 没有 latency benchmark”；其默认 latency 桶为 50 μs，失败不进入该成功延迟统计，限速器积压时还会重置计划。它需要改造才能分辨微秒级差异并保持过载到达口径。[旧 latency 统计](../../thrift/lib/cpp/test/loadgen/LatencyScoreBoard.cpp#L32)、[限速器](../../thrift/perf/cpp/AsyncIntervalTimer.h#L110)

## 5 支撑优化与 URMA 的最小补齐方案

### 5.1 三层实验互相校验

```mermaid
flowchart TB
    A["组件微基准<br/>codec、IOBuf、队列、唤醒"] --> D["同一版本和负载契约"]
    B["传输基准<br/>AsyncTransport 的 TCP / URMA<br/>正确性、批次、回调、信用、完成"] --> D
    C["完整 RPC 基准<br/>EVB / CPU、大小消息、异步业务、流"] --> D
    D --> E["正式运行<br/>成功吞吐、RTT、SLO、CPU、内存"]
    D --> F["应用 PROF<br/>请求、task、batch、WR 关联"]
    D --> G["系统观测<br/>CPU 栈、PMU、sched、IRQ、内存"]
    E --> H["单变量消融与故障验证"]
    F --> H
    G --> H
```

传输基准是建议新增的薄驱动，不是当前已有 URMA target。它保持相同 EventBase、payload、缓冲合同和回调语义，先验证分片／合并／短写／关闭，再解释 post、CQ、复制和信用。结果不能直接代替完整 RPC 收益。

### 5.2 优先补齐四项

1. **可复现构建和统一 RPC 驱动。** 固定 fbthrift／Folly／Fizz／Wangle、编译与 allocator；先支持明确的 EVB noop、CPU noop、小 unary、大 binary。分别记录 offered／sent／received／admitted／success／error／timeout、延迟原始 histogram 和实际 transport。随后按业务需要增加开环、异步依赖、stream／sink 与混合负载。
2. **应用 PROF 采集器。** 优先接现成 observer、processor hooks 和 TaskObserver；补 reply enqueue／consume、完整写失败、对象释放等缺口。记录 request／attempt、连接 generation、task／batch 关联，传播同一请求的抽样选择；使用低开销缓冲输出，量化采集开销。错误／超时总量单独全量计数，不能仅依赖抽样轨迹。
3. **URMA 专属指标。** 区分注册冷路径、copy bytes、pool hit／miss、WR／CQE、空 poll、完成发现、信用等待、接收补充、迟到完成和隔离资源；与 TCP 共享上层统计端点。
4. **外部观测和结果归档。** 两端按角色记录 CPU；按瓶颈假设增加 perf／BPF；保存原始数据、符号、工具版本、窗口和丢样。正式性能与高频归因运行分开，避免把探针成本算成传输差异。

应用 PROF 可以继承 Redis 的边界定义、采样状态、失配和字节计量方法，但 fbthrift 多 executor、Future／coro 和批次聚合更复杂，应重新定义关联与包含关系。不要直接移植阶段名字后把墙钟加成总 CPU。

### 5.3 到什么程度可以开始作决定

| 阶段 | 可以开始的工作 | 放行依据 |
| --- | --- | --- |
| 固定构建后 | 协议／IOBuf／队列的单项优化 | 正确性、稳定重复、路径命中；目标硬件上的有效微基准 |
| RPC TCP 基线后 | 线程配置、批量、内存与调度优化 | 同一业务成功口径、完整 RTT、两端资源、负载扫描 |
| URMA 语义接通后 | 完成方式、copy 池、owner／poller 消融 | 批次回调正确、错误前缀、回压、关闭与源寿命成立 |
| 等价负载与故障验证后 | 判断 URMA 是否值得应用 | 同 SLO／安全／所有权合同及总 CPU 预算下，性能和资源收益可重复 |

无需等所有观察点齐备才开始 TCP 微基准；也不能在缺少成功口径、实际链路或源寿命验证时宣布 URMA 性能达标。

## 6 当前环境与交付边界

本次只读检查确认有 cmake、ninja、g++；PATH 未找到 thrift1、perf、bpftrace、buck2 等。所查 fbthrift／Folly 构建位置未发现可直接运行的 benchmark 制品及 CMakeCache。`perf_event_paranoid=3`、内核 BTF 文件存在只是环境信息，不代表已验证采样权限或 BPF 可用性。结构化记录见 [检查证据](09-readiness-evidence.json)。

目前可以确认源码与接口足以支撑后续工作；尚未确认本机一条命令可完成构建、采集和出报告。本次未安装工具、构建框架、运行 RPC 压测或实现 URMA。后续输入与结果字段继续使用 [measurement-plan.json](measurement-plan.json)，避免不同工具各自采用不可对齐的成功数、时间窗与阶段定义。
