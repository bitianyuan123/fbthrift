# fbthrift 架构、请求流程与负载模型

本文描述本仓 C++2 常规生成代码、`ThriftServer`、Rocket 和 TCP 的架构，并给出 URMA 的接入边界。源码核对基点为 `d375dd87a3867676c4c903404e80bfdc895cc8b6`；独立传输库为 [`urmalib@ac4579de`](https://gitcode.com/m0_55516326/urmalib/tree/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec)。源码结构分析不代表当前安装制品的硬件性能。

详细 URMA 设计见[传输设计](transport-design.md)，修改发生的阶段、线程和源码见[修改场景图](change-analysis.md#scenario-changes)、[修改开发视图](change-analysis.md#development-changes)及[逐项源码对照](change-analysis.md#change-source-map)，实测结果见[综合性能分析](performance.md)。构建与运行见[开发者指南](developer-guide.md)。本文不把 Header、FastTransport、自定义 Processor 或其他语言运行时套入同一条时序。

## 1. 分层与 4+1 视图

```cpp
// 概念分层，不是类型声明。
IDL                 = types + methods + annotations;
Serialization       = object <-> encoded_bytes;           // Binary / Compact
RPC                 = metadata + request_id + completion; // Channel / Processor
Rocket              = frames + stream_id + credit + connection_state;
AsyncTransport      = ordered_bytes + callbacks + lifecycle;
TCP_or_URMA         = transport_specific_progress + resource_ownership;
```

`binary` 是 IDL 字段类型，不意味着采用 Binary 协议；`serializeCpu` 方法名也不选择序列化协议。Binary/Compact 编码与 Rocket 帧可以组合使用。RPC Future、服务器执行线程和底层连接协议是三个独立选择。

| 视图 | 需要回答的问题 | 本文对应对象 |
|---|---|---|
| 逻辑 | 请求经过哪些职责边界 | 生成 Client、Protocol、RequestChannel、Rocket、Processor、ResourcePool、Handler |
| 开发 | 修改、插桩与接口位于哪些源码模块 | 编译器模板、`async`、`server`、`transport`、Folly、独立 urmalib |
| 进程 | 谁执行、谁等待、何时跨线程 | 连接 EventBase、CPU executor、reply queue、异步 continuation |
| 物理/部署 | 资源由主机、进程还是连接承担 | 两端进程、NUMA/CPU、连接、内核 TCP、网卡；URMA 设备资源 |
| 场景 | 上述对象如何协作完成一次操作 | unary 请求/响应、EventBase 方法、异步 Handler、stream/sink、失败与关闭 |

## 2. 逻辑视图：从字节到业务，再回到字节

下图中的边是数据转换或状态交接；响应必须回到原连接所属 EventBase，业务执行器不直接操作该连接。

```mermaid
flowchart TD
  A["生成 Client：对象与 RpcOptions"] --> B["协议编码：业务对象 → IOBuf"]
  B --> C["RequestChannel / RocketClient：metadata、stream ID、帧"]
  C --> D["AsyncTransport：写入有序字节流"]
  D --> E["服务端 Parser：字节 → Rocket 帧"]
  E --> F["ThriftRocketServerHandler：metadata、准入、请求状态"]
  F --> G{"Cpp2Worker：选择 ResourcePool"}
  G -->|普通方法| Q["RequestPile → ConcurrencyController → Executor"]
  G -->|EventBase 方法| X["在当前 EventBase 执行"]
  Q --> H["生成 executeRequest：解码 → Handler → 结果编码"]
  X --> H
  H --> R{"HandlerCallback：是否在连接 EventBase"}
  R -->|否| N["reply queue 发布；EventBase 消费"]
  R -->|是| W["直接处理回复；WriteBatcher 入队"]
  N --> W
  W --> T["flushWrites → AsyncTransport → 客户端结果回调"]
```

| 核心对象 | 输入 → 处理 → 输出 | 必须保留的约定 |
|---|---|---|
| [生成 Client 模板](../../thrift/compiler/generate/templates/cpp2/service_async_client_cpp/function_implementation.whisker) | 参数与调用选项 → 编码与发送 → 请求回调 | 编码失败也必须正确结束该请求；请求身份不能重用到旧回调 |
| [RequestChannel](../../thrift/lib/cpp2/async/RequestChannel.h) | 序列化请求 → request/oneway/stream/sink 提交 → 完成通知 | Channel 的线程约束与回调执行位置是 API 约定的一部分 |
| [Rocket Parser](../../thrift/lib/cpp2/transport/rocket/framing/Parser.h) | 任意分片/合并的字节 → 完整帧 | 一次 read 不等于一个帧；一个帧不等于完整业务对象 |
| [RocketRoutingHandler](../../thrift/lib/cpp2/transport/rocket/server/RocketRoutingHandler.cpp) | 已接入连接 → Rocket handler/connection | 当前 `rocket_server_use_refactored_handler` 默认 false；启用后需追踪另一实现 |
| [ThriftRocketServerHandler](../../thrift/lib/cpp2/transport/rocket/server/ThriftRocketServerHandler.cpp) | 帧与 metadata → 校验、准入、构造请求 → 分派 | 此处处理 RPC 元数据，不应等同于全部业务参数反序列化 |
| [Cpp2Worker::dispatchRequest](../../thrift/lib/cpp2/server/Cpp2Worker.cpp) | 请求与方法 metadata → 选择 Processor/pool → 执行或入队 | 工厂可覆盖 pool 选择；legacy ThreadManager 分支仍存在 |
| [生成 executeRequest](../../thrift/compiler/generate/templates/cpp2/service_tcc/process_and_return.whisker) | 序列化业务参数 → 解压/解码、调用 Handler → 结果 | 业务参数的解码位置随执行位置变化 |
| [HandlerCallbackBase::sendReply](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp) | 编码结果 → payload 处理、交接 → 连接回复 | 当前线程不属于连接时，经 reply queue 返回；不能跨线程直接写连接 |
| [WriteBatcher](../../thrift/lib/cpp2/transport/rocket/server/detail/WriteBatcher.h) | 多个响应 IOBuf → 合并排队 → `flushWrites` | 入队、实际提交和写完成分别发生；配置批量上限不等于实际批量 |

### 2.1 ResourcePool 是调度组合

源码：[ResourcePool::accept](../../thrift/lib/cpp2/server/ResourcePool.cpp)、[AsyncProcessorHelper](../../thrift/lib/cpp2/async/AsyncProcessorHelper.cpp)、[ParallelConcurrencyController](../../thrift/lib/cpp2/server/ParallelConcurrencyController.cpp)。

```cpp
// 与 ResourcePool::accept() 对应的伪代码。
if (requestPile && executor && concurrencyController) {
  requestPile.enqueue(request);
  concurrencyController.onEnqueued(); // 安排 executor 取请求执行
} else if (executor) {
  executor.add(execute_request);       // deferred pool
} else {
  execute_request();                   // sync pool：当前线程内联执行
}
```

| 形态 | 排队位置 | 线程等待的解释 |
|---|---|---|
| Async pool | RequestPile 与执行器调度 | 请求排队持有内存；不代表每个请求各占一个阻塞线程 |
| Deferred pool | Executor 队列 | 执行时间受该执行器任务与线程供给影响 |
| Sync pool | 不经上述工作队列 | 在调用线程执行；从连接接入时就是该连接 EventBase |

默认选择将 EventBase 方法映射到同步 pool，将普通方法映射到异步 pool；应用的 `selectResourcePool()` 可覆盖此选择。测量必须同时保存方法 annotation、ResourcePool 配置和实际忙线程，而非只记录 `cpu_threads`。

## 3. 开发视图：源码及依赖边界

下图描述原生源码的调用/生成依赖，阶段号与第 6 节一致。原生 `IOBufFactory` 是调用方可提供的能力，不表示已经实现 URMA 注册池。

```mermaid
flowchart TD
  IDL["业务IDL + annotation"] -->|编译生成；不属于每RPC开销| GEN["types / Client / Processor"]
  GEN -->|S2 客户端编码| PRE["preprocessSendT：已有factory参数"]
  PRE -->|请求IOBuf及metadata| RC["RocketClientChannelBase / RocketClient"]
  RC -->|S3 Frame::serialize；已有factory参数| F["Folly AsyncTransport → AsyncSocket"]
  F -->|S4 read callback| PARSE["Rocket Parser → ThriftRocketServerHandler"]
  PARSE -->|请求准入/分派| POOL["Cpp2Worker → ResourcePool / executor"]
  POOL -->|S5 executeRequest| PROC["生成Processor → Handler → 结果编码"]
  PROC -->|S6 sendReply| HC["HandlerCallbackBase → reply queue / 直接回复"]
  HC -->|metadata和帧| SC["RocketServerConnection → WriteBatcher"]
  SC -->|S6 flushWrites| F
  F -->|S7 write callback| SC
  DEP["Folly依赖：EventBase、IOBuf、Executor"] -.线程、内存和事件接口.-> PRE
  DEP -.线程、内存和事件接口.-> POOL
  DEP -.线程、内存和事件接口.-> SC
  EXT["URMA修改：M01连接；M02缓冲；M03/M04服务端factory；M06测点"] -.具体边与源码见修改开发视图.-> F
  EXT -.S5/S6扩展.-> PROC
  EXT -.S6/S7扩展.-> SC
```

原生图中的客户端 factory、`Frame::serialize(factory)`、线程调度及 parser 未由本工程新增。M01–M06 的实际修改、独立库 L01–L03 的调用关系及 CMake 链接边均在[修改开发视图](change-analysis.md#development-changes)单独展开；不能把这里的虚线扩展标记解读成原生已交付 URMA。

| 目录/接口 | 开发者首先阅读的函数或文件 | 适合修改/观测的问题 |
|---|---|---|
| [compiler/generate/templates/cpp2](../../thrift/compiler/generate/templates/cpp2) | `process_and_return.whisker`、`service_interface_impl.whisker`、client 模板 | 参数/结果处理、sync/Future/coro 适配；不要手改一次构建生成的代码 |
| [cpp2/protocol](../../thrift/lib/cpp2/protocol) | `BinaryProtocol-inl.h`、`CompactProtocol-inl.h` | 编码写入、IOBuf 链插入、解码对象物化 |
| [cpp2/async](../../thrift/lib/cpp2/async) | `RocketClientChannel`、`PooledRequestChannel`、`FutureRequest` | 请求封装、Channel 线程安全、结果执行位置 |
| [cpp2/server](../../thrift/lib/cpp2/server) | `ThriftServer`、`Cpp2Worker`、`ResourcePool`、`IOWorkerContext` | 线程与准入、队列、执行并发、回复通知 |
| [cpp2/transport/rocket](../../thrift/lib/cpp2/transport/rocket) | Parser、RocketServerConnection、WriteBatcher | 分片/合并、流状态、写批量和背压 |
| [cpp2/transport/core](../../thrift/lib/cpp2/transport/core) | 原有 `ThriftRequest`、`RequestStateMachine`；新增 `BufferedTransport`、`ResponseIOBufFactory` | 原有超时/单次完成；新增能力的 S1/S5/S7 接线见修改视图 |
| [本仓 URMA binding](../../thrift/transport/urma_rpc/TransportFactory.cpp) | `connect()`、`Handshake::establish()`、routing handler | Thrift hello、Wangle admission、Rocket 路由 |
| [UrmaAsyncTransport](../../thrift/transport/urmalab/UrmaAsyncTransport.h) | `getIOBufFactory()`、`setBufferCallback()`、`getApplicationProtocol()` | Thrift 能力发现；数据面算法已由独立库承担 |
| [urmalib/FollyTransport.cpp](https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/FollyTransport.cpp) | `writeChain()`、`drive()`、注册 IOBuf 工厂 | CQ 推进、缓冲租约、回调和关闭；无需复制到 fbthrift |

Folly 版本必须与实际构建匹配。本仓记录的依赖 revision 是 `c517b06a4bfc8ff1fdb0b27557ed0cba560ef3e3`，见[依赖文件](../../build/deps/github_hashes/facebook/folly-rev.txt)；外部已安装 Folly 可能不同。静态/共享库、编译选项和实际加载路径应一起记录，不能由源码目录名称推定。

### 3.1 Folly 不只是线程池

以下链接固定到本次核对的 Folly 源码 `ea41cb2f0b3c13a225a616ffef33cdfa85eb4aad`，用于解释机制；部署的具体实现以构建身份为准。

| Folly 机制 | fbthrift 使用方式 | 性能分析须观察什么 |
|---|---|---|
| [EventBase](https://github.com/facebook/folly/blob/ea41cb2f0b3c13a225a616ffef33cdfa85eb4aad/folly/io/async/EventBase.cpp) | socket/设备事件、timer、loop callback、跨线程工作投递 | 每次回调占用、loop lag、处理预算、公平性、就绪到消费延迟 |
| [IOBuf](https://github.com/facebook/folly/blob/ea41cb2f0b3c13a225a616ffef33cdfa85eb4aad/folly/io/IOBuf.h) | 编码链、切片、共享 backing、定制释放 | 对象与数据区分配、链遍历、coalesce、引用数、跨线程归还 |
| [CPUThreadPoolExecutor](https://github.com/facebook/folly/blob/ea41cb2f0b3c13a225a616ffef33cdfa85eb4aad/folly/executors/CPUThreadPoolExecutor.cpp) | ResourcePool 的业务执行资源 | 队列深度、worker 忙闲、任务成本、唤醒及 runnable 等待 |
| [Future](https://github.com/facebook/folly/blob/ea41cb2f0b3c13a225a616ffef33cdfa85eb4aad/folly/docs/Futures.md)、coro、Executor | 异步结果与 continuation | ready 是否内联、executor 绑定、恢复位置、取消后状态寿命 |
| [EventBaseAtomicNotificationQueue](https://github.com/facebook/folly/blob/ea41cb2f0b3c13a225a616ffef33cdfa85eb4aad/folly/io/async/EventBaseAtomicNotificationQueue-inl.h) | CPU → I/O reply queue | 发布次数、通知次数、批量消费、eventfd/pipe 与调度成本 |
| [LifoSem/ThrottledLifoSem](https://github.com/facebook/folly/blob/ea41cb2f0b3c13a225a616ffef33cdfa85eb4aad/folly/synchronization/ThrottledLifoSem.h) | executor 队列的等待者管理 | 用户态满足与 futex 路径区分；任务数不等于 futex 次数 |

`IOBuf` 引用保活不保证内容不可变，也不单独证明设备 DMA 已结束。URMA 必须另外证明内存注册域、发送源稳定性、设备完成和最后引用释放，见[传输设计](transport-design.md)。

## 4. 进程视图：线程交接、同步与阻塞

### 4.1 普通方法与 EventBase 方法

```mermaid
sequenceDiagram
  participant CI as 客户端 EventBase
  participant SI as 服务端连接 EventBase
  participant Q as ResourcePool / executor 队列
  participant W as CPU worker
  participant R as reply queue
  CI->>CI: S2 生成 Client 编码请求
  CI->>SI: S3 TCP / Rocket 帧
  SI->>SI: S4 Parser、metadata、准入与方法选择
  alt serializeCpu 普通方法
    SI->>Q: enqueue / onEnqueued
    Note over SI,Q: 提交返回后 EventBase 可处理其他连接
    Q-->>W: worker 取得执行任务
    W->>W: S5 参数解码、sync_serializeCpu、结果编码
    W->>R: S6 发布 QueueReplyInfo
    R-->>SI: 需要时通知；连接 EventBase 消费
  else serializeEvb 方法
    SI->>SI: S5 参数解码、async_eb_serializeEvb、结果编码
    Note over SI: callback 立即 result；本例没有异步业务等待
  end
  SI->>SI: S6 WriteBatcher 入队，当前调用栈返回
  SI->>SI: loop callback / timer 触发 flushWrites
  SI->>CI: AsyncTransport 发送响应字节
  CI->>CI: recv_* 解码、校验；S7 释放接收引用
  CI->>CI: complete 记录 RTT；后续 loop callback 补发
```

此图按 [TransportLab IDL](../../thrift/benchmark/transport_lab/TransportLab.thrift)、[server Handler](../../thrift/benchmark/transport_lab/server.cpp)、[client Worker/Callback](../../thrift/benchmark/transport_lab/client.cpp) 展开。`async_eb_serializeEvb` 名称中的 async 表示回调接口；本例在当前栈构造响应并立即调用 `callback->result()`，不构成等待外部业务完成的异步操作。

| 阶段 | 普通方法 | EventBase 方法 | 阻塞或串行化风险 |
|---|---|---|---|
| 客户端编码、发送和结果解码 | 本 benchmark 的客户端 EventBase | 相同 | 大请求编码/校验阻塞同 EventBase 的其他连接与补发 |
| 服务端帧、metadata 与准入 | 连接 EventBase | 相同 | 一条长回调延迟同 EventBase 上其他工作 |
| 请求体解码与 Handler | CPU executor | 连接 EventBase | worker 阻塞损耗执行容量；EventBase 阻塞同时影响收发 |
| 结果编码 | Handler 完成所在执行位置 | 连接 EventBase | 编码与分配消耗 CPU；异步 Handler 可有其他完成位置 |
| 回复交接 | reply queue → 连接 EventBase | 本线程直接消费 | 跨线程发布、通知、排队与缓存迁移；内联仍受当前栈长度影响 |
| 写批次 flush、socket/CQ 回调 | 连接 EventBase | 相同 | flush 不是入队瞬间执行；transport 完成不是远端 Handler 完成 |

### 4.2 唤醒机制的边界

```text
CPU task publication
  -> executor queue / LifoSem 或 ThrottledLifoSem
  -> 已运行的 worker 消费，或必要时 futex 唤醒
  -> runnable 等待 OS 调度

reply publication
  -> IOWorkerContext::ReplyQueue
  -> 消费端需要通知时写 eventfd；支持条件不满足时可用 pipe
  -> EventBase 消费一批 ReplyInfo

TCP receive
  -> 内核网络栈产生 socket 就绪
  -> EventBase 后端通知 AsyncSocket
  -> Parser / Rocket 回调
```

依据：[ThriftServer::makeExecutorQueue](../../thrift/lib/cpp2/server/ThriftServer.cpp)、[IOWorkerContext::ReplyQueue](../../thrift/lib/cpp2/server/IOWorkerContext.h)。eventfd 不承载 RPC payload；任务数、eventfd 写次数、futex 操作数和上下文切换数没有一一对应关系。Linux 常见 EventBase 后端使用 epoll，但必须核对实际后端；不能把所有 EventBase 构建均写成 epoll。

URMA 的 CQ（完成队列）可由轮询或通知推进。即使把 CQ 通知描述符交给 EventBase，也不获得 TCP socket 的 `EPOLLIN/EPOLLOUT` 字节流语义；事件只触发库执行 poll/wait/ack 等操作。原 reply queue 的软件通知仍然存在，详见[传输设计](transport-design.md)。

### 4.3 sync、Future、coro 是完成方式

| 使用方式 | 线程行为 | 源码入口 |
|---|---|---|
| 服务端 `sync_*` | 当前执行线程调用函数直到返回；同步 I/O、锁等待会占用该线程 | [service_interface_impl](../../thrift/compiler/generate/templates/cpp2/service_cpp/service_interface_impl.whisker) |
| 服务端 Future/coro | 挂接 continuation 或挂起/恢复任务；ready 可内联，恢复由 executor 约定决定 | [AsyncProcessorHelper](../../thrift/lib/cpp2/async/AsyncProcessorHelper.h) |
| 客户端同步 API | 等待结果；可能驱动本地 EventBase 或等待 fiber Baton，不统一等同于线程 sleep | [sync_functions](../../thrift/compiler/generate/templates/cpp2/service_async_client_cpp/sync_functions.whisker)、[ClientSyncCallback](../../thrift/lib/cpp2/async/RequestChannel.h) |
| 客户端 Future/SemiFuture | 回调及结果处理位置由 callback 的 inline-safe 属性、Channel 包装和 executor 决定 | [FutureRequest](../../thrift/lib/cpp2/async/FutureRequest.h)、[PooledRequestChannel](../../thrift/lib/cpp2/async/PooledRequestChannel.cpp) |

Future 返回前的同步计算/阻塞仍消耗当前线程；coroutine 不是可抢占的 CPU 调度器。本文 benchmark 使用回调 API，不是一个请求对应一个同步调用线程。

## 5. 物理/部署视图与资源归属

```mermaid
flowchart LR
  subgraph C["客户端主机 / 进程"]
    CW["I 个 Worker：各有 EventBase、请求槽和连接子集"]
    CK["内核 TCP：socket buffer、协议、网络队列"]
    CW -->|read/write；完成回调| CK
  end
  subgraph S["服务端主机 / 进程"]
    SK["内核 TCP：协议与 socket buffer"]
    SI["N 个 I/O worker：连接各自绑定一个 EventBase"]
    SW["CPU executor / ResourcePool"]
    SK -->|就绪与字节| SI
    SI -->|普通方法请求| SW
    SW -->|reply queue| SI
  end
  CK <-->|网卡与网络；K 条 Rocket 连接| SK
  CM["CPU affinity、NUMA、allocator、CPU 频率"] -.-> CW
  SM["CPU affinity、NUMA、allocator、后台负载"] -.-> SI
  SM -.-> SW
```

本图是 TCP 部署模型，不声明 TLS、设备拓扑或绑核已被配置。URMA 部署把数据面替换为两端 provider/设备队列，TCP hello 仍用于当前建链；业务线程结构和 Rocket 请求语义保持。URMA 的进程池、连接队列与内存注册关系见[传输设计](transport-design.md)。

| 作用域 | TCP/Rocket 主要资源 | 容量/性能含义 |
|---|---|---|
| 主机/NUMA | CPU、内存通道、网卡、IRQ/软中断、其他进程 | 不同进程 CPU 均低仍可能受单个 I/O 线程或设备队列限制 |
| 进程 | 线程池、allocator、资源池与准入上限 | 线程总数不等于忙核数；配置的 pool 数也不是 CPU 线程数倍数 |
| EventBase | 连接、parser 回调、timer、reply queue 和 loop callback | 多连接共享执行时间；增加连接数不自动增加 I/O 执行能力 |
| 连接 | Rocket stream ID、帧、待写数据、TCP buffer | 多 RPC 复用；连接内有序字节流可发生队头阻塞 |
| 请求 | context、timeout、参数/响应、callback、排队节点 | 峰值内存取决于实际在途及保留寿命，不只取决于 payload 大小 |
| 长流 | credit、bridge、待消费元素、终止状态 | 首响应完成后仍消耗资源；消费者速度影响缓存与背压 |

## 6. 场景视图与 IPO

<a id="scenario-stages"></a>
### 6.1 场景阶段与原生 IPO

S0–S8 是跨架构/设计/修改分析的稳定阶段号；已建立连接上的 unary 稳态为 S2–S7。S7 是每个方向独立推进的完成/归还状态机，并不要求等到 RPC 结束才执行。下表是原生 TCP 的输入–处理–输出；对应 URMA 差异见[相同阶段的修改图](change-analysis.md#scenario-changes)。

| 阶段 | Input | Process / 位置 | Output / 后续事件 | 原生源码定位 |
|---|---|---|---|---|
| S0 冷准备 | server 配置、处理器与执行器配置 | 建立 I/O worker/CPU executor、监听资源；启动线程 | 可接入服务；不计入持久连接每 RPC RTT | [ThriftServer](../../thrift/lib/cpp2/server/ThriftServer.cpp) |
| S1 建链/路由 | 地址与 socket | connect/accept、协议判别、构建 Rocket connection；连接 EventBase | 与 EventBase 绑定的 AsyncTransport、connection context | [RocketRoutingHandler](../../thrift/lib/cpp2/transport/rocket/server/RocketRoutingHandler.cpp) |
| S2 客户端编码 | 参数、RpcOptions、可用请求槽 | 记录 start；`preprocessSendT` 计算编码容量、生成 IOBuf；本例客户端 EventBase | 编码请求与 callback；已有 factory 可由应用传入 | [Worker::issue](../../thrift/benchmark/transport_lab/client.cpp#L772)、[preprocessSendT](../../thrift/lib/cpp2/async/RequestChannel.h#L317) |
| S3 请求成帧/提交 | IOBuf、metadata、factory | 原 Rocket stream ID/建帧、AsyncTransport 异步写；客户端 EventBase | 有序字节提交；写完成与 RPC 响应分别到达 | [RocketClientChannelBase](../../thrift/lib/cpp2/async/RocketClientChannelBase.cpp#L1187)、[RequestResponseFrame::serialize](../../thrift/lib/cpp2/transport/rocket/framing/Frames.cpp#L275) |
| S4 接收/分派 | 分片字节、frame metadata | Parser 组帧、校验/准入；ResourcePool 选择，入队或内联；服务端 EventBase | ServerRequest/可执行任务，或拒绝 | [Parser](../../thrift/lib/cpp2/transport/rocket/framing/Parser.h)、[Cpp2Worker::dispatchRequest](../../thrift/lib/cpp2/server/Cpp2Worker.cpp#L587) |
| S5 业务/响应编码 | 编码参数、request context | 解码、Handler、结果编码；CPU worker 或连接 EventBase | SerializedResponse | [executeRequest 模板](../../thrift/compiler/generate/templates/cpp2/service_tcc/process_and_return.whisker)、[serializeResponseImpl](../../thrift/lib/cpp2/async/processor/GeneratedAsyncProcessorBase.h#L266) |
| S6 回复交接/flush | SerializedResponse、metadata、SendCallback | 直接消费或 reply queue；payload/framing；WriteBatcher 入队与 flush；最终在连接 EventBase | 响应交给 AsyncTransport；反方向复用传输流程 | [HandlerCallbackBase::sendReply](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp#L175)、[flushWrites](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp#L205) |
| S7 完成/缓冲归还 | transport 写回调、客户端响应帧、剩余引用 | 写回调与缓冲计费；客户端 recv 解码、校验、释放引用并记录 RTT；位置由回调归属决定 | 写缓冲可回收、RPC 槽可复用；二者不是同一事件 | [RocketServerConnection](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp)、[Worker::complete](../../thrift/benchmark/transport_lab/client.cpp#L833) |
| S8 关闭/退役 | 超时、错误、服务停止或主动关闭 | Rocket drain/关闭帧、transport 回调与销毁；连接 EventBase | 回调终止、连接资源释放；已经执行的业务不因此强制停止 | [RocketServerConnection::close](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp#L647) |

以上本仓链接包含 M03/M05/M06 等修改，因此阅读代码时应按[修改源码表](change-analysis.md#change-source-map)区分原有路径与新增条件；原生对照版本为 `ed498f3ec3500706322fe761a69513d72a8e9a70`。原生输出未提供工厂时采用普通堆；URMA 的注册池、设备完成与后台退役不属于原生 TCP 场景。

```cpp
// TransportLab 的主要数据路径；S0/S1已完成。
client_EventBase: {                            // S2/S3
  slot.start = now();
  client.serializeCpu(options, callback, slot.serializedRequest);
  // 返回后继续处理连接/计时/其他请求，不等待本次 RPC。
}
server_executor: {                            // S5
  request = generated_decode(serialized_request);
  response = Handler::fillSerialized(request); // 包含 string response 构造
  payload = generated_encode(response);
  sendReply(payload);                          // S6：回到连接 EventBase
}
client_callback: {                            // 响应消费与S7归还
  Client::recv_serializeCpu(response, state);
  verify(response);
  complete(slot);                              // RTT 终点在校验之后
  eventBase.runInLoop(refill);                 // 不属于上一请求的 RTT
}
```

### 6.2 长流与失败不是 unary 的简单重复

| 场景 | 状态变化与等待点 | 必须单独验证的资源/源码 |
|---|---|---|
| Server stream | 首响应建立流；按 credit 生成/发送元素；credit 不足可挂起生产 | [ServerGeneratorStreamBridge](../../thrift/lib/cpp2/async/ServerGeneratorStreamBridge.cpp)、[ClientStreamBridge](../../thrift/lib/cpp2/async/ClientStreamBridge.cpp)：元素引用、credit、取消 |
| Sink | 客户端发送一组元素，服务端消费后给最终结果 | [ClientSinkBridge](../../thrift/lib/cpp2/async/ClientSinkBridge.cpp)、[ServerSinkBridge](../../thrift/lib/cpp2/async/ServerSinkBridge.cpp)：输入背压、终止与最终结果 |
| Oneway | 没有业务响应；发送成功不能当作服务端执行成功 | 生成 Processor 与 RequestChannel 的 oneway 分支 |
| Queue/task timeout | 请求状态取消/失去响应资格；队列中的请求可能不再执行 | [ThriftRequest](../../thrift/lib/cpp2/transport/core/ThriftRequest.h)、[RequestStateMachine](../../thrift/lib/cpp2/transport/core/RequestStateMachine.h)：已开始 Handler 不被强制中断 |
| 连接断开/应用取消 | 回调终止、清理 context 和流；业务下游需另外传播取消 | Rocket connection、HandlerCallback；URMA 另需证明 DMA 安全和租约回收 |

unary 基准只能证明表 6.1 的已测方法和配置，不能替代 stream/sink、超时竞争和关闭测试。选择原生测试与适配要求见[测试指南](testing.md)。

## 7. 负载模型与基本成本模型

### 7.1 当前 TransportLab 发压行为

| 参数/方法 | 定义 | 不应采用的解释 |
|---|---|---|
| `connections=K` | 持久 Rocket 连接总数，静态分给 I/O workers | 每 RPC 建链或每请求独占连接 |
| `inflight=C` | 全客户端请求槽数上限，按商/余数分给 workers | 每连接 C 个请求，或 C 个阻塞线程 |
| client `io_threads=I` | I 个 Worker/EventBase，各有连接与请求槽子集 | 空闲槽自动跨 worker 迁移 |
| `serialize_cpu` | 普通 IDL binary/string，服务端 CPU 方法 | 纯传输原语或免编解码 |
| `serialize_evb` | 相同业务对象，服务端 EventBase 方法 | 独立网络线程只负责传输、不做业务计算 |
| `echo_cpu/echo_evb` | IOBuf 类型字段；编码模式另由 `iobuf_mode` 决定 | 任意应用缓冲都已经注册、无需所有权检查 |
| `work_iterations` | Handler 中可控整数计算 | 磁盘、数据库或真实下游服务负载 |
| request/response bytes | 两个方向各自的应用字段长度 | 实际线上帧字节；协议头、metadata 另有成本 |

源码：[IDL](../../thrift/benchmark/transport_lab/TransportLab.thrift)、[参数与发压实现](../../thrift/benchmark/transport_lab/client.cpp)、[响应构造](../../thrift/benchmark/transport_lab/server.cpp)。请求 payload 按槽复用；普通 string 响应按请求构造。round-robin 选连接不保证每条连接严格持有 `C/K` 个在途请求。

```python
# 闭环：请求完成后，由后续 EventBase turn 补发。
on_complete(slot):
    record_latency(slot.end - slot.start)
    enqueue_refill(slot)

# 开环：固定间隔到达；不是 Poisson 到达。
scheduled(k) = warmup_begin + floor(k * 1_000_000_000 / rate_rps)
if no_free_slot:                 dropped_inflight += 1
if generator_cannot_catch_up:    dropped_generator_late += 1
```

闭环会随服务变慢主动降低到达率；不能单靠闭环成功请求 P99 描述外部固定到达率下的过载。开环同时报告 accepted RTT、`scheduled_latency`、generator lag、两类 drop，避免生成器限速伪装成服务能力。

### 7.2 队列、吞吐与 CPU

```text
Little 定律：L = λ × W
  L：同一系统边界、稳定总体的平均实际在途数
  λ：同一总体的完成率
  W：同一总体在该边界内的平均停留时间

CPU_seconds_per_RPC = 同测量窗两端各自 CPU_seconds / 成功 RPC 数
busy_cores          = CPU_seconds / wall_seconds
CPU_capacity_bound  = 可用核数 / CPU_seconds_per_RPC
wire_rate           = RPC/s × 实际每 RPC 传输字节数
```

`C` 是最大槽数；补发间隙、失败、启动/排空边缘使平均在途小于或不同于 C。因此 `C/QPS` 不能直接当实测平均 RTT。CPU 容量公式是资源上界估计：单 EventBase 串行工作、锁、远端 credit 或设备能力可先于总核数饱和。

| 负载变化 | 首先检查的流程 | 需要联立的观测 |
|---|---|---|
| C1 小包 | 补发、通知、poll/sleep、两次线程交接 | 同请求阶段、EventBase turn、唤醒/等待、单次 RPC CPU |
| C 增大、K 固定 | 单连接 parser、Rocket 写批次、输出积压、服务端执行队列 | 实际在途、queue delay、write 阶段、每连接队列深度 |
| K 增大、I 固定 | 同 EventBase 上的连接竞争、timer、轮询与通知 | 每 I/O TID CPU、loop lag、各连接公平性和完成观察 |
| payload 增大 | 编解码、对象构造、IOBuf 链、内存带宽、协议/设备传输 | bytes/copy/alloc、cycles/byte、RSS、page fault、吞吐带宽 |
| `work_iterations` 增大 | Handler CPU 和 ResourcePool 并发 | CPU worker 饱和、队列长度、P99 与拒绝率 |
| 短连接 | accept、hello、资源准备、绑定、首请求与关闭 | 建链/首 RPC/稳态/退役分开计时；不能从持久连接 RTT 推导 |

### 7.3 时延分解的可加边界

当前代码增加了普通 unary 的 `replyReady` 与无 FD 写批次的 `writeSubmitted` 测点；它们用于分离回复交接与写入队等待，不改变原 TCP 语义。

```python
# 同一个 server sample，要求全部时间戳有效且单调。
points = [readEnd, processBegin, replyReady, processEnd,
          writeBegin, writeSubmitted, writeEnd]
segments = [right - left for left, right in zip(points, points[1:])]
assert sum(segments) == writeEnd - readEnd
```

| 区间 | 测量内容 | 不能据此断言 |
|---|---|---|
| S4，readEnd → processBegin | 服务端请求可处理到开始执行，含框架调度与等待 | 全部都是 executor 队列或内核调度 |
| S5，processBegin → replyReady | 解码、Handler、编码、payload 处理和抢占 | 等于 on-CPU 时间 |
| S6，replyReady → processEnd | 回复发布/排队/消费或同线程调用 | 一定发生线程切换 |
| S6，processEnd → writeBegin | 回复处理至 WriteBatcher 入队 | 单纯网络发送 |
| S6，writeBegin → writeSubmitted | 排队、当前栈、loop/batch 调度至 transport 调用 | 一定来自显式 timer 延迟 |
| S6→S7，writeSubmitted → writeEnd | transport 提交、协议/设备进展、完成观察与回调 | 纯网络 RTT 或纯 DMA 时间 |

测点：[TServerObserver 时间结构](../../thrift/lib/cpp/server/TServerObserver.h)、[ThriftRequest](../../thrift/lib/cpp2/transport/core/ThriftRequest.cpp)、[ServerStageProfile](../../thrift/benchmark/transport_lab/ServerStageProfile.h)、[stage_evidence](../../tools/fbthrift-lab/stage_evidence.py)。

同请求、同有效总体的分段均值可按上述方式求和；各段 P99 不可相加。客户端与服务端使用各自主机的单调时钟，不能直接相减求单向网络时延。CPU profiling 的采样占比也不能与其他制品/负载的 CPU 时间相乘；当前实测归因与未解部分集中在[性能分析](performance.md)。

## 8. 架构边界对后续开发的约束

```cpp
// 设计审查的不变量；不是新增运行接口。
assert(connection_mutation_runs_on_owner_EventBase);
assert(write_completion_is_not_remote_business_completion);
assert(request_timeout_does_not_imply_handler_or_DMA_stopped);
assert(buffer_reference_does_not_imply_immutable_payload);
assert(configured_threads_do_not_equal_busy_cores);
assert(known_TCP_or_URMA_transport_does_not_select_business_codec);
```

URMA 修改应沿 `AsyncTransport`、输出分配工厂、buffered-bytes 能力和接入工厂落在可审核边界；IDL、业务语义、ResourcePool 与线程归属不因替换传输而自动改变。当前独立库已经承担通用连接/内存/CQ 机制，fbthrift 本仓的代码范围及性能相关改动见[修改分析](change-analysis.md)。
