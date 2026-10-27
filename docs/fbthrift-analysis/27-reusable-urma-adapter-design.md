# 27. 可复用 URMA 传输库与应用适配边界

核对日期：2026-10-27。现有 core/native 已独立构建、安装、导出并由外部软件消费者链接，产物为
**UrmaLab 0.3.0 / C++ ABI3**，实际命令见[32章](32-independent-urma-sdk.md)、[64章接入指南](64-urma-sdk-application-integration.md)。
本章同时保留后续接口设计，逐项区分已有与草案；C ABI、Redis 迁移、通用外部注册对象 API、共享 CQ 尚未实现，现有 fbthrift/Redis wire 也不互通。

当前 `Core::write` 只接受由**同一个 Core**借出的 TX `Lease`；另一连接 TX、RX lease 或任意已注册内存不能直接提交。
进程注册池共享不改变此所有权合同。软件 `stream_consumer` 使用进程内 provider 模拟 SEND，不运行 Redis、不证明设备零拷贝。
Redis 的既有 C 实现 `d06076e7ac125b41bf938220af15cf0238be37af` 是接口/实测对照，不是该 SDK 的第二应用适配。
[Redis 源码接口复审](33-generic-sdk-redis-review.md)

fbthrift 首版已按[62章](62-20261027-ab-final-baseline.md)选择 AA、带已知缺陷交付；严格性能目标仍为未通过。
早期 F.2 的退役失败已由后续 [H](36-20261023-h-retirement-and-idle-cap.md)/[I](37-20261023-i-retirement-and-timer-profile.md)
完成对应终态检查，不能继续写成当前失败；这也不等于设备故障/长稳/第二应用已全部验收。
本章后续提取阶段不是本版的新前置，剩余候选和必需采集为 0；选定制品与实际部署见[最终交付清单](baselines/fbthrift-urma-rpc-v1-final.json)。

可以复用状态机、注册池、批量提交、CQ、信用和退役；应用仍需适配连接、事件循环及内存所有权。只接 `read/write/close` 不会自动获得直接序列化到注册内存。

## 27.1 现有代码已经分离了什么

| 对象 | 已有代码与合同 | 提取时的边界 |
|---|---|---|
| fbthrift `Provider` | [Core.h](../../thrift/transport/urmalab/Core.h) 的 `prepare/connect/postBatch/poll/arm/retire`；提交区分 Accepted、Unposted、Uncertain | 是设备后端接口，不是 RPC 接口；当前 C++ 虚表不是跨编译器稳定 ABI |
| fbthrift `Core` | [Core.cpp](../../thrift/transport/urmalab/Core.cpp) 实现有序字节流、SEND/WRITE_IMM/READ、信用、lease、FIN/停止及退役；`progress()` 不睡眠 | 没有 Thrift IDL、Rocket frame 或 Folly 类型；仍依赖 Linux eventfd、时钟/随机源及 C++20，实现不能直接称跨平台库 |
| 注册与进程池 | [ProcessMemoryPool.h](../../thrift/transport/urmalab/ProcessMemoryPool.h)、[NativeProvider.h](../../thrift/transport/urmalab/NativeProvider.h) 分离共享 TX、连接 RX window、context/segment/import cache | 共享的注册段属于同一应用和权限域；window 范围检查不是硬件级租户隔离 |
| 轮询策略 | [PollingPolicy.h](../../thrift/transport/urmalab/PollingPolicy.h) 是无分配、无系统调用的状态机，返回 Continue/Yield/Timer/ArmEvent 等动作 | 实际 EventBase/ae/epoll 调度和时钟读取由适配器执行 |
| Folly/Thrift 适配 | [UrmaAsyncTransport.h](../../thrift/transport/urmalab/UrmaAsyncTransport.h) 实现 `folly::AsyncTransport`，并依赖 Thrift `BufferedTransport`、`IOBufFactoryProvider` | 此层不能直接给不使用 Folly 的程序链接；IOBuf 的 PMR 元数据、DelayedDestruction、LoopCallback 留在适配器 |
| RPC 建链 | [TransportFactory.h](../../thrift/transport/urma_rpc/TransportFactory.h) 依赖 Folly Future/executor、Thrift routing；[TransportFactory.cpp](../../thrift/transport/urma_rpc/TransportFactory.cpp) 把建链任务交给控制线程，再回到 EventBase | TCP endpoint exchange、Rocket routing、连接管理器属于当前 RPC 集成；通用库只提供可编码的端点和有界建链任务 |
| Redis 连接层 | [connection.h](/root/redis_dev/redis/src/connection.h:49) 是 **C 的 `ConnectionType` 函数表**；[urma.c](/root/redis_dev/redis/src/urma.c:1344) 注册 URMA 实现 | 不能按“所有应用都继承 C++ 连接类”设计；Redis 还要求 ae deferred callback、write barrier 和现有错误语义 |
| Redis 传输引擎 | [ub_stream.h](/root/redis_dev/redis/src/urmatransport/ub_stream.h:1)、[ub_provider.h](/root/redis_dev/redis/src/urmatransport/ub_provider.h:1) 已提供 C stream/provider、直接事件源、初始化任务、源 pin/退役合同 | 与 fbthrift 的思想可共用，现有结构、帧头、握手、线程合同不同，不能互换句柄或直接连通 |
| brpc/UBSocket | brpc `a7b1631662c9` [iobuf.cpp](/root/redis_dev/brpc/src/butil/iobuf.cpp:174) 有块分配/释放函数指针；UBSocket `42aca4ad1582` [RecordAndSetBrpcAllocator](/root/redis_dev/ubs-comm/src/ubsocket/csrc/iobuf/ubsocket_zcopy_adapter.cpp:419) 替换这对入口 | 证明零拷贝包含内存分配器适配。动态符号查找和内部布局是版本相关实现，不宜成为新通用 ABI 的要求 |
| Datasystem | 本地 `8fc5f28ae821` 的 [UrmaManager](/root/redis_dev/yuanrong-datasystem/src/datasystem/common/rdma/urma_manager.cpp:385) 有独立 CQ 线程、注册池和对象读写接口 | 对象搬运应复用 registered-region/transfer 接口及已有控制面，不必伪装成 socket 字节流 |

[CMakeLists.txt](../../thrift/transport/urmalab/CMakeLists.txt) 分 core、native、Folly adapter：core 为 Linux/C++20，公开依赖 Threads；native 编译时需要 SDK 头，运行时动态加载 liburma/provider。Folly adapter 留在原工程单独启用，[打包白名单](../../tools/urma-package/package.py)不复制它或 RPC factory。库文件基名 `urmalab_core_v3` / `urmalab_native_v3`，CMake 导出 `UrmaLab::core` / `UrmaLab::native`；消费者使用 `find_package(UrmaLab 0.3.0 EXACT ...)`，不能用 ABI2 头生成的对象直接替换为 ABI3 库。

两类真实消费者分别验证安装/链接/池借还，以及独立字节流、Unposted 重试、RX 最后跨线程释放。它们不提供通用 listener、地址发现、认证控制面或生产 Redis 适配。未来应用的接入工作以 [64章](64-urma-sdk-application-integration.md)列出的真实 API 为准，不把下面的 `uc_*` 草案当可链接入口。

## 27.2 建议分层与依赖方向

![应用适配、字节流与对象传输的分层](diagrams/27-reusable-urma-layers.svg)

图源：[27-reusable-urma-layers.mmd](diagrams/27-reusable-urma-layers.mmd)。下列名称仍是完整设计草案；当前可交付target仅为`UrmaLab::core`和可选`UrmaLab::native`：

```text
urma_stream_core      state machine, leases, credit, framing, poll policy
urma_object_transfer  registered regions, transfer descriptors, object completion
urma_provider_native  SDK loading, device queues, registration, CQ, retire
urma_stream_c         optional versioned C entry points and opaque handles
urma_stream_cpp       optional RAII wrapper; no new worker on each connection
adapter_folly         AsyncTransport, IOBuf factory, EventBase callbacks
adapter_redis         ConnectionType, ae callbacks, SDS/source ownership
adapter_other         application's connection, event loop and buffer contracts
```

字节流和对象搬运共用 provider、注册池、CQ 和退役合同；framing/流信用与对象 descriptor/完成协议分别实现。第一阶段 core 仍可用 C++20；C 或 C++11/17 应用计划经尚未实现的 C ABI 接入。C ABI 设计不暴露 STL、异常、C++ 虚表或 SDK 原生结构；配置带 `struct_size/abi_major/abi_minor`，未知必选字段拒绝。同源同工具链可直接使用 C++ 接口，但不代表跨编译器 ABI 稳定。

设备后端与线上协议分别版本化。fbthrift 的 160 字节 `Endpoint`、UBL1/version 3，与 Redis endpoint/window 格式是不同合同；提取先保留，统一协议另定兼容矩阵。禁止直接传输 native struct/pointer/padding。

## 27.3 应用必须接入的六个合同

| 合同 | 适配器职责 | 不满足时的行为 |
|---|---|---|
| 连接与路由 | 异步建链、地址/错误映射、accept 生命周期、选择 TCP/URMA | 建链前可按明确策略选 TCP；提交结果不确定后禁止偷偷改用 TCP 重发 |
| 内存与编码 | 从指定 domain 获取输出 lease；封装应用 buffer；把最终释放回传 | 兼容 copy API 显式计数；strict 模式拒绝不属于注册池的借用输入 |
| 事件推进 | 映射 watcher、timer、yield、跨线程 release；提供公平预算 | 有缓冲数据或待重试工作时安排下一轮，不能仅等待下一次 CQ 通知 |
| 回压 | 应用字节、队列条目、TX lease、远端 RX credit 分别设上限 | 返回明确 Backpressure/Exhausted，向应用恢复可写；不临时注册或无限排队 |
| 关闭与超时 | 应用 deadline、drain deadline、设备退役分开；回调恰好一次 | timeout 可以终止业务等待，不能证明 DMA 已停止或允许复用内存 |
| 并发与重入 | 每连接一个 owner；跨线程投递及 lease release 有独立协议 | 不让两个事件线程并发 poll/submit 同一连接；回调可重入时保留工作与对象寿命 |

Redis `write/writev` 返回接受字节前缀，fbthrift `writeChain` 是异步整次写完成，通知点不同。持久化 write barrier、RPC 超时、parser 暂停恢复、RESP/Rocket 编码仍属于应用。

```cpp
// 新应用适配伪代码；不是当前SDK提供的通用socket接口。
accepted = copy_or_pin_prefix_into_reserved_tx(caller_bytes);
if (accepted == 0) return WouldBlock; // 必须安排资源归还/本地重试的未来进度
queue_write_with_owned_source(accepted);
return accepted;                     // 只对这段前缀承担寿命责任
// 对普通write的其余后缀不能偷偷保留指针；设备接受范围不确定不能重发前缀。
```

当前 `Core::write()` 无论接受还是拒绝都消费全部输入 lease，且拒绝可同步回调；应用的请求表/所有权必须在调用前准备好。
Redis [ub_stream.h](../../../redis/src/urmatransport/ub_stream.h)的 source pin/release 是 owner 上的非阻塞叶回调，禁止应用重入；
fbthrift `writeStarting/releaseIOBuf/写完成` 却允许重入。桥接层必须保留各自合同，不能用一个模糊的“回调异步”描述两者。

## 27.4 可审查的接口草案

下面是**未导出的接口伪代码**。冷路径可等待；数据路径只用预留资源，句柄校验 owner/domain/generation。

```c
/* Proposed C ABI: all structs carry size/version in their real definition. */
typedef struct uc_domain uc_domain;
typedef struct uc_conn uc_conn;
typedef struct uc_connect_task uc_connect_task;
typedef struct uc_lease uc_lease;
typedef struct uc_tx_ticket uc_tx_ticket;

/* Cold path, before listen; may allocate, fault pages and call the SDK. */
uc_status uc_domain_prepare(const uc_domain_config *, uc_domain **);
uc_status uc_connect_start(uc_domain *, const uc_peer *, uc_connect_task **);
uc_status uc_connect_poll(uc_connect_task *, uc_conn **);
void uc_connect_cancel(uc_connect_task *); /* Nonblocking; late result retires. */

/* Hot path. No fallback malloc, registration or wait on pool miss. */
uc_status uc_tx_acquire(uc_domain *, size_t capacity, uc_lease **);
uc_mutable_span uc_tx_writable(uc_lease *); /* Valid only before ownership move. */
uc_status uc_tx_commit_length(uc_lease *, size_t length);
uc_status uc_tx_reserve(uc_conn *, size_t parts, uc_tx_ticket **);

/* Consumes ticket and every lease on every return path; callback exactly once.
 * Rejection before DMA releases immediately. Accepted work stays immutable.
 * The callback may run inline; the caller must guard its own lifetime.
 */
void uc_submit_owned(uc_conn *, uc_tx_ticket *, uc_lease **parts,
                     size_t count, uc_write_callback, void *context);

/* Compatibility entry: accepted byte prefix copied into registered storage.
 * A positive return permits the caller to reuse only that input prefix.
 */
uc_copy_result uc_write_copy(uc_conn *, const uc_iovec *, size_t count);

/* Owner-only bounded advancement. No hidden nested epoll or sleeping. */
uc_progress_result uc_progress(uc_conn *, uc_budget, uc_observed_events);
uc_status uc_event_sources(uc_conn *, uc_event_source *, size_t capacity);
uc_status uc_arm_cq(uc_conn *); /* Must be followed by another progress call. */

/* RX is an immutable retained view, not a pointer into reusable scratch. */
uc_status uc_rx_take(uc_conn *, uc_lease **);
uc_const_span uc_rx_data(const uc_lease *);
void uc_lease_release(uc_lease *); /* Allowed off-owner; publish release once. */
void uc_begin_drain(uc_conn *, uint64_t deadline_ns);
void uc_abort(uc_conn *, uc_status); /* Fails application callbacks, not DMA. */
uc_status uc_retire_poll(uc_conn *); /* Control worker only. */
```

`uc_tx_reserve()` 预留 operation/descriptor；ticket 取消归还额度。TX lease 与 ticket 按固定顺序获取，失败即归还，不持有部分资源等待。`uc_submit_owned()` 和现有 `Core::write()` 一样，拒绝也消费 lease，不能按失败后仍拥有 buffer 的 `try_send()` 使用。

C++ wrapper 提供 move-only `TxLease/WriteReservation/RxLease`；析构向退役服务转移资源，不等待 DMA。异常不得穿过 C 回调或 provider 数据路径。

### 后端提交接受范围

```cpp
// Proposed provider result. valid_prefix is usable only with PrefixKnown.
enum class PostDisposition { All, None, PrefixKnown, Uncertain };
struct BatchReceipt {
  PostDisposition disposition;
  uint32_t valid_prefix;
};

switch (receipt.disposition) {
  case All:         mark_all_in_flight(); break;
  case None:        preserve_queue_and_schedule_retry(); break;
  case PrefixKnown:
    mark_prefix_in_flight(receipt.valid_prefix);
    preserve_suffix_without_reposting_prefix();
    break;
  case Uncertain:
    fail_application_once();
    quarantine_entire_affected_resource_closure();
    // Never replay; only successful retirement permits reuse.
    break;
}
```

当前 fbthrift `PostResult` 为 `Accepted/Unposted/Uncertain`，分别对应草案的 All/None/Uncertain；Redis [批量提交合同](/root/redis_dev/redis/src/urmatransport/ub_provider.h:124) 也不凭 `bad_wr` 推断安全前缀。草案 `PrefixKnown` 需要 SDK/设备保证与测试，否则按 Uncertain。应用接受字节前缀与设备接受 WR 前缀分别记账。

**选择性 CQE 必须声明能力范围。** 当前 Core 的完成组不跨 `postBatch`，每批尾部强制 signaled；Native 要求 strong placement、完成排序，READ 加 fence。本地 UMDK [`bondp_post_send_wr_no_store`](../../../umdk/src/urma/lib/urma/bond/bondp_datapath.c#L242) 每条 WR 链只选一次物理路径。因此不能把 Redis 的跨批多路径风险直接套在这组实现上，也不能由此推定任意 backend 都有前缀覆盖保证。Native 目前无条件声明 selective；目标 SDK 身份、实际返回配置/`outorder_comp`、每 WR 增加而每可见 CQ 减一的 `sqe_cnt` 长期计量和故障行为仍待核验。通用能力须绑定 backend、transport mode、ordering domain 和错误完成规则；无保证时逐 WR 完成或按顺序域记账，不能提前回收整个批次。

## 27.5 完成、接收消费与释放不能合并

![发送完成、接收消费和退役的寿命关系](diagrams/27-submit-lifetime.svg)

图源：[27-submit-lifetime.mmd](diagrams/27-submit-lifetime.mmd)。源完成和接收消费分别记账：

| 模式 | 发送源何时可重用 | 接收端何时归还 credit |
|---|---|---|
| SEND | 相关本地发送完成被确认；选择性 CQE 必须有已验证的批次覆盖关系 | 应用最后引用释放，且需要的 receive repost 已确定成功 |
| WRITE_IMM | 本地 WRITE 完成允许释放源；不代表对端业务读完目标 | 应用释放目标 window，并经协议归还；不能因为发送 CQE 到达就覆盖远端目标 |
| READ | 源端自己的 offer 发送 CQE 不够；还需对端 READ 完成后的 ACK/水位 | READ 目标的应用引用释放后回收；源描述的 epoch/范围/寿命必须仍有效 |

现有 [Core.cpp](../../thrift/transport/urmalab/Core.cpp) 分离 `localDone/remoteDone`。取消回调、控制连接 EOF、超时和析构均不证明 DMA 安全；部分 hello 已暴露的段也必须安全退役。

## 27.6 进程池、NUMA 和短连接

进程池的 key 至少包含设备/transport profile、NUMA 策略、访问权限/信任域、页型与 pool epoch。每个 domain 冷启动预触页、注册、创建 context；TX 按请求共享，连接持有有界 RX/control window、队列和 credit。共享 context、segment 不等于共享 JFC，也不等于不同连接可以同时使用同一 RX window。

建链一次性交换：协议版本与必选/可选能力、peer 身份、连接 session、pool epoch、Jetty/EID 与所需 token、transfer mode、队列/帧/SGE 上限、segment 描述及访问权限、连接 window offset/length。JFR/JFS 的全部本地结构无须原样发送；只发送对端完成当前传输模式所必需的描述。首次缓存 miss 能凭同一个 hello 导入，不增加“查询 pool ID，再取描述”的往返。

当前实现：[NativeProvider::endpoint/connect](../../thrift/transport/urmalab/NativeProvider.cpp) 编码/校验版本、slot、mode、session、epoch、segment 与 window；共享 cache 用 descriptor、epoch、access 匹配，并保留活跃引用。**设计需要进一步加入认证后的 peer/domain 身份与能力协商**；现有 plain token 和软件范围检查不能被写成已实现加密认证或强多租户隔离。不同租户需要独立注册和硬件允许的访问边界。

短连接取预备资源、后台补充；命中仍需 peer import/bind/握手。耗尽/失败明确上报，不在 EventBase 同步注册。分别测量准备、控制通道、hello、import、bind、首个 RPC、drain、retire，不能把预注册称为零开销建链。

N 个进程全互连时，每进程不同 peer 的导入通常仍为 O(N)，全局 O(N²)；进程池主要减少同一 peer 的重复注册/导入及空闲 TX 预留。RX 承诺容量、设备 queue 数、退役隔离容量不会变成常数。[第 15 章](15-process-pool-and-short-connections.md)的预算、预备池和缓存约束继续适用。

SEND 的消息头/信用、WRITE 通知及必要的 credit、READ offer/ACK 仍是控制开销；把描述放在建链或已有控制消息中可减少额外往返，不能承诺所有模式“没有控制消息”。对象传输可复用既有控制面发送 descriptor，避免再叠加独立 stream 握手。

### 注册数据与描述符分别预算

进程注册池不会消除 per-connection 元数据。本工程曾为每个 write 预留 `maxParts` 个 Part 和 Lease，
内存按 `maxWrites × maxParts` 放大；增加容量没有 pool miss，仍造成每端约 256MiB 的额外 RSS。
当前 ABI3 用固定 `txSlots` Part 环、固定 `txSlots` adapter 暂存链节点、`maxWrites` Operation/Pending 条目，构造后不调整容器大小。
AA 在 TX/RX 和注册 arena 容量不变时实测 RSS 降约 256MiB/端。[容量与实现依据](validation/20261027-y-transport-review.md)、[目标结果](61-20261027-aa-baseline-closeout.md)

```cpp
// 容量依据：不是单凭move-only推导“Part永远不多于txSlots”。
acquire_tx: reserve_local_freeTx_first(); // 即使使用进程全局TX池
admit_write: require_same_core_tx_lease(); reject_rx_or_foreign();
finish: release_operation_parts_in_fifo_order(); then_call_user();
uncertain: stop_new_writes(); retain_possible_dma_resources();
// Adapter的暂存链独立于Core环；失败要先还空预留节点，再运行用户release回调。
```

Flight 持有的 Part 地址稳定；FIN 使用单独 TX lease，只减少可用配额。每个暂存链在允许重入的回调期间保持独立，不能改成共享 scratch。
如果后续支持外部注册 source、多个描述符切片或提前释放 TX，当前上界可能不再成立；接口必须提供额外描述符 reservation 和明确耗尽行为。
热路径无 malloc/register 是容量与生命周期合同的结果，不能靠偶然负载较小保证。

## 27.7 事件循环与零拷贝接入

现有 `Core::progress(cqeBudget)` 执行有界完成处理，`PollingPolicy` 返回 Continue/Yield/Timer/ArmEvent 等动作，应用循环负责调度；二者不是一个已经返回所有动作的通用驱动器。
busy/adaptive-timer 不监听 CQ fd；event/adaptive-event 才消费 CQ 通知并执行 `poll → arm → poll`。错误/异步事件、跨线程释放通知继续保留。
新适配器应明确完成数、WR/字节及时间预算各由哪层执行；现有 CQ 数量和 owner-turn 预算不是对单个 parser/handler 的抢占。
多连接不能因忙轮询让其他 socket、timer 和业务回调永久饥饿。

```cpp
// Proposed owner-loop binding. No nested epoll_wait in core.progress().
on_source_ready(source, events) {
  merge_observed_events(source, events);
  schedule_owner_turn_once();
}
owner_turn() {
  auto r = core.progress(budget, take_observed_events());
  if (r.local_retry || r.buffered_rx || r.budget_exhausted)
    schedule_next_owner_turn();
  else if (r.arm_cq) {
    core.arm_cq();
    schedule_mandatory_recheck_before_sleep();
  } else if (r.timer_deadline)
    update_timer_if_needed(r.timer_deadline);
}
```

“本轮尚有工作”的定义包含回调重入后 Unposted 的新写，不能只看本轮 CQE 数；[UrmaAsyncTransport::drive](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp) 已有该回归。每连接一组 fd 容易增加 epoll 成本，但共享 CQ/共享 dispatcher 需要连接代际路由、公平预算、故障隔离和销毁同步，不能只把 fd 合并后省略这些合同。

当前 Folly 共享 timer 将重新 arm 延迟到 after-loop，合并此前普通 loop callback 的更新；不保证晚于同轮后来安排的全部 after-loop callback。
到期但尚未派发的 owner 必须排到下一轮，不能让 backend 无限等待；取消、重入和 EventBase 迁移也要移除待调度节点。
AB 实测 server 每批派发 owner 预算 16→1，QPS +16.40%、平均 RTT −11.14%，但 P99 +22.37%，因此按预定门槛拒绝，默认 16 不变。
共享 timer 是适配层调度复用，不是共享 CQ，也不能把较低 timer 次数作为通用性能承诺。
[机制、阶段与尾延迟反例](28-app-on-urma-performance-method.md#timer-dispatch-tail-lesson)

Datasystem 本地版本默认 `urma_event_mode=false`。[PollJfcWait](/root/redis_dev/yuanrong-datasystem/src/datasystem/common/rdma/urma_manager.cpp:2122) 有 wait_jfc 分支，但 [UrmaJfc::Create](/root/redis_dev/yuanrong-datasystem/src/datasystem/common/rdma/urma_resource.cpp:282) 的普通 JFC 未关联单独创建的 JFCE，不能称事件模式已可用/验收。非事件分支空 CQ 会 `nanosleep(1us)`，不是永不等待的纯忙轮询。独立 CQ 线程经 CheckAndNotify 唤醒请求；读写仍可调用 GetOrRegisterSegment。以上是本地源码证据，不证明目标运行模式或全部热路径无注册。

零拷贝接入分三层：普通 `read/writev` 兼容层计量 staging copy；应用 buffer 保留注册 source/RX lease；serializer 使用池 allocator/factory。连接类不能消除已经发生的普通堆分配。

fbthrift 通过 [ResponseIOBufFactory.h](../../thrift/lib/cpp2/transport/core/ResponseIOBufFactory.h)、[生成响应编码路径](../../thrift/lib/cpp2/async/processor/GeneratedAsyncProcessorBase.h) 和 `UrmaAsyncTransport::makeIOBufFactory()` 连接编码与池。Redis [ub_registered_pool.h](/root/redis_dev/redis/src/urmatransport/ub_registered_pool.h:9) 的 pin 带 context/epoch/generation；[urmaInit](/root/redis_dev/redis/src/urma.c:1334) 接入 SDS allocator。UBSocket/brpc 的 allocator 替换给出另一种方式，但需匹配分配/释放来源及已有 block 寿命，不能在存在旧 block 时任意换释放器。

普通 `std::string` 解码仍可分配/复制。跨线程释放只发布归还，owner 执行 repost/credit；提交后的源不可继续写入。免反序列化或 IDL 类型改变属于北向协议，不是传输库隐式功能。

## 27.8 渐进提取与验收门槛

| 阶段 | 交付与边界 | 必须通过的检查 |
|---|---|---|
| 1. 固定现有行为 | 保留 fbthrift wire v3，移动 core/pool/provider 为独立包；Folly adapter 接口保持 | 独立构建无 Folly/Thrift 头；现有 Core、pool、native shim、adapter、RPC shutdown 测试；新旧构建同负载差异 |
| 2. 固定所有权 API | C opaque handles、版本字段、RAII wrapper；兼容 copy 与 owned lease 分离 | C/C++ 编译链接；每返回路径的句柄归属、回调一次、跨线程释放、重入、pool miss、Unposted/Uncertain、退役失败 |
| 3. 接入第二个应用 | Redis 或独立 C stream harness 先接适配器；不直接改写 Redis 全部传输引擎 | ae barrier、短写、可写恢复、pause/resume、fork 拒绝、deadline、断连；两套实现分别对照，不假定 wire 互通 |
| 4. 协议与复用扩大 | 根据实际应用定义版本/能力；再考虑共享 CQ、backend 扩展 | 版本不兼容拒绝、未知必选能力、旧 epoch、越界、重复 CQE、乱序、peer crash、多连接隔离、import eviction |
| 5. 双机性能验收 | 通用库提取完成后，在同一业务负载比较原实现、提取库与 TCP | 吞吐/均值/P99、CPU/RPC、CQ poll与空poll、post批量、通知、拷贝、注册、pool miss、建链/退役分布、RSS+HugeTLB；至少三次重复 |

验收结合采样与计数：无同步注册/资源创建、无未声明 staging/控制往返。故障覆盖部分接受、不确定返回、arm 竞态、最后 RX release、owner/peer 消失、异步错误和旧 epoch；不能证明安全退役时保留隔离容量，不强制 free。

阶段1的软件包、依赖边界及独立消费者已完成，实际源包/安装包/manifest 见[32章](32-independent-urma-sdk.md)，应用接入步骤见[64章](64-urma-sdk-application-integration.md)。
独立 SDK 的第二应用目标同源 A/B、设备故障/长稳尚未完成，阶段2–5是未来独立工作的建议范围，不能标成已交付，也不是当前 fbthrift 首版的新阻断。
fbthrift 的 AA 已知缺陷基线只对已保存场景负责；Redis 自身实现的旧验收不代替新 SDK 迁移。
[33章](33-generic-sdk-redis-review.md)保留真实 Redis GET/SET 存储差异；[28章](28-app-on-urma-performance-method.md)给出可复用的方法、反例及有限停止规则。
