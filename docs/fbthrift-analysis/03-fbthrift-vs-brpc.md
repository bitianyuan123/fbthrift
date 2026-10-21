# fbthrift 与 brpc：生态、执行模型、性能机制和 URMA 扩展对比

分析日期：2026-10-20（Asia/Shanghai）。本文是源码与官方资料分析，未执行编译、压测或生产验证；性能结论均为机制分析或待验证假设，不是实测排名。

## 1. 比较边界与版本

| 对象 | 本次核实的版本/来源 | 使用边界 |
|---|---|---|
| fbthrift | `/root/redis_dev/fbthrift`，HEAD `ed498f3ec3500706322fe761a69513d72a8e9a70`；origin 为 `https://github.com/facebook/fbthrift.git`，另有 GitCode remote `bty`；HEAD 位于本地 `origin/main` 祖先链 | 官方源码的固定快照，并非声称最新版本；主要分析 C++ cpp2 的 `ThriftServer + Rocket` 路径，不能把所有结论推广到 Java、Python、旧 cpp 或其他传输 |
| 本地 brpc | `/root/redis_dev/brpc`，分支 `my_dev`，HEAD `a7b1631662c941ee1eb41152cabf1ad395fa4ffc`；origin 为 `https://gitcode.com/fanzhaonan/brpc.git` | 已含 UBSocket、UBIOBuf、URMA 构建和性能打点改造，是 fork，不代表 Apache 上游原样实现 |
| Apache brpc | 官方 [仓库](https://github.com/apache/brpc/) 与 [文档](https://brpc.apache.org/docs/) | 用于确认框架定位、标准编程模型和协议能力。本次没有另外 checkout 官方固定 SHA，因此不能声称已完成 fork 对官方上游的完整差异审计 |

两个工作树在检查时没有未提交变更。brpc 的本地历史可见 `5631bca6 Wrap ubsocket APIs`、`197db8de support UBIOBuf`、`68dbac8b 使用本地urma编译brpc`、`416f2660 新增Jetty连接复用方式相关参数`，HEAD 添加了 `ubs_minimal_echo`。这些历史和实际源码共同支持“本地 fork 含 URMA/UB 改造”的结论。

**命名陷阱：** brpc 老文档中的 `ubrpc`、`ub_client.md`、`case_ubrpc.md` 指百度旧 RPC/compack/mcpack 体系，并不指 Unified Bus/URMA。因此这些文档中的历史性能数字不能用来证明 UB 网络加速收益，也不能用来比较 fbthrift。[旧 UB 协议文档](/root/redis_dev/brpc/docs/cn/ub_client.md:3)、[本地 UBSocket 包装](/root/redis_dev/brpc/src/butil/ubsocket_wrapper.cpp:23)

## 2. 结论先行

fbthrift 更适合作为“统一 IDL、跨语言类型系统和异步 RPC”的基础：编译器、序列化和 RPC 是一体设计；C++ cpp2 通过 Folly EventBase、Executor、Future/协程和 ResourcePool 组合执行。[fbthrift 定位](../../README.md#L43)、[官方说明](https://github.com/facebook/fbthrift)

brpc 更适合作为“C++ 服务运行与接入框架”：同一套 Channel、Controller、bthread、服务发现、负载均衡和观测设施服务于多种协议。跨语言主要依靠可互通的协议及外部客户端，而不是 brpc 自己为全部语言生成同等能力的运行时。[brpc 能力入口](/root/redis_dev/brpc/README.md:13)

没有证据支持“fbthrift 一定更快”或“brpc 一定更快”。微小请求受调度、序列化和包处理影响，大消息受复制、注册内存及带宽影响，下游长等待受异步挂起、并发上限和背压影响。两者都可以写同步接口或异步接口，但“同步 API”不直接决定“是否阻塞操作系统线程”。

## 3. 北向生态与服务能力

| 维度 | fbthrift C++/跨语言体系 | brpc 标准能力及本地核实 | 对应用的影响 |
|---|---|---|---|
| IDL 与类型 | Thrift IDL、生成类型、客户端与服务端桩；序列化可脱离 RPC 使用 | 常见入口为 Protobuf service/message；也有 Thrift、HTTP、Redis 等专用入口 | fbthrift 更强调统一类型体系；brpc 更强调异构服务接入 |
| 语言 | README 明确重点支持 C++、Python、Hack、Java；不能据此断言各语言拥有完全相同的 stream/sink、拦截器或协程能力 | 核心框架是 C++；使用 HTTP/JSON、gRPC 或 Thrift 的其他语言客户端可以互通，具体特性逐项验证 | 选择前制作“语言 × RPC 类型 × 协议 × 版本”的兼容表 |
| C++ 调用 API | 生成 `sync_`、`future_`、`semifuture_`、`co_` 等接口；受生成选项与 channel 配置约束 | Protobuf stub + Channel/Controller；`done == nullptr` 为同步等待，传 Closure 为异步；有组合 Channel | API 风格不是执行线程或无阻塞性的保证 |
| 通信协议 | Thrift 编码协议与消息传输分层；本报告主线是 Rocket；仓库也有 Header/HTTP channel | 同端口多协议；HTTP/h2、若干 Protobuf RPC 协议、Thrift framed 等；Redis/Memcached 主要作为客户端接入能力 | “支持某协议”不等于任意双向角色及完整高级特性都支持 |
| 流式与状态 | Rocket channel 明确有 stream、sink、BiDi、interaction 相关入口 | 有自己的 Streaming RPC；gRPC 兼容需按具体调用模式、metadata、取消和 flow control 验证 | brpc Streaming RPC、gRPC streaming 和 Rocket stream 不是同一种线协议 |
| 服务发现/负载均衡 | RequestChannel 可组合；存在重连、重试和池化 channel。本次检查没有发现与 brpc 命名服务同等的一站式配置入口 | NamingService/LoadBalancer 是显式扩展点，集成健康检查；Channel 有连接组、备份请求、重试和熔断配置 | fbthrift 选型需核实组织已有路由/发现设施，不能把 Meta 内部平台视作开源包自带 |
| 服务端保护 | RequestPile、ConcurrencyController、ResourcePool；队列拒绝/超时、并发限制、内存跟踪等 | 最大并发、ConcurrencyLimiter、过载错误；客户端健康检查与备份请求等 | 应按故障和过载场景比较实际行为，而非只比正常 QPS |
| 观测 | TServerObserver、ServiceInterceptor、请求时间信息；指标导出可以接 fb303 | 内置 HTTP `/status`、`/vars`、`/connections`、`/rpcz`；CPU/heap/contention profiler | brpc 运维入口更集中；fbthrift 提供可接入平台的 hook，实际可视性取决于导出与采样实现 |
| 依赖与工程 | 当前 README 要求 C++20，主要依赖 Folly/Fizz/Wangle 等；编译器与运行库版本配套管理重要 | Protobuf/bthread/butil/bvar 等；本地 fork 还需 UBSocket/URMA 及对应构建配置 | 本地可编译、发布、回滚和升级成本，应与协议功能同权评估 |

能力证据：

- fbthrift 语言边界：[README](../../README.md#L22)；生成 API：[async_client_functions.whisker](../../thrift/compiler/generate/templates/cpp2/service_h/async_client_functions.whisker#L37)。
- `PooledRequestChannel` 不带 callback executor 的推荐重载不支持 `future_`/普通 callback；支持这些 API 需要相应重载，不能只看生成的桩方法存在就假定都可调用。[PooledRequestChannel.h](../../thrift/lib/cpp2/async/PooledRequestChannel.h#L38)
- Rocket RPC 类型：[RocketClientChannel.h](../../thrift/lib/cpp2/async/RocketClientChannel.h#L36)；重试包装：[RetryingRequestChannel.h](../../thrift/lib/cpp2/async/RetryingRequestChannel.h#L25)。
- brpc 协议与 Thrift 接口：[README](/root/redis_dev/brpc/README.md:13)、[thrift.md](/root/redis_dev/brpc/docs/en/thrift.md:3)；h2/gRPC 的明确文档范围：[http_derivatives.md](/root/redis_dev/brpc/docs/en/http_derivatives.md:23)。
- brpc 治理配置：[ChannelOptions](/root/redis_dev/brpc/src/brpc/channel.h:59)、[命名与健康检查](/root/redis_dev/brpc/docs/cn/load_balancing.md:1)。
- 观测：[TServerObserver.h](../../thrift/lib/cpp/server/TServerObserver.h#L160)、[ServiceInterceptorBase.h](../../thrift/lib/cpp2/server/ServiceInterceptorBase.h#L150)、[fb303 导出说明](../../README.md#L234)、[brpc 内置服务](/root/redis_dev/brpc/docs/en/builtin_service.md:21)。

### Thrift 互通的明确限制

brpc 官方 Thrift 接入文档描述的是 Apache Thrift nonblocking/framed 路径，需要显式启用 Thrift 支持；它不能直接证明 brpc 能原生接入 fbthrift Rocket、interaction、sink 或 BiDi。即使双方类型定义相似，也必须同时匹配**消息 framing、序列化协议、metadata、RPC 类型与错误语义**。默认 Rocket 服务不能因为名字都带 Thrift 就认为可被 `brpc::PROTOCOL_THRIFT` 调用。[官方 Thrift 接入](https://brpc.apache.org/docs/client/access-thrift/)、[本地接口](/root/redis_dev/brpc/docs/en/thrift.md:41)

## 4. 线程、同步和阻塞模型

| 问题 | fbthrift cpp2 / Rocket | brpc 常规 bthread 模式 |
|---|---|---|
| 网络事件归谁 | 连接通常绑定 EventBase；accept 与 IO pool 明确配置 | 有事件分发器，IO/请求处理可进入共享 bthread 执行体系；并非“完全没有专门线程” |
| 业务归谁 | 常规异步 ResourcePool 经 RequestPile/并发控制交给 Executor；旧 ThreadManager 路径仍存在 | 请求处理通常为 bthread，M 个逻辑执行单元映射到 N 个 pthread worker |
| 工作交接 | IO → RequestPile/Executor → handler/continuation → IO 回复；有实际排队和跨核可能 | 事件分发 → 消息处理 bthread；同步下游 RPC 挂起后由可用 worker 恢复，可能发生线程迁移 |
| 下游异步等待 | callback 返回或协程挂起后，可释放当前 Executor worker；恢复线程由执行器/接口约定决定 | 使用 brpc/bthread 感知的等待可挂起 bthread，释放 worker 去执行其他任务 |
| 普通阻塞函数 | handler 中 `sleep`、阻塞第三方库或 contended pthread mutex 会占住其 pthread；在 EventBase 上尤其影响同 loop 连接 | 不会自动把全部 libc/系统调用变成 fiber 等待；阻塞函数仍阻塞当前 pthread worker |
| 线程安全 | 返回非空 EventBase 的 RequestChannel 必须在该线程使用；池化包装可提供跨线程入口 | Channel 用于并发访问；Controller/请求响应对象的调用生命周期仍需单独管理 |
| 同步 API | 需核实具体同步等待实现及调用线程，不可在 IO 回调随意等待 | `done == nullptr` 后 `Join(correlation_id)`；在 bthread、普通 pthread、pthread mode 下等待代价不同 |
| 隔离取舍 | IO 与 CPU 池分离便于观察/隔离，代价是排队和 handoff | IO 与业务共享执行资源减少固定交接，但大量阻塞用户代码可能侵占网络处理能力 |

fbthrift 证据：[accept/IO pool 设置](../../thrift/lib/cpp2/server/ThriftServer.cpp#L707)、[ResourcePool 三种接收路径](../../thrift/lib/cpp2/server/ResourcePool.cpp#L128)、[channel 线程约束](../../thrift/doc/languages/cpp/channel.md#L86)。**ResourcePool 的 `Sync` 名称表示 inline 执行，不表示“业务同步 RPC”，也不保证 handler 不阻塞**；`acceptSync()` 直接执行请求，分析时必须确认调用线程。

brpc 证据：[bthread M:N、非全量 syscall hook](/root/redis_dev/brpc/docs/cn/bthread.md:1)、[等待与 worker 饥饿](/root/redis_dev/brpc/docs/cn/bthread.md:31)、[实际同步 RPC 等待点](/root/redis_dev/brpc/src/brpc/channel.cpp:659)、[请求派发](/root/redis_dev/brpc/src/brpc/input_messenger.cpp:194)、[官方 bthread 说明](https://brpc.apache.org/docs/bthread/bthread/)。

brpc 文档对“协程”的称呼使用其历史上的 N:1 定义。本文用“可挂起的有栈逻辑执行单元”描述 bthread，不沿用“协程必然不能跨线程”这种过宽推论。现代 C++ coroutine 是否跨线程恢复取决于调度器。

### 同一业务“调用下游并等待”的差别

```mermaid
sequenceDiagram
    participant FIO as fbthrift IO EventBase
    participant FEX as fbthrift Executor
    participant BW as brpc pthread worker
    participant BT as 请求 bthread
    participant DS as 下游
    FIO->>FEX: 异步提交请求，可能排队
    FEX->>DS: 发起异步下游 RPC
    Note over FEX: co_await / callback 返回；worker 可执行其他任务
    DS-->>FEX: 完成事件，经约定执行器恢复
    FEX->>FIO: 交回连接所属线程发送响应
    BW->>BT: 调度请求逻辑
    BT->>DS: 同步风格调用 brpc 下游 RPC
    Note over BT,BW: Join 挂起 bthread；worker 可调度其他 bthread
    DS-->>BW: 下游完成，唤醒等待者
    BW->>BT: 恢复逻辑，worker 可与之前不同
    Note over FEX,BT: 若改成普通阻塞 syscall，两侧都会占住当前 pthread
```

图中 fbthrift 采用 IO 与业务分离配置；brpc 采用常规 bthread 模式，不覆盖 inline/特殊执行模式。不要用这张逻辑图断言每个请求固定发生几次线程切换。

本地 brpc 还有 `usercode_in_coroutine` 开关，开启后 `QueueMessage()` 可不再创建新的处理 bthread；`usercode_in_pthread` 又会改变栈及等待行为。因此性能报告必须记录两个开关，不能仅填“brpc 默认线程模型”。[开关定义](/root/redis_dev/brpc/src/brpc/event_dispatcher.cpp:35)、[模式分支](/root/redis_dev/brpc/src/brpc/input_messenger.cpp:205)

## 5. 性能机制：能推断什么，不能推断什么

| 负载 | 可形成的假设 | 必须实测的因果指标 |
|---|---|---|
| 极短 unary / 小消息 | 序列化、队列、调度、原子操作及 syscall 固定成本占比高。fbthrift 多一次 handoff 可能付出成本；brpc bthread 调度和栈管理也不是免费 | CPU cycles/RPC、instructions/RPC、排队时间、上下文切换、EventBase loop 延迟、p99 |
| CPU 密集 handler | 两者最终受可用 CPU 限制。ResourcePool 可提供显式隔离；bthread work stealing 有助于平衡可运行任务，但不创造额外算力 | handler CPU 时间、run queue、核利用率、抢占、LLC miss、混合业务尾延迟 |
| 大量下游等待 | 正确使用异步挂起或 bthread 等待时，并发无需与 pthread 数等量增长；普通阻塞依赖会破坏这个优势 | 在途数、等待分布、worker 可运行比例、每请求常驻内存、下游故障时 p99/超时率 |
| 大 payload | IOBuf 链和 scatter/gather 能减少某些用户态复制；编码、压缩、TLS、普通 string 字段、UB pool 转换仍可能复制 | 字节/RPC、memcpy 热点、链段数、带宽、内存注册命中率、RSS/在途字节 |
| 流式/慢消费者 | Rocket 的 per-stream credit 与出站背压决定生产端如何暂停；brpc streaming 需按其自身流控语义设置等价实验 | 待发送字节、credit 等待、流间公平性、慢流对 unary 的影响、取消后的内存释放 |
| 高并发突发 | 队列上限、并发限制、超时和拒绝策略可能比单次执行效率更重要 | admitted/rejected/timeout 分别计数，排队分位、队列积压、故障恢复耗时 |
| 多核/NUMA | 线程迁移、共享连接状态、原子引用计数及缓冲池位置可能主导扩展曲线 | 核数扫描、远端 NUMA 内存、cache miss、迁移次数、CPU pinning 的增益与代价 |

具体机制：

1. Rocket 客户端将多个请求的 IOBuf chain 拼接成写批次，再交 `AsyncTransport::writeChain()`；这能摊薄写入成本，也使 flush 时机成为延迟变量。源码也说明写完成回调可能同步触发，不能将所有 callback 都理解为“稍后另一个线程执行”。[RocketClient.cpp](../../thrift/lib/cpp2/transport/rocket/client/RocketClient.cpp#L1523)
2. brpc IOBuf 的“复制 IOBuf 不复制 payload”只适用于共享块操作；`append(string)` 会复制，长生命周期引用还可能滞留整个块。[IOBuf 说明](/root/redis_dev/brpc/docs/en/iobuf.md:7)
3. bthread 有栈，栈配置、栈缓存和深调用链影响内存；协程也有 frame、捕获对象、请求上下文和 buffer。不能用“线程数少”直接推导“RSS 小”，也不能把每个 bthread 的栈地址空间大小当成全部实际驻留 RSS。[brpc 栈说明](/root/redis_dev/brpc/docs/en/server.md:426)
4. Rocket server 配置包含 write batching、egress buffer threshold、stream starvation timeout 和 ingress/egress MemoryTracker。比较内存时必须把这些限制与 brpc 的在途及写队列限制一起记录。[RocketServerConnection.h](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.h#L73)

延迟可按单次尝试分解为：

`客户端编码/排队 + 网络发送 + 服务端 IO/解析 + 排队/调度 + handler CPU + handler 外部等待 + 回复编码/排队 + 网络返回 + 客户端完成通知`

重试/备份请求会使一次逻辑 RPC 对应多个尝试；重叠阶段不能简单求和。吞吐必须同时报告逻辑成功 RPC/s、实际尝试/s、线速字节/s 和 CPU 成本，避免把重试流量当作有效工作。

## 6. 扩展点与 URMA 可能性

fbthrift 可以在不同职责边界扩展：RequestChannel 包装调用策略，ServiceInterceptor 处理请求生命周期逻辑，Observer 导出指标，ResourcePool 组合队列/Executor/并发控制。改变业务策略与替换网络传输属于不同层次，不必都改协议。

brpc 的新协议接入是明确的 Parse、SerializeRequest、PackRequest、ProcessRequest/Response 回调与注册流程；NamingService、LoadBalancer 又是独立扩展点。这个结构利于增加企业现有协议，但协议扩展本身不负责把 socket 改成 URMA transport。代码中的协议 ID、注册和对象生命周期仍需整体维护，不应理解为任意动态插件都可无侵入加载。[Protocol 接口](/root/redis_dev/brpc/src/brpc/protocol.h:71)、[新协议说明](/root/redis_dev/brpc/docs/en/new_protocol.md:57)

### fbthrift 的接入层次

| 接入层 | 可复用什么 | 工程代价/不确定性 |
|---|---|---|
| POSIX socket 兼容层/预加载 | 尽量复用 AsyncSocket 和既有 Rocket 逻辑 | 必须覆盖实际使用的 syscall、非阻塞连接、epoll 可读写语义、TLS、关闭/错误；不能凭已有 brpc 包装断言 Folly 透明兼容 |
| 自定义 `folly::AsyncTransport`，以 URMA/UB 完成队列驱动 | 复用 Rocket framing、请求匹配、stream/credit、Thrift 编解码；接口边界相对清楚 | 需实现 EventBase 绑定、读写回调、buffer ownership、完成/错误、backpressure、关闭等契约；服务端 accept/路由也需接入 |
| 自定义 RequestChannel/服务端通道或新协议 | 可保留上层 IDL 与生成类型，按目标网络重设计 framing/批处理 | 需要重新承担对端兼容、请求匹配、错误/取消、stream 语义、治理与观测；不是一个小型传输补丁 |

“AsyncTransport 可作为研究切入点”有直接证据：Rocket 客户端 `newChannel()` 接受 `AsyncTransport::UniquePtr`，RocketServerConnection 构造也接受它。[客户端](../../thrift/lib/cpp2/async/RocketClientChannel.h#L53)、[服务端](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.h#L91)

但服务端现有路径还包括 acceptor、协议探测与 SETUP 处理，换客户端 transport 不等于完成双端接入。[server bootstrap](../../thrift/lib/cpp2/server/ThriftServer.cpp#L715)、[Rocket 协议探测](../../thrift/lib/cpp2/transport/rocket/server/RocketRoutingHandler.cpp#L115)

URMA 完成事件应映射为异步状态推进，而不是在 EventBase 上等待 completion/credit。注册内存的释放时机必须覆盖 transport write completion，不能在“请求提交成功”或业务超时即释放仍被设备使用的内存。此处是对适配器的设计要求，不是已实现能力。

### 本地 brpc fork 已实现的额外接入

| 源码观察 | 含义 |
|---|---|
| `BRPC_WITH_URMA` + `ubsocket_enable` 包装 socket/connect/listen/accept/epoll/readv/writev | 存在显式兼容层，构建开关和运行开关需要同时核实 |
| Channel 的 `use_ub`；连接创建中对应选择 `AF_SMC` | 不是“编译有 URMA 就所有 Channel 自动走 UB” |
| UBSocket 初始化注入 bthread Mutex/RWLock/semaphore 操作 | 等待机制也做了适配，移植到 Folly 时需要重新设计；不能直接把 bthread 等待嵌入 EventBase 回调 |
| UBIOBuf 通过 `ubsocket_iobuf_allocate/deallocate` 分配块 | UB 内存池已进入 buffer 层，影响分配、RSS、缓存与生命周期 |
| 普通 IOBuf 在 UB 发送路径可能 `normalize()` | 对已有 UB block 共享引用；对普通 block 复制到 UB block，因此“UB 路径”不等于“全程零拷贝” |
| 配置包含 pooling、polling、credit、共享接收队列、TCP fallback、统计开关 | 性能结果必须记录有效配置和实际传输类型；回落 TCP 后仍成功不能证明 URMA 成功 |

对应证据：[wrapper 开关](/root/redis_dev/brpc/src/butil/ubsocket_wrapper.cpp:23)、[Channel use_ub](/root/redis_dev/brpc/src/brpc/channel.h:152)、[连接创建](/root/redis_dev/brpc/src/brpc/socket.cpp:1314)、[bthread 同步原语注入](/root/redis_dev/brpc/src/brpc/ubsocket_initializer.cpp:568)、[UB buffer 分配](/root/redis_dev/brpc/src/butil/ubiobuf.cpp:59)、[发送 normalize](/root/redis_dev/brpc/src/brpc/socket.cpp:412)、[normalize 内部](/root/redis_dev/brpc/src/butil/ubiobuf.cpp:499)、[UB 配置](/root/redis_dev/brpc/src/brpc/ubsocket_initializer.cpp:33)、[Bazel 链接 UBSocket](/root/redis_dev/brpc/BUILD.bazel:364)。

本地 fork 的 `InitializeUBSocket()` 还明确拒绝存在 `LD_PRELOAD` 的环境。不能同时开启该原生接入与预加载路径，再将结果归因于一个清楚的传输实现。[初始化检查](/root/redis_dev/brpc/src/brpc/ubsocket_initializer.cpp:521)

因此目前可以说：**本地 brpc 提供现成的 UB 集成研究样本，fbthrift 有可研究的传输抽象；不能说两者已有对等 URMA 支持，更不能按此直接比较 RPC 框架性能。**

## 7. 可复现且公平的 benchmark 矩阵

先将“比较产品组合”和“定位单一机制”分成两类实验。前者允许各自惯用协议，回答业务选型；后者尽量固定 wire schema、连接/传输、批次、并发和负载，回答性能来源。Thrift Compact 与 Protobuf 的编码成本不同，必须报告，不能把全部差异归因于线程模型。

### 7.1 最小版本与传输分组

| 组 | 被测系统 | 目的 |
|---|---|---|
| A | fbthrift 固定 SHA，Rocket/TCP | cpp2 主线基线 |
| B | Apache brpc 固定 SHA，选定协议/TCP | 官方框架对照；本次尚未建立该 checkout |
| C | 本地 brpc `a7b163...`，UB 关闭/TCP | 量化 fork 本身及额外打点的影响 |
| D | 同一 brpc fork，UB 开启、实际 UB 链路 | C→D 才较接近本地传输替换收益 |
| E | 后续完成的 fbthrift URMA 适配，固定 SHA | A→E 比较 fbthrift 传输替换收益；当前不能填结果 |

B 与 C 还需记录上游基准关系；只做 C/D 无法证明“官方 brpc 的 UB 收益”。若存在 preloading、polling、内存池/zero-copy 等多种实现，继续细分，不混为一组。

### 7.2 场景与控制变量

| 维度 | 最低覆盖要求 |
|---|---|
| Schema | 空/极小 echo、固定字段结构、复杂嵌套、bytes 大对象；分别计请求与响应字节 |
| Payload | 按实际业务分位选择小、中、大请求，再做大小扫描；不要只测一个 hello 字符串 |
| 业务处理 | 无业务、固定 CPU 工作、异步下游等待、普通阻塞依赖、fan-out、慢消费者 stream |
| 并发与到达率 | 扫描到饱和及过载；open-loop 到达率用于观测排队与 coordinated omission，closed-loop 用于容量探索 |
| 连接 | 固定连接数并扫描，记录每连接并发、连接复用、短连接/握手；长连接预热与冷连接分别测试 |
| 资源 | 固定总 CPU 配额、NUMA、频率、网卡/UB 设备；同时记各框架实际 IO/worker/额外线程数 |
| 功能 | TLS、压缩、校验、重试、备份请求、timeout、采样、日志、统计与批处理逐项对齐 |
| 故障 | 下游超时、单连接断开、服务端过载、credit 耗尽、UB→TCP fallback、取消与停服 |
| 内存 | 峰值/稳态 RSS、allocator 统计、在途字节、队列占用、注册内存与池缓存；故障后是否回落 |
| 输出 | 成功率、逻辑 QPS、尝试数、p50/p90/p99/p99.9、CPU/成功 RPC、吞吐、超时/拒绝率和恢复时间 |

运行前校准压测端余量，避免客户端饱和；client/server 分离部署，固定构建优化和 allocator；记录原始配置及硬件/软件版本。每组重复运行并保留时间序列、分位直方图和统计区间。对开启额外 profiling 的运行另作标记，避免把观测开销混入主结果。

验收条件应来自业务 SLA，例如“在指定 p99 与错误率以内的最大成功吞吐/单位 CPU 成本”，而不是只比较峰值 QPS。过载时快速拒绝与接收后超时的成功吞吐可能相近，业务影响却很不同。

## 8. 选型建议及待解问题

| 优先需求 | 倾向 | 必须补证据 |
|---|---|---|
| 已有 Thrift schema、多语言服务、希望统一类型与 Rocket stream/sink | fbthrift | 目标语言对目标特性和协议的实测兼容；发现、治理和观测平台接入成本 |
| 主要是 C++，已有 Protobuf/HTTP/Redis 等接入，重视运维入口与同步写法 | brpc | 业务依赖是否使用 bthread 感知等待；共享 worker 被阻塞的风险与并发限额 |
| 在当前工作区快速研究 UB 网络与 RPC 的耦合 | 本地 brpc fork 可先作为实验参考 | 严格分离官方/本地 TCP/本地 UB；确认 fallback、normalization 复制和实际设备路径 |
| 保留 fbthrift 生态并探索 URMA | 先验证 AsyncTransport 适配可行性 | 双端连接生命周期、EventBase 集成、buffer 完成语义、取消/异常、背压与 TLS 路径 |
| 以最低延迟或最高吞吐作为唯一选型条件 | 暂不排名 | 完成上述公平实验，至少覆盖正常、饱和和故障三个工作区间 |

尚未解决的事实边界：

1. 没有与本地 fork 对应的 Apache brpc 固定基线差异审计，不能将全部本地行为归为官方功能。
2. 没有两框架在同硬件、同负载、同功能配置上的性能数据，因此本文不提供速度倍数或最终排名。
3. 没有验证 fbthrift 的 URMA transport；接口存在只能说明插入点，不能证明兼容性、零拷贝或性能收益。
4. 多语言高级特性、brpc 对特定 gRPC streaming 组合、跨协议错误/取消语义，需要专门互通用例。
5. fbthrift README 中指向 `thrift/doc/languages/cpp/cpp2.md` 的旧链接在当前工作树不存在；本报告优先使用实际源码与现存 channel 文档。文档中的旧线程/性能描述不应覆盖当前 ResourcePool 实现。

建议后续按“确定业务 API/语言与传输边界 → 建立 A/B/C 的 TCP 基线 → 分析组件成本 → 进行 C/D 或 A/E 的 URMA A/B 实验”推进。这样可以把生态选型、RPC 内部机制和网络加速贡献分别解释清楚。
