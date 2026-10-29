# 连接池、建链成本与事件循环接入

当前机制与接入边界见[72独立机制](72-independent-mechanisms.md)：通用Core/native、Folly驱动及Prepared资源已迁到独立库。本章的流程/历史性能证据保留；此前标为待提取的能力以72章和公开头为准，不作为新制品硬件结果。

源码核对：2026-10-28；运行时依据提交 `a06d0dcd1f4e3be2434cf5e75fd9e7935ee56f5e`。
本文区分**已有实现**与**设计方案**；无新设备实测，不改变[AA 已知缺陷基线](63-baseline-performance-and-document-map.md)。

## 1. 定义与实现边界

| 本文符号 | 定义 |
|---|---|
| owner | 唯一允许推进某个 Core 协议状态的线程；当前为连接所属的 Folly `EventBase` 线程 |
| TX / RX | 发送 / 接收；RX 窗口表示承诺给远端使用的接收容量 |
| CQ / CQE | completion queue / completion queue entry，完成队列 / 完成记录；URMA 对象名为 JFC |
| JFCE | URMA 完成通知对象；其文件描述符可用于事件通知，不是 Linux `eventfd` |
| segment | URMA 注册/导入内存段；本地注册与远端导入是不同操作 |
| DMA | direct memory access，设备直接访问内存；回收须证明设备与远端不再访问 |
| lease | 带归还规则的内存使用权；最后一个软件引用释放不必然意味着 DMA 已结束 |
| prepare / connect / reuse | 创建未连接资源 / 建立远端会话 / 复用仍连接到同一远端的会话 |

| 机制 | 当前持有对象 | 命中省去的操作 | 命中后仍需执行 |
|---|---|---|---|
| 注册内存池 | `ProcessMemoryPool`：arena、全局 TX 槽、按连接预留 RX/control 窗口 | payload 内存重复分配、触页 | 队列创建、远端建链、容量检查 |
| Native 进程池 | `NativeProcessPool`：context、segment、远端段缓存 | 重复创建 context/注册；缓存命中免 `import_seg` | 每连接队列、`import_jetty`、`bind_jetty` |
| 未连接资源预备池 | `PreparedCorePool`：Prepared 状态 Core、本地队列、RX 窗口、退役名额 | 本次本地资源创建 | TCP hello、远端校验、导入/绑定、RX 预投、适配器构造 |
| 已连接会话池 | **设计方案**；暂无通用借用、归还、淘汰组件 | 健康且容量允许时免本次新建链 | 准入、背压、会话状态检查、失效处理 |
| Rocket 持久连接 | **已有实现**；同一 channel 复用逻辑请求 | 每个 RPC 不重建物理连接 | 编解码、请求路由、传输及完成处理 |

判定条件：`prepared.checkout_hits > 0` 与 `import_hits > 0` 均不推出“免建链”；只有已连接会话复用才成立。
进程池默认关闭，`urma_prepared_connections=0`；AA 使用连接私有 arena，不能据本节推断其短连接收益。

源码：[内存池](../../thrift/transport/urmalab/ProcessMemoryPool.h:16)、[Native 进程池](../../thrift/transport/urmalab/NativeProvider.h:55)、[RPC 工厂](../../thrift/transport/urma_rpc/TransportFactory.h:23)。Core/native 已独立交付；预备池与 RPC 工厂仍依赖 fbthrift，见[64 接入说明](64-urma-sdk-application-integration.md)。

## 2. 已有实现：新连接时序与线程交接

实线消息表示调用或网络发送，虚线表示异步结果投递。`setup executor` 是资源创建执行器；其中 SDK 调用仍可能同步等待，调用者 `EventBase` 不等待该线程返回。

```mermaid
sequenceDiagram
    participant CE as 客户端 EventBase
    participant CX as 客户端 setup executor
    participant SE as 服务端 EventBase
    participant SX as 服务端 setup executor
    CE->>CX: 异步 prepare，启动握手超时
    CX->>CX: 取预备 Core 或创建资源
    CX-->>CE: 投递未连接 Core
    CE->>SE: TCP connect；hello（magic + endpoint）
    SE->>SX: 收齐 hello 后异步 prepare
    SX->>SX: 取预备 Core 或创建资源
    SX->>SX: connect：导入/绑定；RX 预投
    SX-->>SE: 投递已连接 Core
    SE->>CE: 返回服务端 hello
    Note over SE: hello 写成功后构造适配器
    CE->>CX: 异步 bindPeer
    CX->>CX: connect：导入/绑定；RX 预投
    CX-->>CE: 投递已连接 Core
    CE->>CE: 构造适配器与 Rocket channel
    Note over CE,SE: 各端建立适配器后关闭控制 TCP
    CE->>SE: 首次请求发送 Rocket SETUP 及请求
```

因果关系：服务端必须完成自己的 `connect()` 才发送 hello；服务端 hello 写成功不证明客户端已经完成 `connect()`。ready、首次 RPC 成功及最终资源回收是三个不同测量边界。

| 步骤 | 执行位置 / 关键约束 | 源码 |
|---|---|---|
| `makePrepared()` | 启动或 setup 线程：先预留退役名额，再创建 provider/Core | [工厂](../../thrift/transport/urma_rpc/TransportFactory.cpp:33) |
| `prepare()` / `bindPeer()` | 工作投递到 setup executor；结果投递回 EventBase | [prepare](../../thrift/transport/urma_rpc/TransportFactory.cpp:195)、[bindPeer](../../thrift/transport/urma_rpc/TransportFactory.cpp:254) |
| `Core::connect()` | 只接受 Prepared；导入/绑定后批量 RX 预投；WRITE/READ 还按远端容量分配状态数组 | [connect](../../thrift/transport/urmalab/Core.cpp:384) |
| `establish()` | EventBase 构造适配器、metadata、pending/staging 和通知监听；仍存在同步分配 | [establish](../../thrift/transport/urma_rpc/TransportFactory.cpp:292)、[适配器](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp:386) |
| `PreparedReservoir::take()` | 短锁移出一个独占对象；空池显式失败并安排后台补充，无同步创建兜底 | [take](../../thrift/transport/urma_rpc/PreparedReservoir.h:58) |
| `replenish()` | 专用单线程有界补充；一次任务最多创建 capacity 个条目；已取出条目不回该池 | [补充](../../thrift/transport/urma_rpc/PreparedReservoir.h:131) |

**RX 预投属于 connect，不属于 prepare。** 预备命中不表示建链期间零分配，也不表示控制握手已经完成。

### 2.1 hello 交换什么

hello 包含 16 字节 magic 和 160 字节 endpoint；段描述直接内联，无“先查询池 ID，再请求段描述”的额外往返。[编码与发送](../../thrift/transport/urma_rpc/TransportFactory.cpp:283)

| endpoint 字段组 | 作用 |
|---|---|
| 协议版本；Jetty 的设备 EID、进程 UASID、对象 ID；token；设备传输类型 TP | 校验协议、导入并绑定远端 Jetty |
| slot 大小、RX/TX 容量、header 大小、SEND chunk、模式、stride | 协商容量与内存布局 |
| session、pool epoch | 区分会话和注册池代际；不构成身份认证 |
| segment 地址、长度、属性、token | WRITE/READ 导入远端数据段；SEND 不执行此步骤 |
| WRITE 窗口 offset/bytes | 限制本连接的软件接收窗口 |

当前使用 Jetty 及其关联队列，不另行交换每个本地接收队列 JFR、发送队列 JFS 的句柄。[endpoint/connect](../../thrift/transport/urmalab/NativeProvider.cpp:848)

### 2.2 远端绑定与线程迁移

| 操作 | 作用 | 前置条件 / 限制 |
|---|---|---|
| `bind_jetty` | 绑定远端 Jetty | 当前无旧会话 reset/rebind 接口；`Core::connect()` 只接受 Prepared |
| `Core::bindOwner()` | 改变本地 owner 线程标识 | 调用者保证旧线程已停止访问；函数本身不建立同步屏障 |
| 适配器 detach/attach | 迁移 EventBase | idle、无 pending read、无 send timeout；解绑旧通知后再绑定新循环 |
| Redis `connRebindEventLoop` | 迁移已有连接的事件循环 | 不更换远端；原生 Redis 适配见[68 章](68-native-redis-sdk-migration.md) |

已连接 Core 关闭后进入退役流程，最终为 Retired，不恢复 Prepared。重新绑定必须另行证明旧完成记录、DMA、RX 引用、READ offer/ACK、WRITE credit 和远端权限均已清除。[owner](../../thrift/transport/urmalab/Core.cpp:371)、[迁移](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp:1177)、[退役](../../thrift/transport/urmalab/NativeProvider.cpp:1185)

## 3. 已有实现：segment 缓存与容量约束

```cpp
// NativeProcessPool::import 的结构化摘要；不是新增接口。
key = {endpoint.segment_descriptor_48B, endpoint.pool_epoch, access};
{
  scoped_lock guard(metadata);
  if (healthy_match(key)) return increment_reference();
}
scoped_lock cold_guard(cold_import); // 仅未命中路径串行 SDK 操作
{
  scoped_lock guard(metadata);
  if (healthy_match(key)) return increment_reference(); // 二次检查
  slot = reserve_unreferenced_entry(); // 不选 busy/quarantined/in-use 项
  if (!slot) return capacity_error;
}
result = unimport_if_needed_then_import_seg(slot, key);
{
  scoped_lock guard(metadata);
  publish_result_or_failure(result);
}
```

命中要求：同一健康本地池、相同远端段描述与 epoch、条目未淘汰/隔离、权限兼容。WRITE 的连接窗口不属于缓存键，但每个连接仍单独校验窗口并导入/绑定 Jetty。当前为有界线性扫描，无自动扩容；`import_misses` 可包含容量拒绝，`import_calls` 才是 SDK 调用数。[实现](../../thrift/transport/urmalab/NativeProvider.cpp:344)

以互不重叠的状态集合计算容量：

```text
RX 窗口数 = 活跃连接 + 空闲已连接会话 + 未连接预备资源 + 未安全回收连接
TX 槽需求 = |业务/传输仍持有的槽 ∪ DMA 尚未安全结束的槽|
每条持有资源的连接均占用退役预留名额

N 个进程，每对保留一条双向连接：
  每进程端点数 = N - 1
  物理连接总数 = N(N - 1)/2
  WRITE/READ 远端段导入总数可能为 N(N - 1)
```

| 容量 / 权限条件 | 设计含义 |
|---|---|
| `connections_active` 已含部分 prepared/retiring | 不能再次把这些子集相加；同一池的容量也不能按连接重复累计 |
| 空闲连接仍承诺 RX 窗口 | 不能把同一窗口同时借给其他活连接 |
| SEND 无数据段导入 | 仍有 Jetty 导入；不能用 SEND 验证数据段缓存收益 |
| 共享导出段覆盖多连接窗口 | 软件窗口校验不等于逐连接硬件隔离 |
| hello 使用普通 TCP | magic、token、epoch 不等于认证；跨权限域须独立授权与资源隔离 |
| 无法证明远端或 DMA 已停止访问 | 保留隔离资源并计入预算；超时不能强制安全复用 |
| DMA 已安全，但业务仍持有 lease | 正常保留内存直到最后引用释放；不因引用未释放就计为 DMA 不确定隔离 |

源码：[route 计数](../../thrift/transport/urmalab/NativeProvider.cpp:320)、[内存布局](../../thrift/transport/urmalab/ProcessMemoryPool.cpp:59)、[权限合同](../../thrift/transport/urmalab/NativeProvider.h:55)。

## 4. 设计方案：已连接会话池

目标：命中路径不调用 `create/connect/import/bind`，不增加探测往返；创建成本由预连承担，仍计入总 CPU、内存和消息成本。当前尚未实现通用会话池。

```mermaid
flowchart TD
    A[请求投递到连接 owner] --> B{身份、协议、代际匹配<br/>健康且容量允许?}
    B -->|是| C[预留请求和字节额度<br/>复用已连接会话]
    C --> D[提交请求；完成后归还额度]
    D --> E{会话仍有效且状态可复用?}
    E -->|是| F[保持连接；允许后续借用]
    E -->|否| G[Draining：停止新准入]
    B -->|否| H{等待队列有界且未超时?}
    H -->|否| I[明确拒绝；不在 owner 创建资源]
    H -->|是| J[异步等待；有界安排预连]
    J --> K[后台资源创建及异步握手]
    K -->|成功并完成会话初始化| B
    K -->|失败或取消| L[完成等待者错误；部分资源退役]
    L --> G
    G --> M[Retiring：按连接状态关闭并退役]
    M --> N{DMA 安全已确认?}
    N -->|否| P[Quarantined：隔离并继续计入容量]
    N -->|是| R{最后引用已释放?}
    P -->|后续获得安全证明| R
    R -->|是| O[释放资源]
    R -->|否| Q[正常保留内存；等待引用释放]
    Q -->|最后引用释放通知| R
```

图中为会话池逻辑状态，不是 Core 状态枚举。借用、归还和会话状态变更在 owner 执行；资源创建交给有界后台执行器，可能同步等待 SDK。异步握手及后台完成投递回 owner。DMA 安全性未确认的隔离与业务仍持有 lease 的正常引用等待分别计数；两者都禁止提前复用内存。

```cpp
// 设计伪代码；并非 SDK 0.3.0 已发布 API。
struct SessionKey {
  PeerIdentity peer;             // 服务、端点、已知的可信代际
  CredentialsVersion identity;   // 身份、凭据版本、权限域
  ProtocolConfig protocol;       // 协议、编码、wire 版本、传输模式
  ResourceDomain resources;     // 设备、NUMA、注册池、owner
};

borrow(key, deadline):           // 在 owner 线程执行
  if (match_healthy_session(key) && reserve_request_and_byte_limits())
    return Permit(session_generation);
  if (expired(deadline) || wait_queue_full()) return Rejected;
  enqueue_cancellable_waiter(deadline);
  schedule_bounded_preconnect(); // 不在本线程创建资源或同步等待
  return Pending;

release(permit):                // 跨线程调用须先投递 owner
  verify_generation(permit);
  release_request_and_byte_limits();
  if (invalidated || application_state_not_reusable) begin_drain();
  else wake_eligible_waiters();
```

| 会话约束 | 规则 |
|---|---|
| 共享借用 | 仅适用于协议允许并发复用且状态独立的逻辑请求；请求数、字节数、每远端连接数均有上限 |
| 独占借用 | Redis AUTH/SELECT、MULTI/WATCH、Pub/Sub、阻塞状态不得跨逻辑客户端混用；归还前必须排空并证明状态已复位，否则关闭 |
| 身份 / 代际 | 可信发现或握手提供；未知保持未知，IP 相同不证明远端未重启 |
| 健康 / 失效 | 本地 Ready 不证明远端即时存活；错误、凭据变更、代际变化停止准入；空闲保留时限触发排空 |
| 超时 / 重试 | 未提交等待者可取消；提交结果未知时不自动重放 RPC |
| 回池 | 归还逻辑借用权；保持 Core、队列、注册引用和远端绑定；不把已关闭 Core 放回预备池 |
| 容量 | 分别限制连接、预连、等待者、空闲保留、请求/字节和隔离资源，避免批量未命中造成无界建链 |

通用会话池不透明合并不同服务端客户端连接。Rocket unary 的复用能力也不能直接推广到全部有状态 interaction、stream 或 sink。

## 5. 已有实现：完成通知与事件循环

### 5.1 文件描述符就绪不等于 RPC 就绪

Linux epoll 监视文件描述符，既可监视 socket，也可监视通知对象。保留 epoll 多路复用并不要求把 URMA 伪装为 TCP socket。[epoll(7)](https://man7.org/linux/man-pages/man7/epoll.7.html)

| 通知源 | 含义 / 消费接口 | 不能推出的结论 |
|---|---|---|
| `Core::eventFd()` | JFCE fd；`wait_jfc(..., timeout=0)` 后 `ack_jfc` | 不能直接 `read(fd,8)`；不保证有 RX、完整帧或完整 RPC |
| `Core::releaseFd()` | 最后引用归还的 eventfd；`consumeReleaseEvents()` | 不等于远端业务回复 |
| `Core::asyncFd()` | 私有 context 的 SDK 异步事件，或共享 context 的故障 eventfd；`consumeAsyncEvents()` | 不等于 socket 半关闭 |
| timerfd | 退避到期；读取到期数并继续推进 | 不表示 DMA 已完成；共享 timer 不等于共享 CQ |

[Native 通知消费](../../thrift/transport/urmalab/NativeProvider.cpp:1087)、[监听注册](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp:438)。eventfd 的可写条件描述计数器容量；`EPOLLOUT` 不代表 TX 槽、设备队列或远端信用充足。`EPOLLRDHUP` 的 stream socket 含义也不能代替 URMA 协议关闭。[eventfd(2)](https://man7.org/linux/man-pages/man2/eventfd.2.html)、[epoll_ctl(2)](https://man7.org/linux/man-pages/man2/epoll_ctl.2.html)

### 5.2 有界推进与等待的因果关系

```mermaid
flowchart TD
    A[通知或本地工作到达 owner] --> B[按来源消费通知<br/>JFCE 必须 wait / ACK]
    B --> C[Core.progress：读取 CQE<br/>推进发送、接收和同步回调]
    C --> D{连接状态与 PollingPolicy 决策}
    D -->|Continue：预算内| C
    D -->|ArmEvent| E[调用 arm]
    E -->|成功：标记已使能通知，强制复查| C
    E -->|arm 失败| X[停止推进；关闭与退役]
    D -->|Yield 或仍有本地工作| F[安排下一次循环；让出线程]
    F --> A
    D -->|Timer| G[按绝对截止时间安排定时器]
    G -->|到期| A
    D -->|WaitEvent：已 arm 且完成复查| H[返回事件循环；无其他工作时可等待]
    H -->|通知| A
    D -->|关闭或失败| X
```

`Core::progress(64)` 内每次 provider poll 最多读取 16 个完成记录；回调在当前调用栈同步执行。次数/时间预算不能抢占用户回调。[drive](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp:1000)、[策略](../../thrift/transport/urmalab/PollingPolicy.h:13)

```cpp
// 当前实现约束的伪代码摘要；on_event 运行在唯一 owner。
on_event(reason):
  retain_object_lifetime();
  if (already_driving) {
    if (reason == shared_timer) request_next_turn();
    return;                     // write 提交另通过 progressRequested_ 保留待办
  }
  consume_notification_with_matching_API(reason);
  begin_bounded_turn();
  do {
    n = core.progress(64);       // 可同步进入 write/close/release 回调
    if (core_closed_or_failed()) break;
    action = policy.afterPoll(monotonic_now(), n);
    if (action == ArmEvent) {
      if (!core.arm()) break;
      policy.noteArmed();
      continue;                 // mandatory poll-after-arm
    }
    if (action == Yield || locally_requested_progress) queue_next_turn();
    if (action == Timer) schedule_absolute_deadline();
  } while (action == Continue || action == ArmEvent);
  publish_buffer_state();        // 回调仍可能提交新的 write
  if (locally_requested_progress) queue_next_turn();
```

| 条件 | 当前行为 / 适配要求 |
|---|---|
| event / adaptive-event | 订阅 CQ 通知；`arm()` 后必须再次 poll |
| busy / adaptive-timer | 不订阅 CQ 通知；仍处理引用归还和异步错误；busy 有界让出，不是无限独占自旋 |
| `READ | PERSIST` | 当前采用持续监听及水平触发消费合同；有界 wait/ACK 后余下通知由下一轮处理 |
| 改为边沿触发 | 预算耗尽但未处理完时保留软件待办，不能等待另一个边沿；须另行验证 |
| `writable()` | 当前只返回 `good()`；不保证下次 write 获得资源 |
| `Core::write()` 拒绝 | 释放传入 lease，并可同步回调；不可按 POSIX EAGAIN 再使用已移交 buffer |
| provider `Unposted` / `Uncertain` | 前者由 Core 保留并重试；后者失败并保留可能被 DMA 访问的资源，不授权应用重放 |

[write 合同](../../thrift/transport/urmalab/Core.cpp:475)、[状态接口](../../thrift/transport/urmalab/UrmaAsyncTransport.h:113)。边沿触发与事件批次缓存规则见 [epoll(7)](https://man7.org/linux/man-pages/man7/epoll.7.html)。

缺少 brpc+UBSocket 的具体版本、监听掩码和故障记录，不能把其反馈直接归因于 epoll；本节给出可核对的合同与检查点。

## 6. 提取公共驱动时的修改边界

`LoopPort`（应用事件循环接口）与 `ConnectionDriver`（Core 调度/生命周期驱动）是设计名称，当前尚未发布；已有 `UrmaAsyncTransport` 提供实现参考。它们属于通用驱动提取工作，并不表示 Core 不能接入其他应用。

| 提取对象 | 必须保留或补齐的合同 | 验证条件 |
|---|---|---|
| owner 与任务投递 | 协议回调只在 owner；跨线程归还使用既有原子通知 | 并发释放、线程迁移不发生双 owner 访问 |
| 通知分派 | CQ、引用归还、异步错误、timer 分开消费 | 通知 ACK 不丢失；空通知不误报业务数据 |
| 推进与公平 | 有界 progress、下一循环任务、绝对 deadline、arm 复查 | 不饿死其他连接；未提交操作仍有后续推进来源 |
| 回调寿命 | 保留对象、抑制递归推进、处理回调中 write/close | 无释放后使用，无重复完成回调 |
| 关闭与取消 | 停止准入，排空或失败，设备退役，最后引用释放 | 请求取消不被解释为 DMA 取消 |
| 任务代际 | 检查连接实例代际，不只检查整数 fd | fd 重用后旧事件/任务不能作用于新连接 |
| 背压 | 本地资源、设备队列、远端信用分别定义 | `good()` 不承诺可写容量；等待队列有上限 |

具体跨应用适配点见[68 原生 Redis 迁移](68-native-redis-sdk-migration.md)；用例选择见[69 测试评估](69-sdk-functional-stability-test-plan.md)。共享 timer 派发上限 16→1 的 AB 候选因 P99 回退已拒绝，不作为本版待办重新验证。[62 结果](62-20261027-ab-final-baseline.md)

## 7. 建链测量模型与下一步问题

```text
当前已有：
  T_setup = client.ready_ns - client.attempt_begin_ns
  T_close = client.closed_ns - client.close_begin_ns

会话池拟增加：
  T_borrow_wait = permit_granted_ns - borrow_begin_ns
  T_first_operation = first_operation_done_ns - permit_granted_ns
  T_call_total = first_operation_done_ns - borrow_begin_ns
```

时间戳必须来自同一主机的单调时钟。当前没有全部子阶段时间戳，不能把 setup 残差命名为网络时延。预备池预热在 worker 启动前，第零轮 `phase=cold` 也不含进程级预热。[计时入口](../../thrift/benchmark/transport_lab/client.cpp:290)、[预热](../../thrift/benchmark/transport_lab/client.cpp:1205)

| 待回答问题 | 对照及观测量 | 当前不足 |
|---|---|---|
| 首次注册/导入成本 | 同进程多轮 WRITE_IMM；private/process；prepared=0；逐轮 setup、import 调用及命中 | 缺逐 SDK 调用时长；SEND 不覆盖数据段 import |
| 预备资源收益 | prepared=0/4，固定连接数与间隔；命中、拒绝、后台补充 CPU、保留资源 | 当前每 worker 串行建链，增加连接数不等于突发并发建链 |
| 已连接会话收益 | 连接新建与同远端复用；borrow 等待、首操作、建链 API 调用增量 | 通用会话池及计时尚未实现；持久 channel 可作为参考 |
| 短连接回收成本 | connect/load/drain/close；每连接关闭至安全回收、隔离占用 | TCP 本地 close 与 URMA 协议关闭回调不是同一边界 |
| 通知调度成本 | 同制品固定负载，分别比较 event 与 adaptive/timer；arm/wait/ACK/poll、空唤醒、CPU | 策略计数不等于物理中断；缺 trace 时不能归因内核 epoll |
| 大规模连接容量 | 进程数、连接数、RX 承诺、队列/FD、导入、退役积压 | 双机缓存命中不证明网状连接性能 |

可用入口：[connection_pool_lab.py](../../tools/fbthrift-lab/connection_pool_lab.py:25) 的 `prepare/analyze`，以及[65 手工指南](65-developer-performance-manual.md)中的构建、执行和观察步骤。一次选择一个问题；报告成功时延的同时报告失败、超时、拒绝及后台成本。无须重新采集本版全量性能矩阵。
