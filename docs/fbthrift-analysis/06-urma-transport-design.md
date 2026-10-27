# fbthrift 的 URMA 适用性与少侵入传输设计

2026-10-27基线文档校验：本章保留初期可行性与接口设计。当前已实现传输/资源合同见[14章](14-v2-transport-and-validation.md)，已交付SDK及新应用接入见[64章](64-urma-sdk-application-integration.md)；初期未实现项不代表当前状态。

本章保留早期设计审计。当前实现以[第 12 章](12-v2-performance-design.md)、[第 13 章](13-serialization-and-registered-memory.md)、[第 14 章](14-v2-transport-and-validation.md)为准：直接注册输出、大块 WRITE/READ、批量/选择性 CQE 和忙轮询均已纳入本轮开发；CQ 由 owner EventBase 推进。下文“首版 staging”“大对象以后推进”“CQ worker 交接”不再是当前实施要求。

分析日期：2026-10-20。本文以本地 fbthrift `ed498f3ec3500706322fe761a69513d72a8e9a70` 的 C++2、Rocket 和原有 `ThriftRocketServerHandler` 路径为对象；参照本地 brpc、ubsocket、datasystem、Redis 的真实代码和已记录实验。**本文交付可评审的适配设计，未实现 fbthrift URMA transport，未构建或压测。** 下文的 `UrmaAsyncTransport`、配置、能力接口和接入支路均为建议名称，不是已有 fbthrift API/flag。

## 1 结论与适用负载

**fbthrift 具备接入 URMA 的架构条件。建议主线在 `folly::AsyncTransport` 层实现有序字节流适配，保留 IDL、序列化、Rocket wire、Processor、ResourcePool 和业务 Handler；以 ubsocket 兼容路线作为低改动成本的验证对照。** 功能接通并非只增加一个派生类：服务器接入、socket 专属回压、写完成语义和注册内存寿命都需要明确补齐。现有接收 parser 能接管 IOBuf，但只在相应策略下成立。

最值得优先验证的是：同一 UB 网络内、C++ 两端可控、连接长驻、CPU 消耗中网络栈/复制/完成唤醒占比高的服务。异构语言仍可保留 TCP Rocket 入口；保留 Rocket wire 不意味着未安装 URMA transport 的客户端能直接访问 URMA 入口。

| 业务/负载 | 适用判断 | 收益来自流程何处 | 可能使收益消失的条件 |
| --- | --- | --- | --- |
| 小 unary、低并发、极短 Handler | 有条件，适合验证低时延 | 减少系统调用/协议栈、改善完成发现 | 每请求注册、额外 CQ worker 交接、空轮询成本大于原网络成本；客户端序列化或 EventBase 排队占主导 |
| 中大 binary、持续吞吐、长连接 | 优先候选 | 消减用户/内核搬运，批量 WR，复用注册池；RX IOBuf 接管 | 普通源复制进注册池，复杂字段解码再次复制，压缩成为主瓶颈，远端 NUMA 访问 |
| 高 fanout 异步聚合 | 中等优先级，取决于最慢分支 | 降低每分支网络 CPU/完成发现开销；原 Future/coro 接口可保留 | 聚合尾部由最慢下游主导；更多并发放大在途内存、CQ 与 EventBase 队列，单分支均值改善不保证总 P99 改善 |
| 大对象获取/写入，应用可提供稳定源和最终目标 | 后续适合对象数据面直传 | 跨过序列化缓冲和中间 RX buffer | 要求新字段/借用接口和寿命合同，已超出透明传输替换 |
| stream/sink，长期生产消费 | 有条件 | 批处理与内存复用、减少搬运 | 慢消费者长期占注册槽；item credit 无法约束单个巨大元素；控制帧饥饿 |
| CPU 密集 Handler/复杂对象编解码 | 通常收益上限低 | 只替换传输部分 | 编解码/业务仍占绝大多数 CPU；卸载传输后仅把瓶颈推到 CPU 队列 |
| 下游数据库/磁盘等待很长 | 不作为首轮对象 | 仅改善等待前后的网络段 | 长等待主导 RTT，增加传输复杂度但用户体验变化小 |
| WAN、多语言终端、强依赖现成 TLS/代理/FD 传递 | 不宜直接作为首轮范围 | 需另行证明部署与安全兼容 | 网络不可达、生态无 transport 支持、socket 专属功能无法保持 |

### 收益上限应怎样判断

对低负载下可分开的请求关键路径，设原时延为 `T = T_unaffected + T_transport`，URMA 后为 `T' = T_unaffected + T_transport_new + T_adapter`。`T_adapter` 包含注册池处理、分片/聚合、完成发现和新增交接。决策规则是：**减少的 TCP/复制/完成发现成本，必须大于新增的 CQ/信用管理/适配/交接/注册引用成本**。令可替换的关键路径时间占比为 `f = T_transport / T`，即使完全消除该部分且没有适配成本，简化加速上限也只有 `1 / (1 - f)`。这里不代入未经测量的 fbthrift 占比。

不能把各阶段 P99 相加，也不能在接近饱和时直接套用上述线性式：降低瓶颈 CPU 负载可能显著缩短排队尾部，反之 CQ 轮询抢占 EventBase 也可能放大 P99。吞吐上限还受两端 CPU 核预算、有效带宽、单连接窗口、消息大小、并发、业务执行器和内存带宽共同限制。某线程的 CPU 栈占比衡量运行成本，不能直接当作上式的 RTT 时间占比；吞吐资源上界和单请求关键路径需分别测量。验收同时比较固定到达率下的时延/CPU、固定 CPU 预算下的吞吐，以及饱和拐点。

## 2 三个历史项目具体能复用什么

### 2.1 brpc + ubsocket：低层适配与缓冲来源同时设计

本地 brpc 不是未经修改的 Apache 上游。其 `ubsocket_wrapper` 包装 socket、connect、accept、epoll、readv/writev、getsockopt；连接建立在 `ubsocket_enable && _use_ub` 时选择 `AF_SMC`，再调用包装接口。[包装接口](/root/redis_dev/brpc/src/butil/ubsocket_wrapper.cpp:23)、[建链选择](/root/redis_dev/brpc/src/brpc/socket.cpp:1314)

这证明可以把传输切换收敛在少数基础设施边界，但不能推断 Folly 使用的全部系统调用和语义已经兼容。当前 preload 分支还拦截 sendmsg/recvmsg，readv/writev 走显式 copy 接口；是否命中该路径要对实际 Folly、libevent/backend、TLS 和动态链接方式验证。[preload readv/writev](/root/redis_dev/ubs-comm-preload/src/ubsocket/preload/ubsocket_preload.cpp:563)、[preload sendmsg](/root/redis_dev/ubs-comm-preload/src/ubsocket/preload/ubsocket_preload.cpp:721)

`UBIOBuf` 的分配器调用 `ubsocket_iobuf_allocate`；`normalize` 对已有 UB block 保留引用，对普通 block 执行 append，发生复制。[分配来源](/root/redis_dev/brpc/src/butil/ubiobuf.cpp:59)、[normalize](/root/redis_dev/brpc/src/butil/ubiobuf.cpp:499)

**迁移到 fbthrift 的启示：**先把 transport 选路、连接配置、缓冲来源和 copy/direct 计数做好。Folly IOBuf 与 butil IOBuf 不同，不能直接复用 UBIOBuf ABI、block 标志或对象布局。适配器可消费既有 UMQ/ubsocket 提供的能力，也可直接使用 URMA provider；具体依赖以能满足本文合同、维护成本较低者为准，不把整个 datasystem 引入 fbthrift。

### 2.2 datasystem：RPC 控制面与对象数据面分离

当前 datasystem 的对象获取路径通过 RPC 携带 `urma_info`，按源内存 NUMA 信息和目标描述执行 `UrmaWritePayload`/`UrmaWritePayloadWithLane`，完成后将数据来源标成已传输；失败时按配置准备/返回 TCP payload。这是**有业务对象语义的数据面加速**，不是把全部 RPC 通信自动改为 URMA。[对象 WRITE 与来源标记](/root/redis_dev/yuanrong-datasystem/src/datasystem/worker/object_cache/worker_worker_oc_service_impl.cpp:830)、[等待与 fallback](/root/redis_dev/yuanrong-datasystem/src/datasystem/worker/object_cache/worker_worker_oc_service_impl.cpp:1449)

其 `UrmaManager` 明确区分 blocking 与非 blocking 提交；非 blocking 返回 event keys。独立 `ServerEventHandleThreadMain` 轮询 CQ、归类并通知事件；业务事件通知与 lane/WR 资源结算分开。[提交合同](/root/redis_dev/yuanrong-datasystem/src/datasystem/common/rdma/urma_manager.h:402)、[完成线程](/root/redis_dev/yuanrong-datasystem/src/datasystem/common/rdma/urma_manager.cpp:1149)、[独立结算](/root/redis_dev/yuanrong-datasystem/src/datasystem/common/rdma/urma_manager.cpp:1234)

这里的等待基元包含 `bthread::ConditionVariable` 和 `bthread::Mutex`，不能把它移进 Folly EventBase 后仍宣称“不阻塞 I/O 线程”。fbthrift 需要 callback/Promise/协程完成适配；CQ thread 发布完成，由连接所属 EventBase 消费。[等待基元](/root/redis_dev/yuanrong-datasystem/src/datasystem/common/rdma/rdma_util.h:130)

可直接借鉴的是分层原则：连接/Jetty/注册 segment 与单次业务请求分开；NUMA 归属与在途资源有指标；故障先关闭新 post 准入，再退役。当前 `UrmaJetty::PostPermit` 使用单个原子 gate 协调 post 与退役，并包含 `QUIESCING → MODIFYING → WAIT_FLUSH → DELETE_READY` 以及 `QUARANTINED` 状态。[Jetty 生命周期](/root/redis_dev/yuanrong-datasystem/src/datasystem/common/rdma/urma_resource.h:655) 这些状态名反映本地 provider 合同；fbthrift 方案应保留同等不变量，不能不核对 provider 就照抄状态转换。

datasystem 的控制面 fallback 之所以可做，是上层知道对象数据来源、请求结果和目标范围。通用 Rocket 字节流没有这一业务知识，所以不能在部分发送失败后把剩余字节接到新 TCP 连接上，或自动重放可能已执行的 RPC。

### 2.3 Redis：完成发现、注册来源与最终对象接管

Redis 的注册对象路径区分 allocation generation、CPU 对象引用和 DMA pin；源直发必须保持内容稳定，完成/安全退役后才释放。`ub_stream` 对不能证明 DMA 已停止的连接保留隔离资源，且含原业务线程归还约束。[源释放与隔离](/root/redis_dev/redis/src/urmatransport/ub_stream.c:458)、[源线程归属与回收](/root/redis_dev/redis/src/urmatransport/ub_stream.c:3000)

Redis 大 SET 的 READ 直接接收依赖长度已知、注册目标及最终 SDS 接管；GET 源直发还依赖对象不可变/COW。它们属于应用缓冲边界优化，不能由 fbthrift 换 transport 自动获得。[注册对象与源寿命](/root/redis_dev/redis/docs/urma/reference/registered-objects.md:173)、[READ 直接接收](/root/redis_dev/redis/docs/urma/reference/registered-objects.md:231)

历史 64KiB C1/P1 SET 的有界 CQ 检查改善了吞吐，但已记录双端 CPU/命令增加；这是“完成发现换取 CPU”的实例，不是 URMA 对所有负载更省 CPU 的证明。[限定基线与 CPU 口径](/root/redis_dev/redis/docs/urma/performance/baseline.md:61) fbthrift 首轮要同时保留事件等待、EventBase 有界轮询、专用 worker 三个可比方案。

## 3 对照现有流程，哪些位置改变

```mermaid
flowchart LR
    A["IDL and generated Client"] --> B["Serialize and Rocket batch"]
    B --> C["AsyncTransport boundary"]
    C --> T["Existing TCP AsyncSocket"]
    C --> U["Proposed URMA byte stream"]
    U --> R["Registered pool and CQ"]
    T --> P["Rocket Parser"]
    R --> P
    P --> D["Metadata and admission"]
    D --> E["ResourcePool and Processor"]
    E --> H["Handler and result serialization"]
    H --> W["Owner EventBase and Rocket write batch"]
    W --> C
```

| 原流程位置 | 首版替换/保留 | 具体成本和合同 |
| --- | --- | --- |
| 应用对象 → 生成 Client → Protocol | 保留 | 序列化、复杂对象分配没有自动消失 |
| Rocket 请求 metadata、frame、batch | 保留 | 一次 `writeChain` 可能合并多 RPC，也可能对应一个大 RPC 的部分帧 |
| AsyncTransport → AsyncSocket → OS 网络栈 | 替换为候选 URMA transport | 池化、WR、CQ、信用量、字节顺序和回调合同 |
| 服务端接入/协议探测 | 新增已协商 transport 的接入支路 | 保留连接上限、停止状态、身份、安全信息、connection manager |
| RX buffer → Rocket parser | 复用能力分支 | movable buffer 时交付 IOBuf；非 movable 时向 parser buffer 复制 |
| metadata/准入 → ResourcePool → 参数解码/Handler | 保留 | 业务队列、锁、CPU 和下游等待仍存在 |
| 回复序列化 → reply queue → EventBase | 保留 | CPU 与 EventBase 交接仍存在 |
| Rocket flush → transport write | 使用同一适配器 | 保持回调批次、发送超时、egress memory/stream backpressure |

客户端已有 `RocketClientChannel::newChannel(AsyncTransport::UniquePtr)`，服务端 routing handler 也接收 `AsyncTransport`。[客户端注入点](../../thrift/lib/cpp2/async/RocketClientChannel.h#L53)、[服务端 routing](../../thrift/lib/cpp2/transport/rocket/server/RocketRoutingHandler.cpp#L152) 这是选择该层的直接依据。

## 4 三条接入路线与推荐改动清单

| 路线 | 代码侵入与首轮用途 | 必须先证明的兼容项 | 推荐定位 |
| --- | --- | --- | --- |
| ubsocket/preload/POSIX 包装 | 应用改动最少；可做传输可用性与成本对照 | 非阻塞 connect、短写、EAGAIN、sendmsg flags、epoll LT/ET/oneshot、fd 复用/关闭、backend、TLS 及实际 copy 路径 | 快速实验路线；不预设与所有 Folly 构建兼容 |
| 自定义 `AsyncTransport` | 修改集中在 transport、创建/接入和能力桥接 | 有序字节流、回调、所有权、回压、超时和关闭 | 推荐工程主线 |
| Rocket/IDL 大字段旁路，RPC 控制面 + URMA READ/WRITE 数据面 | 需新能力协商、数据描述、字段/应用寿命约定 | 对象来源、最终目标接管、重试/取消和数据完整性 | 仅当首版实测证明复制仍主导时推进 |

### 4.1 最小改动集中在六个位置

1. **独立 transport 库。** 建议提供 `UrmaAsyncTransport`、连接建立器、按 EventBase 分片的 CQ 服务、注册缓冲租约及退役服务。避免让 Rocket/Processor 直接依赖 URMA WR、Jetty 或 segment 类型。
2. **客户端工厂。** 完成 URMA 协商后返回绑定正确 EventBase 的 `AsyncTransport::UniquePtr`，交给现有 `newChannel`。Pooled/Reconnecting Channel 创建连接的回调使用同一工厂；重连决定只作用于新连接，不能逐条 write 任意切路。
3. **服务端接入支路。** 现有 `Cpp2Worker::onNewConnectionThatMayThrow` 对 plaintext 分支取得 `AsyncSocketTransport` 后构造 `TransportPeekingManager`，纯 `AsyncTransport` 不能直接走该分支。[实际约束](../../thrift/lib/cpp2/server/Cpp2Worker.cpp#L154) 建议提取/复用该函数已有的 stop/max-connections 准入，新增“已协商且确认 Rocket”的 transport 入口，再交给 `RocketRoutingHandler::handleConnection`。不伪装 TLS 类型来绕过 plaintext 检查。接入仍需经过原有 connection manager、handler 初始化和拦截器。
4. **缓冲/超时能力桥。** `RocketServerConnection` 仅在 `rawSocket_` 非空时设置 buffer callback/send timeout/socket options；`onEgressBuffered` 又直接访问 raw socket 并驱动内存限额和 stream 暂停。仅插入 URMA transport 会漏掉这部分行为。[构造分支](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp#L94)、[egress 追踪与回压](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp#L807) 建议在 fbthrift 内部增加很小的 transport capability/observer 接口，给出 buffered bytes、变化通知和 write deadline；TCP 和 URMA 分别实现，连接层共用限额/pause/resume 决策。不要求修改整个 Folly 公共 API。refactored connection 同样存在 raw socket 分支，若部署开启应一并覆盖或显式限制首版范围。[refactored 分支](../../thrift/lib/cpp2/transport/rocket/server/RefactoredRocketServerConnection.cpp#L120)
5. **parser 策略与缓冲管理。** `Parser::isBufferMovable` 转发给当前策略；FrameLength 策略支持 IOBuf 移入，Allocating 与 Aligned 不支持。适配器先查能力，不能无条件调用 `readBufferAvailable`。[Parser 分派](../../thrift/lib/cpp2/transport/rocket/framing/Parser.h#L113)、[FrameLength](../../thrift/lib/cpp2/transport/rocket/framing/parser/FrameLengthParserStrategy.h#L236)、[Allocating](../../thrift/lib/cpp2/transport/rocket/framing/parser/AllocatingParserStrategy.h#L141)、[Aligned](../../thrift/lib/cpp2/transport/rocket/framing/parser/AlignedParserStrategy.h#L355)
6. **构建、配置、观测和针对性测试。** 以可关闭依赖引入，默认 TCP；无 URMA 设备时正常使用原路径。增加 transport/peer/copy/credit/CQ/retire 指标与错误原因；不把日志、设备地址或注册细节散入业务 Handler。

“少侵入”的衡量是应用接口与 RPC 语义稳定、变化集中且能回退，并不是承诺零代码改动。

## 5 AsyncTransport 接口合同与所有权

Folly 公共接口说明：带 callback 的写入最终得到一次 success 或 error，write success 主要表示源缓冲可释放/复用，不表示远端应用处理成功；movable read 才使用 IOBuf 所有权转移。`closeNow` 要立即失败所有在途 write，不能用无限延迟错误回调来掩盖 DMA 源仍被访问的问题。这里用它校核接口含义；目标构建仍应冻结配套 Folly SHA 后逐项实现，不能以在线 `main` 代替版本确认。[Folly 官方接口](https://github.com/facebook/folly/blob/main/folly/io/async/AsyncTransport.h)

| 合同 | 建议实现与所有权 | 不允许的捷径 |
| --- | --- | --- |
| 单连接字节顺序 | 每连接逻辑 byte offset/write sequence；首版使用可保证顺序的单 lane，或显式接收重排 | 以任意 CQ 到达顺序拼接 Rocket 字节；无序多 lane 后只依赖 Rocket stream ID |
| `writeChain` | 接管 IOBuf 链，生成一个 WriteOperation；记录总长、分片、已知连续成功前缀、callback、connection generation | 一个 WR 对应一个 callback；把一个批次的字节数误记到另一批次 |
| `write`/`writev` | 维持目标 Folly 的源寿命合同；裸借用源即使已注册也进入有界私有 staging pool | 对任意裸指针只做 register/pin 就认为内容不会改写；错误回调后仍 DMA 访问调用方可复用的内存 |
| 写成功 | 保守首版在本次写全部 WR 完成且源可安全复用后回调一次；按 write 调用顺序交付 | post 返回即认为 DMA 不再访问源；把本地 CQ 当成 RPC 成功 |
| 写错误 | 给出该 write 内已确认的连续成功字节前缀；未知部分不得虚报；普通接口 callback 后调用方源可复用，未退役 DMA 只可引用 adapter 私有 staging 或另有明确不可变合同的自有租约 | 任意累加 out-of-order 成功 WR 长度；错误回调后仅靠 pin 阻止调用方修改源；自动重发不确定 RPC |
| RX movable | 将完成且验证过的有序字节封装 IOBuf；deleter/lease 在最后引用释放后归还槽 | read 回调返回就 repost 仍被 parser/handler 引用的槽 |
| RX 非 movable | `getReadBuffer` → 复制有限字节 → `readDataAvailable`；原槽随复制完成可回收 | 把 parser 给出的普通内存直接当成已注册 DMA 目标 |
| `setReadCB(nullptr)` | 停止向 parser 回调；允许回收 TX/错误完成，但 RX 仅保留在预算内，暂停新授信 | 无限收包堆积；callback 已卸载后仍使用旧指针 |
| EventBase | 所有 Rocket read/write/EOF/error callback 在连接 owner EventBase 上；guard 处理回调触发析构/重入 | 专用 CQ worker 直接调用 Rocket parser |
| detach/attach | 首版在在途 DMA、待交付完成/数据或注册租约未解决时报告不可 detach；迁移需完成明确握手 | 只移动 EventBase 指针，让旧 CQ worker 继续回调 |
| close/closeNow | 逻辑关闭与物理资源退役分开；closeNow 立即清算 callback，隔离记录只保留 adapter 自有块/显式不可变租约 | 请求超时/连接断开后立即 unregister/free；将裸借用源转入隔离而不通知调用方其仍不可复用 |
| byte counters/observers | 应用字节、传输协议字节、buffered allocation 分开；writeStarting 和 batch 完成保持一致 | 将控制帧/填充/池容量全部算作业务发送字节 |

### 写批次为什么是关键兼容点

客户端 `writeScheduledRequestsToSocket` 为合并批次中的每个 request 保存 `endOffsetInBatch`；`writeSuccess` 推进“下一个发送批次”，`writeErr(bytesWritten)` 根据该前缀与请求末尾位置判断发送情况。[组批及末尾偏移](../../thrift/lib/cpp2/transport/rocket/client/RocketClient.cpp#L1514)、[成功与错误回调](../../thrift/lib/cpp2/transport/rocket/client/RocketClient.cpp#L1562) 服务端同样从 `inflightWritesQueue_.front()` 清算请求与发送 callback。[服务端队列](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp#L745)

因此 TX CQE 必须先归属 WR，再归属 WriteOperation，最后推进连续可交付的 batch。零长度写、提交到一半失败、完成乱序、同一 callback 被多次 write 复用都需要测试。`bytesWritten` 不是远端已执行字节或幂等证明；不确定提交要保留 adapter 自有 DMA 引用并终止连接，交由上层决定是否重试。客户端只对 `AsyncSocket` 设置 `setCloseOnFailedWrite(false)`；自定义 transport 还需验证错误回调/关闭重入顺序，不能依赖该分支自动修正。[客户端 socket 特例](../../thrift/lib/cpp2/transport/rocket/client/RocketClient.cpp#L158)

## 6 建链、请求与关闭时序

以下三张图均为拟议方案。控制建链可以使用独立的短 TCP/TLS rendezvous 服务；它负责能力和端点协商，不改变 Rocket 帧格式。保留一个控制连接还是握手后释放，取决于故障检测和认证方案；数据路径须有自己的状态与有效期。

### 6.1 建链：先完成 transport，再进入 Rocket

```mermaid
sequenceDiagram
    participant CF as Client transport factory
    participant CT as Control endpoint
    participant P as URMA provider
    participant SE as Server owner EventBase
    participant R as Existing Rocket runtime
    CF->>CT: Negotiate version security budgets endpoint
    CT->>P: Allocate or lease Jetty CQ registered pool
    CF->>P: Allocate or lease and import peer descriptors
    Note over CF,P: Slow allocation and registration stay off EventBase hot path
    CT-->>CF: Confirm connection generation and ready
    CT->>SE: Publish accepted transport and verified peer context
    SE->>SE: Check stopping and connection admission
    SE->>R: Routing handleConnection with AsyncTransport
    CF->>R: Client newChannel with AsyncTransport
    R->>P: Existing Rocket SETUP through URMA byte stream
    Note over CF,R: No application replay during fallback
```

实际部署中两端各自完成资源准备和 READY 协商，服务端控制端点将连接交付本地 owner EventBase。若协商失败且尚未提交 Rocket/业务字节，工厂可以新建 TCP 连接；安全策略必须等价，不能静默降级为明文。

### 6.2 请求：owner CQ 为首个可解释基线

```mermaid
sequenceDiagram
    participant C as Client EventBase
    participant U as URMA transport and provider
    participant S as Server EventBase
    participant X as CPU executor
    C->>U: writeChain accepts one Rocket batch
    U->>U: Check credit lease source split WR post
    Note over C,U: Callback pending does not block EventBase
    U-->>S: RX completion available
    S->>U: Drain bounded CQ batch and validate
    U-->>S: Ordered IOBuf lease or copy to parser buffer
    S->>S: Rocket frame metadata and admission
    S->>X: Publish ServerRequest
    Note over S,X: Queue wait and scheduler wait measured separately
    X->>X: Decode Handler encode result
    X-->>S: Publish reply queue entry
    S->>U: Rocket response writeChain
    U-->>C: Read callback and response handling
    U-->>C: Local write callback when source reusable
    Note over C,U: Response and local write callback may race
```

RX 回调只保证传入 Rocket 的字节有效；业务参数解码和业务对象分配仍按原路径发生。响应可能先于客户端发现自己的 TX CQ，代码必须允许这种顺序；应用超时也可能先于硬件完成。

### 6.3 关闭：用户完成与 DMA 资源回收分开

```mermaid
sequenceDiagram
    participant E as Owner EventBase
    participant T as Transport state
    participant W as Retire service
    participant P as Provider and CQ
    E->>T: closeNow or fatal error
    T->>T: Stop admission detach read callback seal generation
    Note over T,P: Baseline DMA accesses adapter private staging only
    T-->>E: Deliver pending write errors once in order
    T->>W: Transfer private DMA blocks and retirement record
    W->>P: Stop new posts and retire according to provider contract
    alt DMA stopped and all references released
        P-->>W: Completion or verified flush retirement
        W->>W: Release leases unregister and delete resources
    else Completion or retirement uncertain
        W->>W: Quarantine retain memory report bounded failure
    end
    Note over E,W: Retirement record never keeps a dead Rocket callback pointer
```

图的默认前提是首版 **DMA 只访问 adapter 私有 staging**，因此立即 `writeErr` 后调用方可以修改/释放原源，隔离私有块不破坏其合同。若未来做 registered direct，必须先证明 DMA 不再访问源，或使用调用方显式接受的不可变所有权租约，规定 write callback 与“源租约可释放/复用通知”是两件事；后者不能从普通 `write`/`writev` 的裸指针偷偷推导出来。仅增加引用/pin 可以防止 free，不能阻止错误回调后的原地修改。不能满足这些条件的源继续 copy；不能为了等待 DMA 而阻塞 EventBase 或延迟 `closeNow` 必须立即交付的 callback。

RPC 的逻辑超时/失败可以先发生，它不授权复用尚未释放的显式 DMA 租约。graceful close 则先停止新请求、排空已接受写入并处理 stream 关闭，再进入退役；有独立截止时间。失败隔离必须有内存/数量预算和健康信号，预算耗尽时拒绝新连接；不能通过强制 free 隔离资源恢复容量。

### IPO：每一步的产物与释放条件

| 步骤 | 输入 I | 处理 P | 输出 O / 释放条件 |
| --- | --- | --- | --- |
| 能力协商 | peer、版本、安全级别、设备/预算 | 验证身份、拓扑和协议；交换描述/代次 | READY transport 或完整失败；业务字节尚未发送 |
| 发送准入 | write buffer、callback、总长 | 检查 queue/byte/WR credit；普通/裸借用源复制到私有池，direct 仅接受显式不可变所有权租约 | WriteOperation；调用返回不表示完成，普通 callback 合同不延长 |
| provider 提交 | 已准入片段/SGE | post permit、防关闭竞争、记录可能接受前缀 | WR ID 与 generation；部分失败保留不确定引用 |
| TX 完成 | CQE、WR ID、状态 | 核验代次、归属、顺序；清算源租约 | 有序一次写回调；不返还尚未消费的远端 RX credit |
| RX 完成 | 有效字节、buffer lease | 验证/重排、检查长度、调用 parser 能力分支 | 部分帧或完整帧；lease 可能跨 CPU 线程 |
| RX 消费归还 | 最后 IOBuf 引用释放 | 投递 owner 回收队列；更新 byte/slot credit | 可复用槽，必要时向对端授信 |
| 业务完成 | Handler 结果 | 原序列化与 reply queue | RPC 响应；不等于所有 transport 资源归零 |
| 退役 | close/fatal、在途表、私有块/显式不可变租约 | 关闭准入、清算 callback、provider flush/delete、隔离 | callback 生命周期可结束；DMA 自有资源继续保留，直到安全退役才归还；裸借用源不得进入此路径 |

## 7 线程模型：EventBase owner CQ 与专用 worker

| 方案 | 工作位置与交接 | 好处 | 代价与验收点 |
| --- | --- | --- | --- |
| 每 EventBase 拥有/分片 CQ，事件通知 | EventBase 接 CQ 通知，有限批量 drain 后直接调用 parser | 无额外 RX 软件交接，线程语义清晰 | 唤醒和完成发现时延；必须公平让出给计时器/其他连接 |
| 同上 + 活跃期有界 CQ 检查 | 有工作后进入有限 polling 预算，空闲恢复事件等待 | 可降低低并发完成发现延迟 | 活动 CPU、空检查、功耗、同 EventBase 其他连接 P99 |
| 专用 CQ worker | worker 只取完成和发布；EventBase 消费队列后回调 | 可提高批处理效率，隔离 provider 轮询 | 队列/唤醒/调度/cacheline 转移；多一个饱和点 |

推荐先实现事件驱动 owner CQ，然后加可关闭的有界 polling；只在 provider CQ 共享限制或测量显示必要时引入专用 worker。设备是否允许每 EventBase 一组资源、CQ/Jetty 数量限制及中断归属需现场核实，不预设一个线程一套硬件队列必然可行。

专用 worker 不得驱动 Rocket 状态。完成描述带 connection generation、WR ID、buffer lease，由有界队列投递 owner。若一个 worker 对一个 EventBase，可选 SPSC；多个生产者应选满足并发合同的队列，不把 SPSC 误用为多生产者。CPU 的 release/acquire 只解决软件可见性，DMA 数据就绪仍依赖 provider completion 合同。

事件模式必须处理 drain/rearm/check 竞态，避免 CQ 在重新武装前后到达而丢唤醒；具体调用次序以 provider API 为准。完成批量同时限制“数量”和“时间”，防止一条大流让 EventBase 长时间不执行超时、keepalive 和小 RPC。应用所有权跨线程释放时通过轻量回收队列回到池 owner，避免在任意业务线程注销 segment 或销毁 Jetty。

## 8 内存、三层回压与安全边界

### 8.1 注册池先把功能成本固定，再优化 direct path

首版普通发送源使用预注册 staging 池：多一份复制，但来源、错误回调与寿命容易证明。随后可增加**显式不可变注册所有权租约** fast path：检查 context、address range、generation、不可变性、SGE 能力，并保留源到完成/安全退役。该可选 API 必须另外定义租约释放通知；writeErr 不等于允许修改仍被冻结的对象。普通裸指针/裸借用 IOBuf 一律 copy，即使它恰好落在注册范围。不能把“IOBuf 引用计数未归零”等同于“内容不会修改”；共享可写内存必须有 COW、冻结或独占合同。

接收池优先交付 movable IOBuf，其最后一个共享引用释放后才归还 credit；FrameLength parser 在 buffers scarce 时可以选择复制帧，因此即使移动接收也要统计后续复制。[scarce 分支入口](../../thrift/lib/cpp2/transport/rocket/framing/parser/FrameLengthParserStrategy.h#L242) Allocating/Aligned 使用 copy fallback，不能拿这条路径的性能声称 RX 零拷贝。

建议把常驻 pool、已租 buffer、queued IOBuf、inflight DMA、parser 保留、应用借用、隔离内存分开计数。计算总内存时以 allocation ID 去重：一个注册池块同时被 parser 持有，不应既计入全部池容量又作为新物理内存相加。已有框架 memory tracker 衡量逻辑占用/准入，新增 transport 指标衡量物理常驻及注册资源，两者不能互相替代。

冷路径做容量预热/注册、NUMA 放置和必要的 page touch；稳态不按请求 register/unregister。大池会提高 pin/驻留和冷启动成本，线程本地缓存会增加低利用率连接的内存；“池命中率高”必须与实际复制字节、remote NUMA 字节、RSS/注册容量一起看。

### 8.2 三层回压不能合并

| 层次 | 控制对象 | 达到上限的行为 |
| --- | --- | --- |
| URMA transport | queued bytes、WR 数、RX slots/bytes、pool lease | 停止继续 post/授信；有限排队或明确失败 |
| Rocket stream/sink | 应用元素 `REQUEST_N`、stream 生命周期 | 暂停生产/消费；保留 control/cancel/credit 进展 |
| Thrift admission/ResourcePool | 请求数、排队、执行并发 | 排队、拒绝、超时和业务隔离 |

本地 TX CQ 释放的是本地发送资源；远端消费回来的 credit 才允许复用对应接收容量；RPC response 表示应用结果。三者分别计数。一个巨大的 stream item 可耗尽许多 RX slot，因此 item credit 不能代替字节预算。还要为协议控制消息保留独立容量/优先机会，但不能通过重排 Rocket 原始字节破坏字节流顺序；URMA 自有 credit/control 可走独立的传输控制通道。

### 8.3 Socket 专属功能、TLS 与 fallback

| 能力 | 首版应如何处理 |
| --- | --- |
| TCP socket options、TCP_INFO、内核 zero-copy 通知 | 作为明确 capability；URMA 返回 unsupported/独立指标，不能把控制 socket 的 TCP 信息当作数据路径信息 |
| Peer/local address | 保留逻辑服务端点并另记 URMA 标识；不把 EID/Jetty ID 伪装成真实 TCP fd |
| FD passing/Unix ancillary data | 首版排除；携带 FD 的调用在连接选择前走原支持路径，不能静默丢 FD |
| write timeout、egress limit、stream pause | 必须实现同等有效行为，不能因为 rawSocket 为空而静默跳过 |
| Rocket keepalive/cancel | 通过原字节流保留；同时有 transport 层失联/故障状态，避免重复完成 |
| TLS/身份认证 | 控制通道 TLS 仅保护握手，不自动保护 URMA 数据；需要兼容的加密 transport、数据面认证/加密，或显式允许明文的受控部署 |
| fallback | 连接建立前选择/失败回退；已提交数据后的故障关闭原连接，新请求在新连接上选择 TCP；不得由 transport 自动重放不确定 RPC |

不假设 `AsyncSSLSocket` 能任意包裹 URMA transport。若生产必须保持现有 TLS 行为而首版无法完成验证，应继续使用现有 TLS/TCP 连接，或单独验证具备 AsyncTransport 包装能力的安全层。连接能力、证书/身份来源和实际数据加密状态应进入日志/指标，不能只把 `getSecurityProtocol()` 填成 `"tls"`。服务端 routing 当前读取这一字段并用于观察信息，因此错误标记会误导运维。[security protocol 读取](../../thrift/lib/cpp2/transport/rocket/server/RocketRoutingHandler.cpp#L177)

## 9 使用配置草案

以下是**建议的语义配置**，不是可直接传给当前 fbthrift 的 flags。实际 API/文件格式应随应用装配方式确定，首版避免把设备选择暴露给每个 RPC 调用者。

```yaml
rpc_transport:
  mode: tcp
  # Proposed values: tcp, urma_preferred, urma_required
  fallback: before_application_bytes
  security: preserve_existing_policy
  urma:
    control_endpoint: configured_service_endpoint
    device: deployment_selected
    cq_owner: event_base
    completion_mode: event
    poll_budget_us: 0
    rx_pool_bytes: deployment_budget
    tx_pool_bytes: deployment_budget
    max_queued_bytes_per_connection: deployment_budget
    max_inflight_wr_per_connection: provider_validated_budget
    max_quarantine_bytes: deployment_budget
    source_mode: copy_to_registered_pool
    parser_buffer_mode: capability_checked
    write_timeout: inherit_server_policy
```

`tcp` 是默认与回退基线；`urma_required` 在能力/安全/预算不满足时明确失败，用于证明测试确实走 URMA；`urma_preferred` 只在协商失败且没有提交应用字节时允许按相同安全策略重建 TCP 连接。每个连接发布实际 transport、协议版本、source mode、CQ owner 和降级原因，不能只记录全局配置。

容量配置在初始化时校验 provider 上限和进程预算；连接已有能力和 generation 在连接寿命内保持稳定。动态切换 transport、池类型或 CQ owner 通过排空旧连接后新建实现，首版不做在线搬迁。阈值不直接照搬 Redis 的 32µs 或 datasystem 的 pool 大小，先测 fbthrift 的延迟/CPU/连接数分布。

## 10 实施顺序与验收

| 阶段 | 有界交付 | 必须通过的证据 |
| --- | --- | --- |
| 0 冻结 TCP 基线与兼容面 | 固定 fbthrift/Folly、构建、IDL、payload、线程、TLS、parser 策略；可加 ubsocket 对照 | unary/stream/sink、断链、超时行为与 CPU/内存基线；实际系统调用/backend 已识别 |
| 1 最小 URMA 字节流 | copy 池、单连接有序 lane、owner CQ、客户端工厂和服务端支路 | 分片/合并与随机 chunk 边界；批次一次回调；错误前缀；read pause；连接准入与停止 |
| 2 完整资源与运维语义 | 回压桥、发送超时、安全协商、fault/retire/quarantine | 慢消费者、信用耗尽、部分 post、迟到 CQ、设备故障、关闭竞争；无 UAF/重复回调/未计账增长 |
| 3 性能消融 | 事件/有界 polling/专用 worker；copy/显式 registered source；movable/copy RX | 同一应用合同下固定吞吐和固定 CPU 对照，归因到复制/完成/交接；不只看 QPS |
| 4 可选大对象旁路 | RPC 控制面 + binary buffer 租约/READ 或 WRITE 目标 | 证明首版剩余复制是主要成本；协议协商、最终对象接管、取消/失败/重试合同独立评审 |

最低正确性验收应覆盖：一个 write 多 WR、多个 write 共 callback、同步回调重入、RX 部分 Rocket frame、多个 frame 一次 RX、TX/RX 完成乱序、响应先于本地写完成、应用超时先于 CQ、旧 generation 迟到完成、部分提交不确定、远端退出、半关闭、读暂停与恢复、pool/credit 耗尽、在途 detach 拒绝、graceful close 截止和隔离资源归还。还必须测试 `writeErr/closeNow` 后立即修改/释放普通调用方源，确保 DMA 只访问私有副本；registered direct 单独验证冻结与租约释放通知，不用引用计数代替不可变性。refactored handler、Header、FD 和安全层只有通过相应测试才纳入支持矩阵。

性能验收以同一业务 payload、同一可变/不可变源合同、同一压缩/TLS 设置和相同 CPU 预算比较。至少记录：

- 两端按线程分组的 CPU/有效 RPC、QPS、P50/P95/P99、错误/超时、排队与完成发现；
- 复制字节/有效 payload 字节、注册次数、pool hit/miss、WR/CQE 数、每次 CQ batch、空 poll 次数、credit 等待；
- EventBase stall、CQ worker → EventBase 交接、reply queue 等待、内存常驻/在途/隔离和 NUMA 分布；
- 冷启动、稳态、突发、过载、慢消费者、空闲和关闭后回收，而非仅固定热缓存峰值。

当前只能给出“架构可行、适用条件清晰、接口缺口可局部修复”的判断，不能给出 fbthrift URMA 的吞吐倍数或 P99 改善承诺。后续实测应先证明瓶颈确实位于被替换的流程段，再决定是否投入对象级直传。

## 11 本次证据与复核范围

本章核对了实际客户端/服务端 transport 调用、plaintext 接入依赖、parser 能力分支、egress 回压、批次回调，以及三个历史项目的对应实现。datasystem 按其仓库指引读取上下文并以源码复核；本次未修改该仓库、未继承其上下文中未验证的旧 ZMQ 路径描述。所有实现建议明确标为拟议，未将旧项目实验转换成 fbthrift 实测结论。

版本补充：[Folly 专题](08-folly-boundary-and-wakeup.md)已核对本地官方 Folly 及 fbthrift 记录的依赖 revision，关键目录内容一致；这补齐了接口与唤醒机制的源码证据。目标二进制实际依赖、构建 ABI、安全层可组合性、provider 硬件能力和设备故障退役合同仍需实现阶段验证。[05 章审计的 BoostKit 旧基线依赖](05-kunpeng-optimizations.md)不能替代当前官方版本。文档已检查本地引用和行号存在性；未运行构建、单元测试或性能测试。
