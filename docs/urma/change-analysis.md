# URMA 使能修改分析与上游审阅边界

对照源码：原生 fbthrift `ed498f3ec3500706322fe761a69513d72a8e9a70` → 当前实现 `d375dd87a3867676c4c903404e80bfdc895cc8b6`；独立 urmalib 固定为 `ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec`。本文按最终行为解释修改，不按实验轮次排列。

详细流程见[URMA 设计](transport-design.md)，未修改部分见[原生架构](architecture.md)，收益及不足统一见[性能分析](performance.md)。修改量指实际接口、文件和状态转移，不换算为人周。

## 1. 修改总览：哪些属于功能，哪些服务于性能

阶段编号在本文、[原生架构](architecture.md#scenario-stages)与[URMA 设计](transport-design.md)中保持一致。`M` 表示本仓运行期修改，`L` 表示独立库实现，`B` 表示构建修改；不带这些标记的业务解码、ResourcePool 和 Rocket Parser 仍使用原有实现。编号表示职责位置，不表示所有工作严格串行；请求源的 S7 完成可以早于服务端 S5。

<a id="scenario-changes"></a>
### 1.1 场景视图：一次普通 unary 请求的修改位置

```mermaid
flowchart TD
  S0["S0 / L01：准备注册池、队列与退役容量"] --> S1["S1 / M01：TCP hello、bindPeer、交给Rocket"]
  S1 --> SNAP["S1 / M02+M03：设置缓冲回调/超时；快照响应factory"]
  SNAP --> S2["S2：生成客户端编码；复用已有factory接口"]
  S2 --> S3["S3 / L02：Rocket帧 → writeChain → Part → 批量post"]
  S3 --> S4["S4 / L03：poll CQ → 按序RX IOBuf → 原Parser/准入"]
  S4 --> Q{"原ResourcePool：普通方法或EventBase方法"}
  Q -->|普通方法：异步排队| W["CPU worker：解码与Handler"]
  Q -->|EventBase方法：当前线程| E["连接EventBase：解码与Handler"]
  W --> S5["S5 / M03：同步编码scope → 注册SerializedResponse"]
  E --> S5
  S5 --> T["M06：记录replyReady"]
  T --> R{"是否已在连接EventBase"}
  R -->|否：原reply queue| H["S6：发布、通知与消费回复"]
  R -->|是| META["S6 / M04：metadata/control/frame使用factory"]
  H --> META
  META --> FLUSH["S6 / M06：WriteBatcher → sendSubmitted → writeChain"]
  FLUSH --> RESP["L02+L03：同一提交/接收机制，方向反转"]
  RESP --> DONE["客户端原recv解码、校验、完成RPC"]
  S3 -.本方向设备完成.-> S7["S7 / L03：CQE前缀处理；源引用/ACK条件满足后归还"]
  RESP -.本方向设备完成.-> S7
  S4 -.RX最后引用释放.-> RX["S7：发布归还 → owner收集 → repost/信用"]
  S7 -.有缓冲字节变化.-> BP["M02：缓冲计费/背压；超限触发关闭"]
  FLUSH -.有缓冲字节变化.-> BP
  SNAP -.断链、超时、停止.-> S8["S8 / M05：可选关闭帧；L03后台退役"]
  BP --> S8
```

读图示例：若 `replyReady → writeSubmitted` 变长，先检查 S6 的 reply queue/WriteBatcher，再检查 M04 metadata 成帧；此时尚不能归因于 L02 的设备提交。若已提交数据的缓冲长期不归还，检查 S7 的 CQ 观察、控制 ACK 和引用寿命，而不是修改 S5 的业务线程数。

<a id="scenario-sequence"></a>
### 1.2 线程与所有权时序：新增的代码在哪里运行

```mermaid
sequenceDiagram
  participant CI as 客户端EventBase/Core
  participant SI as 服务端EventBase/Core
  participant W as CPU worker
  participant RET as 后台退役线程
  Note over CI,SI: S0/L01在冷准备线程创建资源；S1/M01完成hello/bind后才接入Rocket
  CI->>CI: S2 原生成编码入口使用已传入factory
  CI->>CI: S3 writeChain保留IOBuf；Core组批并post
  CI->>SI: 设备传输请求
  opt 请求源本地完成早于业务响应
    CI->>CI: S7观察完成；源满足条件后归还
  end
  SI->>SI: S4 poll、交付RX IOBuf、原Parser/准入
  SI-->>W: 原ResourcePool投递；请求保留M03 factory快照
  W->>W: S5解码、Handler、同步编码scope
  Note over W: M03 scope仅包围同步编码；不可跨await
  W->>W: M06 replyReady
  W-->>SI: S6原reply queue发布与通知
  SI->>SI: M04响应metadata与帧 → 原WriteBatcher
  SI->>SI: M06 sendSubmitted；L02 writeChain/post
  SI-->>CI: 响应字节；客户端Parser与recv解码
  CI->>CI: RPC完成；RX引用释放后进入S7归还
  SI->>SI: S7完成观察/ACK/引用归零；M02更新缓冲计费
  opt 关闭或错误
    SI->>SI: S8/M05尝试可选关闭帧；停止新写；回调一次
    SI-->>RET: L03交接资源与预留退役槽
    RET->>RET: 证明设备访问结束，再销毁/注销/归还
  end
```

此时序使用普通 CPU 方法；EventBase 方法把 S5 放回服务端连接线程，省去原有的两次线程交接。两种方法都经过 M03/M04/L02/L03，因此不能用 EventBase 方法名称推断“只测网络”。注册 Lease 的寿命与 RPC 的寿命是两个状态机；WRITE/READ 的本地完成和协议 ACK 条件见[传输设计](transport-design.md)。

| 类别 | 最小目标 | 当前实现及必要性 |
|---|---|---|
| 功能接入 | Rocket 可使用非 socket AsyncTransport | Factory、hello、routing、FollyTransport；没有此层无法把 URMA 完成映射到 Rocket 输入/回调 |
| 正确性接入 | 输出内存、超时、关闭仍受框架约束 | `BufferedTransport` 与通用 egress 计费；只替换 send/recv 会漏掉这些约定 |
| 零 staging 性能 | 编码结果直接成为已注册传输源 | 客户端复用已有 factory；服务端新增 factory 传播和 metadata/control 输出入口 |
| 传输性能 | 降低提交、完成、调度及内存成本 | 批量、选择性 CQE、SG、轮询、进程池、描述符容量优化位于独立库 |
| 可观测性 | 分清应答准备、排队、传输提交与完成 | `replyReady`、`sendSubmitted`，不能以设备完成时间命名 |
| 工程交付 | 安装消费、TCP-only、构建依赖及测试隔离 | 可选 CMake 目标、安装库依赖、工具、确定性测试 |

固定源码对照中，`thrift/lib` 范围共 25 个文件、386 行增加/59 行删除，其中两个是新增能力头。该数值排除 benchmark、工具、文档、独立库代码；它是源差异统计，不代表风险按行数线性增加。独立库迁移后不能把数千行传输实现当作“已消失的修改成本”。

## 2. 4+1 视图中的变化与保持项

| 视图 | 保持 | 改变 | 评审重点 |
|---|---|---|---|
| 逻辑 | Thrift 服务/IDL、方法语义、Compact/Binary、Rocket 多路复用 | AsyncTransport 数据通路；可选注册分配能力 | 是否把设备语义泄漏到业务 IDL；错误是否仍由请求框架处理 |
| 开发 | 原有生成器、协议 writer/reader、客户端 factory 插点 | 独立库三个 targets、Thrift 薄绑定、响应 factory、缓冲能力接口 | 构建可选、头/库一致、依赖和 ABI 清晰 |
| 进程 | EventBase 所属线程；CPU executor 业务调度 | 有界 CQ 推进、准备/补充线程、后台退役、跨线程 RX 释放通知 | 不把冷注册/销毁移入 IO 热路径；关闭后回调与资源寿命 |
| 物理 | 两个应用进程与现有 TCP listener/admission 框架 | TCP hello + UB 数据路径、注册 arena、设备与 NUMA 参数 | TLS/身份认证差异、真实设备拓扑、内存预算 |
| 场景 | 请求→解码→handler→编码→响应 | 注册输出、三类设备操作、完成观察、信用/ACK、退役 | 同一请求打点边界、额外控制通信、源/目标复用条件 |

<a id="development-changes"></a>
### 2.1 开发视图：调用、能力发现与链接依赖

图中实线标明调用或资源传递，虚线标明编译/链接依赖；上下两个方向分别是请求输入和响应输出。注册算法不在业务生成代码中。

```mermaid
flowchart TD
  APP["应用/benchmark：connect、Client Options、server routing"] -->|S1/M01| FACT["TransportFactory.cpp：prepare/bindPeer/establish"]
  APP -->|S2 原接口：setIOBufFactory| CLIENT["preprocessSendT；RocketClientChannelBase"]
  FACT -->|构造并交给Rocket| BRIDGE["M01：UrmaAsyncTransport薄绑定"]
  BRIDGE -->|S1/M03 getIOBufFactory| CTX["Cpp2ConnContext → Cpp2RequestContext"]
  CTX -->|S5/M03 factory快照| HC["HandlerCallback::doResult/doDone"]
  HC -->|同步scope| ENC["GeneratedAsyncProcessorBase::serializeResponseImpl"]
  ENC -->|编码结果与原reply queue| SERVER["RocketThriftRequests / RocketServerConnection"]
  SERVER -->|S6/M04| META["PayloadSerializer策略；Frame::serialize原接口"]
  META -->|注册IOBuf入WriteBatcher| SERVER
  SERVER -->|S6/M06 sendSubmitted| OBS["MessageChannel / ThriftRequest / TServerObserver"]
  SERVER -->|S1/S7/M02 可选能力| BUFFER["BufferedTransport：callback、timeout、计费"]
  CLIENT -->|S3 AsyncTransport写| BRIDGE
  SERVER -->|S6 AsyncTransport写；S8/M05关闭| BRIDGE
  BUFFER -->|能力实现| BRIDGE
  BRIDGE -->|继承及调用| LIB["L01–L03 独立库：FollyTransport → Core → NativeProvider"]
  LIB -->|S4 movable RX IOBuf| PARSER["原Rocket Parser → handler → ResourcePool"]
  PARSER -->|请求上下文| CTX
  BUILD["B01 CMake：THRIFT_URMA；UrmaLab 0.3.0"] -.头/库/ABI一致.-> BRIDGE
  BUILD -.链接core/native/folly.-> LIB
```

`preprocessSendT`、`Frame::serialize(factory)` 和客户端 Options 是**上游已有接口**；M03/M04 是新增服务端传播和接线；L01–L03 的算法位于独立库。图中回边 `META → SERVER` 表示编码完毕后写入原 WriteBatcher，不表示循环编码。

<a id="change-source-map"></a>
### 2.2 从图到修改点：源码、输入输出与审阅条件

下表与图中的 ID 一一对应。行号以文首固定版本为准；“验证”列描述应检查的性质，不把已存在测试等同于全部设备场景已通过。

| ID / 场景 / 执行位置 | 原行为 → 当前行为；关键源码 | 必要性、代价与验证 |
|---|---|---|
| M01 / S1 / setup executor + 连接 EventBase | 直接 AsyncSocket → [`Handshake::prepare`](../../thrift/transport/urma_rpc/TransportFactory.cpp#L174)、[`bindPeer`](../../thrift/transport/urma_rpc/TransportFactory.cpp#L233)、[`establish`](../../thrift/transport/urma_rpc/TransportFactory.cpp#L270)，建立 [`UrmaAsyncTransport`](../../thrift/transport/urmalab/UrmaAsyncTransport.h#L12) 后交回原 Rocket routing | 非 socket 数据面必须有接入层；新增 hello/设备失败状态。验证版本不匹配、半握手、超时、停止期间建链与资源退役；不透明重放到 TCP |
| M02 / S1、S6、S7、S8 / 连接 EventBase | 仅 `rawSocket_` callback/计费 → [`BufferedTransport`](../../thrift/lib/cpp2/transport/core/BufferedTransport.h#L26)；[`RocketServerConnection` 初始化](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp#L131)、[`onEgressBuffered`](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp#L848)、重构路径 [`ConnectionBufferCallback`](../../thrift/lib/cpp2/transport/rocket/server/detail/ConnectionBufferCallback.h#L35) | 不可因无 AsyncSocket 失去发送超时/egress 限制；增加 RTTI 能力接口。验证非 socket 缓冲增长/归零、超限关闭以及 TCP/TLS 原计费来源 |
| M03a / S1→S4 / 连接 EventBase | 无响应分配能力快照 → [`IOBufFactoryProvider`](../../thrift/lib/cpp2/transport/core/ResponseIOBufFactory.h#L29) → [`Cpp2ConnContext`](../../thrift/lib/cpp2/server/Cpp2ConnContext.h#L121) → [`Cpp2RequestContext`](../../thrift/lib/cpp2/server/Cpp2ConnContext.h#L726) | request 可以活得比 transport 久，不能捕获 transport 裸指针；增加上下文字段/引用。验证请求延迟完成、连接先销毁及嵌套请求 |
| M03b / S5 / Handler 完成线程 | 普通堆结果编码 → [`HandlerCallback<T>::doResult`](../../thrift/lib/cpp2/async/processor/HandlerCallback.h#L546) / [`doDone`](../../thrift/lib/cpp2/async/processor/HandlerCallback.cpp#L88) 建立同步 scope，[`serializeResponseImpl`](../../thrift/lib/cpp2/async/processor/GeneratedAsyncProcessorBase.h#L266) 借注册首块并配置 queue factory | 为消除编码后的 staging 必需；线程局部 scope/容量失败是新增维护约束。验证异常恢复、无 factory 回退、容量上界、严格模式失败；不把 stream/异常 payload 自动算作覆盖 |
| M04a / S1、S6 / 连接 EventBase | metadata 默认堆分配 → [`DefaultPayloadSerializerStrategy::packCompact`](../../thrift/lib/cpp2/transport/rocket/payload/DefaultPayloadSerializerStrategy.h#L88) 预估上界，先借一块，再编码；[`RocketThriftRequests`](../../thrift/lib/cpp2/transport/rocket/server/RocketThriftRequests.cpp#L585) 和 [`handleSetupFrame`](../../thrift/lib/cpp2/transport/rocket/server/ThriftRocketServerHandler.cpp#L361) 传 factory | 仅改 response body 会留下 metadata 复制；新增 size pass，但防止 QueueAppender 慢路径绕过工厂。验证 setup/正常响应头、零长度 metadata 与足够 headroom |
| M04b / S6、S8 / 连接 EventBase | 原 `Frame::serialize()` 默认分配 → [`sendPayload/sendError/...`](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp#L919) 显式传 factory；重构版 [`sendPayload`](../../thrift/lib/cpp2/transport/rocket/server/RefactoredRocketServerConnection.cpp#L535) 有 factory 时走 WriteBatcher | control/error/keepalive 也需要注册源；重构实现暂绕过 OutgoingFrameHandler，可能改变批处理成本。验证两种 server 路径，不能只验证成功 unary |
| M05 / S8 / 连接 EventBase | 关闭时总尝试编码连接错误帧 → [`RocketServerConnection::close`](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp#L647) 对注册 factory 的可选通知检查状态并只捕获 `bad_alloc` | 槽耗尽/peer close 后仍须完成 drain；可能省略可选关闭通知。验证 [`RocketShutdownTest`](../../thrift/transport/urma_rpc/RocketShutdownTest.cpp)；普通响应错误不能被吞掉 |
| M06a / S5→S6 / Handler 完成线程 | 无 reply-ready 边界 → [`sendReply`](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp#L210) 写原子 `replyReady`；结构在 [`CallTimestamps`](../../thrift/lib/cpp/server/TServerObserver.h#L118) | 分离业务编码与回复交接；增加对象字段及被采样请求时钟读取。仅 ordinary unary 测到该边界，缺失不能当作零 |
| M06b / S6→S7 / 连接 EventBase | 只有入队/完成 → [`SendCallback::sendSubmitted`](../../thrift/lib/cpp2/async/MessageChannel.h#L54)，两种 server [`flushWrites`](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp#L205) / [`flushWrites`](../../thrift/lib/cpp2/transport/rocket/server/RefactoredRocketServerConnection.cpp#L196)，[`LogRequestSampleCallback`](../../thrift/lib/cpp2/transport/core/ThriftRequest.cpp#L192) 保存当前 batch 快照 | 分离 Rocket 等待与传输完成区间；新增 virtual 改变 C++ ABI。验证并发 batch 回调归属、采样总体、FD 缺失边界；不是 provider post 时刻 |
| L01 / S0、S1 / 冷准备与后台补充 | 每连接重复冷资源成本 → [`ProcessMemoryPool`](https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/ProcessMemoryPool.cpp#L59)、[`NativeProvider::preparePool`](https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/NativeProvider.cpp#L602)、prepared reservoir | 注册和队列预建换取热路径稳定；仍有 hello/bind 及每连接 RX/队列资源。验证预算/缓存命中/容量不足和 cold-vs-prepared 建链，不外推为免建链连接池 |
| L02 / S3、S6 / 各端连接 EventBase | IOBuf 链 → [`FollyTransport::writeChain`](https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/FollyTransport.cpp#L629) 检查 Lease/保留源 → [`Core::pumpSend`](https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.cpp#L674) / [`pumpBulk`](https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.cpp#L881) → [`postBatch`](https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/NativeProvider.cpp#L966) | 批量、选择性 CQE 和 SG 的作用发生在此处，具体条件见设计；减少 WR/post/CQE，不是消除编解码。验证实际批量分布、顺序、信用、提交失败与尾部完成 |
| L03 / S4、S7、S8 / 连接 EventBase + 释放线程 + 退役线程 | [`FollyTransport::drive`](https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/FollyTransport.cpp#L1000) → [`Core::complete`](https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.cpp#L1533) / [`deliver`](https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.cpp#L1621)；[`collectReleased`](https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.cpp#L1312) 与 [`retireResources`](https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.cpp#L1773) | 有界轮询及通知、完成前缀、跨线程归还与设备安全销毁；用 CPU/预留容量换低等待。验证最后引用、arm/recheck、超时取消、错误完成和 quarantine 可见性 |
| B01 / 所有场景之前 / 构建阶段 | [`THRIFT_URMA`](../../CMakeLists.txt#L88) 可选；[`UrmaLab 0.3.0 EXACT`](../../thrift/transport/urmalab/CMakeLists.txt#L24) 安装消费；[`thriftcpp2` atomic 链接](../../thrift/lib/cpp2/CMakeLists.txt#L493) | 不运行任何 RPC；保障头/库及 target 一致，避免复制独立实现。验证 TCP-only、安装消费、源码开发模式；不能据此宣称新制品设备性能等价 |

M03/M04/M06 的支持性声明同样属于修改：[`RocketServerConnection.h`](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.h#L228)、[`RefactoredRocketServerConnection.h`](../../thrift/lib/cpp2/transport/rocket/server/RefactoredRocketServerConnection.h#L284) 保留工厂，[`ThriftRequest.h`](../../thrift/lib/cpp2/transport/core/ThriftRequest.h#L160) 声明测点；[`PayloadSerializer`](../../thrift/lib/cpp2/transport/rocket/payload/PayloadSerializer.h#L180)、[`PayloadSerializerStrategy`](../../thrift/lib/cpp2/transport/rocket/payload/PayloadSerializerStrategy.h#L64)、[`ChecksumPayloadSerializerStrategy`](../../thrift/lib/cpp2/transport/rocket/payload/ChecksumPayloadSerializerStrategy.h#L85)、[`CustomCompressionPayloadSerializerStrategy`](../../thrift/lib/cpp2/transport/rocket/payload/CustomCompressionPayloadSerializerStrategy.h#L93) 转发工厂；重构 setup 的 [`RocketSetupProcessor`](../../thrift/lib/cpp2/transport/rocket/server/detail/RocketSetupProcessor.cpp#L407) 同步接线。这些转发不证明压缩后的 payload 已完成注册分配接线。

性能采集是旁路而非传输步骤：[`ServerStageProfile`](../../thrift/benchmark/transport_lab/ServerStageProfile.h) 消费 M06 与原 observer 测点，[`stage_evidence.py`](../../tools/fbthrift-lab/stage_evidence.py) 检查区间完整性，[`host_agent.py`](../../tools/fbthrift-lab/host_agent.py#L549) 驱动系统 perf/BPF。它们关联 S2–S7 的观测，但不进入无采样业务执行路径；统计实现和采样开销仍需独立验证。基准的 CPU/EventBase 方法及客户端补发属于应用测试代码，不是为 URMA 新增的 RPC 调度机制。

当前无需更改 IDL 编译器模板、Rocket framing 的基本编码格式或 Folly `AsyncTransport` 的虚表来实现传输。`IOBufFactory`、客户端序列化入口、Rocket `Frame::serialize(factory)` 已存在于对照原生源码；本工程新增的是服务端传播和调用接线。不能把复用上游能力统计为新发明的接口。

## 3. M01：连接工厂与路由（S1）

源码：[TransportFactory.h](../../thrift/transport/urma_rpc/TransportFactory.h)、[TransportFactory.cpp](../../thrift/transport/urma_rpc/TransportFactory.cpp)、[UrmaAsyncTransport.h](../../thrift/transport/urmalab/UrmaAsyncTransport.h)。

| 函数/类 | 修改原因 | 输入→处理→输出 | 替代方案及代价 |
|---|---|---|---|
| `urma_rpc::connect` | 普通 TCP connect 不创建 Jetty、注册区和远端访问约定 | Options/address → 准备 + hello + connect → Future AsyncTransport | 用独立端口/control service；仍需可靠交换和失败清理 |
| `RoutingHandler::canAcceptConnection` | 现有监听入口需区分 Rocket/TLS/URMA hello | 首 13 字节 → magic 判断 → 对应 handler | 固定 URMA 专用 listener；不消除协议版本协商 |
| `Handshake::prepare/bindPeer` | 注册、导入和队列操作可阻塞 | setup executor → 库冷操作 → EventBase 接回 | 在 EventBase 同步创建更简单，但引入所有连接的尾延迟风险 |
| `Handshake::establish` | 成功后必须进入现有 Wangle/Rocket 生命周期 | Core + 退役槽 → transport → RocketRoutingHandler | 自己重写 Rocket server/session 会扩大侵入和维护范围 |
| `UrmaAsyncTransport` | 将不依赖 Thrift 的库映射到框架能力 | FollyTransport → Buffer/IOBuf factory + `rs` | 在独立库直接依赖 Thrift 将破坏组件复用边界 |

```cpp
// establish 的关键异常安全顺序，伪代码。
storage = allocate_transport_storage();        // 先允许分配失败
slot = exchange(prepared.retirement_slot, {}); // 再交接预留退役容量
transport = construct_in(storage, move(core), slot);
route_to_rocket(move(transport));
// 失败由仍持有Core/slot的对象进入退役；不直接unregister。
```

侵入范围：新增构建目标与 runtime 配置；不改应用方法签名。运行行为变化：URMA connect 是多阶段异步操作；不支持在错误后透明重放到 TCP。当前 encrypted routing 返回 false，URMA 数据通路不继承 TCP/TLS 加密。上游提交需显式限定为实验性明文设备传输，不能用 `rs` 协议名称暗示 TLS 等价。

## 4. M02：脱离 AsyncSocket 的缓冲计费（S1/S6/S7/S8）

原 server 代码从 `rawSocket_` 注册 BufferCallback、设置发送超时、查询 buffered bytes、触发 egress 限制。URMA 的底层不是 AsyncSocket；仅让 `getUnderlyingTransport<AsyncSocket>()` 返回空会漏计费或在回调路径解引用空指针。

源码：[BufferedTransport.h](../../thrift/lib/cpp2/transport/core/BufferedTransport.h)、[RocketServerConnection.cpp](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp)、[RefactoredRocketServerConnection.cpp](../../thrift/lib/cpp2/transport/rocket/server/RefactoredRocketServerConnection.cpp)、[ConnectionBufferCallback.h](../../thrift/lib/cpp2/transport/rocket/server/detail/ConnectionBufferCallback.h)。

```cpp
void setTransportBufferCallback(AsyncTransport& t, BufferCallback* cb) {
  if (auto* capability = dynamic_cast<BufferedTransport*>(&t))
    capability->setBufferCallback(cb);
  else if (auto* socket = t.getUnderlyingTransport<AsyncSocket>())
    socket->setBufferCallback(cb);
}

AsyncTransport& getEgressAccountingTransport(AsyncTransport& t) {
  if (auto* socket = t.getUnderlyingTransport<AsyncSocket>()) return *socket;
  return t;
}
```

| 改动 | 为什么保留 TCP 分支 | 对抽象的影响 |
|---|---|---|
| 可选 `BufferedTransport` 能力 | 保持 TCP/TLS 原缓冲观测来源 | 新增 Thrift 层 RTTI 能力发现，不改 Folly vtable |
| `getEgressAccountingTransport` | TLS wrapper 与 underlying socket 计费不能随意混用 | 非 socket transport 对 retained bytes 承担同等约定 |
| 通用 send timeout 与 closeNow | 不能因没有 rawSocket 而失去资源限制 | 传输实现必须让超时、失败与取消回调一致 |

可替代方案是推动 Folly 将注册 BufferCallback 提升为 AsyncTransport 标准接口；这需要独立上游 API/ABI 审阅。当前能力接口减小 Folly 侵入，但产生一个需要长期测试的旁路接口。

## 5. M03/M04：直接序列化到注册输出（S1/S4/S5/S6）

### 5.1 客户端复用已有插点

```cpp
// benchmark/client.cpp 真实接入结构；省略错误检查。
auto transport = urma_rpc::connect(eventBase, address, options).getVia(&eventBase);
GeneratedAsyncClient::Options clientOptions;
clientOptions.setIOBufFactory(urma_transport->makeIOBufFactory());
auto channel = RocketClientChannel::newChannel(std::move(transport));
// 将clientOptions传给生成客户端；由原有RequestChannel/Rocket代码使用factory。
```

来源：[client.cpp](../../thrift/benchmark/transport_lab/client.cpp)、[preprocessSendT](../../thrift/lib/cpp2/async/RequestChannel.h)、[RocketClientChannelBase](../../thrift/lib/cpp2/async/RocketClientChannelBase.cpp)。仅创建 URMA transport 不能自动保证所有客户端编码都进入注册区；应用需传入 factory，严格模式会暴露漏接路径。

### 5.2 服务端新增跨线程工厂传播

```mermaid
sequenceDiagram
  participant T as transport与连接EventBase
  participant X as Cpp2ConnContext/RequestContext
  participant W as HandlerCallback执行线程
  participant G as GeneratedAsyncProcessorBase
  T->>X: 快照shared_ptr IOBufFactory
  X->>W: 请求保留factory，独立于transport裸指针
  W->>G: ScopedResponseIOBufFactory包围同步编码
  G->>G: factory(headroom + size)，设置queue factory
  G-->>W: 注册SerializedResponse
  W-->>T: sendReply，可能经应答队列
  T->>T: 元数据和帧同样使用factory
```

| 文件/函数 | 修改 | 必须保留的约束 |
|---|---|---|
| [ResponseIOBufFactory.h](../../thrift/lib/cpp2/transport/core/ResponseIOBufFactory.h) | `IOBufFactoryProvider` 与线程局部 scope | 工厂拥有资源，不捕获 transport 裸指针；嵌套/异常后恢复；不跨异步挂起 |
| [Cpp2ConnContext.h](../../thrift/lib/cpp2/server/Cpp2ConnContext.h) | connection/request 保存工厂快照 | handler 可晚于连接关闭；不能临时回查已销毁的 transport |
| [HandlerCallback.h](../../thrift/lib/cpp2/async/processor/HandlerCallback.h)、[HandlerCallback.cpp](../../thrift/lib/cpp2/async/processor/HandlerCallback.cpp) | `doResult/doDone` 包围同步生成编码 | scoped 分配环境仅在序列化调用有效 |
| [GeneratedAsyncProcessorBase.h](../../thrift/lib/cpp2/async/processor/GeneratedAsyncProcessorBase.h) | 首块及 queue 使用工厂，保留 128B headroom | 无 factory 时原 heap 路径；不能在耗尽时偷偷换 allocator |
| [DefaultPayloadSerializerStrategy.h](../../thrift/lib/cpp2/transport/rocket/payload/DefaultPayloadSerializerStrategy.h) | `packCompact(data, factory)`，预计算 metadata 上界并一次借出 | 固定 Folly 的 QueueAppender 慢路径可能绕过 queue factory，必须覆盖真实分配点 |
| [PayloadSerializer.h](../../thrift/lib/cpp2/transport/rocket/payload/PayloadSerializer.h) 及三个 strategy 包装 | 向下传 factory | 所有策略签名保持一致；默认参数保留旧调用源码兼容 |
| [RocketThriftRequests.cpp](../../thrift/lib/cpp2/transport/rocket/server/RocketThriftRequests.cpp)、[ThriftRocketServerHandler.cpp](../../thrift/lib/cpp2/transport/rocket/server/ThriftRocketServerHandler.cpp)、[RocketSetupProcessor.cpp](../../thrift/lib/cpp2/transport/rocket/server/detail/RocketSetupProcessor.cpp) | 业务响应、setup metadata 带入工厂 | setup/control 也是严格零 staging 路径的一部分 |
| 两种 RocketServerConnection 实现 | response/error/requestN/cancel/metadata 的 framing 使用工厂；旧实现 `handleFrame` 的 keepalive 回写也显式传入 | 各控制帧入口逐一核查；重构 handler 的路径不能由旧实现外推 |

这组修改对“能传 RPC”不是绝对必要：非严格适配器可以先复制到注册 TX。对“编码后不再搬运”的目标则必要；单纯替换 `send()` 无法消除已有普通堆输出。

**抽象代价**：新增请求上下文成员、响应序列化的隐式线程局部环境、注册工厂容量错误。公开类布局改变，相关 C++ 消费者必须重新编译。未来可将 allocator 显式传入生成编码 API 来去掉线程局部状态，但会扩大模板/生成接口修改；当前方案是可控范围内的折中，不是完全无侵入。

### 5.3 现有旁路与未覆盖能力

`RefactoredRocketServerConnection` 在存在注册 factory 时绕过 `OutgoingFrameHandler`，改用能显式传 factory 的 WriteBatcher 路径。它保留功能通路，但意味着 URMA 与启用该 handler 的 TCP 不一定执行完全相同的上层批处理代码。对比时需固定该开关/记录路径；上游化可为 OutgoingFrameHandler 显式增加 allocator 约定，不能直接删除条件后宣称零 staging 保持。

当前工厂保障范围是无压缩普通 unary 成功响应及 initial metadata。`HandlerCallbackBase::exception` / `ep_` 不进入上述同步 scope；异常 payload、stream/sink 后续消息、压缩输出未完整接线或验证。产生未注册 buffer 时，strict 模式的拒绝是预期保护，不能记为业务用例通过。交互对象、FD-bearing Rocket 帧与具体业务 `IOBuf` 字段也须独立验证；当前 `sendSubmitted` 不覆盖 FD 分段写，URMA 字节流约定不包含 Unix FD 传递，TLS 数据通路未交付。

`DefaultPayloadSerializerStrategy.cpp::makePayloadWithHeadroom` 仍可能通过 `IOBuf::advance()` 移动已编码 metadata，使其贴近 body；该小块 `memmove` 未消除。普通 string 的 size pass 包含 payload 字节；大的 IOBuf 字段可能只计算长度字段再附加共享链。设置 factory 不会把这些已有 backing 自动变成独占注册区。固定槽要容纳编码上界、128B headroom 与 framing；`slotBytes == bodyBytes` 不能作为足够容量的判据。

## 6. M05/L03：关闭通知、引用与退役（S8）

`RocketServerConnection::close()` 原本会继续编码一个连接级错误帧。注册 allocator 在正常 peer close 时也可能已停止接纳 TX，或已经耗尽槽位。因此当前只对**可选连接关闭通知**使用受限的 best-effort 处理：有 factory 时先检查 transport 状态，对 `bad_alloc` 完成 drain；普通响应、控制消息和其他异常不会被统一吞掉。无 factory 的 TCP 路径保留原 half-close/backpressure 行为。

修改源码：[RocketServerConnection::close](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp)。对应专门用例：[RocketShutdownTest.cpp](../../thrift/transport/urma_rpc/RocketShutdownTest.cpp)。两个 server connection 实现不是逐行对称；重构版本的关闭路径须按其自身状态机继续回归，不能由一套用例外推全部场景。

```cpp
// 不变式，适用于当前库和未来外部缓冲扩展。
if (request_cancelled) notify_user_once();
if (!device_safe) retain_source_and_target();
if (provider_submission_uncertain) never_replay();
if (device_safe && application_refs == 0) return_capacity();
```

后台退役由 [Core::retireResources / RetirementService][core] 与 [NativeProvider::retire][native] 实现；不再留在 fbthrift 私有库。已预留 retirement slot 才允许连接进入活动状态；资源销毁不占 EventBase 的时延预算。隔离内存是错误情况下保正确性的成本，必须暴露 quarantine/retire pending 计数，不可隐藏为稳定内存利用率。

## 7. M06：排队和完成观察的测量边界（S5/S6/S7）

| 修改 | 语义 | 不代表什么 | 维护影响 |
|---|---|---|---|
| `CallTimestamps::replyReady` | 普通 unary payload 准备完，准备直接发送或发布到应答队列之前 | handler 结束的全部路径；设备可发送时刻 | 原子快照避免 CPU 编码与 IO timeout 读取并发；增加对象字段 |
| `SendCallback::sendSubmitted()` | 含该请求的完整非 FD Rocket batch 即将交给 AsyncTransport | provider post 开始、DMA 开始或线上的时刻 | 新增 virtual，改变该 C++ ABI；默认 no-op 保留源码调用兼容 |
| `LogRequestSampleCallback::sendSubmitted()` | 只更新被采样请求的 IO 私有日志快照 | 全请求采集；其他路径的零值不能当 0µs | 仅采样增加时钟读取，仍需报告采样开销 |
| `RocketServerConnection::flushWrites` 及重构版本 | 对当前 batch 的 callbacks 发通知 | inflight 队首一定是本批 | 避免多个 pending batch 时误归属 |

源码：[TServerObserver.h](../../thrift/lib/cpp/server/TServerObserver.h)、[HandlerCallbackBase.cpp](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp)、[MessageChannel.h](../../thrift/lib/cpp2/async/MessageChannel.h)、[ThriftRequest.cpp](../../thrift/lib/cpp2/transport/core/ThriftRequest.cpp)。

```cpp
// 仅同一请求、同一时钟、实际存在的边界可相减。
reply_handoff = processEnd - replyReady;
rocket_batch_wait = writeSubmitted - writeBegin;
transport_completion_interval = writeEnd - writeSubmitted;
// 后者包含设备操作、CQ观察和回调安排，不能直接命名“网络时延”。
```

`processEnd/writeBegin` 的原有定义和样本总体仍需共同检查；父子区间不能相加，缺失边界不能用不同实验均值补齐。性能分析展示实际可计算区间和未解释部分。

## 8. L01–L03：独立库中的性能修改、代价与验证

这些实现已由 fbthrift 拆出。源代码位置固定在 [Core][core]、[FollyTransport][folly]、[NativeProvider][native]、[ProcessMemoryPool][pool]；业务框架不应再次复制一份。

| 机制 / 场景位置 | 消除/降低的成本 | 保持正确性所需条件 | 代价与未覆盖范围 |
|---|---|---|---|
| L02/L03，S3/S6/S7：TX/RX post 批量 | 每 WR 的 provider 入口与设备提交成本 | 整批结果与不确定提交保留；不延迟等待凑批 | 配置批量不等于实际批量；部分负载常为小批 |
| L02/L03，S3/S6→S7：选择性发送完成、尾 signaled | CQE 和完成处理次数 | 有序成功前缀证明；错误不放大；批尾必须完成 | 不能无限等待后来请求来释放已提交源 |
| L02，S3/S6：SEND gather 1..12 | 多个已就绪 Part 的 WR 数 | 同一次 write、连续字节、同注册 arena | 不是任意对象 SG；大 SGE 本身有构造和设备成本 |
| L02/L03，S4/S7→S3/S6：CQ callback 内写聚合 | 多个完成回调各自立即 pump 的重复成本 | 不跨同步批次、不改变流顺序/信用 | 可能改变实际聚集，需记录 WR/post 分布 |
| L03，S4/S7：active/busy/adaptive | 空闲等待与完成观察迟滞 | 每次推进有界、arm 后重查、下轮让出 | CPU/功耗、调度公平性和尾延迟取舍 |
| L03，S4/S7：共享 timer + 到期续跑 | 每连接 timerfd_settime/read 和重复唤醒 | 最早绝对 deadline、有界派发、不漏到期任务 | 一条 owner 队列，不能认为共享 CQ；dispatch 参数改变尾部 |
| L03，S7：RX 释放批次唤醒合并 | 每次跨线程释放的 eventfd 开销 | 发布/arm/最终重查顺序必须保留 | 原子协议不可用普通 store 替代 |
| L01/L02，S0→S3/S6：总 Part 描述符池 | `maxWrites × maxParts` 元数据放大 | 真实 TX Lease 和有界描述符总量一致 | 外部共享对象接口不能沿用该证明，需独立 admission |
| L02/L03，S3/S4/S6/S7：仅初始化已用 WR/SGE/CQE 区间 | 小包空 poll 和小批次的 memset/cache 成本 | provider 填满返回前缀；保留 SDK reserved 字段初始化 | 不得以“性能”为由让 SDK 读取未初始化字段 |
| L01，S0/S1：进程池、import cache、prepared pool | 每连接重复映射/注册和冷资源创建 | 设备/NUMA/权限域一致，RX 信用独占，退役后再复用 | 短连接仍有 hello/bind；RX窗口与队列仍按连接增长 |

收益只能引用对应负载、配置、版本和观测窗口。已确认描述符改动每端约减少 256MiB；共享 timer 的特定 SEND64B/C64/K4 对照显示系统态成本下降。这些证据不证明库化后任意配置的加速。当前小包用户态 CPU 和 EventBase 方法退化仍是公开缺陷，见[性能分析](performance.md)。

## 9. RDMA 与 URMA：哪些修改是共同要求

比较对象必须先固定：

```text
A. 直接 ibverbs/rdma-core：应用拥有QP、CQ、MR和完成约定。
B. socket兼容层：中间层实现socket字节流/就绪语义，应用仍调用socket接口。
C. 本实现：URMA Core拥有流/信用，FollyTransport直接推进CQ，不模拟POSIX socket。
```

不能将 B 隐藏的工作解释成 A 没有该工作。以下 RDMA 列是参考语义比较，不宣称本工程已经实现/测试 verbs 后端。

| 问题 | 直接 RDMA 同样需要 | 当前 URMA 的具体实现/差异 | 对 fbthrift 的结论 |
|---|---|---|---|
| M03/M04，S2/S5/S6：编码输出可被设备直接访问 | 普通 MR/SGE 路径需注册及保持内存；inline 有特定例外 | segment + Lease + IOBufFactory | 响应工厂不是 URMA 专属需求；socket兼容层若自行复制则可隐藏，但不满足直接编码目标 |
| L03，S4/S7：完成事件与 CQE 区别 | completion channel get/ack、notify、poll 都是独立操作 | JFCE wait/ack、JFC rearm/poll | EventBase不能将通知当payload，也不能用EPOLLOUT代表信用；两者都需正确驱动 |
| L02/L03，S3/S6/S7：批量/选择性完成 | WR 链和 signaled 标志，需要完成及寿命策略 | URMA WR 的 complete_enable/order/fence字段由provider构造 | 通用批量策略位于Core；原生描述符差异位于provider |
| M01/L01，S1：远端地址访问 | MR的远端地址/rkey与连接状态需交换 | Jetty/token/EID/UASID、segment描述、poolEpoch/window | 控制面字段不同，但都不能不协商就访问未知目的地址 |
| M05/L03，S8：应用取消和关闭 | 不代表NIC已停止访问；需flush/销毁与引用管理 | peer quiescence、JFCE ACK、unbind/delete/unimport/unregister | 后台退役是共同资源问题；调用顺序和SDK返回证明具体化 |
| L02，S3/S6：单次批量 post 失败 | `ibv_post_send` 文档给出首个失败 WR；可基于其严格约定处理前缀 | 本URMA provider未把bad_wr当可移植接受前缀收据，失败整批Uncertain | 不自动复用verbs前缀假设；这是当前provider约定限制，不是所有URMA设备永远不能改进 |
| L01，S1/S8：导入远端内存 | 经典verbs WR使用remote_addr/rkey，通常无对应逐远端MR的import_seg对象 | URMA显式import/unimport segment与target jetty，可能有缓存/销毁成本 | 这部分资源管理是当前URMA API的明确差异，应独立测建链和全互连规模 |
| L01，S0/S1：bonding和传输路径 | 取决于具体RDMA provider与设备能力 | 当前CTP/RTP配置、EID、priority、standalone-iodie及JFCE内部路径需核验 | 不能从另一个provider的中断/重试含义推定当前设备行为 |

RTP/CTP 是当前 SDK 的传输路径类型配置，分别使用 `tpType=0/1`。实际设备支持以 `NativeProvider` 能力与优先级映射校验为准，不以名称推断硬件实现。

RDMA 依据为 rdma-core 的原始接口文档：[ibv_post_send](https://github.com/linux-rdma/rdma-core/blob/master/libibverbs/man/ibv_post_send.3)（链式提交、失败位置和缓冲复用）、[ibv_get_cq_event](https://github.com/linux-rdma/rdma-core/blob/master/libibverbs/man/ibv_get_cq_event.3)（通知确认、重启通知与空 CQ 事件）、[ibv_reg_mr](https://github.com/linux-rdma/rdma-core/blob/master/libibverbs/man/ibv_reg_mr.3)（MR 权限和 lkey/rkey）。URMA 判断来自当前固定 provider 源码，未把未验证的厂商实现特征当成标准保证。

因此，“哪些 RDMA 不需要改而 URMA 需要改”的准确范围是**特定后端资源/API 的差异**，不是 RPC 序列化、生命周期、背压等问题的有无。若比较 socket兼容实现，应同时计入其内部复制、内存池、通知与连接成本，再讨论应用修改量。

## 10. ABI、北向接口和维护负担

| 边界 | 当前变化/保持 | 发布要求 |
|---|---|---|
| IDL / 业务方法签名 | 当前 unary 注册输出不要求改IDL；已有测试服务只是benchmark业务 | 服务语义回归；不能外推全部业务字段都零复制 |
| Rocket wire | 保留原帧；底层URMARPC3/Endpoint是独立传输协议 | 对端模式/版本严格检查；不宣称与TCP直接互通 |
| Folly AsyncTransport ABI | 本仓未修改其虚表 | 固定兼容Folly构建，薄绑定使用可选能力 |
| Thrift C++ ABI | 请求/连接context增加字段；SendCallback增加virtual；observer字段变化 | 重编相关库和应用；不能替换so后声称二进制兼容 |
| 独立C++ SDK | `UrmaLab 0.3.0/ABI3`，安装库/头一起固定 | 安装消费测试；私有lib路径与制品身份 |
| transport和应用生命周期 | Core单owner，工厂可跨CPU线程借槽，RX可跨线程释放 | 引用、线程迁移、timeout、异常、退役测试 |
| 新Rocket server实现演进 | allocator旁路与缓冲能力在两个server实现均须维护 | 升级时按函数差异复审，不能仅成功编译 |

需要后续贡献上游的候选可分为：通用缓冲/分配能力、采样边界、可选URMA绑定、独立库依赖与构建修复、benchmark。将这些边界写清有利于审阅，但本文件不宣称已有上游认可或稳定 ABI 承诺。

## 11. B01：构建及可维护性修改

| 位置 | 行为 | 与URMA的关系 |
|---|---|---|
| [根CMake](../../CMakeLists.txt#L87)、[cpp2 CMake](../../thrift/lib/cpp2/CMakeLists.txt#L493) | 新实验选项、测试注册、Linux `libatomic` 链接；benchmark 所需 test 子目录构建 | 可选功能；TCP-only 不加载 SDK。atomic/benchmark 修复不是 URMA 协议专属需求 |
| [绑定CMake](../../thrift/transport/urmalab/CMakeLists.txt) | 精确安装包版本；显式源码开发模式 | 独立交付，消除fbthrift私有传输实现 |
| [FollyNoLiburing.h](../../thrift/cmake/FollyNoLiburing.h) | 显式禁用LibUring时使源码编译特征与CMake发现一致 | 构建兼容修复，不是URMA传输原理所需；限定构建树，避免错误安装特征 |
| 根CMake的fmt处理 | 在当前目录解析被依赖引入的fmt target | 构建作用域修复，不是性能收益 |
| [transport_lab](../../thrift/benchmark/transport_lab/CMakeLists.txt) | 同一服务的TCP/URMA、CPU/EventBase方法和软件测试 | 对照基础，不属于生产IDL要求 |

构建命令、在线/离线依赖及客户端/服务端配置见[开发者指南](developer-guide.md)和[配置](configuration.md)。运行期实际加载库路径、头文件身份、二进制 hash 应随每次实验输出；它们是防止混用制品的工程信息，不能替代功能和性能证据。

## 12. 尚需验证或修改的明确事项

| 项目 | 当前判断 | 下一步所需修改/验证 |
|---|---|---|
| 库化后的硬件行为与性能 | 源/安装消费软件测试通过；未形成新硬件性能等价结论 | 同设备、同配置、同负载复核，不挪用旧制品结果 |
| 小包用户态CPU与EventBase方法退化 | 已知缺陷；严格性能目标未满足 | 按提交前/提交后、CQ poll/provider/序列化分项定点归因 |
| 短连接与mesh | prepared pool已实现，已连接session pool未实现 | 建链分项、缓存命中、RX/队列/退役容量；按需设计channel复用 |
| 注册业务源/最终目标 | 当前C++RPC只接受本连接TX Lease | `region/slice/transfer hold`接口、每SGE注册身份、目标授权与安全释放 |
| TLS/认证与FD传递 | 不能从原生TCP支持推出URMA支持 | 独立设计、明确协商/拒绝；不是隐藏fallback |
| stream/sink/interaction与长期可靠性 | 不能用unary吞吐测试验收全部RPC语义 | 选定原生用例+故障注入+长稳，见测试指南 |
| 继续减小框架侵入 | factory scope和OutgoingFrameHandler旁路有维护成本 | 显式allocator传参、统一可选transport能力，保持TCP回归 |

这些事项不是增加旧基线的执行轮次。当前版本可按已知缺陷交付；新开发分支应明确承接未测范围和后续验证责任，而不是在删除执行日志时同时删除限制结论。

[core]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.cpp
[native]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/NativeProvider.cpp
[folly]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/FollyTransport.cpp
[pool]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/ProcessMemoryPool.cpp
