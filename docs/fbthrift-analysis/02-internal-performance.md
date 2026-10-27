# fbthrift 组件内性能分析：线程、内存、同步与等待

2026-10-27基线文档校验：本章保留初始组件源码分析。当前选定制品的性能与缺陷见[63章](63-baseline-performance-and-document-map.md)，不能将本章潜在成本作为AA热点占比；手工观测见[65章](65-developer-performance-manual.md)。

分析日期：2026-10-20（Asia/Shanghai）。

分析对象：`/root/redis_dev/fbthrift`，提交 `ed498f3ec3500706322fe761a69513d72a8e9a70`；另查阅 `/root/redis_dev/BoostKik_fbthrift` 的文档与补丁。本篇中的“当前实现”均指这个本地快照，不自动代表某个已发布版本或所有上游配置。版本来源和本地修改的完整边界见本组报告的源码清单。

**本篇完成的是源码级组件内性能分析和测量设计，没有执行吞吐量压测，没有产生新的性能实测数值。** 下面用“源码事实”“分析判断”“待测假设”区分证据层级。函数可定位到实际代码；成本占比、最优线程数、硬件相关瓶颈必须由指定构建与场景实测确定。

## 1. 可先采用的结论

1. C++ RPC 的常见路径是连接所属 I/O EventBase 完成接收、帧解析和派发，再将请求交给 CPU executor；结果经回复队列回到连接所属 EventBase 后发送。**这是两个方向的工作交接，不保证每次交接都发生操作系统上下文切换。**
2. 当前代码同时有 ResourcePool 和 legacy ThreadManager 路径。ResourcePool 把请求排队、并发许可和实际 executor 拆开；还允许同步池、直接延迟到 executor 的池、自定义池以及 ThreadManager 适配路径。因此不能用一张“固定线程池图”覆盖所有部署。
3. `async_eb`/EVB 方法在 I/O 线程执行，`async`、Future、协程描述的是完成方式，不能直接推导执行线程或“没有阻塞”。在 EventBase 执行耗时 CPU 工作或同步等待会延迟同一 EventBase 的其他连接。
4. `IOBuf` 能保留和传递缓冲区所有权、减少部分 payload 复制，但不等于全链路零复制。IDL 字段类型、协议、分帧、共享/非共享所有权、压缩、TLS 和实际传输后端都会改变复制次数。
5. ThreadManager 快路径并非“每个请求必经大锁”：当前 `add` 和有任务可取时的 `waitOnTask` 走并发队列；空队列到休眠路径才显式经过 mutex 和信号量。ResourcePool 的原子计数、通知队列和 executor 唤醒也有成本，不能用“无 mutex”推导“无同步成本”。
6. 当前源码足以建立瓶颈假设，**不足以给出 fbthrift 相对 brpc 的吞吐量倍数、绝对延迟或一组通用最佳线程数**。

## 2. 线程与执行单元

| 执行单元 | 主要职责 | 阻塞/等待含义 | 源码证据 |
|---|---|---|---|
| 接入与 I/O worker | 建立/持有连接、运行 EventBase、读写回调、帧与元数据处理、派发、回复消费 | EventBase 等待 I/O 就绪是正常空闲；回调内同步等待会占住事件循环 | [ThriftServer::createIOThreadPool](../../thrift/lib/cpp2/server/ThriftServer.cpp#L2433)，创建命名为 `ThriftIO` 的 Folly I/O executor |
| 默认异步 ResourcePool | RequestPile 保存请求；ConcurrencyController 决定何时向 executor 投递取请求任务；executor 执行 | 队列等待不占用一个专属 handler 线程；executor 任务还可能等待线程/调度 | [ResourcePool::acceptAsync](../../thrift/lib/cpp2/server/ResourcePool.cpp#L128)、[ParallelConcurrencyController::scheduleOnExecutor](../../thrift/lib/cpp2/server/ParallelConcurrencyController.cpp#L142) |
| 同步 ResourcePool | 不配置 pile、executor、controller，直接 inline 执行 | “同步池”指不发生这一次 executor 投递；通常是 EVB 方法，并不代表阻塞式客户端 | [acceptSync](../../thrift/lib/cpp2/server/ResourcePool.cpp#L162)、[EVB 选池](../../thrift/lib/cpp2/async/AsyncProcessorHelper.cpp#L80) |
| deferred ResourcePool | 没有 pile/controller，直接 `executor_->add` | 有 executor 排队，没有同一套 pile 并发控制 | [acceptDeferred](../../thrift/lib/cpp2/server/ResourcePool.cpp#L140) |
| legacy ThreadManager | `Runnable`/`FunctionRunner`、优先级队列、工作线程、过期检查 | 无任务时等待 `LifoSem`；业务代码也可能让 worker 阻塞 | [Task::run](../../thrift/lib/cpp/concurrency/ThreadManager.cpp#L158)、[waitOnTask](../../thrift/lib/cpp/concurrency/ThreadManager.cpp#L944) |
| Future/协程 continuation | 等待下游后恢复计算；恢复位置由 executor 绑定、生成代码及用户实现决定 | 挂起本身不等于占住 OS 线程；调用同步阻塞 API 则仍可能占住线程 | 应检查具体方法生成代码和 handler，不能从 `co_` 前缀概括全部行为 |
| 回复队列 | CPU/其他完成线程将结果送回连接 I/O worker | 回复队列等待与 EventBase 延迟；不是 handler CPU 时间 | [IOWorkerContext::ReplyQueue](../../thrift/lib/cpp2/server/IOWorkerContext.h#L34)、[putMessageInReplyQueue](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.h#L485) |
| 可选压缩执行器 | 当前快照可将符合条件的回复压缩从 I/O 线程移到 CPU executor | 多一次投递与排队，但可降低 I/O 线程独占时间 | [HandlerCallbackBase::sendReply](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp#L175)；是否启用和阈值必须记录 |

ResourcePool 的组合方式见 [ThriftServer::ensureResourcePools](../../thrift/lib/cpp2/server/ThriftServer.cpp#L1328)。它会准备 `defaultSync`；在相应分支创建 `CPUThreadPoolExecutor`、标准 pile/controller；已有 ThreadManager 时也可能以 `TMConcurrencyController` 包装。因此 ResourcePool 与 ThreadManager 在配置上不是严格互斥的两个世界。启用条件、元数据兼容及回退见 [runtimeResourcePoolsChecksImpl](../../thrift/lib/cpp2/server/ThriftServer.cpp#L1224)。

接入池与 I/O worker 也不是必须共用一组线程：[setup](../../thrift/lib/cpp2/server/ThriftServer.cpp#L707) 创建 `Acceptor Thread` 池，并将它与 I/O pool 一起交给 `ServerBootstrap::group`。连接建立/握手压测应单列接入线程；长连接稳态 RPC 分析主要看 I/O worker、CPU worker 和可选执行器。

标准 controller 也不是一个永不改变的算法：[makeStandardConcurrencyController](../../thrift/lib/cpp2/server/StandardConcurrencyController.cpp#L23) 在对应开关下创建 TokenBucket controller，否则创建 Parallel controller。以下时序图明确限定为 **Rocket unary + 非 interaction + CPU 池 + Parallel controller + 无压缩/拦截器额外异步动作**。

## 3. 正常 unary 场景：线程交接、排队与完成

```mermaid
sequenceDiagram
    autonumber
    participant C as 客户端/网络
    participant IO as 服务端连接所属 I/O EventBase
    participant P as RequestPile + Controller
    participant E as CPU executor
    participant W as CPU worker / Handler
    participant R as I/O 回复队列
    C->>IO: 请求字节到达，读回调
    IO->>IO: 帧完整性检查、元数据、准入检查
    IO->>IO: Cpp2Worker::dispatchRequest / 选池
    IO->>P: acceptAsync → enqueue(request)
    P->>P: onEnqueued → trySchedule / 原子许可
    Note over P,E: 许可不足时留在 pile；许可充足则投递取请求任务
    P-->>E: H1: executor.add / addWithPriority
    Note over E,W: Q1: executor 等待 + worker 可运行后的调度等待
    E-->>W: 执行任务，pile.dequeue
    W->>W: 过期检查、RequestContext、解压/反序列化、handler
    opt handler 使用异步下游
        W-->>C: 发起下游操作（示意）
        Note over W: handler 挂起，worker 可运行其他任务
        C-->>E: 完成通知/continuation（实际 executor 由实现决定）
        E-->>W: Q2: continuation 恢复
    end
    alt Future 或 coro 的 complete 入口
        W->>P: maybeNotifyComplete 先释放许可
        W->>W: result / doResult 序列化
        W-->>R: H2: putMessageInReplyQueue
    else 直接 result 入口
        W->>W: doResult 序列化
        W-->>R: H2: putMessageInReplyQueue
        W->>P: 通常在 callback 析构时释放许可
    end
    Note over R,IO: Q3: 回复队列 + EventBase 调度等待
    R-->>IO: ReplyInfoConsumer
    IO->>IO: framing / 写批处理
    IO-->>C: writeChain 异步提交
    Note over IO,C: socket 可写/缓冲排空等待；write callback ≠ 对端应用收到
```

图中区分了两个普通完成入口：[complete](../../thrift/lib/cpp2/async/processor/HandlerCallback.h#L535) 先通知许可归还，再进入结果处理；直接 `result` 路径通常由 [callback 析构](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp#L42) 通知。异常及自定义完成方式仍需单独核对。许可归还、结果可用、写入完成和对象释放不能合并成一个“RPC 执行结束”时间点。

源码链与处理成本：

| 阶段 | 输入 I | 处理 P | 输出 O | 执行位置 / 成本与等待 |
|---|---|---|---|---|
| 接收与拼帧 | 若干网络片段 | parser 计算帧长、保留未完整数据、拆出完整帧 | `IOBuf`/帧 | I/O；分配、链遍历、可能复制；未完整时等待下一次可读 |
| 准入与元数据 | Rocket metadata、payload | 协议/方法识别、过载检查、构造请求上下文 | `SerializedCompressedRequest` | I/O；注意仍是压缩/序列化形态，不能把所有 body 反序列化默认算在 I/O |
| 选池 | 请求、方法 metadata、优先级 | 自定义选池或默认选池；interaction 另走专用流程 | `ServerRequest` + executor | I/O；[dispatchRequest](../../thrift/lib/cpp2/server/Cpp2Worker.cpp#L606) |
| 入队与许可 | `ServerRequest` | pile 入队、CAS 更新计数、投递取请求任务 | 排队请求和 executor task | 生产者线程；[acceptAsync](../../thrift/lib/cpp2/server/ResourcePool.cpp#L128) |
| 取请求与执行入口 | executor task、pile | CPU worker 执行 task，取出请求、检查队列超时、恢复上下文 | generated processor 执行 | CPU；[executeRequest](../../thrift/lib/cpp2/server/ParallelConcurrencyController.cpp#L166) |
| 方法执行 | 序列化 body、上下文 | 按方法生成代码做解压/反序列化、参数构造、handler | 值 / Future / callback / 异常 | 通常 CPU；EVB 方法则 inline。handler CPU、同步阻塞和异步挂起分开 |
| 结果形成 | 返回对象 | 生成 serializer、可选校验/压缩、构造 payload | `SerializedResponse`/payload | 完成线程或额外压缩 executor；[HandlerCallback::doResult](../../thrift/lib/cpp2/async/processor/HandlerCallback.h#L545) |
| 回复交接 | payload、请求所有权 | 跨线程通知队列，I/O 消费 | ReplyInfo 执行 | [回复分支](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp#L213)；本就在 I/O 则可直接执行 |
| 发包与释放 | framed `IOBuf` chain | batching、`writeChain`、完成回调、释放请求/缓冲 | 写入完成或错误 | I/O；[send/flushWrites](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp#L200) |

解压和 body 反序列化的生成代码证据是 [process_and_return 模板](../../thrift/compiler/generate/templates/cpp2/service_tcc/process_and_return.whisker#L146)：执行路径取得 compressed request 后调用 `uncompress()`，再调用 `deserializeRequest`。这与 I/O 入口完成 metadata/准入后将 serialized body 交给 processor 是两个阶段。

**两层队列应分别理解，而不是机械相加。** Parallel controller 投递的是 `pile.dequeue()` 任务；请求会在 executor task 真正运行时才从 pile 取出。因而对一个请求测得的 `enqueue → dequeue` 时间，已经可能包含 controller 许可等待、executor 等待和 CPU 调度等待。若再加一个总的 executor 等待值，会双重计算；而在多优先级/多 bucket 下，某个调度 task 也不能直接按投递顺序绑定某个请求。

正常路径之外：

- EVB 方法：默认选择 `defaultSync` 并 inline 执行，省掉 H1；若在相同 I/O 线程完成还可能省掉 H2。这是轻量方法的路径选择，代价是该工作占用事件循环。
- legacy：`processViaExecuteRequest` 对 `ANY` + ThreadManager 方法用 `UPSTREAM` 来源投递，否则 inline，见 [GeneratedCodeHelper](../../thrift/lib/cpp2/GeneratedCodeHelper.h#L1051)。其 continuation 可使用 `INTERNAL` 优先级来源，不应把所有任务混成同一队列。
- interaction：在 `dispatchRequest` 中直接分支到 `processInteraction`，见 [interaction 分支](../../thrift/lib/cpp2/server/Cpp2Worker.cpp#L719)。有状态/顺序要求要单独建图，不能用普通 unary 的池并行度估算。
- streaming：除了初始 RPC，还要观察逐元素生产/消费、RequestN credit、连接出站回压；普通 unary 的 QPS 不能描述 streaming 的元素吞吐与首元素延迟。

## 4. 同步、锁、原子与阻塞清单

| 位置 | 已核实机制 | 可产生的成本 | 不应得出的结论 |
|---|---|---|---|
| Parallel controller | `trySchedule`/`onExecuteFinish` 用 CAS 更新执行数/待取数；Counters 有 lock-free 静态断言 | 重试、跨核 cacheline 争用、请求完成与入队竞争 | 无 mutex ≠ 无争用；默认执行上限也不能假定等于线程数 |
| 单 bucket pile | 底层 `UMPMCQueue<MayBlock=false>`；限额非零时 `fetch_add/fetch_sub` | 队列段分配、原子计数、不同生产者共享状态 | `limit=0` 只是省掉本层限额计数，底层队列仍需同步 |
| 多 bucket pile | 优先级、bucket 选择、retrieval-index queue | 遍历、附加队列操作、公平性/局部性权衡 | bucket 越多不一定越快 |
| weighted pile 可选路径 | `tryDequeueWithCapacity` 明确有 `std::lock_guard` | 互斥等待；保持过大首元素的状态管理 | 不能把整个 ResourcePool 宣称为全无锁 |
| ThreadManager `add` | 创建 Task、并发队列入队、原子计数、必要时 `waitSem_.post()` | 对象分配、上下文保存、唤醒 | 不能宣称每次 enqueue 都获得全局 mutex |
| ThreadManager 空队列路径 | `waitOnTask` 快速 dequeue 失败后 mutex 转空闲、`waitSem_.wait()` | Folly LifoSem 的条件等待／唤醒已补充源码分析，实际命中和调度仍需追踪 | 空闲线程的 off-CPU 不等于性能故障；详见 [Folly 专题](08-folly-boundary-and-wakeup.md) |
| 回复队列 | `EventBaseAtomicNotificationQueue` | 跨核所有权传递、通知、批量消费延迟 | 一个回复不一定对应一个 syscall 或一次调度切换 |
| handler | 可以任意调用同步 I/O、锁、sleep、`future.get()` 等 | 同步等待占住 worker；若在 EVB 上则阻塞同循环其他工作 | async API 名称不能保证 handler 不阻塞 |

定位：[CAS 调度](../../thrift/lib/cpp2/server/ParallelConcurrencyController.cpp#L84)、[计数类型/默认上限](../../thrift/lib/cpp2/server/ParallelConcurrencyController.h#L93)、[单 bucket](../../thrift/lib/cpp2/server/SingleBucketRequestPileQueue.h#L27)、[weighted 锁](../../thrift/lib/cpp2/server/WeightedRequestPileQueue-inl.h#L69)、[ThreadManager 入队](../../thrift/lib/cpp/concurrency/ThreadManager.cpp#L861)、[空闲等待](../../thrift/lib/cpp/concurrency/ThreadManager.cpp#L944)。

`ParallelConcurrencyController` 的 `onRequestFinished` 才归还许可；callback 的 `maybeNotifyComplete` 会通知 pile/controller，见 [完成通知](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.h#L122)。所以“controller 执行中请求数”不能直接当作“正在 CPU 上运行的线程数”。异步 handler 等待下游时，worker 可以执行其他任务，而请求仍可能占有并发许可。

**待测假设：** 小包高 QPS 时，跨核同步和分配可能比业务计算更显著；大包时序列化、复制、压缩及网络带宽更可能主导。是否成立必须按 TID、协议与 payload 分开取证。

## 5. 内存、生命周期和复制账本

### 5.1 需要核算的对象

每连接：transport/socket、parser 未完成数据、stream 状态表、写批处理、socket 出站缓冲。

每请求：payload buffer/chain、请求包装、metadata/header/context、队列元素或 Task、handler 参数/结果、callback/Future/协程状态、序列化输出。

每线程：栈、executor/队列状态、allocator 缓存、线程局部业务数据。开启自定义缓冲池时还要单独算保留容量，而不只是当前 payload 长度。

源码可见的两种所有权移交：

- `ServerRequest` 和 payload 多次 `std::move`，移动所有权自身不复制大 payload；但包装对象、队列节点或共享引用仍有成本。
- 请求需要在 EventBase 上销毁，`releaseRequest` 对其他线程完成的请求用 `runInEventBaseThread` 送回，见 [releaseRequest](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp#L61)。内存释放可能落在 I/O TID，而分配发生在另一个线程。

### 5.2 可证明/不可证明的复制

| 环节 | 当前源码事实 | 性能解释 |
|---|---|---|
| parser 拆帧 | FrameLength strategy 用 `readBuffer_.split`；`copyFrames_` 分支显式新建缓冲并 `pull` | 能避免部分整帧复制，但不能无条件标“零复制” |
| Binary `ByteRange` 写入 | `out_.push(v.data(), size)` | 需要把字节写入序列化输出，成本随字节数增长 |
| Binary `IOBuf` 写入 | 非 managed 且不允许 share 时走 `push`；其他情况走 `insert(str, pack)` | ownership/pack 影响复制与链结构，不能只看 IDL `binary` |
| Binary `IOBuf` 读取 | `in_.clone(... cloneOwnership(sharing_))` | 可能复用底层缓冲并增加引用；代价可能转为延长大块内存生命周期 |
| Compact `IOBuf` 读取 | 同样有 `clone` 路径 | Compact 的整型编码成本与二进制大块共享是两项问题 |
| 网络发送 | `writeChain` 接收 buffer chain | 应用提交链不证明内核/NIC/加密全过程无复制 |
| 压缩 | 当前 callback 有压缩分支和可选 CPU offload | 通常增加 CPU 与输出缓冲；节省线速是否值得由压缩比和 CPU 预算决定 |

定位：[拆帧及可选复制](../../thrift/lib/cpp2/transport/rocket/framing/parser/FrameLengthParserStrategy.h#L127)、[ByteRange 写入](../../thrift/lib/cpp2/protocol/BinaryProtocol-inl.h#L171)、[IOBuf 写入](../../thrift/lib/cpp2/protocol/BinaryProtocol-inl.h#L230)、[IOBuf 读取](../../thrift/lib/cpp2/protocol/BinaryProtocol-inl.h#L640)、[Compact 读取](../../thrift/lib/cpp2/protocol/CompactProtocol-inl.h#L816)。

本地快照另提供 Rocket allocating parser 的 `std::pmr::memory_resource` 安装接口，注释明确允许将帧缓冲放进例如已注册内存，并要求进程级生命周期、线程安全、首次使用前安装，见 [Parser.h](../../thrift/lib/cpp2/transport/rocket/framing/Parser.h#L48)。**这只是缓冲分配扩展点；它本身不证明已实现 URMA transport、零复制发送、注册缓存、完成处理和端到端生命周期协议。**

可用的内存估计式：

```text
M_live ≈ Nconn × Mconn
       + Nqueued × Mserialized_request
       + Ninflight × (Margs + Mresult + Mcallback_or_coro)
       + Mread_incomplete + Mwrite_buffered
       + Nthreads × Mstack_and_thread_state

RSS ≈ M_live + allocator 保留/碎片 + 共享库及其他常驻开销
```

`Nqueued × 平均 payload 长度` 可能低估占用：共享 slice 会保留其背后的整块 buffer；又可能高估实际物理占用：多个 slice 引用同一块内存。应同时采集逻辑字节、唯一 backing allocation、分配容量和 RSS。

## 6. 准入、超时、回压与尾延迟

| 控制层 | 行为 | 测量点 / 容易误判之处 |
|---|---|---|
| 服务端准入 | `checkOverload` 在正常派发前执行 | 拒绝率、原因、完成错误；不能将快速失败计入成功吞吐改善 |
| pile 限额 | 满时返回 `ServerRequestRejection` | 分优先级/bucket 统计；限额和并发许可是不同限制 |
| controller 许可 | 有队列请求但许可不足时不向 executor 继续调度 | 队列时间增加但线程不一定忙，可能是异步在途请求占许可 |
| 队列超时 | I/O timer 可先发送错误；CPU 取出后再以 `getShouldStartProcessing` 检查并释放过期请求 | 超时不证明队列已物理移除；deadline/queue timeout/processing timeout 分开，完整竞争时序见架构章 |
| Rocket ingress | 内存额度超限停止读回调并开始 drain | 不能把所有入站压力都描述为无损延迟重试 |
| Rocket egress | 统计 socket 缓冲；超内存额度可关闭连接；超阈值 pause streams，低水位恢复 | 连接级缓存、慢接收端和 stream credit 分开统计 |
| streaming credit | 对端消费能力限制元素生产/发送 | credit 等待是协议回压；并非等待 CPU 调度或等待裸网络设备 |

定位：[准入](../../thrift/lib/cpp2/transport/rocket/server/ThriftRocketServerHandler.cpp#L818)、[pile 限额拒绝](../../thrift/lib/cpp2/server/RoundRobinRequestPile.cpp#L245)、[队列超时](../../thrift/lib/cpp2/server/ParallelConcurrencyController.cpp#L174)、[ingress 超限](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp#L999)、[egress 缓冲/回压](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp#L807)。

当前 `RoundRobinRequestPile.cpp` 276 行附近仍有“single bucket 暂不启用限额”的旧注释，但实际代码调用的 `SingleBucketRequestPileQueue` 已有非零 limit 的计数拒绝逻辑。分析应以构造配置与可执行代码为准，不能孤立引用旧注释。最终部署是否配置非零限额仍需检查运行时配置。

## 7. 可归因的成本模型与埋点

### 7.1 三种时间口径

**墙钟跨度（wall span）**：某请求从一个业务边界到另一个边界的 elapsed time。

**CPU 时间**：某 TID 真正运行的时间。应用内跨度若跨线程，只用起终点线程 CPU clock 相减无效；协程在同一线程挂起期间，线程可能运行别的请求，也不能把这段线程 CPU 全算到该协程。

**off-CPU / runqueue**：线程不可运行的阻塞时间与已经可运行但未被调度的时间。异步 RPC 等待通常没有一个专属线程一直 off-CPU；要测“逻辑请求等待”，同时以调度事件解释相关线程的行为。

单请求延迟可以拆成互不重叠的边界：

```text
T_server_observed =
  T_ingress_parse_and_admit
  + T_admit_to_handler_start
  + T_handler_start_to_response_ready
  + T_response_ready_to_write_submit
  + T_write_submit_to_local_write_complete
```

每项都是墙钟；其中可包含 CPU、排队、调度和异步等待。端到端客户端延迟还包含客户端排队/编码、网络、接收解码和回调调度。**不能把嵌套 CPU 函数的 wall span 相加，也不能把 p99 分项直接相加得到端到端 p99。**

每请求 CPU 模型可写为：

```text
C_request =
  C_read_parse + C_metadata_admission
  + C_queue_and_handoff + C_decode
  + C_handler + C_encode_compress
  + C_reply_queue + C_frame_write + C_cleanup
```

需按 I/O、CPU worker、额外压缩 executor、客户端分别汇总，保留 request/span/TID 关联。线程数 `n`、平均服务 CPU `c` 给出 `QPS ≤ n/c` 只是一个理想 CPU 上界，还会受带宽、并发许可、内存及串行部分限制。Little 定律 `L = λW` 只用于稳定区间、统一请求口径和同一观测边界。

### 7.2 建议最小埋点

| 埋点 | 位置 | 记录 | 可回答的问题 |
|---|---|---|---|
| S0 frame 完整 | parser 调用 `owner_.handleFrame` 前后 | connection、stream ID、wire bytes、时间、I/O TID | 网络片段等待与解析成本分界 |
| S1 准入/派发 | `ThriftRocketServerHandler` → `dispatchRequest` | method、protocol、拒绝原因、I/O TID | 公共入口成本和准入成功率 |
| S2 pile enqueue | `RoundRobinRequestPile::enqueue` | request ID、pool、bucket、priority、队列时间戳 | 入队速率及请求排队起点 |
| E0 executor task | `scheduleOnExecutor` 投递/执行任务 | task ID、投递 TID/时间、执行 TID/时间 | executor 队列和任务唤醒；不要强行认作同一 request |
| S3 dequeue/execute | controller `executeRequest` / `AsyncProcessorHelper` | request ID、CPU TID、队列超时、起点 | 请求从 pile 到 CPU 的实际等待 |
| S4 decode/handler | 具体生成 processor 与 handler 边界 | decode 起止、handler CPU 活跃片段、await 事件 | 序列化成本和业务成本分离 |
| S5 callback/serialize | `HandlerCallback::doResult` 等 | 完成入口、序列化起止、压缩 offload 标记 | 同步完成、异步完成及压缩成本 |
| S6 reply enqueue/consume | `putMessageInReplyQueue`、ReplyInfoConsumer | 请求/队列项 ID、两端 TID 和时间 | CPU → I/O 的等待 |
| S7 batch/write | Rocket `send`、`flushWrites`、写完成 | batch ID、请求列表、逻辑/分配字节、完成错误 | batching 的吞吐收益/延迟代价、慢对端积压 |
| S8 完成释放 | callback 完成通知、request/buffer release | 许可归还、销毁 TID、内存存活时长 | 在途计数与释放成本是否被误归因 |

已有 [ServerRequestData](../../thrift/lib/cpp2/async/ServerRequestData.cpp#L21) 提供 `queueBegin`、`requestExecutionBegin/End`。其 `queuedDuration()` 是 `executionBegin − queueBegin`，不能进一步直接解释为纯锁等待。controller 中 `requestExecutionEnd` 围绕一次 `executeRequest` 调用设置，因此对异步 handler 不能把它默认当作全 RPC 完成时间。

埋点先抽样、固定小记录、按线程缓冲，避免每请求格式化日志改变瓶颈。先做无埋点基线和有埋点基线，报告探针开销。火焰图须保留 TID；必要时分别按角色/CPU/NUMA 聚合，禁止只展示所有线程叠加后归因于某个线程。

## 8. 实测资产、环境检查和执行矩阵

### 8.1 已核验的基准资产

| 资产 | 能测什么 | 可用性/限制 |
|---|---|---|
| [thrift/perf/cpp2](../../thrift/perf/cpp2/README.md) | noop、sum、阻塞 timeout、upload/download、stream；客户端并发 | 源文件在，但该目录没有公开 CMake target；server 源码还依赖 HTTP2/proxygen。不能承诺顶层一次 CMake 就会生成这两个程序 |
| [ProtocolBench](../../thrift/lib/cpp2/test/ProtocolBench.cpp#L263) | Binary、Compact 等 read/write，多种数据结构 | [CMakeLists](../../thrift/lib/cpp2/test/CMakeLists.txt#L46) 明确创建 `ProtocolBench`；要求生成代码、Thrift/Folly/google benchmark 等依赖 |
| [RoundRobinRequestPileBenchmark](../../thrift/lib/cpp2/server/test/RoundRobinRequestPileBenchmark.cpp#L89) | single/multi bucket、有限/无限队列、拒绝、优先级 | 源码在；未发现本次公开 CMake 接入或可执行文件，不能直接给一个已存在的运行命令 |
| [PayloadSerializerBenchmark](../../thrift/lib/cpp2/transport/rocket/payload/test/PayloadSerializerBenchmark.cpp) | Rocket payload 序列化微基准 | 源码在，当前没有可运行产物；无法替代端到端 |
| `fast_thrift/bench` | 新路径自身的测试/benchmark | 与本篇经典 ThriftServer/Rocket 路径分开记录；不能混作同一实现的样本 |
| BoostKit `press_*` + `run.py` | 文档描述连接数、QD、payload、压缩及 CSV 分位数 | 指向外部 `AccLibBenchmark`；本地未检出源码/二进制/原始 CSV，本次未验证其参数实现 |

一个影响结论的基准细节：当前 [Api.thrift](../../thrift/perf/cpp2/if/Api.thrift#L22) 将 noop、onewayNoop 和 sum 标注 `ProcessInEbThreadUnsafe`，对应 handler 是 [async_eb_noop/async_eb_sum](../../thrift/perf/cpp2/server/BenchmarkHandler.h#L56)。因此这组小包 QPS 不是“普通 CPU 池路径”的代表。`timeout()` 明确 sleep 1 ms，适合观察阻塞与超时，不适合作为纯框架 CPU 成本。

客户端 README 的 `--async` 示例与当前代码不一致；当前 [Client.cpp](../../thrift/perf/cpp2/client/Client.cpp#L42) 定义的是 `--sync=false` 默认异步。README 的示例 QPS 是说明性输出，不能当作本机或当前提交的实测。现有 `QPSStats` 汇总包含错误等计数，stream／oneway 的计数单位和完成点也不同，不能直接把 TOTAL QPS 当成功 RPC/s，更不能替代 p99 延迟直方图。Folly 微基准、经典流基准、旧 loadgen 和观测接口的进一步核查见 [PROF 与 benchmark 能力](09-profiling-and-benchmark-readiness.md)。

另外，[Runner::run](../../thrift/perf/cpp2/util/Runner.h#L48) 明确保留 `TODO: Implement sync calls`，实际只调用 `ops_->async`。因此**定义了 `--sync` 不等于具备有效的同步压测实现**，本报告只提供 `--sync=false` 的模板。upload/download/stream 的执行分支受 [STREAM_PERF_TEST](../../thrift/perf/cpp2/util/Operation.h#L85) 编译宏控制，必须在实际构建里确认；仅看到 CLI 权重参数并不足以确认可用。

### 8.2 本机只读检查结果

2026-10-20 检查范围为当前 PATH、workspace、`/opt`、`/usr/local` 以及常见系统 Folly 安装路径：

- 架构为 `x86_64`。
- 找到 `cmake`、`ninja`、`g++`、`pkg-config`。
- PATH 未找到 `clang++`、`thrift1`、`perf`、`bpftrace`、`numactl`、`pidstat`。
- 常见 `/usr/include/folly`、`/usr/local/include/folly`、Folly CMake config 路径未发现安装；没有在所查目录发现 `ProtocolBench`、`press_client`、`press_server` 或 `CMakeCache.txt`。
- workspace 没有 `AccLibBenchmark`；本次未找到 fbthrift 原始性能 CSV。

这些检查支持“**本环境目前没有已确认可直接运行的 fbthrift 基准**”，不代表整台机器任何私有路径均无依赖。未执行昂贵构建、依赖安装、压测，也没有修改 fbthrift 源码。顶层 CMake 当前可在依赖缺失时 fetch，见 [依赖处理](../../CMakeLists.txt#L122)，因此本次没有用 configure 代替只读依赖检查。

### 8.3 可执行步骤与已核实参数

以下是**获得相应版本的 benchmark 二进制以后**可采用的命令模板；占位路径需指向实际构建产物。参数来自当前 C++ 定义，未把 BoostKit 参数混入本地 perf/cpp2。

```bash
# 两个独立终端；先启动服务端，再启动客户端。
FB_PERF_SERVER=/absolute/path/to/perf-cpp2-server
"$FB_PERF_SERVER" --port=7777 --io_threads=2 --cpu_threads=4 \
  --stats_interval_sec=1 --terminate_sec=120
```

```bash
FB_PERF_CLIENT=/absolute/path/to/perf-cpp2-client
"$FB_PERF_CLIENT" --host=127.0.0.1 --port=7777 --transport=rocket \
  --num_clients=2 --sync=false --max_outstanding_ops=8 \
  --noop_weight=1 --stats_interval_sec=1 --terminate_sec=30
```

这个例子是 EVB noop 功能/小包吞吐检查。分别使用 `--transport=header`、`--timeout_weight=1`、`--upload_weight=1`、`--download_weight=1` 或 `--stream_weight=1` 形成不同用例时，**应清除其他权重，而不是逐次叠加**。`--chunk_size` 在客户端和服务端都有定义，应同时设置；stream 的 `--batch_size` 控制流量批次。`num_clients` 每个会创建独立线程和 EventBase，不能把它当作只增加连接而不增加客户端 CPU。

参数证据：[客户端参数与线程创建](../../thrift/perf/cpp2/client/Client.cpp#L28)、[服务端参数](../../thrift/perf/cpp2/server/Server.cpp#L32)、[服务端 chunk_size](../../thrift/perf/cpp2/server/BenchmarkHandler.h#L22)。

ProtocolBench 的目标名已核实；在完整配置的构建树中可以构建该目标，再运行程序自带帮助，确认实际链接的 google benchmark 版本支持的输出/过滤参数：

```bash
FB_BUILD_DIR=/absolute/path/to/configured-fbthrift-build
cmake --build "$FB_BUILD_DIR" --target ProtocolBench
FB_PROTOCOL_BENCH=/absolute/path/to/ProtocolBench
"$FB_PROTOCOL_BENCH" --help
```

本机没有 `perf` 等工具，故不提供声称“本机 help 已验证”的 perf/bpftrace 命令。后续安装到测量机后先核对版本、help、内核权限和 PMU 事件；本篇定义采集内容，不虚构命令可执行性。

### 8.4 测量矩阵

先固定一个请求类型完成全量归因，再逐维扩展；避免将所有维度一次全排列。

矩阵中的 CPU noop、可控 CPU/异步等待、独立协议选择、TLS、队列算法和细粒度内存统计需要相应 harness/配置扩展；当前 perf/cpp2 的 CLI 没有完整暴露全部维度。下面是实施规格，不是宣称现有程序加几个参数就已支持整个矩阵。

| 阶段 | 自变量 | 固定条件 | 主要产出 |
|---|---|---|---|
| M0 正确性与基线 | Rocket/Header；EVB noop | 1 连接/低并发、无压缩、无业务 | 成功/错误、协议实际选择、线程角色 |
| M1 交接成本 | EVB noop vs CPU 池 noop | 同 IDL/payload/实现计算；CPU noop 需要新增明确的非 EVB 方法 | 每请求 CPU、H1/H2 频率、排队跨度；现有 noop 无法代替 CPU noop |
| M2 线程规模 | I/O 线程 1/2/4；CPU 线程 1/2/4/8 | 同负载、固定 CPU 配额与绑定 | 吞吐曲线、I/O 与 CPU TID 利用率、runqueue、迁移 |
| M3 负载与并发 | 每连接在途 1/8/64；低/中/高连接数 | 客户端能力先验证；保持方法不变 | 低负载延迟、拐点、过载尾延迟、拒绝率 |
| M4 缓冲/序列化 | 64 B/1 KiB/16 KiB/256 KiB/1 MiB；Binary/Compact；string/IOBuf | 同逻辑内容和压缩设置 | bytes/copy、alloc/request、CPU/byte、链长度、RSS |
| M5 业务执行 | 无工作；可控 CPU 工作；同步 sleep；真正异步定时等待 | 同一等待时长、同池参数 | worker 占用、挂起恢复、并发许可、队列堆积 |
| M6 队列算法 | legacy / ResourcePool；single/multi bucket；有限/无限 | 明确运行时路径；同 executor/线程数 | CAS/锁热点、分配数、队列延迟、公平性 |
| M7 回压 | 降低接收速率、限制 stream credit、队列限额 | 明确 timeout 与错误分类 | egress bytes、pause 时长、reject/drain、内存上界 |
| M8 压缩/TLS/NUMA | 单独开关压缩与 TLS；同/跨 NUMA | 同 payload 分布、固定 allocator | CPU 与带宽权衡、额外交接、内存远端访问 |
| M9 补丁消融 | 匹配的 2022 基线 vs 单项补丁 vs 组合 | 同编译器、依赖、主机和 schema | 每个优化的因果效果；不能拿 2022/2026 两版本总差异归因某补丁 |

每个样本至少保存：全部 Git SHA、编译器/优化/LTO/符号、Folly/Fizz/Wangle 版本、allocator、CPU/NUMA/频率/配额、内核与 NIC、CPU 绑定、I/O/CPU/压缩线程配置、ResourcePool/controller/限额、协议/transport/TLS/压缩、payload 分布、连接/在途模型、预热与采样区间、成功/失败/超时/取消计数、各延迟分位数、server/client CPU、RSS/分配、原始日志。

闭环压测用于吞吐和服务能力拐点，但客户端完成越慢就越少发请求，可能掩盖过载时的延迟。需要补充固定到达率或生产流量回放时，要另写/引入负载驱动，当前 `max_outstanding_ops` 闭环客户端不能冒充开环测试。至少多次重复，展示离散程度；不要只挑最高 QPS 样本。

## 9. BoostKit 补丁：可复用的线索与证据边界

本地目录拼写为 `BoostKik_fbthrift`，其内容描述 Kunpeng BoostKit 优化。它是独立补丁交付，不能并入当前快照能力描述。

### 9.1 本次实际校验

- [quick_start](/root/redis_dev/BoostKik_fbthrift/docs/zh/quick_start.md:34) 指定 fbthrift 基线 `v2022.11.14.00`；依赖部分指定 BoostKit Folly `dev_iouring`、2022 同期 Fizz/Wangle。当前 2026 快照不同。
- `fbthrift_folly.patch` 的 SHA-256 为 `d797722a101bf67f9769b42ae76154d6a8c56c3c7639735358beee5842842980`，与本地 `.sha256` 文件一致。只证明这两个本地文件一致，不证明发布者身份或性能效果。
- 对当前 fbthrift 执行只读 `git apply --check` 返回 **1**，出现 `CMakeLists.txt`、构建清单等不匹配和文件已存在错误。没有应用补丁、没有修改源码。
- 补丁包含 62 个 `diff --git` 条目；没有 Folly 源码路径，没有 `thread_local`、`TLS`、`MemoryPool` 或 `IOBuf.cpp` 内容。该单独补丁不能验证 IOBuf TLS 池；后续已取得并固定文档指定的外部 Folly 分支，源码审计见[鲲鹏优化章](05-kunpeng-optimizations.md)。默认开关、管理对象分配、回收与大块滞留需要分别评估。
- 未发现文档所指 `AccLibBenchmark` 的完整压测制品、可执行程序、原始数据或可复算 CSV；另在 git 历史中发现独立 benchmark 插桩分支，已审计其统计边界和限制，见[历史证据](05-kunpeng-optimizations.md)。存在埋点不等于已有可复现实测成绩。

### 9.2 逐项适用性

| 优化 | 源码/文档可核实的内容 | 对当前分析的意义 | 需要补齐的验证 |
|---|---|---|---|
| ThreadManager direct-func | patch 增加 Task 的 `variant<Runnable, folly::Func>`、`addFunc`、运行时回退 | 对 legacy 或使用 ThreadManager 的实际路径有价值；若实际是 CPUThreadPoolExecutor 则不能假定收益相同 | 分配计数、Runnable/FunctionRunner 热点、回退 A/B、旧接口/过期路径 |
| Header 动态读缓冲 | 帧长 EWMA 决定目标 readSize，范围 2 KiB～512 KiB；不代表所有缓冲参数和连接内存都被此上限限制 | 属于 Header/FramingHandler 路径；不是 Rocket 通用优化 | recv/read 次数、大小分布、尾延迟、保留内存；固定缓冲依赖方回归 |
| 热路径去锁 | patch 修改 ThreadManager 等处锁路径 | 需要明确锁保护对象及启动/停止/并发修改关系 | 不能只用吞吐提升证明正确；需要并发生命周期回归与压力验证 |
| Binary 批量整数读／写 | 连续整数容器批量处理，向量化效果依赖编译器和布局 | 对特定 schema/容器/协议有意义 | 反汇编、不同元素数量、截断／溢出与端到端占比 |
| Compact SVE2 | ARM SVE2 特定编码路径及 scalar 回退 | 本机 x86_64 不能测 ARM SVE2 路径 | 在支持 SVE2 的目标 CPU 做独立测量 |
| Folly TLS 池 | 发布补丁无实现；配套外部分支现已固定并审计 | 默认关闭，数据块复用不等于每请求总 malloc 次数减少 | 目标依赖匹配、跨线程释放、切片钉住整块、池容量／碎片、NUMA、关闭与回退 |

定位：[direct-func diff](/root/redis_dev/BoostKik_fbthrift/fbthrift_folly.patch:1609)、[FramingHandler diff](/root/redis_dev/BoostKik_fbthrift/fbthrift_folly.patch:3912)、[Binary diff](/root/redis_dev/BoostKik_fbthrift/fbthrift_folly.patch:4742)、[SVE2 diff](/root/redis_dev/BoostKik_fbthrift/fbthrift_folly.patch:5002)、[兼容性说明](/root/redis_dev/BoostKik_fbthrift/docs/zh/release_notes.md:49)。

## 10. 需要实测才能回答的问题

| 问题 | 目前判断 | 最短闭环 |
|---|---|---|
| 主要瓶颈在 I/O 还是 CPU worker？ | 未知，随 EVB/CPU handler、payload 和压缩变化 | 各角色 TID CPU + S0/S3/S6 延迟 |
| 排队时间是不是锁等待？ | 不能等同；可能是许可、executor、OS 调度或长 handler | 请求 span + executor task span +调度事件关联 |
| `IOBuf` 省了多少复制？ | 有避免复制的路径，具体字节数未知 | 字段类型/ownership/pack 固定，采集复制字节与 allocation |
| direct-func 能否改善当前系统？ | 只有实际经过相应 ThreadManager 路径才成立 | 运行时配置确认 + 栈采样 + 对应版本 A/B |
| 异步是否提高吞吐？ | 可减少同步等待占线程，但会增加 continuation/状态开销 | 同步 sleep vs 等时异步等待，控制并发与线程数 |
| 能否直接接 URMA 获得提升？ | 分配扩展点不等于 transport 完成；当前未测 | 完整适配边界与完成语义审查后，分别测 CPU、复制、网络与完成观察 |

优先顺序是：确认实际运行路径 → 获取可复现构建与基准 → 区分 EVB/CPU noop → 按 TID 和请求边界归因 → 仅对命中热点的优化做消融。现在已有足够源码证据避免把队列墙钟当 CPU、把异步当无等待、把 `IOBuf` 当全链路零复制、把补丁宣传当上游现状；性能数值仍需目标环境实测。
