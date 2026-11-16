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
  A->>C: 异步请求；注册输出编码
  C->>C: Rocket framing与批量写
  C->>U: writeChain；postBatch
  U-->>S: poll CQE；有序RX Lease
  S->>S: Rocket解析；方法查找
  S->>W: 队列发布请求
  W->>W: decode；handler；encode到注册TX
  W->>S: 发布应答；replyReady已记录
  S->>S: framing；WriteBatcher；sendSubmitted
  S->>U: post响应
  U-->>C: RX CQE；解析响应
  C-->>A: 完成Future或用户回调
  Note over S,W: EventBase方法省去业务执行器交接；仍保留传输完成观察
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

```cpp
// Core::pumpSend / pumpBulk 的策略概括。
batch = collect_already_ready_work(min(batchSize, peerRxCapacity));
for (i = 0; i != batch.size(); ++i) {
  batch[i].signaled = !selective_supported ||
                      reached_signal_interval(i) || i + 1 == batch.size();
}
result = provider.postBatch(batch);
switch (result) {
  case Accepted:  advance_submission(); break;
  case Unposted:  rollback_unposted_descriptors(); retry_later(); break;
  case Uncertain: fail_and_retain_dma_resources(); break; // 不重发
}
```

- `batchSize` 当前上界 32，`signalEvery` 上界 32；每个实际批次的尾 WR 必须请求完成。低流量时不等待后续请求来补一个 signaled 尾。
- signaled 成功完成只在当前 provider 的有序队列约定下释放相应前缀；错误 CQE、重复/旧代际、未知 WR 不可扩大为其他 WR 的安全证明。
- `callbackBatchWrites` 将一次**已经 poll 到的同步 CQ 回调批次**内产生的写统一到后续 pump；不跨下一次 poll/线程让出等待凑批。
- `sendGatherParts=1..12` 只聚约定一次 write 内已经就绪的连续注册 Part；另有一个 wire header SGE。WRITE/READ 不支持该 SEND gather 选项。它减少 WR，不保证减少编码复制，也不是任意业务字段的 SG 接口。
- gather 仍受一条 SEND 的总字节上限约束。当前 `NativeProvider::postBatch` 对 CTP 拒绝总长超过 4096B 的 SEND；默认 `sendChunkBytes=4072` 加 24B wire header 正好达到该上限。增加 SGE 数不会把 2MiB payload 变成一条 SEND。
- CQ moderation count/period 是显式设备配置；配置成功与实际中断次数是两个观测。`ack_jfc` 对同一 JFC 的多个通知合并确认，不等于减少 CQE 数量。

验证分别统计 `acceptedBatchWrs / acceptedBatchPosts`、`sendCqes / signaledWrs`、`acceptedWriteParts / acceptedWriteOperations`、RX/post/credit 与端口/IRQ 数据。RPC、Part、WR、CQE、JFCE 通知不能共用同一分母。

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
