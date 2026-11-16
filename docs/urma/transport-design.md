# fbthrift on URMA：传输、内存与执行设计

本文描述当前实现，并将未实现的接口单独列出。源码基准为 fbthrift `d375dd87a3867676c4c903404e80bfdc895cc8b6` 与独立库 urmalib `ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec`。URMA 后端是可选实验功能；库化后的软件测试结果不能替代目标机硬件验证。

阅读顺序：[原生架构](architecture.md) → 本文 → [修改分析](change-analysis.md) → [性能分析](performance.md)。实际选项和命令分别见[配置](configuration.md)、[开发者指南](developer-guide.md)、[测试设计](testing.md)。

## 1. 设计约束与术语

```cpp
// 应用层继续使用 Thrift IDL、生成代码、Compact/Binary 和 Rocket。
// 替换的是 AsyncTransport 后端及与注册缓冲有关的分配入口。
AsyncTransport = TCP_AsyncSocket | URMA_FollyTransport;

// 三类时间不能合并。
submission_accepted != device_completed;
device_completed != application_consumed;
request_cancelled != memory_safe_to_reuse;
```

| 名称 | 本文含义 |
|---|---|
| EventBase | Folly 的事件循环；连接有一个当前所属的 EventBase 线程 |
| Core | 独立库的有序字节流、信用、提交与完成状态机，不理解 RPC 方法 |
| Provider | Core 到具体 URMA SDK 的接口，负责队列、注册、导入、提交、完成与退役 |
| Jetty / JFR / JFC / JFCE | 当前 SDK 的收发端点、接收队列、完成队列、完成事件通道；`NativeProvider` 使用组合 Jetty 的发送配置，不单独创建一个可供应用操作的 JFS 对象 |
| CQE | 完成队列中的完成记录；JFCE 通知不是 CQE 本身 |
| Lease | 注册槽的所有权句柄，保持其 `Resources` 存活；不是任意地址的注册证明 |
| Part / WR | 一次 Core 写入的一段注册输入 / 一条设备工作请求；一个 RPC 可对应多个 Part/WR，也可与其他 RPC 合入一次 Rocket 写入 |
| 退役 | 停止提交后证明设备不再访问资源，再释放注册、队列和内存；不等于立即析构 |

约束：运行期不临时注册新 payload；容量耗尽必须显式失败或在已配置的有界机制中等待；不确定提交不重放；关闭回调不能提前授权 DMA 内存复用。`strictZeroCopy=false` 允许普通输入搬入注册 TX，故“无 staging”须由配置和计数共同证明。

### 1.1 场景编号与开发模块的对应

全文与[修改分析的场景图](change-analysis.md#scenario-changes)、[开发模块图](change-analysis.md#development-changes)使用相同阶段编号。S3a–S3e 是通用发送流水线；服务端 S6 调用同一流水线。S7 是两端并行发生的传输完成/缓冲归还，不能画成“RPC 响应之后才允许回收请求源”。

| 场景阶段 | 关键输入 → 处理 → 输出 | 开发视图中的实现与精确入口 |
|---|---|---|
| S0 冷准备 | 配置 → arena、注册、队列和描述符预分配 → Prepared Core | `UrmaLab::native/core`；[Native prepare][native-prepare]、[Core 构造][core-construct] |
| S1 建链 | peer Endpoint → import/bind/预投 RX → Ready Core | fbthrift `TransportFactory` 与 `UrmaLab::native`；[建链工厂](../../thrift/transport/urma_rpc/TransportFactory.cpp)、[Native connect][native-connect] |
| S2 客户端编码 | 业务对象、输出工厂 → 协议编码 → 注册 IOBuf | fbthrift 生成客户端与协议编码；[客户端工厂接线](../../thrift/benchmark/transport_lab/client.cpp)、[注册工厂][folly-factory] |
| S3 请求发送 | IOBuf → Rocket 帧 → Part/WR/SGE → SDK 提交 | fbthrift `RocketClient`、`UrmaLab::folly/core/native`；见 §9.1 的 S3a–S3e |
| S4 接收分派 | CQE → 有序 RX Lease → Rocket parser → 方法执行线程 | [Core complete/deliver][core-complete]、[Folly readDone][folly-read] |
| S5 业务与响应编码 | handler 结果 → 注册输出编码 → 应答链 | [响应工厂作用域](../../thrift/lib/cpp2/transport/core/ResponseIOBufFactory.h)、[HandlerCallback](../../thrift/lib/cpp2/async/processor/HandlerCallback.cpp) |
| S6 应答交接与 flush | 应答链 → owner EventBase → WriteBatcher → S3b–S3e | [WriteBatcher::enqueueWrite](../../thrift/lib/cpp2/transport/rocket/server/detail/WriteBatcher.h#L62)、[flushWrites](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp#L205) |
| S7 完成与归还 | 成功 CQE/READ ACK、最后应用引用 → 回调、源释放、RX repost/信用 | [Core complete][core-complete]、[completeBulk][core-complete-bulk]、[repostReleasedSlots][core-repost] |
| S8 关闭退役 | 停止提交 → DMA 安全证明 → 最后引用释放 | [Core retire][core-retire]、[Native retire][native-retire] |

## 2. 逻辑视图：保留 RPC 语义，替换数据传输与缓冲来源

```mermaid
flowchart TB
  A[生成客户端或服务端响应] -->|Compact或Binary编码| B[IOBufFactory借用注册TX槽]
  B --> C[Rocket帧与WriteBatcher]
  C -->|writeChain转移所有权| D[UrmaAsyncTransport薄绑定]
  D --> E[FollyTransport校验链和管理回调]
  E --> F[Core有序流、信用、批量提交]
  F --> G[NativeProvider构造URMA工作请求]
  G -->|SEND或WRITE_IMM或READ| H[对端注册RX窗口]
  H -->|poll_jfc完成| I[对端Core按streamOffset交付]
  I -->|movable IOBuf持有RX Lease| J[Rocket Parser与请求分派]
  J -->|任务提交| K[业务执行器与Handler]
  K -->|应答编码| B
  J -.最后RX引用释放.-> L[发布释放节点]
  L -->|所属EventBase收集| I
```

图中缓冲工厂不改变业务对象的表示。普通 `std::string` 仍写入协议编码，接收端仍可能构造新对象。改变的是“编码后再复制到注册内存”以及适配器接收搬运。

**TCP 对应关系**：`AsyncSocket::writeChain()` 管理内核 socket 写入；本实现由 `FollyTransport::writeChain()` 接管注册链并由 Core/Provider 推进。Rocket 的请求编号、并发流、超时和方法语义仍在框架中。URMA 内部帧的 stream offset、信用和代际属于独立传输协议，不替代 Rocket 帧。

源码：[Thrift 薄绑定](../../thrift/transport/urmalab/UrmaAsyncTransport.h)、[响应分配能力](../../thrift/lib/cpp2/transport/core/ResponseIOBufFactory.h)、[独立 FollyTransport][folly]、[Core][core]。

## 3. 开发视图：独立交付与链接关系

| 模块/目标 | 实际实现 | 应用或库承担的约定 |
|---|---|---|
| `UrmaLab::core` | `Core`、`ArenaMemory`、`ProcessMemoryPool`、`PollingPolicy` | 字节流排序、容量、Lease、设备无关状态机 |
| `UrmaLab::native` | `NativeProvider`、`NativeProcessPool`、`NativePreparedCore` | URMA ABI、设备能力、注册/导入、退役证明 |
| `UrmaLab::folly` | `FollyTransport`、注册 IOBuf、EventBase/JFCE/timer 驱动 | Folly `AsyncTransport`、回调及循环线程约定 |
| fbthrift `UrmaAsyncTransport` | 继承 FollyTransport，并实现 `BufferedTransport`、`IOBufFactoryProvider` | Thrift 能力发现，`rs` Rocket 协议标识 |
| fbthrift `TransportFactory` | `Handshake`、`RoutingHandler`、`Options` | TCP hello 封装、Wangle admission、Rocket 路由、应用配置 |
| fbthrift 生成序列化/响应路径 | `HandlerCallback`、`GeneratedAsyncProcessorBase`、Rocket serializer | 将注册输出工厂带到真正执行编码的线程 |
| benchmark 与诊断工具 | `thrift/benchmark/transport_lab`、`tools` | RPC 负载、阶段观测、两端配置与制品身份 |

`thrift/transport/urmalab/*.h` 中的旧 Core/native 头是转发入口；不能在这里寻找第二份实现。安装库消费使用安装前缀 `URMALIB_PREFIX`。`URMALIB_SOURCE_DIR` 仅用于显式开发构建；CMake 要求 `UrmaLab 0.3.0 EXACT`。

Core/native 可静态或共享链接。Folly 组件必须与实际 Folly target 的链接类型匹配：当前已验证的共享组合是 shared Core/native + static/PIC Folly；不能把同一静态 Folly 同时嵌入独立适配器 so 和应用而重复初始化全局注册项。源码：[绑定 CMake](../../thrift/transport/urmalab/CMakeLists.txt)、[库 CMake][sdk-cmake]。

## 4. 进程视图：线程、交接与阻塞位置

| 执行主体 | 工作 | 可以等待/阻塞的位置 | 不得移入此处的工作 |
|---|---|---|---|
| setup executor / prepared refill worker | 分配、预触页、注册、创建队列、import/bind、初始 RX post | SDK 冷操作、准备队列等待；影响建链时延 | 不在每个 RPC 上重复 |
| 连接 EventBase 线程 | Rocket parser、Core progress、CQE、post、定时器、IO 回调 | 事件循环空闲等待；provider 调用本身仍需测开销 | 注册、资源销毁、等待后台线程 join |
| CPU executor | handler、普通响应编码 | CPU 调度、业务同步/锁；具体由应用决定 | 直接操作该连接 Core/Provider |
| 任意持有 IOBuf 的应用线程 | 读取业务视图、释放 Lease | 池借还涉及原子操作；不是设备同步等待 | 直接 repost RX、修改 owner-only 状态 |
| RetirementService 工作线程 | 通知/CQ/flush、停止、解除绑定、销毁、释放 | SDK 调用及等待远端静默/最后引用 | 阻塞连接 EventBase |

响应编码工厂的 `shared_ptr` 从连接快照到请求上下文，拥有分配资源，不拥有裸 transport 指针。它可在 CPU executor 上借 TX 槽。`ScopedResponseIOBufFactory` 的线程局部作用域只包围同步编码调用，不能跨 `co_await`、线程派发或 `sendReply()`。

```cpp
// HandlerCallback<T>::doResult()，省略错误处理。
auto response = [&] {
  ScopedResponseIOBufFactory scope(request->getResponseIOBufFactory());
  return generated_serialize(value);  // 当前线程直接写入注册输出
}();
sendReply(std::move(response));       // 可交给所属 EventBase

// FollyTransport::writeChain() / Core::writeInput()，概念流程。
assert(on_owner_event_base());
validate_flags_and_bounded_descriptors();
leases = take_exclusive_registered_chain();
core.writeInput(leases, completion);  // 消耗输入；回调可能同步发生
scheduleProgress();
```

RX 最后引用释放通过 MPSC 释放链发布给 owner；`eventfd` 只用于该用户态释放通知。`Core::ProgressBatch` 在一轮有界推进期间合并唤醒，在准备休眠前重新检查释放链。它不是“所有线程直接调用设备 repost”。见 [Core::Lease::reset / beginProgressBatch / endProgressBatch][core]。

## 5. 部署视图：控制连接与数据设备

```mermaid
flowchart LR
  subgraph C[客户端进程]
    CA[生成Client与Rocket]
    CE[EventBase和Core]
    CM[预注册TX与RX窗口]
    CA --> CE
    CE --> CM
  end
  subgraph S[服务端进程]
    SA[ThriftServer和Handler]
    SE[EventBase和Core]
    SM[预注册TX与RX窗口]
    SE --> SA
    SE --> SM
  end
  CE -.TCP建链和176字节hello.-> SE
  CM -->|UB设备数据传输| SM
  SM -->|响应和信用控制| CM
```

每端预先确定 device、EID index、RTP/CTP、priority、bonding policy、内存页型和 NUMA 放置。设备和 host CPU 的“最近 NUMA”必须实测或读取拓扑，不能仅凭绑核节点推定。

TCP hello 结束后关闭该 socket，RPC 数据没有自动回退 TCP。当前 URMA routing handler 不接收加密连接；不能把原 TCP/TLS 的认证、加密能力等同于此 URMA 通路。保留 TCP/TLS listener 可以提供并存路径，但不是同一请求失败后的重放机制。

## 6. 场景视图一：建链、预准备与短连接

```mermaid
sequenceDiagram
  participant C as 客户端EventBase
  participant CC as 客户端setup线程
  participant S as 服务端EventBase
  participant SC as 服务端setup线程
  C->>CC: makePreparedCore或preparedPool.take
  CC-->>C: Core、Endpoint、退役预留容量
  C->>S: TCP connect；URMARPC3 magic + Endpoint
  S->>SC: prepare；Core.connect(clientEndpoint)
  SC->>SC: 校验、import/bind、预投RX
  SC-->>S: 已连接Core
  S-->>C: URMARPC3 magic + serverEndpoint
  S->>S: establish；构造transport；Rocket路由
  C->>CC: Core.connect(serverEndpoint)
  CC->>CC: 校验、import/bind、预投RX
  CC-->>C: 已连接Core
  C->>C: establish；Future返回AsyncTransport
  Note over C,S: 两端关闭控制socket；后续传输走URMA
```

源码：[Handshake::prepare / bindPeer / establish](../../thrift/transport/urma_rpc/TransportFactory.cpp)、[makePreparedCore][prepared]、[Native::connect][native]、[Core::connect][core]。

### 6.1 hello 中实际交换什么

外层 magic 16 字节；内部 `Endpoint` 固定 160 字节，显式网络字节序，不直接传 native struct 或进程指针。hello 是当前实现的 176 字节应用记录，不含 TCP/IP 头，也不代表总建链通信量。

| Endpoint 内容 | 用途 |
|---|---|
| magic/version，Jetty EID/UASID/id，token | 识别版本与导入/绑定远端端点 |
| slotBytes、rxSlots、txSlots、wire header size、sendChunkBytes | 校验容量及双方数据分片约定 |
| transferMode、tpType、priority | 模式与设备路径参数；当前逐连接选定 SEND/WRITE_IMM/READ |
| session、poolEpoch | 区分连接会话和池代际，拒绝陈旧/跨会话引用 |
| 导出的 segment EID/UASID/VA/length/attributes/token | WRITE/READ 的远端访问描述；SEND 不导入远端数据段 |
| stride、receiveWindowOffset、receiveWindowBytes | 将当前连接限制到已承诺的 RX 窗口；范围检查属于软件协议 |

当前没有每次连接另发“查询 pool id → 获取 segment”的往返；hello 内联需要的描述。**导入缓存不消除首次 import，也不把 N 个不同 peer 的导入缩为常数。** 全互连的全局 peer 关系仍可达 O(N²)。

### 6.2 prepared resource pool 与已连接会话池

```cpp
// 当前 PreparedReservoir：一次性未绑定资源。
prepared = pool.take();       // 有界；未命中不在调用点偷偷冷创建
prepared.core.connect(peer); // 仍需hello、import/bind、初始RX post
transport = handoff(prepared);
pool.refill_async();

// 未实现：已连接 Rocket channel 的复用池。
channel = connected_channel_pool.checkout(peer, security_profile, limits);
// 只有复用仍存活的会话，才可能避开该次握手与bind。
```

Prepared 命中减少分配/注册/创建成本，但不能命名为“池内免建链”。真正会话池还需健康检查、请求隔离、超时/取消代际、空闲回收、并发流配额和服务发现失效策略。优先复用 Rocket 既有多路复用连接；不能为每次 RPC 新建物理 URMA 连接而期待资源预热消除全部成本。

### 6.3 建链 IPO

| Input | Process | Output / failure |
|---|---|---|
| `Options`、设备/权限域、容量 | validate → reserve retirement → prepared checkout/cold prepare | Prepared Core；容量或 SDK 错误显式返回 |
| peer Endpoint | 校验模式/尺寸/代际 → import → bind → RX batch post | Ready Core；错误进入关闭/后台退役 |
| Ready Core、EventBase、Wangle worker | 分配 transport storage → 交接 Core 和退役槽 → Rocket 路由 | AsyncTransport；worker stopping/构造失败不泄漏预留容量 |

建链时间模型应分别测 `prepare_wait + prepare + tcp_connect + hello + import_bind_rxpost + owner_handoff`，不能把“prepare pool 命中”推导为整体短连接性能已收敛。

## 7. 场景视图二：一次普通 unary RPC

```mermaid
sequenceDiagram
  participant A as 客户端调用线程
  participant C as 客户端EventBase
  participant U as URMA设备和两端Core
  participant S as 服务端EventBase
  participant W as 服务端CPU执行器
  A->>C: S2 异步请求；注册输出编码
  C->>C: S3a Rocket framing与flush
  C->>U: S3b-e writeChain、Part/WR/SGE、post
  par 请求接收与业务推进
    U-->>S: S4 RX CQE；按offset交付Lease
    S->>S: Rocket解析；方法查找
    S->>W: 发布请求任务
    W->>W: S5 decode、handler、注册响应编码
    W->>S: S6 发布应答；replyReady
    S->>S: framing、WriteBatcher；sendSubmitted
    S->>U: S6复用S3b-e提交响应
    U-->>C: S4 RX CQE；解析响应
    C-->>A: Future或用户回调完成
  and 本地传输完成与缓冲归还
    U-->>C: S7 请求TX完成条件满足；READ含ACK
    C->>C: 释放已安全完成的请求TX Lease
    U-->>S: S7 响应TX完成条件满足；READ含ACK
    S->>S: 释放已安全完成的响应TX Lease
  end
  Note over C,W: RX最后引用释放另行发布；S7 owner负责repost或信用归还
```


同步客户端可能在调用线程等待 Future；传输推进仍由 EventBase 执行。一个异步 handler 也不意味着其内部没有阻塞。负载模型应注明调用方式、方法执行线程、连接数 K、全局在途 C、报文大小和响应内容，见[性能分析](performance.md)。

### 7.1 数据路径 IPO 与待测成本

| Input | Process / 源码入口 | Output | 成本/等待 |
|---|---|---|---|
| 业务对象、注册工厂 | `GeneratedAsyncProcessorBase::serializeResponseImpl` | 注册 IOBuf 链 | 编码写入、槽/metadata 借还、容量错误 |
| IOBuf 链、回调 | `FollyTransport::writeChain` → `Core::writeInput` | 已接管 Part 和有界 operation | 独占校验、不可用容量；非严格模式可复制 |
| 未提交 Part、信用 | `pumpSend` / `pumpBulk` → `postBatch` | WR 链与 Flight | 设备提交、信用不足；不等待凑满批 |
| CQE | `progressWithCompletions` → `complete/completeBulk` | 完成源、已就绪 RX | CQ poll、完成校验、批次前缀释放 |
| 连续 RX 字节 | `deliver` → `FollyTransport::readDone` | Rocket 输入链 | 乱序暂存、movable 回调；非 movable 路径复制 |
| Rocket 请求/响应 | parser → executor → handler | 应用结果 | 调度、编解码、执行、响应排队 |

## 8. SEND、WRITE_IMM、READ 的区别

模式在建链时协商校验；当前不按每条消息大小自动切换。

```mermaid
sequenceDiagram
  participant A as 源端Core
  participant B as 目的端Core
  alt SEND
    A->>B: SEND(header + payload SGE)
    Note over A: 本地完成覆盖后源可释放
    B->>B: RX CQE；校验offset；交付Lease
    B->>B: 最后引用释放后repost RX
  else WRITE_IMM
    A->>B: WRITE_IMM到已获信用的注册RX槽
    Note over A: 本地WRITE完成覆盖后源可释放
    B->>B: immediate完成；校验序号；交付Lease
    B-->>A: RX释放后的信用watermark，可捎带
  else READ
    A->>B: offer(session, source id, offset, length)
    B->>A: READ请求，读入本地注册RX槽
    A-->>B: 设备数据返回
    B->>B: READ CQE；交付数据；推进完成watermark
    B-->>A: ACK watermark，可捎带
    Note over A: offer本地完成且READ ACK满足后才释放源
  end
```

图中完成与应用交付不是相同事件：SEND/WRITE 的本地源可回收，不代表对端业务完成。READ 的 ACK 证明对源端远端读已完成，不要求对端应用已释放其 RX 目标。

| 模式 | 内存访问 | 接收准备 | 额外协议成本 | 源与目标释放条件 |
|---|---|---|---|---|
| SEND | 本地注册源 → 对端预投 RX | JFR RX 批量 post | 本传输 framing；可受接收资源/设备 RNR 约束 | 源按本地完成；RX 按最后 Lease 释放后 repost |
| WRITE_IMM | 本地源 → 远端授权窗口 | 已交换 segment/window 与软件信用 | 信用控制可捎带，缺少反向数据时独立发送 | 源按本地完成；远端槽按应用释放信用复用 |
| READ | 远端已暴露源 → 本地 RX | offer 描述与本地目标容量 | offer、READ、ACK 的协议关系必须计入 | 源同时满足 localDone、remoteDone；目标按应用 Lease |

源码：[Core::pumpBulk / completeBulk / applyWatermark][core] 与 [NativeProvider::postBatch][native]。WRITE/READ 使用 `slotBytes` 容量；SEND 的 RX stride 使用 `min(slotBytes, sendChunkBytes)`，大块 SEND 分片数量不能只按业务 payload/slotBytes 估算。

## 9. 批量提交、选择性 CQE 与 scatter-gather

这三项分别减少 **SDK 提交调用、发送完成记录、设备工作请求与传输帧**。它们处在不同层次，不能用“开了 batch”概括，也不能将 `sendGatherParts=8` 解读为一次发送八个 RPC。

### 9.1 S3/S6 的展开：从 IOBuf 到 WR，再到 S7 回收

```mermaid
flowchart TD
  A["S3a / S6 Rocket flush：已编码IOBuf链"] --> B["S3b writeChain：独占注册链与容量校验"]
  B -->|合格| C["转移Lease：一个Operation拥有多个Part"]
  B -->|不合格且strict| X["拒绝输入；不提交DMA"]
  B -->|不合格且非strict| Y["整链复制到TX槽；计copiedTxBytes"]
  Y --> C
  C --> D["S3c pump：选已有字节、Flight和远端容量"]
  D --> E{"传输模式"}
  E -->|SEND| F["同一Operation按字节顺序gather；一WR含头SGE及payload SGE"]
  E -->|WRITE / READ| G["按slot和credit构造bulk数据或控制WR"]
  F --> H["S3d 已就绪WR达到上限或本轮耗尽：标记间隔与批尾signaled"]
  G --> H
  H --> I["S3e Native：范围/设备校验，链接WR.next，一次post调用"]
  I -->|Accepted| J["提交游标前进；源Lease由Flight/Part保留"]
  I -->|Uncertain| K["失败并停止重放；资源保留至S8退役证明"]
  J --> L["S7 poll成功CQE：校验WR代际及完成组"]
  L --> M["按组更新全部Part的完成字节；READ还需remoteDone"]
  M --> N["队首Operation全部完成：源归还TX池并成功回调"]
```

| 阶段 | 实际入口 | 数据结构与不变量 |
|---|---|---|
| S3a / S6 | [RocketClient 写循环](../../thrift/lib/cpp2/transport/rocket/client/RocketClient.cpp#L1499)、[服务端 flushWrites](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp#L205) | 一个 transport write 可含多个 Rocket 帧；RPC 与 write 不一一对应 |
| S3b | [FollyTransport::writeChain][folly-write] → [Core::writeInput][core-write] | 非空 IOBuf 节点 → 本 Core 独占 TX Lease → Part；保留全链顺序；一次 write 对应一个 Operation |
| S3c | [Core::pumpSend][core-pump-send]、[pumpBulk][core-pump-bulk] | Part 可以分成多条 WR；SEND gather 可让一条 WR 引用多个 Part；Flight 保留每个参与范围 |
| S3d | [SEND 批处理与完成组][core-batch]、[bulk 批处理][core-pump-bulk] | 已就绪 WR 分组；`groupFirst/groupNext` 记录单个 signaled 完成覆盖的前缀 |
| S3e | [NativeProvider::postBatch][native-post] | 每个 SGE 带地址/长度/本地 segment；`user_ctx=WR id`，`next` 链接一批 WR |
| S7 | [Core::complete][core-complete]、[completeBulk][core-complete-bulk] | 成功完成按组更新所有源；只有全部字节安全完成后才成功回调；READ 另需远端完成水位 |

```cpp
// 概念模型；字段来自Core.h，省略计数、错误处理和环形索引。
Operation = { ordered Parts[], write_callback };
Part      = { TxLease, streamOffset, postedBytes, completedBytes };
Flight    = { wr_id, groupFirst, groupNext, gathered_ranges[] };
SEND_WR   = { header_SGE, payload_SGEs[], signaled, next };

// 一个Part可以跨WR；一个WR也可以跨多个Part。
// 完成映射必须保存逐范围字节数，不能仅记“最后一个IOBuf”。
for (range : completed_flight.gathered_ranges) {
  range.part.completedBytes += range.bytes;
  range.part.completed =
      range.part.completedBytes == range.part.lease.size();
}
```

### 9.2 五种合并机制：条件与代价

| 机制 | 位置和合并对象 | 实际触发条件 | 减少什么 / 不能替代什么 |
|---|---|---|---|
| Rocket flush 批量 | S3a / S6；多个已编码帧组成一个 IOBuf 链 | 客户端写循环；服务端 `WriteBatcher` 的 loop callback 或显式时间/数量/字节策略 | 减少 transport write 次数；会改变链的 Part 数、flush 等待；不等于 SDK post 批量 |
| CQ 回调批量 | S4/S7 回调产生的 S3 写；多个 Operation 暂缓 pump | `callbackBatchWrites=true`，仅在同一次**已经 poll 到的** CQ 前缀的 `finish()/deliver()` 同步回调内 | 减少逐回调立即 post 的碎片；结束该前缀就 pump，不等下一次 CQ poll 或线程让出 |
| WR 批量 post | S3d–S3e；多个 WR 链成一次 SDK 调用 | SEND/WRITE/offer 达 `min(batchSize, peerRxSlots)`；本地 READ 达 `batchSize`；或 Flight 用尽/本轮输入耗尽 | 摊薄调用/doorbell 路径；不合并 WR 的数据帧，不推迟到未来请求凑满 |
| SEND gather | S3c；同一 Operation 内的连续 Part 范围进入同一 WR | `sendGatherParts>1`，SGE 和字节预算均允许；输入必须已注册并保持顺序 | 少 WR、少 24B 传输头、通常少接收 CQE/repost；不消除此前字段编码复制 |
| 通知合并与 ACK 合并 | CQ→EventBase 与 S7；通知记录 | 显式设备 moderation 配置；一次 wait 返回同一 JFC 的多个通知后合并 ACK | 减少通知/ACK 路径成本；不等于减少 CQE，且可能增加完成观察等待 |

源码：[callback deferral][core-progress]、[Native 通知消费][native-events]。**“不等待凑批”适用于 Core post/gather/callback 批处理，不是对 Rocket 的所有配置作保证**；若应用显式配置非零 Rocket batching interval，S3a/S6 确实可以等待定时器。

### 9.3 批量 post：可提交集合、失败与低并发

```cpp
// Core::pumpSend，表达实际边界，不是完整代码。
limit = min(config.batchSize, peerRxSlots); // config.batchSize <= 32
for (ready_operation : operations_in_stream_order) {
  while (ready_operation.has_unsubmitted_bytes()) {
    if (freeFlights.empty()) { submit_ready_prefix(); return; }
    batch.push(build_one_wr(ready_operation));
    if (batch.size() == limit && !submit_ready_prefix()) return;
  }
}
submit_ready_prefix(); // 即使只有1条也提交；不引入凑批定时器
```

`batchSize` 是一次 post 的上限，不是业务在途请求数、一次 poll 的 CQE 数或真实平均批量。C=1 且每轮只有一个短 write 时，`batchSize=16, signalEvery=16` 仍可能表现为一次 post、一条 WR、一个发送 CQE。

| `PostResult` | Core 行为 | 当前 NativeProvider 的实际可达结果 |
|---|---|---|
| `Accepted` | 更新 accepted 计数，前移提交游标，保留 Flight/Lease 等待完成 | SDK `post_jetty_send_wr` 成功 |
| `Unposted` | 仅在 provider **证明整批未接受**时回退 `postedBytes`/Flight，保留待提交输入 | Core/测试 provider 接口约定；当前 Native post 路径不返回它 |
| `Uncertain` | 停止连接、不得重发该批，保留所有可能被 DMA 引用的源，转 S8 | 参数/状态不合法，或 SDK 提交失败；不能从 `bad_wr` 可移植地推定已接受前缀 |

提交前的资源等待还要按模式区分，不能统一标成“等网络”：

| 限制 | 停止/恢复条件 | 保留资源与观测 |
|---|---|---|
| 通用输入容量 | `maxWrites`、总 Part 描述符、TX槽/metadata不足时写入准入失败；已接管输入等待空闲 Flight | 未提交的 Operation 仍持有源；记录 pool miss、write error、held slots；不在热路径扩容 |
| SEND | 一个批次受 `peerRxSlots` 上限约束，但**没有 WRITE 式应用释放信用水位** | 已投接收容量与设备接收资源约束仍存在；不得把该上限称为每次post已确认远端空闲槽数 |
| WRITE_IMM | `bulkSequence >= peerRxSlots + peerWatermark` 时停止数据写；接收应用释放连续前缀后返回信用 | `remoteCreditStalls` 增长；对端只释放乱序后缀不能授权覆盖前缀 |
| READ目标端 | 先等下一段 `streamOffset == nextReadOffset` 的offer，再等空闲 Flight 和 RX目标槽 | 不用后段填满所有RX而阻塞缺口前段；READ完成推进ACK，应用最后引用归还RX |
| READ源端 | offer可以提交，但源必须同时等本地offer完成和远端READ ACK | 两个完成条件均满足才标Part完成；本地CQE不授权提前复用远端仍在读取的源 |

对应 [Core::writeInput][core-write]、[pumpBulk信用与READ目标选择][core-bulk-admission]。正常完成时，`Core::finish` 仅归还队首完整成功 Operation 的所有 Part，再触发写成功回调；后续 Operation 不能因为先观察到部分 CQE 就越过未完成前缀释放。[有序归还][core-finish]

当前 Native 保守地把 SDK 失败归为 `Uncertain`，不能描述成“硬件队列暂满便自动安全重试”。增加更精确的未提交判断必须有 SDK/驱动契约与故障验证。否则重试可能重复发送，提前回退则可能复用尚被设备读取的内存。[Native 结果映射][native-post-result]、[Core 回退/保留][core-batch]。

接收补投也使用独立 WR 链批量：最后应用引用释放后，S7 收集 `pendingReposts`，按 `batchSize` 提交 JFR；只有成功后推进 RX generation 和 `kPosted` 状态。它影响接收容量恢复，不能计入发送 post 的平均批量。[repostReleasedSlots][core-repost]、[Native receiveBatch][native-receive]。

### 9.4 选择性 CQE：完成组与缓冲寿命

```cpp
// 每一次实际post独立起算，成功有序完成才允许覆盖组内前缀。
until_signal = signalEvery; // 1..32
for (i = 0; i < ready_batch.size(); ++i) {
  signaled = !provider.selectiveCompletions()
          || --until_signal == 0
          || i + 1 == ready_batch.size();
  if (signaled) until_signal = signalEvery;
  record_completion_group(i, signaled);
}
```

```mermaid
sequenceDiagram
  participant C as Core owner
  participant P as NativeProvider与设备
  participant F as Flight及Part
  C->>F: 保留WR1到WR5涉及的全部源
  C->>P: 同一post：WR1 U、WR2 U、WR3 S、WR4 U、WR5 S
  Note over C,P: signalEvery=3；S=请求CQE，U=不请求成功CQE
  P-->>C: 成功CQE(WR3)
  C->>F: 验证id与group；完成WR1到WR3的源范围
  P-->>C: 成功CQE(WR5)
  C->>F: 完成WR4到WR5；完整Operation才成功回调
  Note over C,F: 两个组的CQE可被分次观察；未观察完成的组仍保留
```

对实际 batch 长度 `B_j`，成功发送 CQE 的设计数量为 `sum(ceil(B_j / signalEvery))`，而不是 `ceil(总WR / signalEvery)`。批尾强制 signaled 防止低流量时最后一组一直没有可观测完成；代价是短批不能获得配置值所暗示的 CQE 压缩率。关闭 FIN 和 bulk 控制请求要按其实际路径单独核算。

Native 设置 `complete_enable=signaled`、`place_order=2`、`comp_order=1`；该前缀释放依赖 provider 提供的有序完成约定。Core 在成功 CQE 上验证 active、完整 WR id、signaled，再按完成组回收；unsignaled WR 的错误 CQE、陈旧 id、重复 CQE 均不能证明其他源安全。[Native WR 标志][native-wr-flags]、[SEND 完成校验][core-send-cqe]。

扩大 `signalEvery` 可能减少 CQE，但前缀源要等待后面的 signaled WR 完成，延长注册 TX/Flight 占用；大量小 Part、低 TX 配额、强尾延迟约束时不能只追求 CQE 最少。`WRITE_IMM` 的源可在本地写完成后释放；`READ` offer 的本地完成还不足够，必须同时满足远端 READ ACK 水位。错误路径按 S8 退役协议证明设备安全，错误回调并不授权复用。[bulk 完成状态][core-complete-bulk]。

### 9.5 SEND scatter-gather：已实现范围与设备预算

```cpp
// Core::pumpSend的gather，简化表达。
capacity = min(sendChunkBytes, slotBytes);
wr.add(control_header_24B);
for (part : remaining_parts_of_this_operation) {
  if (payload_sges == sendGatherParts || payload_bytes == capacity) break;
  n = min(part.unsubmitted_bytes(), capacity - payload_bytes);
  wr.add(part.registered_address(), n);
  flight.retain(part, n);  // 完成时逐范围累计completedBytes
  part.postedBytes += n;
}
// 不跨Operation、不复制、不等待下一次write；结束即进入post集合。
```

| 检查层 | 实际限制 | 不满足时的结果 |
|---|---|---|
| 配置 | `sendGatherParts=1..12`；非 SEND 必须为 1 | 冷路径拒绝配置；WRITE/READ 当前无该多 payload gather |
| IOBuf/Lease | 全链为本 transport 独占 metadata，且没有 `ReleaseIOBufCallback`；Core 校验相同 `Resources`、非 RX、非空 | strict 拒绝；非 strict 整链 staging；不是逐字段混合选择 |
| 一条 SEND | payload 总长 ≤ `min(sendChunkBytes,slotBytes)`；源范围按 stream offset 连续 | 切分后续 WR；gather 不改变字节流顺序 |
| 冷准备设备能力 | `max_jfs_sge >= 1+sendGatherParts`，并复查创建后的 Jetty 实际 `max_sge` | 明确建链/准备失败，不静默削减用户配置 |
| Native 提交 | 每个 span 在本 segment 范围内；SGE 数 ≤实际 Jetty 上限；SEND 总长 ≤设备 max message | 验证失败归 `Uncertain`，连接停止 |
| CTP SEND | 当前 provider 额外限制 `24 + payload <= 4096`；默认 chunk=4072 | 增大 SGE 数不能绕过限制，也不能把 MiB 负载变成一条 SEND |

源码：[配置校验][core-config]、[gather 构造][core-gather]、[设备能力][native-sge]、[创建后复查][native-created-sge]、[本地 SGE 范围与 segment][native-sges]。

一个仅用于说明工作量的例子：同一次 write 内已有 `32 × 64B` 注册 Part，无额外 RPC 元数据，`batchSize=16, signalEvery=16, chunk>=2048`。gather=1 需要 32 WR、两次 post、两个发送 CQE、768B 传输头；gather=8 需要 4 WR、一次 post、一个发送 CQE、96B 传输头。payload 都是 2048B，且两者 staging 都可以为零。**这是源码推算，不是端到端性能测量**；实际链形状与 Rocket 合批会改变命中率。

gather 的代价包括更多 SGE、每个范围的 Flight 引用与完成更新、设备取数的地址离散性。Core 仅在显式 `sendGatherParts>1` 时分配 `txSlots × sendGatherParts` 范围描述符；Native 按实际使用前缀紧凑构造 SGE，避免默认双 SGE 路径为最大 13 SGE 清零/跨行写入。增加 gather 上限之前先检查 Part 分布和 byte cap，不能假定越大越快。[描述符预分配][core-construct]、[Native SGE 构造][native-post]。

### 9.6 与 Cornflakes 的关系：优化层次和后续可验证设计

Cornflakes 的论文 §3.2 在字段构造时依据大小选择复制或引用 DMA 安全内存，并用引用计数保留被引用数据；组合序列化/发送接口还减少中间表示。论文实验采用的 512B 阈值来自其平台；这里的“动态”是对每个字段作选择，不能解释成已实现在线自学习阈值。[作者论文](https://www.microsoft.com/en-us/research/wp-content/uploads/2023/09/cornflakes-sosp23.pdf)

作者仓库固定版本 `fb1a678cff02c0776129b5d2aa4689025c0cf537` 的 mlx5 路径用 `length >= copying_threshold` 且已注册作为 zero-copy 条件，默认值为 256，并提供 setter；`Datapath` 另有恢复引用元数据的接口。这是不同制品中的参数，不能将论文阈值或作者仓库默认值直接作为 URMA 最优值。[判定函数](https://github.com/deeptir18/cornflakes/blob/fb1a678cff02c0776129b5d2aa4689025c0cf537/mlx5-datapath/src/datapath/connection.rs#L603)、[默认值](https://github.com/deeptir18/cornflakes/blob/fb1a678cff02c0776129b5d2aa4689025c0cf537/mlx5-datapath/src/datapath/connection.rs#L1965)、[注册元数据接口](https://github.com/deeptir18/cornflakes/blob/fb1a678cff02c0776129b5d2aa4689025c0cf537/cornflakes-libos/src/datapath.rs#L450)。

| 比较维度 | 当前 fbthrift on URMA | 借鉴 Cornflakes 后的候选；**未实现** |
|---|---|---|
| 决策位置 | S3c；字段已经编码成注册 IOBuf Part | S2/S5；字段进入编码器时决定复制或保留已注册引用 |
| 主要减少的工作 | 多个已有 Part 的 WR/帧/完成工作 | 业务大字段 → 编码输出的 payload 搬运，再结合 S3c gather |
| 输入所有权 | 同 Core、独占 TX Lease；无逐字段 retain 接口 | `RegisteredSlice + immutable object hold + TransferHold`；引用存活覆盖 DMA |
| 非注册/短字段 | 当前非合格整链拒绝或整链 staging | 短字段、无注册字段写入预注册 header/copy arena；合格字段保留引用 |
| 注册身份 | Native 对全部本地 SGE 使用本池 `segment_` | 每个 slice 显式携带设备、权限域、segment、地址范围及代际；不可只放裸地址 |
| 格式兼容 | 保留 Compact/Binary/Rocket 字节流 | 保持同一线格式时，仍要编码字段标识/长度；按原顺序交错 header 与payload SGE |
| 当前证据能证明什么 | 已编码 Part 的设备 gather 与减少WR是否有收益 | 不能证明字段复制已消失；需新的字段级实验和寿命故障验证 |

下面是本工程的候选决策规则，不是 Cornflakes 源码，也不是已交付 API：

```cpp
// threshold在单独校准实验中确定；发送路径不注册、不扩池、不在线搜索。
choice encode_binary(Field field, FixedDescriptorBudget& budget) {
  emit_protocol_field_header_and_length(field.size());
  if (field.size() < calibrated_threshold ||
      !field.has_registered_immutable_slice() ||
      !budget.can_hold(field.required_sges())) {
    return encode_into_registered_copy_arena(field);
  }
  // 验证device/domain/generation/range，并在发布WR之前取得不可变引用。
  return retain_slice_until_device_safe(field.slice());
}
```

保持 Thrift 线格式时，不能为了减少 SGE 随意把所有 header 移到消息开头；编码顺序是兼容性约束。SGE 预算不足时，先复制/合并哪些小段也必须由固定容量的计划器完成，避免发送中途才发现容量不够或新增同步注册。若字段需要压缩、加密或变换，其输出通常仍需新缓冲，不能直接引用原字段。

适合分两步验证：先固定编码后的总字节数与 Part 分布，在现有 S3c 测 gather；再新增保持 IDL/业务结果一致的多 binary 字段场景，比较“预注册输出复制 / 全字段引用 / 阈值混合”。后一步必须补齐 serializer 输出片段、独立注册引用、逐 SGE segment 与完成保持接口，不是仅调整 `sendGatherParts`。S2/S5 的复制字节与编码 CPU、S3 的 WR/SGE/post、S7 的完成 CPU/持有字节均要分别测量；现有 `copiedTxBytes=0` 只证明适配器没有 staging。

### 9.7 用成本模型选择参数

```text
CPU_service ≈ copy_bytes / measured_copy_bandwidth
            + Parts × ownership_cost
            + SGEs × descriptor_cost
            + WRs × per_WR_cost + posts × per_post_cost
            + CQEs × completion_cost
            + polls × poll_cost + notifications × notification_cost
```

这是分辨成本来源的模型，各系数须按目标设备与实际热路径测定；它不表示这些工作没有重叠，也不能把 CPU service time 直接相加当 RTT。针对同一 RPC 字节流和负载：

| 观察结果 | 可验证的判断 | 反例与代价 |
|---|---|---|
| 多个小 Part 落在同一 write、合计小于SEND容量 | 增大gather可减少WR/头部；比较新增SGE/引用成本与节省的WR/CQE成本 | 单Part或Part已填满chunk时几乎不合并；较大gather元数据仍有空间成本 |
| 同次CQ回调产生多个短write | callback batching可能增加每post的WR数 | Future回调把新请求派往下一EventBase轮次时，不在当前同步合并范围 |
| 已有多个WR却逐条提交 | 增大batch上限可摊薄SDK调用 | C1/单WR工作点无收益；不可用额外等待时间制造“批量收益” |
| 实际post大且CQE处理占比高 | 调大signal间隔减少成功发送CQE | 实际post只有1WR时仍需1CQE；更晚完成观察增加TX/Flight占用 |
| 通知/ACK成本高且CPU可预算 | 对比busy或adaptive；单独控制moderation | 忙轮询会提高空poll CPU；通知合并可能拉长P99，不能只报告QPS |
| 字段搬运CPU高且已有合格业务slice | 才有必要验证字段级copy/gather阈值 | 当前已编码Part gather不能补救此前发生的字段复制 |

给定目标P99和双端CPU预算后，选择满足目标的配置。计数改善而P99回退、CPU显著增加或可用注册槽减少，都必须进入取舍记录，不能视为无条件优化。历史 gather=1→8 的同制品结果与更大gather的边界见[性能分析](performance.md)。

### 9.8 调参证据与验收条件

使用同一测量窗口的计数差值；首尾未排空会影响完成比值。先验证数据完整性、零错误、源寿命，再比较 QPS/P99/双端 CPU，而不是只比较计数下降。

| 要回答的问题 | 当前可采计数或测试入口 | 判读与边界 |
|---|---|---|
| RPC 合批后真实输入多碎？ | `acceptedWriteParts / acceptedWriteOperations`、`writePartsHistogram` | Part/write，不是 Part/RPC；与 Rocket 写次数共同解释 |
| post 是否真的合批？ | `acceptedBatchWrs / acceptedBatchPosts`、`acceptedPostWrsHistogram` | 只含成功整批；排除 SEND 单独 FIN，包含 bulk 控制 WR |
| 配置的 CQE 压缩是否实现？ | `signaledWrs`、`sendCqes`、实际 batch 分布 | 比较 `sum(ceil(B_j/E))`；选择性完成不消除接收 CQE |
| gather 命中多少？ | `gatheredSendWrs/Parts/Bytes`、`sendWrs`、`wireTxBytes` | gather计数只覆盖跨多个 Part 的 WR；还需观测单Part分片与payload大小 |
| callback 合批是否有效？ | `callbackBatchedWrites` + accepted post 分布 | 前者是推迟立即pump的write数，不是节省post次数 |
| 资源是否转成新的瓶颈？ | `txHeldSlots/rxHeldSlots`、`peakBufferedBytes`、`remoteCreditStalls`、pool miss | 选择性完成/零复制可延长保留；必须有容量与尾延迟对照 |
| 通知是否真减少？ | `cqArmCalls/cqEventCalls`、SDK wait/ACK 栈、IRQ、CPU | 当前通用counter不等于每次ACK/物理IRQ计数；必要时单点补采 |
| 失败后源是否安全？ | [批尾/不确定提交用例][test-batch]、[unsignaled错误][test-error]、[gather边界与退役][test-gather] | 合成Provider回归证明软件接口约定；实际设备断连/故障与长稳仍须独立验收 |

调参采用单变量：gather=1/8；callback batching=false/true；batch 与 signal 分别变化。若输入主要为单 Part、post 长期为1，则扩大上限没有相应机会；若合批已命中但 CPU 仍高，沿 S4/S6/S7 检查 EventBase 交接、空 poll、通知、回调与元数据成本。已发生的硬件收益、回退和未收敛项以[综合性能分析](performance.md)为准。

## 10. 事件循环：完成队列推进，而非 socket 可读写仿真

```mermaid
flowchart TD
  A[本地写、CQ通知、timer或RX释放] --> B[按来源消费通知]
  B --> C[Core.progress：repost、pump、poll、complete、deliver]
  C --> D{策略决策}
  D -->|Continue| C
  D -->|Yield| E[排入下一轮EventBase]
  D -->|Timer| F[绝对deadline的timerfd]
  D -->|ArmEvent| G[rearm_jfc]
  G --> H[记录armed]
  H -->|必须再poll一次| C
  D -->|WaitEvent| I[归还EventBase等待通知]
  E --> C
  F --> B
  I --> B
```

源码：[PollingPolicy][poll]、[FollyTransport::drive][folly]、[NativeProvider::consumeEvents][native]。

| 模式 | 活跃推进 | 空闲行为 | 适用的成本判断 |
|---|---|---|---|
| `busy` | 连续有界 poll；达到次数/时间预算排到下一轮 | 继续有界轮询，不进入 CQ 事件等待 | 降低观察等待，消耗 CPU；不是独占线程无限循环 |
| `adaptive/timer` | 按完成观察间隔调节活跃窗口 | `idlePollMinNs..idlePollMaxNs` 退避 timer | 计入 timerfd 系统调用、调度和退避尾部 |
| `adaptive/event` | 同上 | rearm + 必须重查 CQ，再等待 JFCE | 计入 SDK wait/ACK 与物理事件路径 |
| `event` | 有进展继续按预算处理 | 空 CQ 后 arm → poll → 等待 | CQE 可被重查先消费，之后仍可能收到空通知 |

`Core::progress(64)` 的完成预算、`kPollBatch=16` 的 provider poll 批量和 `maxPollsPerTurn` 的策略轮数是不同层次。时间预算在调用之间检查，不能抢占一个正在执行的 SDK 调用。

JFCE FD 可以挂到 EventBase 的 epoll 后端；就绪之后必须调用 `urma_wait_jfc(..., timeout=0)` 并 `urma_ack_jfc`。禁止直接 `read(JFCE)`，也不能根据“FD可写”判断 TX 槽或远端信用。用户态 RX 释放的 eventfd 和轮询 timerfd 则分别按其自身 Linux 语义消费。

`busy` 和 `adaptive/timer` 不订阅 CQ 通知 FD，以免 provider 持续可读导致无意义 wait/ACK；这不等于已证明硬件无中断。当前 provider 仍创建相应资源，设备/驱动 always-armed 行为必须由实际配置和 IRQ 证据确认。

共享 timer 为同一 EventBase 的连接复用一个 timerfd，不共享各连接 CQ。到期连接按有界派发预算运行；未处理完的到期项通过下一轮回调继续，不能反复重设已经过期的 timer。默认 dispatch limit 为 16；减为 1 的候选有尾延迟回退，当前不采用，数值见[性能分析](performance.md)。

## 11. 内存：注册、池化、零 staging 与容量

```text
设备/NUMA/权限域
  NativeProcessPool：context、local segment、可选export segment、import cache
    ProcessMemoryPool：全局TX槽 + 固定RX/control窗口
      connection：TX配额、独占RX/control窗口、Jetty/JFR/JFC/JFCE
        operation：Part Lease、Flight、完成状态
          IOBuf：编码输出或接收窗口的引用
```

进程池需显式启用；未启用时每个连接使用私有 arena/context。共享 TX 容量按活跃请求借用，连接仍有自身配额；RX 窗口是向该连接远端承诺的容量，不能同时借给其他连接。注册内存共享不等于共享 CQ，也不等于跨设备/权限域通用注册。

`NativeProcessPool::prewarm()` 先创建 context，再注册整个本地 arena；WRITE 另外导出 RX 区，READ 另外导出 TX 区，SEND 仅需要本地注册。导出区的硬件访问权限是该池级范围，连接 window/epoch 是软件约束；有互不信任 peer 时应分权限域，不可把软件范围检查当作设备隔离。

源码容量公式，省略页映射舍入与特殊 receiveAreaOffset 对齐：

```cpp
tx_stride = align64(slotBytes + 24);
rx_stride = align64((SEND ? min(slotBytes, sendChunkBytes) : slotBytes) + 24);
rx_window = rx_stride * rxSlots;
control_window = 64 * (connection_tx_quota + rxSlots);
logical_pool_bytes = receiveAreaOffset(tx_stride * global_tx_slots, mode)
                   + receive_windows * (rx_window + control_window);
// mapped bytes、RSS、注册句柄覆盖字节和metadata分别统计，不能互相替代。
```

arena 在冷路径映射、预触页、注册；`system`、`hugetlb`、`prefer_hugetlb` 的实际页型及 fallback 需记录。进程池不是动态无限扩容的 heap。TX/RX/operation/Part/IOBuf metadata/退役容量均需预算；`maxParts` 的描述符池按总 TX 配额有界，避免每个 write 再保留一整套 maxParts。

### 11.1 直接编码与接收

```cpp
factory = transport.getIOBufFactory();   // 缓存；持有Resources和metadata
queue.setIOBufFactory(factory.get());
encode_into(queue);                       // 有容量约束的注册输出
transport.writeChain(cb, queue.move());  // 独占注册Lease转入Core

// 接收成功后
readBufferAvailable(wrap(rx_lease));      // movable IOBuf，不复制payload
decode(buffer);                           // 普通对象物化仍有分配和复制
```

工厂一次申请超过 `slotBytes` 会抛 `length_error`；槽或 metadata 耗尽显式失败。设置 queue factory 并不保证所有编码入口都遵从：当前 metadata 路径先计算上界、借完整缓冲再编码，以绕过固定 Folly 版本中 `QueueAppender::ensureSlow` 的直接分配入口。

客户端应将该工厂显式交给 `GeneratedAsyncClient::Options::setIOBufFactory`；只换 transport 不能自动改变全部客户端编码。服务端已覆盖无压缩普通 unary 成功响应和 initial metadata；异常序列化、stream/sink 后续输出和压缩路径未完整接线或验证，详见[修改与限制](change-analysis.md)。

严格 writeChain 要求所有非空节点属于该 transport 的独占 TX metadata，且无需将输入返还给 `ReleaseIOBufCallback`；否则拒绝。非严格路径会 staging，增加 `copiedTxBytes`。非 movable 接收回调会增加 `copiedRxBytes`。

### 11.2 当前能力与后续内存接口

| 当前支持 | 当前未支持 | 所需扩展 |
|---|---|---|
| 直接编码到本连接 TX Lease；RX Lease 包装 IOBuf | 任意已注册业务对象、其他连接 Lease 直接发送 | 注册 region/slice 与对象存活引用分离；每 SGE 携带注册身份 |
| 同一 write 的连续注册 Part gather | 任意字段 header/value/trailer 的跨 allocator SG | 独立 source pin、容量预留、provider 能力校验 |
| WRITE/READ 到既有注册 RX 窗口 | 直接 DMA 到任意最终业务对象 | 独占未发布目标、范围授权、成功发布/失败回收协议 |

后续接口应采用 `RegisteredRegion + RegisteredSlice + TransferHold` 的组合：注册负责地址/设备权限；应用负责对象不可变性和最后引用；传输负责本地/远端设备使用安全。不能将请求取消回调当作可释放引用的唯一信号。此接口**尚未在当前 C++ RPC 后端实现**；本节是边界要求，不是已交付 API。

## 12. 关闭、错误与可维护性

```mermaid
stateDiagram-v2
  [*] --> Prepared: 冷准备完成
  Prepared --> Ready: hello和connect成功
  Ready --> Draining: 正常排空
  Ready --> Failed: 协议或provider错误
  Ready --> Closed: 取消或立即关闭
  Draining --> Closed: 协议关闭完成
  Prepared --> Closed: 建链取消
  Failed --> Retiring: 移交资源和预留退役槽
  Closed --> Retiring: 移交资源和预留退役槽
  Retiring --> Retiring: 设备或远端仍可能访问
  Retiring --> Safe: provider证明不能继续DMA
  Safe --> Released: 最后应用Lease释放
  Released --> [*]
```

`Retiring/Safe/Released` 是资源生命周期概念；Core 的实际枚举为 `Prepared/Ready/Draining/Closed/Failed/Retired`。后台资源安全与应用 IOBuf 最后引用可先后到达，最终释放必须同时满足。

```cpp
on_close() {
  core.close(reason);                  // 停止新TX，回调错误可立即交付
  retirement.submit(reserved_slot, core.resources());
}
retirement_worker() {
  if (!provider.retire()) retain_and_retry();
  else mark_device_safe();             // 再考虑最后引用与池容量回收
}
```

`NativeProvider::retire` 校验远端静默、通知与 CQ 排空、flush、unbind/delete/unimport/unregister 的顺序；一个 SDK API 返回、一次空 poll 或失败回调都不能单独替代完整证明。无法证明安全的 TX/RX 窗口保持计费/隔离，宁可显式耗尽，不交给后续连接覆盖。

诊断至少保留：当前状态、错误类型、provider stage、资源计数、active/retiring/quarantined、实际页型、版本与制品 hash。仅凭 RPC 成功率不能证明退役无泄漏；仅凭资源最终为零也不能证明逐连接关闭时延符合目标。软件故障注入和硬件长稳计划见[测试设计](testing.md)。

## 13. 设计验收边界

| 可据代码确认 | 必须通过目标验证 | 当前不能声明 |
|---|---|---|
| 可选 AsyncTransport、批量/选择性完成、三模式、预注册池、独立库 | 实际 SDK/驱动下 bytes 完整、并发、断连、DMA 安全、性能和长稳 | URMA 已无额外瓶颈、迁库后硬件性能完全等价 |
| 注册输出与 movable RX 可以省去适配器 staging | 严格模式、copied 字节、注册次数、分配热点、真实 Part/WR 分布 | 全 RPC 零复制、零分配或免序列化 |
| Prepared pool 减少冷资源准备 | 冷/热建链分项、池耗尽、短连接与全互连资源规模 | prepared 命中后完全免建链 |

后续优先消除测得的完成观察、EventBase 交接和用户态 CPU 成本；不得仅增加忙轮询预算就将 CPU 开销转移解释为“底层瓶颈消失”。详细收益及局限集中在[性能分析](performance.md)，不在架构图中隐含性能承诺。

[core]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.cpp
[core-h]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.h
[native]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/NativeProvider.cpp
[folly]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/FollyTransport.cpp
[poll]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/PollingPolicy.h
[prepared]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/NativePreparedCore.cpp
[sdk-cmake]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/CMakeLists.txt
[core-config]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.cpp#L18
[core-construct]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.cpp#L322
[core-write]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.cpp#L480
[core-pump-send]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.cpp#L674
[core-batch]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.cpp#L681
[core-gather]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.cpp#L734
[core-pump-bulk]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.cpp#L881
[core-complete-bulk]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.cpp#L1112
[core-progress]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.cpp#L1493
[core-complete]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.cpp#L1533
[core-send-cqe]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.cpp#L1583
[core-repost]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.cpp#L1382
[core-retire]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.cpp#L1789
[folly-write]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/FollyTransport.cpp#L629
[folly-read]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/FollyTransport.cpp#L773
[folly-factory]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/FollyTransport.cpp#L476
[native-prepare]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/NativeProvider.cpp#L617
[native-connect]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/NativeProvider.cpp#L887
[native-sge]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/NativeProvider.cpp#L692
[native-created-sge]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/NativeProvider.cpp#L794
[native-post]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/NativeProvider.cpp#L966
[native-sges]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/NativeProvider.cpp#L978
[native-wr-flags]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/NativeProvider.cpp#L1007
[native-post-result]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/NativeProvider.cpp#L1034
[native-receive]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/NativeProvider.cpp#L1044
[native-events]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/NativeProvider.cpp#L1094
[native-retire]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/NativeProvider.cpp#L1179
[test-batch]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/tests/CoreTest.cpp#L713
[test-error]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/tests/CoreTest.cpp#L931
[test-gather]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/tests/CoreTest.cpp#L1908
[core-bulk-admission]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.cpp#L997
[core-finish]: https://gitcode.com/m0_55516326/urmalib/blob/ac4579defadbbc8a51ee1307ae1d0fb2a46d73ec/Core.cpp#L1664
