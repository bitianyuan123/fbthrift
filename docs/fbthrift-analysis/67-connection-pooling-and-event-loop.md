# 连接池、建链成本与事件循环接入

2026-10-28源码核对，基于提交`a06d0dcd1f4e3be2434cf5e75fd9e7935ee56f5e`。
本文供开发交接使用，没有新设备实测，不重新打开AA验收。AA是带已知缺陷的首版；
当前源码、AA制品与最后安装的AB制品分别标识，见[63章](63-baseline-performance-and-document-map.md)。

## 1. “连接池命中”必须说明命中了哪一层

| 机制 | 当前持有对象 | 命中省去什么 | 仍须做什么 |
|---|---|---|---|
| 注册内存池 | `ProcessMemoryPool`的arena、全局TX槽、按连接预留RX/control窗口 | payload内存重复分配/触页 | 队列创建、远端建链；借用须有容量 |
| Native进程池 | `NativeProcessPool`的context、本地/导出segment、远端segment缓存 | 同池重复context创建/注册；缓存命中省`import_seg` | 每连接JFCE/JFC/JFR/Jetty、`import_jetty`/`bind_jetty` |
| 未连接资源预备池 | `PreparedCorePool`内`State::Prepared`的Core、本地队列、RX窗口、退役名额 | 把本地创建提前到启动/补充线程 | TCP hello、peer校验、import/bind、RX预投、adapter构造 |
| 已连接会话池 | 当前没有通用checkout/checkin、peer键和淘汰组件 | 健康会话已连到所需peer时，省本次新建链 | 准入、请求复用、背压、错误与连接寿命管理 |
| 同连接复用逻辑请求 | Rocket channel和benchmark持久连接已有 | 每RPC不重新建链/交换segment | 编解码、stream路由、传输与完成；逻辑RPC结束不关闭物理连接 |

`prepared.checkout_hits>0`或`import_hits>0`都不能证明“免建链”。只有拿到**已经连接到目标peer、仍健康且容量允许**的会话，再提交请求，才避免这次握手。当前K条持久连接已有RPC复用效果，但不是独立交付的通用会话池。

源码：[ProcessMemoryPool.h](../../thrift/transport/urmalab/ProcessMemoryPool.h:16)、[NativeProcessPool](../../thrift/transport/urmalab/NativeProvider.h:55)、[PreparedCorePool/Options](../../thrift/transport/urma_rpc/TransportFactory.h:23)、[client建channel](../../thrift/benchmark/transport_lab/client.cpp:275)。独立SDK0.3.0/ABI3交付Core/native；预备池和RPC工厂仍在fbthrift工程内，见[64章](64-urma-sdk-application-integration.md)。

进程池默认关闭，`urma_prepared_connections=0`。AA使用连接私有arena，不能把下面的机制称为AA已验收的短连接收益。

## 2. 新会话实际经过的路径

```text
client EventBase                 setup executor                    server
startClient + handshake timer
  prepare任务 ----------------> take Prepared / makePrepared
  <---------------------------- 返回未连接Core
TCP connect ----------------------------------------------------> accept/peek
send hello(16B magic + 160B endpoint) ----------------------------> 收齐hello
                                                                 setup任务:
                                                                 take / makePrepared
                                                                 Core::connect(client)
                                                                 import/bind + RX预投
recv server hello <--------------------------------------------- send hello
  bindPeer任务 ---------------> Core::connect(server)
                                import/bind + RX预投
  <---------------------------- 已连接Core
establish: EventBase上构造adapter、metadata、watcher，关闭控制TCP
Rocket channel构造；第一次请求时再发送Rocket SETUP
```

服务端在自己的hello写成功后进入`establish()`；客户端在远端import/bind完成后进入。没有额外“按pool ID查询segment”的往返，但TCP建立、双方hello和本地设置仍存在。服务端hello写完成不证明客户端已完成全部设置，也不是首个RPC成功。[Handshake](../../thrift/transport/urma_rpc/TransportFactory.cpp:53)、[prepare](../../thrift/transport/urma_rpc/TransportFactory.cpp:195)、[bindPeer/establish](../../thrift/transport/urma_rpc/TransportFactory.cpp:254)。

`makePrepared()`先取得退役名额，再创建provider/Core。Core构造分配描述符并创建本地资源；**RX预投在`Core::connect()`，不在预备池填充时**。bulk connect还按peer TX容量分配ACK/source状态数组。预备命中后仍有同步CPU工作和可能分配；adapter的metadata/pending/staging和watcher在EventBase构造，不能说全部建链分配已移出IO线程。[makePrepared](../../thrift/transport/urma_rpc/TransportFactory.cpp:33)、[Core构造/connect](../../thrift/transport/urmalab/Core.cpp:322)、[adapter构造](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp:386)。

| hello中endpoint字段组 | 用途 |
|---|---|
| 版本、Jetty EID/UASID/ID、token、TP类型 | 验证协议并import/bind目标Jetty |
| slot大小、RX/TX容量、header大小、SEND chunk、模式、stride | 双方容量与布局合同 |
| session、pool epoch | 会话与注册池代际；不等于身份认证或硬件撤权 |
| bulk的segment地址/长度/属性/token | WRITE/READ导入远端段 |
| WRITE窗口offset/bytes | 本连接远端RX子窗口范围 |

SEND不需远端数据段import；WRITE/READ需要。当前协议经Jetty及其关联队列工作，不把每个本地JFR/JFS句柄另发一次控制消息。[endpoint/connect](../../thrift/transport/urmalab/NativeProvider.cpp:848)。

### 2.1 预备池提供一次性未连资源

`take()`在短锁下移出一个`unique_ptr`，不等待补充；空池记录miss、排补充任务并显式失败，没有同步冷建兜底。预备池独立单线程补充，每任务最多创建capacity个条目，失败记`refill_errors`。已checkout、已绑定或失败的Core不回ready队列；停止时未用条目也走退役。它不是把旧会话清空后重新绑定。[PreparedReservoir](../../thrift/transport/urma_rpc/PreparedReservoir.h:16)、[take](../../thrift/transport/urma_rpc/PreparedReservoir.h:58)、[补充](../../thrift/transport/urma_rpc/PreparedReservoir.h:131)、[工厂/析构](../../thrift/transport/urma_rpc/TransportFactory.cpp:440)。

### 2.2 三种“绑定”不能混淆

| 操作 | 含义 | 能否换远端peer |
|---|---|---|
| Native `bind_jetty` | 将本地Jetty绑定远端目标 | 新会话建立步骤；当前无旧会话reset/rebind复用接口 |
| `Core::bindOwner`、adapter detach/attach | 迁移本地唯一推进线程/EventBase | 否；远端和协议会话不改变 |
| Redis `connRebindEventLoop`/`rebind_event_loop` | 将已有connection关联另一ae事件循环 | 否；名称不表示重新绑定URMA远端 |

`Core::bindOwner()`只改owner线程标识，调用者须先保证旧线程停止访问，它不提供迁移同步屏障。adapter detach要求idle、无pending read/send timeout，并解绑watcher。[owner](../../thrift/transport/urmalab/Core.cpp:371)、[detach/attach](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp:1177)、[Redis接口](/root/redis_dev/redis/src/connection.h:367)。

`Core::connect()`只接受`State::Prepared`，Native connect拒绝已有`target_`。退役等待远端静默与本地完成证明，再ERROR、poll/flush、通知判空、unbind/delete/unimport，最终Core为`Retired`，没有恢复Prepared的API。[Core状态门](../../thrift/transport/urmalab/Core.cpp:384)、[Native状态门](../../thrift/transport/urmalab/NativeProvider.cpp:887)、[退役](../../thrift/transport/urmalab/NativeProvider.cpp:1185)。

即使目标SDK支持某种Jetty rebind，也必须另行处理旧CQE/异步事件、WR ID/slot代际、RX引用、流offset、READ offer/ACK、WRITE credit、远端权限及失败回调；新peer还需获得会话描述。未知DMA或远端权限未撤销时，重置软件计数不能使地址安全复用。当前复用的是注册池及安全释放后的槽/窗口，或保持健康会话不关闭。

## 3. segment缓存命中条件与规模边界

缓存key为endpoint中48B完整segment描述、pool epoch和所需access；描述含EID/UASID、地址、长度、属性和token。WRITE的每连接窗口offset不在key内，同一远端进程池不同窗口可共用一个import；每连接仍单独验证窗口并import/bind Jetty。[缓存](../../thrift/transport/urmalab/NativeProvider.cpp:344)、[窗口校验](../../thrift/transport/urmalab/NativeProvider.cpp:900)。

可以声称命中，须同时满足：

1. 本端仍是同一个健康`NativeProcessPool`/context；重启client会丢失其缓存。
2. 对端提供相同segment描述及epoch；对端私有arena每连接变化，不能预期稳定命中。
3. 项未淘汰、未quarantine、未处于SDK变更操作，缓存容量足够。
4. 权限域、设备、模式、布局兼容；不能跨不兼容池借用。

hit增加引用，最后连接退役降低active ref；零引用项可保留，不立即unimport。miss通过独立冷路径锁串行调用SDK，拿锁后再查一次，合并同key并发miss。仅淘汰无引用、非busy/非quarantine项；无候选则失败。hit不等冷路径SDK锁，但仍使用metadata锁并线性扫描有界缓存；当前无TTL、哈希索引或自动扩容。`import_misses`可能包含容量拒绝，`import_calls`才是SDK调用次数。[import/releaseImport](../../thrift/transport/urmalab/NativeProvider.cpp:344)。

池化减少同peer多连接重复注册/导入，不消除distinct peer规模。N进程每对一条双向连接时，每进程N−1个端点，总物理连接N(N−1)/2；bulk全局仍可能有N(N−1)个远端池import。若每进程都主动连接每个peer，会形成双份连接，端点/队列/RX预算翻倍。SEND数据段import为0，Jetty import仍存在。双机缓存命中不能证明mesh时延。[容量模型](../../tools/fbthrift-lab/connection_pool_lab.py:25)。

## 4. 资源、权限与短连接边界

| 资源/约束 | 当前合同 | 将来会话池还需定义 |
|---|---|---|
| TX | 全局槽池，连接另有TX/Part/operation额度 | peer/租户公平配额、借用失败和应用排队上限 |
| RX/control | active/prepared/未安全回收连接各留窗口 | idle会话也占窗口；TTL不越过DMA/引用寿命 |
| 队列/FD | 每连接JFCE/JFC/JFR/Jetty，context可共享 | 上限同时受队列、FD、退役名额约束 |
| 导入 | 留存零引用项，拒绝淘汰在用项 | peer重启/凭据变更使旧健康判断失效 |
| 权限 | 导出段可能覆盖多连接窗口或TX区 | 会话key含peer/身份/权限域，不能仅IP:port |
| 失败 | context级异步错误可影响多个连接 | 区分连接失败与pool失败，停止准入并传播错误 |
| close | 协议关闭、设备退役、最后引用分开 | checkout/连接失败不等于允许重放已有RPC |
| 线程 | 唯一owner改Core协议状态 | 按owner分片；禁止多线程同时poll/post同一Core |

按不重叠的状态预算：

```text
RX窗口需求 = active + idle_connected + ready_prepared + retiring_or_quarantined
退役预留名额 >= 上述持有资源的连接总数
全局TX需求 = 当前业务/传输持有槽 + 尚未安全归还槽
```

当前`connections_active`统计Native route仍附着，可能包含prepared/retiring，不是忙于RPC的连接数，不能再把这些子集加上去。同池`capacity_bytes`被多连接打印时不能重复相加。RX窗口是对远端的容量承诺，连接暂时空闲也不能重复借出。[attach/detach](../../thrift/transport/urmalab/NativeProvider.cpp:320)、[布局/快照](../../thrift/transport/urmalab/ProcessMemoryPool.cpp:59)。

共享导出段是受信权限域内的软件窗口合同，不是逐连接硬件隔离。hello含token，工厂使用普通TCP；magic、随机token和epoch不是对端身份认证。跨租户/不可信peer需独立权限池和明确认证授权，不能仅凭软件窗口校验共用导出域。无法证明远端不再访问时资源保留/隔离，缩TTL或清缓存不能强制安全回收。[权限合同](../../thrift/transport/urmalab/NativeProvider.h:55)、[hello](../../thrift/transport/urma_rpc/TransportFactory.cpp:283)。

### 4.1 已连接会话池的初步设计（尚未实现）

可行的起点是客户端channel池：保留健康物理会话，借出逻辑请求额度，而非每次销毁再rebind。
它不透明地合并服务端接入的不同客户端，也不改变RPC重试或认证合同。
以下名称为设计伪码，SDK0.3.0未发布这些接口。

```cpp
SessionKey = {
  peer_service, resolved_endpoint, peer_incarnation_if_known,
  auth_principal, credential_generation, permission_domain,
  protocol_and_codec, wire_version, transfer_mode,
  device_and_NUMA_policy, registered_pool_identity, owner_event_loop
};
Borrow = {session_generation, request_permit, deadline, release_to_owner};
```

peer身份/代际只接受受信发现或握手证据；未知保持未知，不以IP复用猜测对端没有重启。
key相同仍须检查健康、应用状态及容量；凭据按身份/版本匹配，不能仅因使用同一segment就跨权限借用。
按owner分片，跨线程请求先投递owner；借用不迁移Core或允许调用线程直接post/poll。

```text
Absent -> Preconnecting -> Ready -> Shared(inflight>0) -> Ready
                                  -> ExclusiveBorrowed -> Ready
Ready/Shared/Exclusive --失效、TTL或停机--> Draining
Draining --请求处理结束、协议关闭--> Retiring --DMA安全且最后引用释放--> Removed
Retiring --不能证明安全--> Quarantined --后续证明安全--> Removed
```

`Preconnecting`包含冷资源准备、hello/import/bind/RX预投和应用要求的会话初始化；完成后才发布Ready。
预连失败不发布，已有资源仍按退役合同处理。Draining不再接收新借用；故障时在途请求显式失败，
仍须保留设备可能访问的资源。Quarantined占容量，不因TTL或调用者超时直接返池。

| 操作 | 设计合同 |
|---|---|
| 命中 | owner校验key/代际/健康并预留请求额度与必要容量，任一预留失败则全部归还；不调用create/connect/import/bind，不额外发探测往返 |
| 共享借用 | 仅协议允许独立stream复用且应用会话状态兼容的RPC；单连接有请求/字节上限，按peer有总上限，完成后归还permit |
| 独占借用 | 有连接级状态的会话只给一个逻辑使用者；归还须无未读回复、无在途操作且应用状态恢复得到确认，否则drain |
| 缺失或满额 | 明确选择有界异步等待或立即拒绝；等待有deadline/取消，后台setup executor有界补充，owner不执行冷建兜底 |
| 回池 | 只归还借用权；Core、队列、注册引用和peer绑定保持。失效/到期项不重回Ready，改建新会话替换 |
| 限流 | 总连接、每peer连接、正在预连、空闲保留、等待者及请求/字节额度分别限额，防止大量miss同时建链 |

本地`Ready/good`不能证明远端此刻存活。错误通知、协议关闭、受信peer代际变化或凭据更新使会话停止准入；
idle TTL只触发drain，替换使用新的会话代际。必要的健康探测在后台按协议实施，并单独计其消息/CPU成本；
不能声称缓存命中天然没有失效竞争。排队超时移除未提交请求；已提交但结果未知的请求不由连接池自动重放。

Redis的AUTH身份、SELECT数据库、MULTI/WATCH、Pub/Sub及阻塞命令等会改变借用约束。
初版应对这类逻辑客户端使用固定或独占会话，不在不同客户端之间任意回池；即使用户和数据库相同，
事务/订阅状态也不能共享。若未来实现重置协议，必须验证回复完全排空和全部状态恢复；仅清本地标志无效。
普通Rocket unary的stream复用也不能外推为所有有状态interaction/stream/sink均可任意共享。

测量应拆为`borrow入队→获得permit`、`获得permit→首操作完成`，并另外报告hit/miss、排队超时和拒绝。
若复用现有RTT从获得连接之后才计时，须另给包含borrow等待的调用端总时延。
预热时间、后台补池CPU/注册/握手量、空闲资源、失效替换和最终回收成本单独列出；不能把提前支付当作成本消失。
验证命中时检查建链API调用增量为0；同时确认请求成功、对端身份和资源上限，而非仅看一个hit标签。

## 5. epoll可保留，socket readiness不能原样套用

用户反馈brpc+ubsocket有epoll适配问题，但当前没有对应版本、注册mask、trace或停顿样本。不能据此判断是epoll缺陷、ET漏唤醒、CQ未arm或背压映射错误。以下是接口合同审查，不是现场根因结论。

Linux epoll监视可poll的FD，不要求socket。LT与ET等待规则不同；ET处理若因公平预算停下，须保留用户态待办，不能假定已有数据还会产生新边沿。[Linux epoll(7)](https://man7.org/linux/man-pages/man7/epoll.7.html)

当前有四类FD，不能统称“CQ eventfd”：

| 来源 | 实际意义 | 当前消费方式 |
|---|---|---|
| `Core::eventFd()` | `jfce_->fd`；**JFCE不是eventfd**，可读表示SDK通知可取 | `wait_jfc`/`ack_jfc`，再progress读CQ；禁止直接`read(fd,8)` |
| `Core::releaseFd()` | 应用最后引用归还的eventfd | `consumeReleaseEvents`合并消费，owner收集归还槽 |
| `Core::asyncFd()` | 私有context的SDK异步事件FD；共享context时是route故障eventfd | `consumeAsyncEvents`；共享context后台线程消费原始SDK事件/ACK |
| timerfd | 轮询退避到期，可在同EventBase共享 | 读到期计数，再推进各自Core |

[Native事件接口](../../thrift/transport/urmalab/NativeProvider.cpp:1087)、[release](../../thrift/transport/urmalab/Core.cpp:1820)、[watcher](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp:438)。普通eventfd可读表示计数非零，可写表示计数可增加；其`EPOLLOUT`不是URMA发送额度。[Linux eventfd(2)](https://man7.org/linux/man-pages/man2/eventfd.2.html)

CQ通知可能对应TX/RX完成、错误或已被轮询取走的CQE，一次可读不保证有完整RPC。应用可读还需流有序及解帧条件。可写至少分本地TX/operation容量、provider队列容量、远端credit；FD readiness不能替代这三项。`EPOLLRDHUP`也是stream socket语义，不代替URMA FIN/STOP或SDK异步错误。[Linux epoll_ctl(2)](https://man7.org/linux/man-pages/man2/epoll_ctl.2.html)

当前adapter的`writable()`只返回`good()`，表示Ready，不保证下一write有额度。`Core::write()`可能因operation/Part容量返回`Exhausted`，拒绝时释放传入lease并同步回调；不能按POSIX短写/EAGAIN习惯再次使用已移交buffer。Native的`Unposted`由Core保留操作并重试，`Uncertain`失败并保留DMA资源，也不是应用重放许可。[状态接口](../../thrift/transport/urmalab/UrmaAsyncTransport.h:113)、[write](../../thrift/transport/urmalab/Core.cpp:475)。

### 5.1 当前Folly推进与等待

```cpp
// 机制伪代码，不是新增公开API。
on_fd_or_local_work(reason):
  retain_owner_lifetime();
  consume_notification_with_its_API(reason);
  begin_bounded_turn();
  do {
    done = core.progress(64); // 每次provider poll最多16个CQE
    // 回调在本栈同步执行，可能再次write/close/release。
    action = policy.afterPoll(now(), done);
    if (action == ArmEvent) {
      if (!core.arm()) break;
      policy.noteArmed();
      continue;              // 必须再次poll，不能直接睡眠
    }
    if (action == Yield) queue_next_turn();
    if (action == Timer) schedule_deadline();
  } while (action == Continue || action == ArmEvent);
  // WaitEvent只允许在arm成功且复查之后。
```

`Core::arm()`自己不复查。event/adaptive-event订阅CQ通知，busy/adaptive-timer不订阅，但保留release/async。watcher用Folly `READ | PERSIST`，Native依LT合同一次只做有界wait/ACK；换成ET不能照搬消费次数后等待新边沿。EventBase是抽象，目标后端须从实际构建/运行确认；使用epoll后端时仍可做通知多路复用，post/poll和逻辑就绪由URMA适配器处理。[drive](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp:1000)、[PollingPolicy](../../thrift/transport/urmalab/PollingPolicy.h:13)。

arm防漏通知与应用调度不同。回调可同步执行Rocket/handler，turn预算不能抢占它们。共享timer合并通知，不合并CQ。AB派发owner上限16→1缩短提交前等待却损害P99，已拒绝；不重开该候选。[26流程](26-current-flow-and-load-model.md)、[62结果](62-20261027-ab-final-baseline.md)。

## 6. 公共LoopPort/ConnectionDriver必须保留的合同

两者仍是设计名，不是SDK0.3.0已发布类。应提取现有adapter的生命周期/调度合同，不能仅把URMA fd伪装成socket。

| 必须约定 | 当前可复用机制 | 提取时需明确/补齐 |
|---|---|---|
| 唯一owner/跨线程投递 | owner、原子lease归还、EventBase任务 | 协议回调均在owner执行，禁止跨线程直接改Core |
| 事件分类 | CQ/release/async/timer分别消费 | 不以单一readable吞掉ACK/异常；明确LT/ET/oneshot |
| 待办/公平 | 有界progress、next-turn、绝对deadline | ET未耗尽、Unposted、本地发布须留推进来源，不饿死flush/其他连接 |
| arm复查 | adapter已有 | SDK CQ arm与epoll oneshot rearm不同，不能互相代替 |
| buffer/背压 | lease/factory、完成、RX最后引用 | 额度不足通知及应用排队；good不包装成额度保证 |
| 回调重入 | DestructorGuard、driving_/progressRequested_ | callback里close/write安全，不能假定回调总异步 |
| close | 停提交、取消任务/通知、Core close、后台退役 | 对象寿命与DMA回收分开；请求取消不取消DMA |
| FD/任务代际 | 当前watcher解绑和延迟销毁 | 新层需以owner实例代际验证旧任务，不能只查整数fd |
| 模式/观测 | 纯PollingPolicy、transport计数 | 输出订阅/arm/wait/ACK/poll/续跑，未知IRQ保持未知 |

注销/关闭FD不应被设计成“已取出的事件批次全部作废”；整数fd被新连接复用后，旧任务还需应用代际/寿命规则拒绝。Linux文档也说明批量事件处理中删除对象后仍有缓存事件的问题。[epoll(7)事件缓存](https://man7.org/linux/man-pages/man7/epoll.7.html)

未来驱动测试至少覆盖：arm并发到达、LT多通知、ET预算耗尽续跑、callback中close、跨线程最后释放、fd复用旧任务、乱序完成、未知DMA隔离。这是公共层提取合同，不是AA新增交付前置；本轮未生成/发布该模块。

## 7. 建链时延能拆到哪里

```text
T_setup_observed = client.ready_ns - client.attempt_begin_ns
T_close_observed = client.closed_ns - client.close_begin_ns

setup路径包含：
  client setup排队/取预备或冷建
  TCP connect、client hello发送
  server接收/排队/取预备或冷建/import/bind/RX预投
  server hello返回
  client setup排队/import/bind/RX预投
  client EventBase交接、adapter与Rocket channel构造
```

这是关键路径项目列表，不是当前已有逐阶段可加时间戳。两机时钟不能相减；server写hello后的adapter构造还可能与client处理重叠。现有整体`connection_sample`、池快照/计数不能提供逐SDK调用时长。

`makeUrmaOptions()`的池预热在worker前，因此启用池时首条`phase=cold`也排除了进程级预热；cold仅表示第0轮，不是零资源启动。ready不含首次Rocket SETUP、首RPC成功、业务RTT、最终回收。TCP close是本地返回，URMA close是协议shutdown回调，不能直接比较为设备资源回收速度。[连接时间戳](../../thrift/benchmark/transport_lab/client.cpp:290)、[预热](../../thrift/benchmark/transport_lab/client.cpp:1205)、[输出](../../thrift/benchmark/transport_lab/client.cpp:925)。

| 问题 | 当前证据 | 缺少的量 |
|---|---|---|
| 注册复用 | 同process_instance的contexts/registrations/容量 | 进程启动与预热逐阶段时间/总成本 |
| import命中 | 同本地池hits/calls/misses/evictions差值 | 单连接hit耗时和SDK持续时间 |
| prepared命中 | checkout_hits/misses、ready、prepared、refill_errors | checkout排队、补充CPU和queue-create时长 |
| 短连接释放 | close_status、退役stage、refs/TX/RX/quarantine | 每连接close到最终回收；ready池存在时占用不应全为0 |
| 会话池免握手 | 持久channel建立一次，多RPC复用 | 通用checkout/排队/淘汰组件与计时尚无 |

未来加测点可选setup入队/开始、prepare、import_seg、import_jetty、bind、RX预投、回EventBase、adapter构造、首RPC完成，记录本机单调时间、会话ID和hit结果。这些细分字段尚未实现，不能用总setup减旧均值补造。

## 8. 后续定点实验：一次选择一个问题

这是后续研究方案，不是首版待办。先用[65手册](65-developer-performance-manual.md)建立新制品、双端SHA、独立目录及`manual-base.json`；不复用AA输出，不自动启动全量矩阵。

| 问题 | 对照 | 必须同时检查 |
|---|---|---|
| 注册/缓存收益 | WRITE_IMM，K1，private/process、prepared0；同进程20轮，3次独立进程对重复 | 第0/后续轮、双端命中计数、setup失败、close/退役 |
| 补充能否跟上 | 固定processpool，prepared0/4，pause0/10ms分组 | checkout miss、补充错误、时延、保留资源；不能混合pause |
| 回收是否限制短连接 | churn与churn-pause20ms | 窗口/retirement/refs积压，不把暂停回收归为import收益 |
| 通知语义 | 同负载/资源，event与adaptive/timer独立组 | 订阅、arm/wait/ACK/poll、空唤醒；trace缺失不归因epoll |
| 健康会话复用 | 持久K1与同进程connect/load/close分开 | setup摊销与RPC稳态分母分开，不冒称通用会话池收益 |

SEND可查本地池/队列，却不能检验远端数据段import缓存；先用WRITE_IMM，READ另按问题选择。现有client每IO worker内串行建连接，增加K不等于并发握手。补充可能在两次take间完成，不能用K4称突发极限；突发研究需明确并发建链harness。

以下命令只生成/校验计划；文档工作没有执行负载：

```bash
set -euo pipefail
# LAB_RUN/manual-base.json来自65章，含本次制品路径、CPU/NUMA与双端身份。
export URMA_CONN_BASE="$LAB_RUN/manual-base.json"
export URMA_CONN_WORK
URMA_CONN_WORK=$(mktemp -d /tmp/urma-connection-study.XXXXXXXX)
python3 -B tools/fbthrift-lab/connection_pool_lab.py prepare \
  --base "$URMA_CONN_BASE" --output "$URMA_CONN_WORK/plans" \
  --connections 1 --rounds 20 --repeats 3 --modes write_imm \
  --urma-memory-mode prefer_hugetlb --urma-hugepage-bytes 2097152
for name in functional churn churn-pause prepared; do
  python3 -B tools/fbthrift-lab/run.py "$URMA_CONN_WORK/plans/$name.json" \
    --output "$URMA_CONN_WORK/$name-results" --validate-only
done
```

base的client `io_threads=1`才保留K1，否则生成器拒绝而不改线程合同。还会生成备用active及`RUN-CONNECTIONS.sh`，此处不执行整份脚本。prepared另含K1/K4、prepared0/4、pause0/10ms；从`plans/index.json`核对case数。页回退按实际页型分组，不混入HugeTLB。

测试环境空闲并确认资源后，另行执行选择的一项，例如缓存研究：

```bash
set -euo pipefail
: "${URMA_CONN_WORK:?先生成并校验本次计划}"
URMA_CONN_SUITE=churn  # 可选prepared或churn-pause，一次一项
case "$URMA_CONN_SUITE" in churn|churn-pause|prepared) ;; *) exit 2 ;; esac
python3 -B tools/fbthrift-lab/run.py "$URMA_CONN_WORK/plans/functional.json" \
  --output "$URMA_CONN_WORK/functional-results"
python3 -B tools/fbthrift-lab/run.py "$URMA_CONN_WORK/plans/$URMA_CONN_SUITE.json" \
  --output "$URMA_CONN_WORK/$URMA_CONN_SUITE-results"
python3 -B tools/fbthrift-lab/connection_pool_lab.py analyze \
  "$URMA_CONN_WORK/$URMA_CONN_SUITE-results" \
  --output "$URMA_CONN_WORK/$URMA_CONN_SUITE-connections.json"
printf '连接分析文件：%s\n' "$URMA_CONN_WORK/$URMA_CONN_SUITE-connections.json"
```

每case/repeat重启双端，仅case内部20轮共享池。另做实验用新目录，保留原件。每轮100ms业务是connect/load/drain/close，不是connect-only压测；setup失败率和成功时延一起报告。分析保留每run `valid_for_comparison`、coverage、解析错误、传输合同和池快照，不能只统计成功均值。

终端回传至少包含：制品/配置、计划与实际case数、run有效性、setup/close分布及失败数；双端pool ID/epoch、首末快照、prepared命中/缺失、import命中/SDK调用、退役阻塞/quarantine。缺失字段明确未知；setup P99加hit计数不能替代SDK耗时。需要细分时只选setup或通知路径采样，不首先追加全量record/BPF。

## 9. 本次核对范围

核对TransportFactory/PreparedReservoir、Core/NativeProvider/ProcessMemoryPool、UrmaAsyncTransport/PollingPolicy、benchmark连接时间戳和`connection_pool_lab.py`实际入口；Linux事件语义引用man-pages。没有改runtime、没有执行远端或新负载。会话池、网络rebind、LoopPort/ConnectionDriver、新测点均为尚未实现的设计边界，不据示例宣称已交付。
