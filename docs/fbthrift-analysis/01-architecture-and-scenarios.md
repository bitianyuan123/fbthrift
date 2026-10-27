# fbthrift 架构与场景分析：4+1 视图、时序与 IPO

2026-10-27基线文档校验：本章为初始固定源码的4+1架构审计。当前URMA请求/CQ/线程与寿命流程见[26章](26-current-flow-and-load-model.md)，独立模块和适配改动见[64章](64-urma-sdk-application-integration.md)。

分析基线：`/root/redis_dev/fbthrift`，commit `ed498f3ec3500706322fe761a69513d72a8e9a70`。本文以这一快照的 **C++2、常规生成代码、ThriftServer 与 Rocket** 为主要对象，同时分析 Header 兼容通路。语言绑定、FastTransport 和自定义 Processor 的具体线程行为不能直接套用本文的默认路径。

Rocket handler 的主路径选择依据是：`rocket_server_use_refactored_handler` 在当前源码中默认 `false`，`RocketRoutingHandler` 据此创建原有 `ThriftRocketServerHandler`；启用该开关则创建 `RefactoredThriftRocketServerHandler`。本文追踪前者，不拼接两套 handler 的内部时序；运行环境若覆盖开关，应另行核对。[handler 默认开关](../../thrift/lib/cpp2/transport/rocket/server/RocketRoutingHandler.cpp#L40)、[创建分支](../../thrift/lib/cpp2/transport/rocket/server/RocketRoutingHandler.cpp#L185)。

本文是源码与仓库文档分析，没有把静态分析推断写成实测结果。“通常”“条件分支”指本节明确给出的配置条件；部署图是架构模型，不是当前机器已部署的系统。

## 1. 主要判断

1. fbthrift 的核心边界是 **IDL/代码生成、类型与序列化、RPC 运行时**。RPC 运行时又分为请求语义、Channel、传输协议、接入与调度、业务 Handler。Binary/Compact 是序列化协议，Rocket/Header 是 RPC 传输与封装通路，二者不能混为同一层。[官方介绍][D1]、[序列化协议][D2]。
2. 常规 C++2 服务端采用连接所属的 I/O `EventBase` 加业务执行器的模型。接入线程解帧、解析 RPC metadata、准入和分派；**业务参数反序列化在生成的 `executeRequest_*` 中**。使用异步 ResourcePool 或 ThreadManager 时，它通常位于 CPU 执行器；EVB 方法、同步 ResourcePool 或其他 inline 路径则可能在 I/O 线程。[分派][S3]、[生成的执行函数][S6]。
3. ResourcePool 是明确的调度抽象：`RequestPile + ConcurrencyController + Executor`。它不等同于一个线程池，也不意味着所有方法必然入队：当前源码同时保留异步、deferred、同步三种 pool 形态以及 legacy ThreadManager 路径。[ResourcePool][S4]。
4. `sync`、`future`、`coro` 是业务调用和完成方式；Rocket/Header 是网络通路；EVB/CPU 是执行位置。这三个维度应分别记录。异步返回不会自动把同步文件访问、锁等待或 CPU 密集循环变成非阻塞操作。[服务端调用适配][S8]、[Future/Coro 完成适配][S9]。
5. Stream/Sink 在首个 RPC 处理之外，拥有长期存在的流状态、信用量和跨线程桥接。首响应结束不意味着整条流结束；无信用量时，所分析的 coroutine stream 实现会挂起协程，而不是持续占用工作线程等待。[Stream bridge][S15]、[Sink bridge][S17]。
6. 超时结束的是框架请求状态与响应资格；源码中的 task-timeout 回调没有强制中断业务线程。分析超时后 CPU、内存和下游请求是否继续消耗，必须跟踪业务取消传播。[请求状态机][S19]、[超时处理][S18]。

## 2. 4+1 视图总览

| 视图 | 回答的问题 | 本文主要元素 | 对性能分析的意义 |
|---|---|---|---|
| 逻辑视图 | 系统提供哪些能力，职责如何划分 | Schema、生成 Client/Processor、Protocol、Channel、Request/Callback、ResourcePool、流状态机 | 区分编解码、调度、网络、业务成本 |
| 开发视图 | 哪些源码模块实现这些职责 | `compiler`、`lib/cpp2/async`、`server`、`transport`、`protocol`、`lib/thrift` | 确定代码入口、插桩位置与扩展接口 |
| 进程视图 | 工作在哪些线程执行，如何协作 | Acceptor、I/O EventBase、CPU Executor、应用异步任务、reply queue、流 bridge | 定位排队、交接、阻塞、串行化与生命周期 |
| 部署视图 | 组件如何分布到进程、主机与网络 | 生成客户端、客户端连接、服务端进程、线程池、业务依赖 | 区分远程时延、同机资源争用、连接级影响 |
| +1 场景视图 | 上述设计如何一起完成具体行为 | Rocket unary、Header unary、stream、sink、超时与过载、interaction | 将抽象映射为逐阶段时序、IPO 和观测点 |

## 3. 逻辑视图

```mermaid
flowchart TB
    IDL["Thrift IDL：类型、服务、方法、注解"] --> CG["thrift compiler"]
    CG --> TYPES["生成的类型与读写逻辑"]
    CG --> CLI["生成的 Client"]
    CG --> PROC["生成的 AsyncProcessor / ServiceHandler 接口"]
    APP_C["客户端业务"] --> CLI
    CLI --> PROTO["Binary / Compact 等序列化"]
    TYPES --- PROTO
    PROTO --> CH["RequestChannel：请求、回调、metadata"]
    CH --> WRAP["可选 Pooled / Reconnecting 等 Channel 包装"]
    WRAP --> WIRE["Rocket 或 Header 传输"]
    CH --> WIRE
    WIRE --> ROUTE["服务端路由、连接与请求状态"]
    ROUTE --> ADMIT["准入、超时、拦截器、方法 metadata"]
    ADMIT --> DISPATCH["Cpp2Worker 分派"]
    DISPATCH --> POOL["ResourcePool / legacy ThreadManager"]
    POOL --> PROC
    PROC --> HANDLER["业务 Handler：sync / future / coro / callback"]
    HANDLER --> CB["HandlerCallback：结果编码与完成"]
    CB --> REPLY["连接所属 EventBase 写响应"]
    REPLY --> WIRE
```

### 3.1 三层协议与数据边界

| 层次 | 核心内容 | 不应混淆的概念 |
|---|---|---|
| Schema / 业务语义 | struct、union、exception、service、方法参数和返回值 | 方法与字段定义不直接规定 TCP 调度方式 |
| 序列化 | 类型到字节、字节到类型；Binary、Compact 等 | Compact 与 Rocket 可以共同使用；Compact 不是连接协议 |
| RPC / transport | 方法 metadata、request ID 或 stream ID、帧、超时、流控、连接生命周期 | Rocket stream 的信用量与 TCP 自身流控属于不同层次 |

官方文档将 Thrift 描述为生成器、序列化框架和 RPC 框架，并把跨语言与类型演进列为设计目标。[D1] 当前 C++ Channel 接口按 response、stream、sink、oneway 等请求种类划分，使用回调适配 Promise、事件或其他语言运行方式。[D3]

### 3.2 服务端核心对象

| 对象 | 责任 | 生命周期 / 所有权重点 |
|---|---|---|
| `ThriftServer` | 服务端配置、线程与接入初始化、路由、准入规则、关闭 | 通常对应一个服务端实例；业务可装配不同执行资源 |
| `Cpp2Worker` | I/O worker、方法 metadata 查询、共同请求分派 | 是 Rocket 与 Header 进入执行体系的汇合点 |
| `RocketServerConnection` / `IRocketServerConnection` | Rocket 连接与帧、流 ID、连接写出 | 一条连接可承载多个 RPC/流；连接不是请求专有线程 |
| `ThriftRocketServerHandler` | Rocket 请求 metadata 解释、合法性与准入、构造框架请求 | 从 transport 语义转换为 Thrift 请求语义 |
| `Cpp2Connection` | Header 请求与 legacy 连接适配 | 同样进入 `Cpp2Worker::dispatchRequest` |
| `ServerRequest` | 封装序列化请求、request context、目标 Processor、执行 metadata | 跨调度边界移动，不要求先构造全部业务参数 |
| `AsyncProcessor` / 生成 Processor | 按方法与协议分发、解参数、调用 Handler、编码结果 | 自定义 Processor 可以改变默认路径 |
| `HandlerCallback` | 最终完成、异常、生成的返回值编码、reply queue 交接 | 异步业务完成前可能持有请求及上下文 |
| Stream / Sink bridge | 应用侧生产/消费与 I/O 回调之间传递 payload、信用量和终止事件 | 首响应之后仍可能存活很长时间 |

Rocket unary 请求对象持有 frame context，后者维持连接及 handler 生命周期；源码明确记录了这一所有权链。因此，连接对象、单个请求对象、流对象和用户 Handler 的生命周期不能以“收到响应”简单统一。[S2]

## 4. 开发视图

```mermaid
flowchart LR
    SCHEMA["业务 .thrift 与注解"] --> COMP["thrift/compiler"]
    COMP --> GEN["生成的 types / client / processor"]
    GEN --> PROT["thrift/lib/cpp2/protocol"]
    GEN --> ASYNC["thrift/lib/cpp2/async"]
    ASYNC --> SERVER["thrift/lib/cpp2/server"]
    ASYNC --> TRANS["thrift/lib/cpp2/transport"]
    SERVER --> TRANS
    TRANS --> WIREMETA["thrift/lib/thrift：RPC metadata 类型"]
    ASYNC --> FOLLY["Folly：EventBase、Executor、IOBuf、Future、coro"]
    SERVER --> WANGLE["Wangle / 接入与 TLS 支持"]
    TRANS --> FOLLY
```

| 源码位置 | 阅读入口 | 适合回答的问题 |
|---|---|---|
| `thrift/compiler/generate/templates/cpp2` | `service_tcc/process_and_return.whisker`、`service_cpp/service_interface_impl.whisker`、客户端模板 | 参数在哪里解码；sync/future/coro 如何映射到同一回调接口 |
| `thrift/lib/cpp2/async/processor` | `GeneratedAsyncProcessorBase`、`HandlerCallbackBase`、`ServerRequest` | 执行入口、结果完成、跨线程回传、请求持有 |
| `thrift/lib/cpp2/async` | `RequestChannel`、`PooledRequestChannel`、`FutureRequest`、stream/sink bridge | 客户端线程约束；回调运行位置；流数据交接 |
| `thrift/lib/cpp2/server` | `ThriftServer`、`Cpp2Worker`、`ResourcePool`、`ParallelConcurrencyController` | 准入、资源隔离、排队、执行并发与传统路径 |
| `thrift/lib/cpp2/transport/rocket` | `ThriftRocketServerHandler`、`RocketThriftRequests`、连接、frame 和 payload | metadata、帧、请求种类、压缩、流控、连接状态 |
| `thrift/lib/cpp2/transport/core` | `ThriftRequest`、`RequestStateMachine` | task/queue timeout、单次完成与状态竞争 |
| `thrift/lib/cpp2/server/Cpp2Connection.cpp` | `requestReceived`、`buildAndDispatchRequest` | Header 到统一分派的适配、Header 超时和响应 |
| `thrift/lib/cpp2/fast_thrift` | FastTransport 的 pipeline、fast client/handler 模板 | 另一套需要单独确认是否启用的实现路径 |
| `thrift/doc` | Introduction、Channel、Serialization | 定义、公共契约和语言无关设计意图 |

FastTransport 源码已经存在，仓库 README 描述了 framing、Rocket setup、stream state 和 request-response handler 的 pipeline。[D4] 本文没有证明业务已切换到该路径，也没有把常规 `ThriftRocketServerHandler` 的时序直接外推给 FastTransport。

扩展点可以按层次选择：IDL 注解和生成代码定制影响 API 与执行 metadata；Channel 包装影响连接与回调调度；`AsyncProcessorFactory::selectResourcePool` 影响资源分派；RequestPile/ConcurrencyController 影响排队策略；Handler 影响业务执行；transport/routing 扩展影响网络接入。修改更低层通常需要承担更多状态机、错误与生命周期契约。[S3]、[S4]

## 5. 进程与线程视图

### 5.1 常规服务端的线程结构

```mermaid
flowchart LR
    NET["网络连接"] --> ACCEPT["Acceptor pool"]
    ACCEPT --> IO1["I/O EventBase 1"]
    ACCEPT --> ION["I/O EventBase N"]
    IO1 --> Q["RequestPile / 调度入口"]
    ION --> Q
    Q --> CC["ConcurrencyController"]
    CC --> CPU["CPU Executor / ThreadManager"]
    CPU --> EXT["应用异步依赖"]
    EXT --> CPU
    CPU --> RQ["worker reply queue"]
    RQ --> IO1
    RQ --> ION
    IO1 --> WRITE["Socket 写就绪 / 写完成"]
    ION --> WRITE
    IO1 -. "EVB 方法：inline 执行" .-> EVB["解参数与 Handler"]
    EVB --> IO1
```

`ThriftServer::setup` 添加 Rocket routing handler，并在开关允许时添加 legacy Header routing handler；它调整 I/O pool 大小并建立 acceptor pool。[S1] 因此，应在测量时分别报告 acceptor、I/O worker、CPU executor 的数量，不能只写“线程数 = N”。

### 5.2 线程位置矩阵

| 阶段 | 常规路径位置 | 改变这一结论的条件 |
|---|---|---|
| 客户端方法调用与参数序列化 | 调用生成 API 的线程 | 上层主动迁移到其他 executor；不同生成 API / fast path |
| 客户端实际 socket 调用 | Channel 所属 EventBase | thread-safe wrapper 将发送投递给选定 EventBase |
| 服务端帧与 RPC metadata 解析 | 连接所属 I/O EventBase | 替代 transport / 自定义接入 |
| 服务端 admission、方法选择、pool 选择 | 当前 I/O EventBase | 自定义 Processor / routing 路径 |
| 请求体解压和业务参数反序列化 | 执行 `executeRequest_*` 的线程；常规异步 pool 为 CPU executor | EVB/defaultSync inline；legacy 内联；旧 crc32c 压缩分支提前在 I/O 解压 |
| sync Handler | 当前执行器线程直到函数返回 | 业务自行调度；阻塞调用仍占用这个线程 |
| Future Handler 完成 | ready 时可 inline；未 ready 时通过内部 executor 安排 continuation | Handler 自定义 callback / executor |
| Coro Handler | 内部 executor 上启动/恢复；不保证每次 suspend 都换 OS 线程 | awaitable、业务调度方式、协程实现条件 |
| 结果序列化 | `HandlerCallback::doResult` 所在线程调用生成返回函数 | 自定义 callback、fast handler |
| 响应压缩 | 配置允许时可在 CPU 做；否则取决于具体发送路径 | EVB 线程上可额外投递 CPU 压缩任务 |
| socket 写响应 | 连接所属 I/O EventBase | CPU 完成经 reply queue 回到该 EventBase |
| 客户端响应反序列化 | 取决于 API 和 callback 是否 inline-safe | sync、Future、SemiFuture 及包装 Channel 差异，见 5.4 |

证据：[客户端序列化模板][S24]、[Pooled 发送与回调][S22]、[服务端分派][S3]、[参数解码][S6]、[结果编码及发送][S10]、[压缩][S11]。

### 5.3 ResourcePool 三种路径

| 形态 | 组件 | 行为 | 等待含义 |
|---|---|---|---|
| Async pool | RequestPile、Executor、ConcurrencyController 都存在 | 入 pile，通知控制器，控制器安排 executor 拉取并执行 | 排队请求占用内存；不意味着占住一个业务线程等待 |
| Deferred pool | 仅 Executor 存在 | `executor->add` 后执行 | 排队由 executor 承担 |
| Sync pool | 三者均无 | `acceptSync` 内联调用执行 | 运行在调用线程；I/O 接入时就是 I/O 线程 |

`AsyncProcessorHelper::selectResourcePool` 将 EVB metadata 映射到 defaultSync，将 ANY 映射到 defaultAsync；服务可在 factory 层覆盖选择。[S25] `Cpp2Worker` 仍有 ResourcePool 未开启或未配置时的 ThreadManager 和兼容分支。[S3]

ParallelConcurrencyController 的常规模式在 CPU executor 上出队并执行，出队后先检查请求是否仍可开始。它也有 SerialExecutor 分支。因此“全局只有一个队列”或“所有 Handler 一定并行”均不成立。[S5]

### 5.4 同步、异步、阻塞的精确定义

**服务端 sync。** 生成的 `async_tm_*` 可以适配用户实现的 `sync_*`，先执行函数，再 `callback->result/done`。它仍处于异步服务器体系中；如果函数执行同步 I/O、等待 mutex 或长时间计算，会占据分配给它的线程。[S8]

**服务端 Future。** 返回未完成 Future 后，适配器挂接 completion continuation，不通过 `get()` 等结果；ready Future 可以直接完成。Future 的创建函数自身仍在执行线程上同步运行，它在返回 Future 前发生的阻塞不能被 Future 接口隐藏。[S9]

**服务端 Coro。** `async_tm_coro_impl` 使用 callback 的内部 executor 和 `startInlineUnsafe` 启动任务；业务 `co_await` 挂起是逻辑任务等待，不等同于内核线程阻塞。任务执行中的普通阻塞函数仍会阻塞当前 OS 线程；协程并非可抢占 CPU 调度器。[S9]

**客户端 sync。** 生成代码在 `waitUntilDone` 返回后解压/接收结果。等待函数有驱动 `EventBase::drive()` 的分支，也有 `fibers::Baton::wait()` 分支。对普通线程、fiber 和本地驱动 EventBase 的用法，等待成本不同；不能统一描述为“线程 sleep”，也不能把同步返回误写成非阻塞调用。[S20]、[S21]

**客户端 Future / SemiFuture。** 本版本的 `FutureCallback::replyReceived` 直接调用生成结果处理器；`SemiFutureCallback` 继承它，并标记 `isInlineSafe() = true`。`PooledRequestChannel` 只将非 inline-safe callback 投给 callback executor。因此，仅仅选择 SemiFuture 不能证明响应反序列化已从 I/O 线程卸载；应结合 Channel 类型、callback 和 continuation 实现确认。普通 Future callback 经 Pooled wrapper 可能在 callback executor 上执行；sync 回调只唤醒等待者，结果处理发生在等待返回后。[S21]、[S22]、[S23]

**Channel 线程安全。** 文档契约是：`getEventBase()!=nullptr` 的 Channel 必须在所属 EventBase 线程操作，包括构造和销毁；返回 null 的 Channel 才可以跨线程使用。同步封装存在内部驱动策略，不应由此推导出底层 Rocket Channel 可被任意多线程并发调用。[D3]

## 6. 部署视图

```mermaid
flowchart LR
    subgraph CLIENT["客户端进程"]
      CALLER["应用线程 / coroutine executor"]
      STUB["生成的 Client + Channel wrapper"]
      CEVB["客户端 I/O EventBase 与连接"]
      CALLER --> STUB --> CEVB
    end
    subgraph SERVER["服务端进程"]
      LISTEN["监听与接入"]
      SEVB["I/O workers / EventBase"]
      RP["一个或多个 ResourcePool"]
      H["生成 Processor + 业务 Handler"]
      LISTEN --> SEVB --> RP --> H
      H --> SEVB
    end
    CEVB <-->|"Rocket 或 Header；按配置使用安全传输"| LISTEN
    H --> DEP["业务下游：存储、其他 RPC、计算服务"]
    CONF["运行配置、观测、线程与连接限制"] -.-> SERVER
```

部署与容量分析应明确以下边界：

- **进程级**：CPU executor、内存分配器、资源池与准入限额可能被多个方法共享。请求方法隔离需要实际 pool 配置支持。
- **I/O worker 级**：该 EventBase 上的多个连接共享事件循环。把耗时解码、压缩、日志或业务放在 I/O 上，影响范围可能跨连接。
- **连接级**：Rocket 的多个 request/stream 复用连接，受该连接的写出能力和网络拥塞共同影响。独立 stream ID 不等于独立物理带宽。
- **请求级**：request context、timer、序列化缓冲、参数对象、callback 与异步状态在不同阶段存活。
- **流级**：首响应后仍有 credit、bridge、待消费 payload、应用 generator/consumer 和终止状态。
- **业务系统级**：服务发现、负载分配、重试策略、鉴权和下游资源需结合真实应用装配核对。图中没有把所有外围能力都假设为 `ThriftServer` 自动完成。

## 7. +1 场景视图

以下时序中，实线表示同步调用或数据传递，虚线表示返回或异步交接；真正的线程切换以参与者名称和“投递”说明为准。图中的网络箭头省略了 kernel、TLS 和网卡内部细节。

### 7.1 场景 A：Rocket unary，经异步 ResourcePool，业务异步完成

前提：常规生成 C++2 Processor；Rocket 已建立；非 interaction、非 EVB 方法；ResourcePool 已开启且选择异步 pool。

```mermaid
sequenceDiagram
    autonumber
    participant A as 客户端调用线程
    participant CI as 客户端 I/O EventBase
    participant SI as 服务端 I/O EventBase
    participant Q as RequestPile 与控制器
    participant E as CPU Executor
    participant H as 业务 Handler / 下游
    A->>A: 生成 Client 编码参数
    A-->>CI: Pooled Channel 投递已序列化请求
    CI->>SI: Rocket REQUEST_RESPONSE 帧
    SI->>SI: 解帧和 metadata，校验、准入、方法查询
    Note over SI: 普通请求体此时可仍为压缩字节
    SI->>Q: ServerRequest 入队
    Q-->>E: 调度执行 / 出队
    E->>E: 检查开始资格，解压并反序列化业务参数
    E->>H: async_tm 适配调用
    alt sync Handler
        H->>H: 同步执行；阻塞会占用当前 CPU 线程
        H-->>E: 结果
    else Future 或 coroutine
        H-->>E: 返回 Future 或任务挂起
        Note over E: 线程可执行其他任务，逻辑请求仍存活
        H-->>E: 完成或恢复，由内部 executor 续执行
    end
    E->>E: HandlerCallback 调生成函数编码结果
    E-->>SI: reply queue 移交响应缓冲
    SI->>CI: Rocket PAYLOAD / error
    CI-->>A: 完成 callback 或唤醒 sync 等待
    Note over CI,A: 结果解码位置取决于 API 和 callback 策略
```

**关键代码链：** `ThriftRocketServerHandler::handleRequestResponseFrame` → `handleRequestCommon` → `Cpp2Worker::dispatchRequest` → `ResourcePool::accept` → `ParallelConcurrencyController::executeRequest` → 生成 `executeRequest_*` → `async_tm_*` → `HandlerCallback::doResult` → `HandlerCallbackBase::sendReply` → reply queue / I/O。[S2]—[S11]

**两个重要例外：**

1. `metadata.crc32c` 与 compression 同时存在的兼容分支，会在 `RocketRequestProcessor::processPayloadCompressionImpl` 中先解压再校验旧 crc32c，发生在进入 pool 之前。没有这个条件时，`SerializedCompressedRequest` 可将解压保留到生成执行函数。[S12]
2. CPU response compression 有专门开关与资格检查。若 `sendReply` 在 I/O EventBase 运行且满足 offload 条件，会先投 CPU 压缩，再回 reply queue；因此不是所有请求都固定只有一次 I/O→CPU 和一次 CPU→I/O。[S11]

### 7.2 场景 B：Header unary 兼容通路

Header 是接入协议分支；它与业务执行器选择是独立维度。同一个 Header 请求可以进入 ResourcePool，也可以进入 legacy ThreadManager。

```mermaid
sequenceDiagram
    autonumber
    participant C as Header 客户端
    participant H as HeaderServerChannel / I/O
    participant N as Cpp2Connection / I/O
    participant W as Cpp2Worker / I/O
    participant E as 选定执行线程（CPU 或 I/O）
    C->>H: Header 封装消息
    H->>N: requestReceived
    N->>N: 解析消息 envelope，检查过载与 preprocess
    N->>N: trim message begin，保留序列化参数体
    N->>N: 创建 Cpp2Request，安排 queue/task timer
    N->>W: dispatchRequest
    alt ResourcePool 已开启且配置
        W-->>E: 选择 pool 并投递
    else legacy，ANY metadata 且有 ThreadManager
        W-->>E: processViaExecuteRequest / ThreadManager 投递
    else EVB 或 inline 条件
        W->>E: 当前 I/O 线程内联执行，不发生线程切换
    end
    E->>E: executeRequest 解参数并调用 Handler
    E-->>N: 编码结果；跨线程时经 reply queue，I/O 内可直接发送
    N->>H: sendReply / sendException
    H->>C: Header 响应
```

`buildAndDispatchRequest` 只移除 envelope 对应的 message begin，不在此处完整构造业务参数；之后把 `SerializedCompressedRequest` 交给共同分派器。[S13] legacy `processViaExecuteRequest` 根据 `ExecutorType::ANY` 和 ThreadManager 决定是否调度。[S26]

HeaderClientChannel 明确拒绝 stream 和 sink 请求；不能据 unary 的兼容通路推断其支持 Rocket 的全部 RPC 形态。[S27] Header 通路另有[升级 Rocket 的处理分支](../../thrift/lib/cpp2/server/Cpp2Connection.cpp#L435)，升级成功后应按实际新 transport 分类测量。

### 7.3 场景 C：Rocket server stream 与信用量等待

前提：server-streaming RPC；使用本文追踪的 coroutine generator bridge。首次请求的解码与 Handler 调度沿用场景 A，之后转为流状态机。

```mermaid
sequenceDiagram
    autonumber
    participant C as 客户端消费方
    participant I as 服务端 I/O EventBase
    participant B as Stream bridge
    participant G as Generator 所属 executor
    C->>I: REQUEST_STREAM，initial request N
    I-->>G: 首请求经调度、解参数、调用 Handler
    G-->>I: 首响应与 stream factory
    I->>C: 首响应
    I->>B: onStreamRequestN(initial credits)
    B-->>G: 唤醒等待的 producer
    loop 有信用量且 generator 未结束
        G->>G: co_await generator.next，编码一个元素
        G-->>B: push payload
        B-->>I: 将 payload 交给 I/O 回调
        I->>C: PAYLOAD，消耗一个 token
    end
    Note over G: credits=0 时 co_await Baton，协程挂起
    C->>I: REQUEST_N
    I->>B: 增加信用量
    B-->>G: 恢复 producer
    alt 自然结束
        G-->>I: complete，经 bridge
        I->>C: complete 并释放流状态
    else 客户端取消
        C->>I: CANCEL
        I->>B: onStreamCancel
        B-->>G: 取消消息 / cancellation token
    end
```

`RocketStreamClientCallback` 保存 token，每个 `onStreamNext` 消耗一个；收到 `REQUEST_N` 增加 token 并通知 server callback。generator bridge 在无 credit 或 pause 时等待 `coro::Baton`，有 credit 时才尝试 `gen.next()`，并把取消 token 传给 generator 等待。[S14]、[S15]

**性能分析必须分开的三个等待：**

- 等客户端 credit：应用消费背压，可能不占用 OS 线程，但仍持有流与 generator 状态。
- 等 generator 的下一个元素：业务生产时延或下游等待，未必是网络慢。
- 已生成元素等待 socket 写出：传输/写队列背压，可能与上述两个等待同时存在。

credit 是消息数量层面的约束，不足以单独推出内存上界；还要计入单条消息大小、应用预取、bridge 缓冲和网络写队列。本文没有据 token 数量直接计算内存峰值。

### 7.4 场景 D：Rocket sink，客户端上传流与最终响应

```mermaid
sequenceDiagram
    autonumber
    participant C as 客户端生产方
    participant I as 服务端 I/O EventBase
    participant B as ServerSinkBridge
    participant U as Sink consumer 所属 executor
    C->>I: REQUEST_CHANNEL，sink metadata 与首请求
    I-->>U: 调度首请求、解参数、建立 consumer
    U-->>I: 首响应与 sink factory
    I->>C: 首响应
    U-->>B: 请求 N 个输入元素
    B-->>I: 汇总信用量，投递到 EventBase
    I->>C: REQUEST_N
    loop 客户端有 credit
        C->>I: sink PAYLOAD
        I->>B: onSinkNext，移动序列化 payload
        B-->>U: 消费方获取元素，解码并处理
    end
    C->>I: complete
    I->>B: onSinkComplete
    B-->>U: 输入结束
    U->>U: 生成最终结果
    U-->>B: final response / error
    B-->>I: 在 EventBase 上执行最终回调
    I->>C: final PAYLOAD complete
```

sink 接收的主体方向与 server stream 相反。`RocketSinkClientCallback::onSinkRequestN` 发出 REQUEST_N；`onSinkNext` 将数据交给 bridge；客户端输入 complete 后，状态进入 `StreamOpen` 并等待最终结果，不能立即当作整个 RPC 结束。[S16]

`ServerSinkBridge::onSinkNext` 接收序列化 payload 并推入队列；`consume` 明确通过 `runInEventBaseThread` 处理发往客户端的 credit/final response。业务元素的解码在消费侧 `getInput` / decoder 路径，而不是这段 I/O `onSinkNext` 自动完整解成业务对象。[S17]、[S28]

### 7.5 场景 E：准入拒绝、排队超时、执行超时

```mermaid
sequenceDiagram
    autonumber
    participant C as 客户端
    participant I as 服务端 I/O 与 timer
    participant Q as 请求队列
    participant E as CPU Executor / Handler
    C->>I: 请求
    alt admission 检测过载或 preprocess 拒绝
        I->>C: LOADSHEDDING / 配额 / 应用错误
        Note over I,Q: 不进入业务执行队列
    else 已准入，入队
        I->>Q: ServerRequest
        alt queue timeout 先赢得状态竞争
            I->>I: tryStopProcessing 成功
            I->>C: queue timeout
            Q-->>E: 之后可能才被取出
            E->>E: getShouldStartProcessing 为 false
            E-->>I: 释放请求，不调用 Handler
        else 已开始执行
            Q-->>E: 出队并取得开始资格
            E->>E: 解参数与执行 / 挂起等待
            alt task timeout 先到
                I->>I: tryTerminate(TaskTimeout)
                I->>C: task expired
                Note over E: 框架没有在这里强制中断业务线程
                E-->>I: 迟到结果
                I->>I: 已终止，正常响应不能再次完成
            else 正常结果先到
                E-->>I: reply queue
                I->>C: 正常响应并取消 timer
            end
        end
    end
```

准入检测在 Rocket `handleRequestCommon` 中、共同分派之前执行；队列满也可能在 `ResourcePool::accept` 返回 rejection 后拒绝，这属于另一个控制点。[S2]、[S3]

queue timeout 与任务开始通过 `startProcessingOrQueueTimeout_` 的原子交换竞争；响应终止通过终止原因 CAS 确保单次生效。queue timeout 并不证明缓冲当时已经从队列物理删除，后续 dequeue 仍需检查并释放。[S5]、[S19]

task timeout 定时器从框架请求设置超时时开始，而不是等 Handler 真正进入才开始；因此命名不能被理解成“只统计业务函数耗时”。最终时限来自 client/server 配置和计算规则；在特定 `getUseClientTimeout` 分支，源码用客户端 timeout 的 1.1 倍设置 task timeout。这个 10% 是当前实现策略，不是性能测量数据，也不是所有配置的固定行为。[S18]、[S29]

过载、超时、客户端取消、socket 关闭、业务异常是不同终止原因。业务端必须显式核对 cancellation token 和下游调用传播，才能判断已超时工作是否真正停止。

### 7.6 场景 F：Interaction 对执行与路由的影响

Interaction 将多次 RPC 关联到服务端会话对象。官方 Channel 文档要求创建、传递 interaction ID 并终止 interaction；同一 interaction 的请求有次序约束，但不同请求的响应不因此获得统一顺序。[D3]

当前 `Cpp2Worker` 对 interaction 请求调用 `processor->processInteraction`，不直接走普通请求的 `resourcePool->accept` 分支；legacy `processInThread` 也有 Tile 查询和 `maybeEnqueue`。客户端 Pooled Channel 通过 interaction state 保持所选 EventBase。[S3]、[S7]、[S22]

因此 interaction 适合单列观测：会话存活时间、每会话并发或串行化、热点会话、会话内部排队、连接故障时的资源清理。不能用普通无状态 unary 的工作交接次数和并发模型直接替代。

## 8. IPO：输入、处理、输出与等待

### 8.1 Unary 通路逐阶段 IPO

| 阶段 | 输入 Input | 处理 Process | 输出 Output | 执行位置 / 等待 |
|---|---|---|---|---|
| 客户端生成 API | 类型化参数、RpcOptions、方法 metadata | 拦截器、编码参数、组装请求 | SerializedRequest、callback | 调用线程；这段 CPU 不因 Future API 自动消失 |
| Channel 发送 | 序列化参数、header、callback | 选择连接/EVB、帧构造、写出 | 网络帧、待完成请求状态 | socket I/O 在所属 EVB；Pooled 可先投递 |
| Rocket 接收 | frame payload | 解 RPC metadata、合法性校验、旧 crc32c 条件处理 | RequestRpcMetadata 与压缩或原始 body | 服务端 I/O；不是默认完整业务参数解码 |
| Header 接收 | Header frame 和 message envelope | 协议识别、message begin 处理 | Cpp2Request 与序列化 body | 服务端 I/O |
| 准入与分派 | 方法名、headers、请求上下文、资源状态 | overload/preprocess、metadata 查询、选择执行资源 | rejection 或 ServerRequest | I/O；准入代码自身也是 I/O 预算的一部分 |
| 排队与控制 | ServerRequest、priority、并发额度 | 入 pile、控制执行并发、出队资格检查 | 可执行请求或过期丢弃 | 逻辑等待占内存；executor 启动后才用业务线程 |
| 解码与调 Handler | 序列化 body、Protocol、生成 reader | 解压、构造 ArgsState、反序列化、拦截器、调用接口 | 参数对象与业务任务 | 通常 CPU executor；EVB/inline 分支例外 |
| 业务等待 | 参数与下游操作 | sync 执行，或 Future/coro 挂起与恢复 | 返回值 / exception | sync 阻塞占线程；异步等待保留状态 |
| 响应生成 | 类型化返回值或异常 | 生成 writer 编码、按条件压缩、转 response payload | IOBuf / payload | callback 完成线程；可能再 CPU offload |
| 回写 | payload、request ID / stream ID | reply queue、EventBase 发帧、写完成回调 | 响应到客户端，清理请求 | 可有跨线程队列与 socket 写等待 |
| 客户端完成 | ClientReceiveState | 按 callback/API 解码、Promise 完成或唤醒 | 类型化结果 / exception | 不同 API 的解码位置不同，须实测验证 |

### 8.2 长流与失败场景 IPO

| 场景 | 输入 | 核心处理 | 输出 | 保留状态 / 等待 |
|---|---|---|---|---|
| Server stream | 首请求、initial credits、后续 REQUEST_N | Handler 创建 generator，按 credit 拉取和编码元素 | 首响应、多个 payload、结束/异常 | generator、bridge、tokens、写队列；等 credit 或等业务数据 |
| Sink | 首请求、客户端 payload/complete | 建立 consumer、发 credit、跨线程传递并解码输入、聚合最终结果 | 首响应、REQUEST_N、最终响应 | consumer、输入队列、最终结果等待 |
| Admission rejection | metadata、资源指标、preprocess 结果 | 在进入业务执行前判断拒绝 | overload/quota/error | 仍有接收、metadata 和错误编码成本 |
| Queue timeout | 待执行请求、timer | 与开始处理竞争，标记不可执行，发送错误 | timeout；出队时跳过 Handler | 入队缓冲可能等后续 dequeue 才释放 |
| Task timeout | 已准入请求、timer | 终止响应资格，记录超时 | timeout；迟到结果不再次发送 | 业务任务与下游不必然终止 |
| Interaction | interaction ID、会话方法 | 找 Tile、会话相关排队和状态访问 | 返回值、stream 或会话结束 | 会话对象、连接关联、热点会话等待 |

## 9. 与组件内性能分析衔接

### 9.1 推荐分段

将一次 RPC 的时延至少拆为：

`客户端准备/序列化 → 客户端投递等待 → 发送/网络 → 服务端 I/O 处理 → 服务端排队 → 解压/反序列化 → Handler 执行与业务等待 → 结果编码/压缩 → reply queue 等待 → socket 写出/网络 → 客户端回调/解码`。

这个分解不要求各段全部串行：缓冲传输、业务异步任务和多个并发 RPC 可能重叠。不能把 CPU profiler 的采样占比直接当作端到端时延占比；等待需使用时间戳、调度事件或 off-CPU 证据。

### 9.2 最值得验证的源码假设

| 假设 | 源码理由 | 需要的动态证据 |
|---|---|---|
| EventBase 可能成为大包或特殊压缩配置的瓶颈 | metadata、旧 crc32c 解压、部分响应/流压缩路径落在 I/O | 按线程 CPU 栈、event-loop delay、payload 大小与压缩配置 |
| 排队时延可能高于业务 CPU 时间 | RequestPile、executor 和异步并发额度共同决定启动时间 | enqueue/dequeue、executor queue、active/in-flight 分开观测 |
| 协程改善的是等待占线程，不自动减少所有内存 | coroutine frame、callback、请求上下文、流状态仍存活 | 活跃请求与流数量、分配栈、驻留内存、阻塞时间 |
| 同步小 Handler 放 EVB 可能节省交接，却增加耦合 | defaultSync inline，无 CPU queue；但共享 I/O 线程 | 小包吞吐与尾延迟，以及同 worker 混入慢请求后的影响 |
| SemiFuture 可能把响应解码留在 I/O | inline-safe callback 条件 | 实际 Client/Channel/Callback 类型、响应解码调用栈 |
| 超时后可能仍有资源消耗 | task timeout 只终止请求响应状态 | timeout 后 Handler、下游、callback 生命周期 |
| 长流需要独立容量模型 | credit、bridge、generator 与首请求生命周期不同 | 流数、消息大小、credit、buffered chunks、消费者速度 |

这些是测量方向，不是已确认的性能缺陷。最终优化应以所用 commit、编译选项、Channel、executor、注解、负载和测量结果为约束。

## 10. 文档与源码证据索引

本地链接含准确入口行号，便于在相同工作区定位。代码模板描述生成行为；若分析具体业务，应进一步检查实际生成产物和对应 IDL 注解。

| 编号 | 证据 | 支持的核心结论 |
|---|---|---|
| D1 | [官方 Introduction][D1] | 三大组件、跨语言、性能与演进目标 |
| D2 | [官方 Serialization Protocols][D2] | Binary/Compact 的层次与格式区别 |
| D3 | [官方 Channels in C++][D3] | callback、ordering、interaction、线程契约 |
| D4 | [FastTransport Rocket server README][D4] | 存在另一套 pipeline 实现 |
| S1 | [ThriftServer setup][S1] | routing handler、I/O 和 acceptor pool |
| S2 | [ThriftRocketServerHandler][S2] | 四类请求入口、metadata、准入与 dispatch |
| S3 | [Cpp2Worker::dispatchRequest][S3] | ResourcePool、interaction、legacy 分支 |
| S4 | [ResourcePool::accept][S4] | async/deferred/sync 三种 pool |
| S5 | [ParallelConcurrencyController][S5] | executor 出队、过期检查、执行模式 |
| S6 | [生成 executeRequest 模板][S6] | 解压、业务参数反序列化、Handler 调用 |
| S7 | [GeneratedAsyncProcessorBase::processInThread][S7] | legacy 调度、Tile 排队、inline 条件 |
| S8 | [生成服务接口实现模板][S8] | sync/future/semifuture/coro 适配 |
| S9 | [GeneratedCodeHelper 异步完成适配][S9] | ready inline、continuation executor、coro 启动 |
| S10 | [HandlerCallback::doResult][S10] | 结果编码入口 |
| S11 | [HandlerCallbackBase::sendReply][S11] | CPU 压缩条件与 reply queue |
| S12 | [RocketRequestProcessor][S12] | 旧 crc32c+compression 提前解压条件 |
| S13 | [Cpp2Connection Header 构造与分派][S13] | envelope 移除、timer、统一 dispatch |
| S14 | [RocketStreamClientCallback][S14] | credit、payload、REQUEST_N、cancel |
| S15 | [ServerGeneratorStreamBridge][S15] | 无 credit 时 coro Baton 挂起、取消传播 |
| S16 | [RocketSinkClientCallback][S16] | sink credit、输入 complete、最终响应 |
| S17 | [ServerSinkBridge][S17] | payload 入桥、返回 I/O 发 credit/final response |
| S18 | [ThriftRequestCore timeout][S18] | timer 设置、queue/task 超时动作 |
| S19 | [RequestStateMachine][S19] | 开始/排队超时竞争、单次终止 |
| S20 | [生成 sync client 模板][S20] | 等待后处理响应 |
| S21 | [ClientBatonCallback][S21] | drive EventBase / Baton 等待分支 |
| S22 | [PooledRequestChannel][S22] | 发送投递与 callbackExecutor 条件 |
| S23 | [FutureRequest][S23] | Future 响应解码与 SemiFuture inline-safe |
| S24 | [生成 future client 模板][S24] | 返回 future 前编码和发送请求 |
| S25 | [AsyncProcessorHelper pool 选择][S25] | EVB→defaultSync；ANY→defaultAsync |
| S26 | [legacy processViaExecuteRequest][S26] | ThreadManager 与 inline 条件 |
| S27 | [HeaderClientChannel stream/sink 拒绝][S27] | Header RPC 形态边界 |
| S28 | [ServerSinkBridgeInput][S28] | 消费侧读取与解码输入元素 |
| S29 | [ThriftServer timeout 计算][S29] | client/server timeout 和 1.1 倍条件 |

### 分析边界与待核对事项

本文已经核对常规 C++2 路径，但没有构建运行 fbthrift，也没有采集火焰图、端到端时延或硬件计数器。具体项目仍需确定：实际启用 ResourcePool 还是 ThreadManager，是否存在自定义 Processor/Channel，是否使用 FastTransport，是否启用 CPU compression，方法是否标注 EVB，stream/sink 的 API 实现，以及业务 cancellation 的传播方式。

不同语言对 Rocket、stream/sink、interaction 的支持程度和执行模型应分别核对，不能用 C++2 实现推定所有语言具有相同能力。本文也未把 RDMA/URMA 视为当前 Rocket 常规路径的已实现能力。

[D1]: /root/redis_dev/fbthrift/thrift/doc/intro.md:7
[D2]: /root/redis_dev/fbthrift/thrift/doc/features/serialization/protocols.md:25
[D3]: /root/redis_dev/fbthrift/thrift/doc/languages/cpp/channel.md:12
[D4]: /root/redis_dev/fbthrift/thrift/lib/cpp2/fast_thrift/rocket/server/README.md:3
[S1]: /root/redis_dev/fbthrift/thrift/lib/cpp2/server/ThriftServer.cpp:666
[S2]: /root/redis_dev/fbthrift/thrift/lib/cpp2/transport/rocket/server/ThriftRocketServerHandler.cpp:435
[S3]: /root/redis_dev/fbthrift/thrift/lib/cpp2/server/Cpp2Worker.cpp:587
[S4]: /root/redis_dev/fbthrift/thrift/lib/cpp2/server/ResourcePool.cpp:113
[S5]: /root/redis_dev/fbthrift/thrift/lib/cpp2/server/ParallelConcurrencyController.cpp:142
[S6]: /root/redis_dev/fbthrift/thrift/compiler/generate/templates/cpp2/service_tcc/process_and_return.whisker:97
[S7]: /root/redis_dev/fbthrift/thrift/lib/cpp2/async/processor/GeneratedAsyncProcessorBase.h:372
[S8]: /root/redis_dev/fbthrift/thrift/compiler/generate/templates/cpp2/service_cpp/service_interface_impl.whisker:114
[S9]: /root/redis_dev/fbthrift/thrift/lib/cpp2/GeneratedCodeHelper.h:1833
[S10]: /root/redis_dev/fbthrift/thrift/lib/cpp2/async/processor/HandlerCallback.h:545
[S11]: /root/redis_dev/fbthrift/thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp:175
[S12]: /root/redis_dev/fbthrift/thrift/lib/cpp2/transport/rocket/server/detail/RocketRequestProcessor.cpp:37
[S13]: /root/redis_dev/fbthrift/thrift/lib/cpp2/server/Cpp2Connection.cpp:564
[S14]: /root/redis_dev/fbthrift/thrift/lib/cpp2/transport/rocket/server/RocketStreamClientCallback.cpp:193
[S15]: /root/redis_dev/fbthrift/thrift/lib/cpp2/async/ServerGeneratorStreamBridge.h:195
[S16]: /root/redis_dev/fbthrift/thrift/lib/cpp2/transport/rocket/server/RocketSinkClientCallback.cpp:96
[S17]: /root/redis_dev/fbthrift/thrift/lib/cpp2/async/ServerSinkBridge.cpp:59
[S18]: /root/redis_dev/fbthrift/thrift/lib/cpp2/transport/core/ThriftRequest.h:518
[S19]: /root/redis_dev/fbthrift/thrift/lib/cpp2/transport/core/RequestStateMachine.cpp:50
[S20]: /root/redis_dev/fbthrift/thrift/compiler/generate/templates/cpp2/service_async_client_cpp/sync_functions.whisker:38
[S21]: /root/redis_dev/fbthrift/thrift/lib/cpp2/async/RequestChannel.h:243
[S22]: /root/redis_dev/fbthrift/thrift/lib/cpp2/async/PooledRequestChannel.cpp:142
[S23]: /root/redis_dev/fbthrift/thrift/lib/cpp2/async/FutureRequest.h:150
[S24]: /root/redis_dev/fbthrift/thrift/compiler/generate/templates/cpp2/service_async_client_cpp/future_functions.whisker:24
[S25]: /root/redis_dev/fbthrift/thrift/lib/cpp2/async/AsyncProcessorHelper.cpp:80
[S26]: /root/redis_dev/fbthrift/thrift/lib/cpp2/GeneratedCodeHelper.h:1051
[S27]: /root/redis_dev/fbthrift/thrift/lib/cpp2/async/HeaderClientChannel.h:177
[S28]: /root/redis_dev/fbthrift/thrift/lib/cpp2/async/ServerSinkBridgeInput.h:25
[S29]: /root/redis_dev/fbthrift/thrift/lib/cpp2/server/ThriftServer.cpp:2759
