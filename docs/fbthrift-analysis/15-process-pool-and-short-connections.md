# 15. 进程级注册内存池与短连接

2026-10-27定版复核：当前首版已按[62章](62-20261027-ab-final-baseline.md)保留AA带缺陷制品，无新增短链/mesh采集前置。
本章池化和寿命合同仍适用，历史短链/退役结果不自动成为选定AA制品的全规模验收。
独立SDK0.3.0/ABI3包含`ProcessMemoryPool`和`NativeProcessPool`；`PreparedCorePool`、TCP控制建链和Folly setup executor
仍属于[RPC适配层](../../thrift/transport/urma_rpc/TransportFactory.h)，不是随SDK导出的通用连接服务。
`--urma_process_pool=1`和`--urma_prepared_connections=K`均需显式配置，默认分别关闭和0；
共享context/segment不等于共享CQ，也不允许不同权限域自动共享导出段。新应用的实际步骤见[64章](64-urma-sdk-application-integration.md)。

以下带日期更新保存各版本状态；其中“待验”“当前步骤”均指当时，不是本版待执行清单。

2026-10-23 I更新：31功能、六项双端退役、两项record全部通过；退役收尾降到30.5–46.3ms而通知数量级不变。短周期timer系统调用得到采样支持，本轮新增可选同EventBase共享timer，目标收益待J；详见[37章](37-20261023-i-retirement-and-timer-profile.md)。以下H/G/F.2状态按各自版本保留，当时步骤为19.J。

2026-10-23 H更新：六项双端退役终态已通过，SEND K4的10µs cap提高吞吐并增加系统态CPU；本轮新增退役调度/时钟修改尚待设备验收，见[36章](36-20261023-h-retirement-and-idle-cap.md)。Provider新增默认false的重试提示，旧二进制SDK/派生provider消费者须重新编译。

2026-10-23 G轮更新：server六条件completion20且资源归零，client最后after_workers_destroyed不是后台退役终态。本轮补默认0的主线程有界等待及独立资源判定，quota和DMA条件不变。详见[35章](35-20261023-g-retirement-and-timer.md)；当前操作见19章H。

本章对应 2026-10-20 夜间的工程修改，取代第 14 章“每连接独立 arena/segment”作为唯一实现的描述。保留独立连接模式用于对照；共享模式由 `--urma_process_pool=1` 启用。真实 UB 设备结果与本地软件验证分别记录，不用软件模拟的耗时推断硬件建链收益。

**2026-10-23 F.2 状态更新：** 目标 `89bd640bf3` 的六个短链条件已完成 RPC 与采集，但 12 个端点 `retire_completions` 仍为 0，通知 FD 持续 ready；不能按 RPC 退出 0 验收池窗口回收。[34.5](34-20261023-f2-performance-and-next.md#345-退役没有通过从cq推进收敛到通知积压)保留新计数和版本证据。后续每次冷退役调用最多 16 次 SDK wait 的排空修改仅完成本地验证，目标效果待验；本章新增15.12节，15.10–15.11 保留此前实验和修改记录。

## 15.1 规模与容量

有 N 个进程，每对进程一条双向连接时，每进程持有 N-1 个连接端点，全局 N(N-1)/2 条连接、N(N-1) 个端点。若双方各自发起独立连接，数量还会增加。改成进程池不会消除 Jetty、CQ、连接状态等随端点数量增长的开销。

本地注册从“每连接一/两个段”降为“每进程池一/两个段”。远端 import 则从“每连接”降为“每个不同的远端池”；如果网状拓扑本来就是每 peer 仅一条连接，大块 READ/WRITE 仍需每进程 N-1 份远端导入，全局仍为 O(N²)。缓存主要消除同 peer 多连接、短连接反复 import；不能消除访问不同远端内存所必需的描述。SEND 模式本身不需要 remote data segment import。

保留的私有连接模式每连接预留全部 TX payload 容量，含注册起点对齐后的内存需求为：

```text
txStride = align64(slotBytes + 24)
rxCapacity = SEND ? min(slotBytes, sendChunkBytes) : slotBytes
rxStride = align64(rxCapacity + 24)
gap(txBytes) = WRITE_IMM ? align4096(txBytes) - txBytes : 0

privateBytes = connections *
  (txQuota * txStride + gap(txQuota * txStride) +
   rxSlots * rxStride + 64 * (txQuota + rxSlots))
```

新实现将注册与申请粒度分开：

```text
ProcessMemoryPool
  [global TX slots]               // 活跃请求借用，连接数不乘 TX quota
  [WRITE_IMM alignment gap]        // 每池一次，不按连接窗口重复
  [RX windows for connections]    // 每窗口 rxSlots 个槽，保证已经承诺的接收额度
  [control windows]              // 小块 header/credit/offer/close 控制消息

sharedBytes =
  globalTxSlots * txStride + gap(globalTxSlots * txStride) +
  receiveWindows * (rxSlots * rxStride + 64 * (txQuota + rxSlots))
```

`receiveWindows` 是配置容量，整池在启动时申请、触页、注册，空窗口也属于常驻容量。活跃窗口、预备连接、仍被业务 IOBuf 持有的窗口及隔离窗口都占用该容量。预算必须另外计入 IOBuf 元数据、RPC 对象、队列描述符、设备/驱动资源；Native 的 `registeredBytes` 会包含有重叠地址的本地段与导出段注册长度，不能当作物理 RSS。

下列字节数仍是有效布局容量；显式 HugeTLB 另将整块分配长度向所选页大小取整，并按取整后长度检查预算。`capacityBytes` 保持有效布局容量，实际分配长度由 `arena_mapped_bytes` 单独报告；共享池记录不能按连接重复相加。

注册起点对齐填充最多 4095 字节，私有模式每连接一份，共享模式每池一份；它计入 `maxArenaBytes`/`maxBytes` 与整池 `capacityBytes`。`region.txBytes` 仍是实际全局 TX 槽长度，不能因 RX 起点后移而包含填充；RX 导出长度、每连接窗口偏移/长度和 `windowReservedBytes` 均不扩大。SEND/READ 的 gap 为零，READ 导出 TX 起点仍为 arena 基址。规则由共享 [MemoryLayout.h](../../thrift/transport/urmalab/MemoryLayout.h) 实现；4 KiB 注册要求、参照源码版本及现场证据见[故障说明](16-two-host-troubleshooting.md#64-kib-write_imm客户端退出-1服务端正常退出)，不由目标机可能采用的页大小或大页策略推断。

源码：[ProcessMemoryPool.h](../../thrift/transport/urmalab/ProcessMemoryPool.h)、[ProcessMemoryPool.cpp](../../thrift/transport/urmalab/ProcessMemoryPool.cpp)。

上述公式描述payload/control arena，不含Core总Part环、Operation/Flight/SG描述符、IOBuf metadata及设备资源。
ABI3的Part环按连接`txSlots`配额预分配，替代旧`maxWrites × maxParts`矩阵；它与本节进程级注册池是两种独立优化。
AA已测得约256MiB/端的描述符RSS下降，不表示减少了连接RX承诺容量或注册arena，见[61章](61-20261027-aa-baseline-closeout.md)。

```cpp
PoolConfig config;
config.connection = queues;  // txSlots 是连接配额，rxSlots 是窗口额度
config.txSlots = globalTxCapacity;
config.receiveWindows = rxWindowCapacity;
config.maxBytes = registeredMemoryBudget;
auto memory = std::make_shared<ProcessMemoryPool>(config);
auto native = std::make_shared<NativeProcessPool>(nativeConfig, memory, importLimit);
native->prewarm();           // serve/connect 前；失败不进入业务阶段
```

进程可以按设备、NUMA 策略、应用权限域建立多个 pool 对象；并非跨全部设备和租户强行共享一个段。当前通过进程的 `numactl --membind` 策略约束 NUMA，不做自动节点选择。`ArenaMemory` 已支持显式 HugeTLB、普通分配及大页失败回退；这不等于已验证目标设备的 NUMA 或大页性能收益。配置和实际分配记录见[内存分配说明](17-memory-allocation.md)。

## 15.2 资源归属与热路径

| 资源 | 归属及申请时机 | 连接结束 |
|---|---|---|
| arena、local segment、exported segment | 进程池；启动申请/触页/注册 | 池退出且 DMA 安全后注销 |
| URMA context | NativeProcessPool | 最后资源退出后销毁 |
| imported remote segment | 进程池内有界缓存；按远端池身份复用 | 活跃引用归零后可保留供短连接复用 |
| TX payload slot | 全局空闲位图；序列化输出时借用 | 完成覆盖/READ ACK 确认后归还 |
| RX/control window | 连接建链或预备连接池借用 | DMA 安全且最后业务引用释放后归还 |
| Jetty、JFR、JFC/JFCE | 连接独立 | 后台清理；不把未知状态的队列重新分配 |
| byte stream offset、credit、CQE 关联、timeout | 连接独立 | 随连接清理 |

池的 TX 分配使用 64 位空闲位图和 CAS；不是逐次 malloc/register。每连接仍保留本地配额状态，用来限制单个连接占满全局 TX 容量。位图耗尽时显式失败，不进入同步扩容、注册或隐式复制。

```cpp
localSlot = reserve_connection_quota();
globalSlot = processPool.acquireTx();
if (globalSlot == invalid) {
  release_connection_quota(localSlot);
  return exhausted;
}
txMemory[localSlot] = globalSlot;
return Lease(connectionResources, localSlot);
```

序列化 factory、IOBuf Lease、WRITE/READ 生命周期继续沿用既有接口。READ offer 发送的是实际全局 TX 地址相对导出 TX 区的偏移；不能再用连接本地槽位编号计算远端地址。WRITE 的偏移仍相对该连接 RX window，NativeProvider 在检查边界后加上窗口偏移。

源码：[Core.cpp](../../thrift/transport/urmalab/Core.cpp)、[UrmaAsyncTransport.cpp](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)。

## 15.3 RX 预留的约束

共享池已经消除每条空闲连接的整组 TX payload 预留，RX 仍需配置。若要求每个空闲连接随时接收一次大块 WRITE，且发送前没有额外申请目标地址的交互，接收端就必须提前提供有效目标容量。这份已经承诺的容量不能同时借给另一连接。

因此当前 WRITE 实现使用小而固定的连接窗口和 credit。不能把 `rxSlots=64, slotBytes=4MiB` 原样带到数千连接，再宣称进程池解决了内存规模问题。应根据突发量、业务保留 RX 数据时间、credit 归还时间调整 `rxSlots`，并测量 `remoteCreditStalls` 和尾延迟。

```text
初始窗口小 → 内存少，但突发可能等待 credit
初始窗口大 → 突发余量大，但每个空闲连接也保留更多容量
```

继续缩减 RX 占用有三种不同机制，不能混为一项已实现特征：

1. READ 接收目标可在收到 offer 后从全局 RX 池借用；需要把当前按连接 RX 槽编号的状态机改为可变物理槽映射。
2. WRITE 可通过既有反向控制消息发布新增窗口描述，按信用扩大/缩小窗口；首次无目标额度仍要等待，不能承诺消除这个依赖。
3. 共享 JFR/CQ 或复用物理连接可以进一步摊销资源，但需要接收分发和连接隔离机制。当前 JFR/CQ 仍连接独立。

本轮没有把上述三项标为完成。固定窗口是明确的容量合同，既不是临时注册慢路径，也不是可无限扩展的内存保证。

## 15.4 建链仍要交换什么

外部握手为 `URMARPC3`；Endpoint 固定 160 字节，按网络字节序编码。版本不匹配直接拒绝，不在含糊的布局上尝试兼容。

| 字段 | 用途 | 是否随连接变化 |
|---|---|---|
| magic/version、mode、slot/stride、sendChunk | 解析和容量校验 | 配置变化时变化 |
| EID、UASID、Jetty ID、Jetty token、TP/priority | import/bind 当前远端队列 | Jetty 相关随连接变化 |
| session | byte stream 与 READ offer 代次 | 是 |
| exported segment descriptor、地址、长度、权限、token | 导入远端池；本地构造合法 SGE | 池重建时变化 |
| poolEpoch（偏移 132） | 区分池重建/进程重启后的旧描述 | 池重建时变化 |
| receiveWindowOffset（偏移 140） | 当前连接相对 RX 导出区的窗口起点 | 是 |
| receiveWindowBytes（偏移 148） | 当前连接可访问的 RX 窗口大小 | 随配置或窗口租借变化 |

JFS/JFR/JFC 的本地指针不跨进程交换；使用 Jetty 接入时不需要逐一发送这些本地对象。SEND 不导出远端数据 segment。

缓存键包含本地共享 context，以及远端 poolEpoch、完整 segment 描述、权限和 token；不把每连接 session/窗口偏移放进 segment 缓存键。缓存命中后仍校验本连接窗口边界。仅以 IP、PID、虚拟地址或 token 中的一项作为键都不够。

每次 hello 仍内联完整描述。这样缓存未命中可直接 import，不需要先询问“是否认识 pool ID”再补发描述。优化的是驱动注册/import次数，而不是为节省几十个控制字节增加一次 RTT。缓存有限，只有没有活跃引用的条目可淘汰；容量耗尽时不能注销正在被 DMA 使用的条目。

源码：[NativeProvider.cpp](../../thrift/transport/urmalab/NativeProvider.cpp)、[TransportFactory.cpp](../../thrift/transport/urma_rpc/TransportFactory.cpp)。

## 15.5 短连接时延拆解

```text
T_ready =
  本地取得或准备资源
  + TCP 控制连接建立
  + Endpoint 双边交换及线程排队
  + remote segment cache lookup / 首次 import
  + remote Jetty import + bind
  + receive prepost
  + EventBase 交接
```

这不是所有阶段都串行的精确加法；采集应使用各阶段实际起止时间，并保留重叠关系。应用侧 `ready_ns - attempt_begin_ns` 是可直接比较的建链总时间。

```mermaid
sequenceDiagram
    participant P as 启动与资源预热
    participant E as 连接 EventBase
    participant S as setup executor
    participant R as 远端
    P->>P: allocate / prefault / register process pool
    P->>P: 可选预备未绑定连接
    E->>S: 取得预备资源或准备连接队列
    S-->>E: Core + RX/control window
    E->>R: 控制 TCP + hello(队列、池描述、窗口、session)
    R-->>E: hello
    E->>S: 校验并查 segment cache
    alt 首次对端或池代次变化
        S->>S: import segment
    else 缓存命中
        S->>S: retain existing import
    end
    S->>S: import Jetty / bind / prepost
    S-->>E: ready
```

共享注册和 import 缓存不能消除首次远端 import、Jetty import/bind、TCP 建链、调度等待。预备连接池只能提前准备本地尚未绑定的队列，不能提前绑定未知 Jetty，也不能保证任意连接突发永不耗尽。

`NativeProcessPool::prewarm()` 负责共享 context 和注册段，不创建连接队列。队列预备通过独立开关 `--urma_prepared_connections=K` 启用，默认 0：

```cpp
// 启动时；K 个未绑定的 Core 已有本地队列和 RX/control window。
prewarmPrepared(options, K);

// setup executor
auto prepared = options.preparedPool->take(); // 取空显式失败；没有同步创建 fallback
prepared->core->bindOwner();
prepared->core->connect(peerEndpoint);       // import/cache lookup, bind, prepost

// 独立的单线程补充 executor
// 同时最多一个补充任务，每个任务最多构造 K 个资源。
replenish_ready_cores();
```

补充线程与负责远端 import/bind 的 setup executor 分开，避免本地 queue-create 排在当前握手的 bind 前面。已绑定或失败的 Core 不回到预备池；未使用的预备 Core 在停止时走既有退休路径。后台任务只保留共享 State，不保留自己的 executor，避免最后引用在 executor 线程上触发自我 join。

预算必须满足 `active + readyPrepared + retiring + quarantined <= receiveWindows`，退役服务的 admission 容量也要覆盖这些项。预备池占用的是实际 RX/control 和队列资源，并非无成本提速；持续建链速率超过后台补充速率时仍会耗尽。源码：[PreparedReservoir.h](../../thrift/transport/urma_rpc/PreparedReservoir.h)、[TransportFactory.h](../../thrift/transport/urma_rpc/TransportFactory.h)。

远端缓存的 metadata 锁只覆盖查找、引用与发布；未命中和淘汰的 SDK 调用由独立冷路径锁串行化。同 key 并发未命中在取得冷路径锁后再检查，合并为一次导入。已有其他 key 的命中不等待这把冷路径锁，异步事件 ACK 也不等待缓存 SDK 操作。`importCalls/importSuccesses` 是实际 SDK 尝试/成功数，`importMisses/importFailures` 还可能包含容量拒绝，不能互相替代。

同进程反复建链必须保持 `NativeProcessPool` 活着。每轮退出 client 进程会重建自己的 context/内存池，不能用这种测试证明客户端缓存命中。服务端也要持续运行，不能每个 round 重启。

## 15.6 共享内存的回收条件

共享模式面向同一受信应用/权限域。整个导出段的硬件访问权限大于单个连接窗口，软件边界校验不能提供对恶意远端的硬件隔离。不同租户应使用不同权限域/池；不能把 session 或 generation 当作硬件撤销 DMA 权限。

对遵守协议的对端，旧 WR 只引用它已经取得的窗口或源槽位。回收必须保留这些地址，直到确实可以复用：

```cpp
on_tx_lease_release(slot):
  if (completion_proved_safe || provider_retired)
    global_pool.release(slot);
  else
    mark_retained(slot);  // 不回到全局空闲位图

on_connection_retire():
  stop_new_posts();
  require_peer_quiesced_for_exported_windows();
  drain_and_destroy_local_queues();
  drop_remote_segment_active_reference();
  // 应用 IOBuf / factory 仍可持有 Resources
  release_window_only_after_last_resource_reference();
```

本轮特别修正了共享池下的区别：旧连接独占 arena 时，Core 销毁后的槽位状态不会使别的连接取得该地址；共享模式中，若 Lease 析构直接归还槽位，就会产生迟到 DMA 写入新请求的错误。因此新增 `txSafe` 与 retained 状态，未知完成的槽位保持占用。异常连接不因超时或空 CQ 自动恢复容量。

进程池 context 的异步事件必须统一消费、确认和传播，不能由多个连接各自读取同一 async fd 而丢失别人的错误。CQ/JFCE 仍属于各连接，批量完成和 owner EventBase 的既有规则不变。

本地 SDK 的 `urma_cmd_delete_jfr()` 仍调用 `wait_async_event_ack()`，该路径没有像部分其他队列删除函数那样检查 non-blocking 标志。见 [urma_cmd.c](https://gitcode.com/openeuler/umdk/blob/adcf6e5c624a633aeff9df423c3458c822a55e28/src/urma/lib/urma/core/urma_cmd.c#L1005)。因此本轮新增 `asyncConsumerDead`：已知唯一事件消费者不可恢复地退出时，provider 退休和进程池销毁直接保留资源，不进入可能永远等 ACK 的 SDK 删除调用。测试注入 `get_async_event=EIO` 和未确认事件，检查后续删除/注销次数保持零。

这个保护不等于能取消已进入 SDK 的等待。如果删除已开始，随后设备或事件接口发生不可恢复错误，当前 SDK 的同步等待仍可能阻塞后台回收线程；本模块不能安全地取消该调用或释放仍被它引用的内存。该故障竞争需要目标 SDK/驱动的有界退出契约和设备故障测试，不用本地 shim 通过替代这个结论。业务 EventBase 不执行这些删除调用。

## 15.7 参考代码与采用范围

| 参考 | 本地源码证据 | 本轮采用 |
|---|---|---|
| brpc + ubsocket | [ubiobuf.cpp](/root/redis_dev/brpc/src/butil/ubiobuf.cpp)、[umq_ub.c](/root/redis_dev/ubs-comm/src/hcom/umq/src/umq_ub/core/private/umq_ub.c) | 输出 allocator 接管；按设备内存池注册；按远端进程身份共享 import |
| Redis on URMA | [ub_provider_native.c](/root/redis_dev/redis/src/urmatransport/ub_provider_native.c) | context/已注册 arena 缓存；返池前验证队列、target、bind 状态已安全清理 |
| datasystem | [urma_manager.cpp](/root/redis_dev/yuanrong-datasystem/src/datasystem/common/rdma/urma_manager.cpp) | 整池注册后分配；复用健康连接以摊销建链与远端导入 |

ubsocket 当前引用计数归零后可能销毁远端 import，不能直接称其已实现“无连接期间持续缓存”。本轮为短连接保留有界空闲缓存，并独立统计命中、未命中、淘汰与失败。

## 15.8 验证与性能采集

本地功能测试包括：多连接共享少量 TX 槽、SEND/WRITE/READ 实际槽映射、RX 引用超过连接寿命、未知 DMA 阻止复用、并发位图分配、容量上限。测试 provider 用 memcpy 模拟 DMA，只验证状态机和数据内容。Native ABI shim 验证真实适配器调用、注册/import计数与资源释放顺序，不代表真实设备 DMA。

短连接基准增加 `--connection_rounds`，同进程反复执行 connect/load/drain/close；`connection_sample` 记录成功与失败、attempt/ready/close 时间；`process_pool_snapshot` 记录双端池占用和 Native 缓存累计计数。分析入口：[connection_pool_lab.py](../../tools/fbthrift-lab/connection_pool_lab.py)。

```bash
# 在原 Redis UB 环境的 fbthrift 构建/功能入口成功后，沿用其地址、CPU、
# NUMA、库路径和制品信息；output 必须是新的目录。
python3 tools/fbthrift-lab/connection_pool_lab.py prepare \
  --base /absolute/path/to/two-host-plan.json \
  --output /absolute/path/to/new-connection-plans
bash /absolute/path/to/new-connection-plans/RUN-CONNECTIONS.sh
```

生成器分别输出 functional、active、churn、churn-pause、prepared 计划；前四项显式关闭队列预备，最后一项在共享注册池固定的条件下比较预备容量 0/4。生成时按最终展开的双端参数检查内存预算及 active/prepared/retiring 容量。完整默认矩阵共 195 个进程对运行，计划本身不表示这些实验已经执行。

| 实验 | 固定项 | 观察项 |
|---|---|---|
| 私有池 vs 共享池 | 连接数、payload、在途量、轮询和 CQE 设置 | 注册次数、RSS、locked memory、建链 P50/P99 |
| 同 peer 连续短连接 | 双端进程不退出 | 首次 import 与后续 cache hit、注销/淘汰、close→reclaim |
| 多 peer 网状连接 | 每进程活跃度和业务量 | 每进程容量、全局端点数、cache 容量压力 |
| 空闲连接多、活跃连接少 | 总连接数逐级增加 | TX 是否只随活跃量增长；RX/control 保留成本 |
| 突发与长时间持有 RX | 注册预算固定 | pool misses、credit stalls、业务时延、被持有窗口 |
| 失败/进程重启 | 同地址的新 poolEpoch | 错误传播、旧导入不误命中、未知 DMA 资源不复用 |

PROF/perf/BPF 应分别采集 setup executor、owner EventBase 和后台回收/补充线程。对 `urma_register_seg`、`urma_import_seg`、`urma_create_jetty`、`urma_bind_jetty` 做实际调用计数/耗时探针；Native 内置计数用于交叉核对，不能替代驱动实际延迟。以同一采样窗口记录 CPU、RSS、page faults、上下文切换、队列长度、进程池高水位和业务 P99。

2026-10-20 夜间从开发机再次连接 Redis 双机地址 `76.53.151.39` / `76.53.151.40`，SSH 仍超时。本地没有 UB 设备，暂不填写 URMA 建链延迟或相对 TCP 的收益数值。

本轮最终构建包含 client/server、ProtocolBench 和全部相关测试目标。最终二进制的 9 次测试运行、15 项 TCP 功能回归、6 项无硬件握手检查均通过；共享池/Core、Native SDK shim、预备连接容器另通过 ASAN/UBSAN 检查。51 项采集工具测试、11 项部署入口测试通过。完整记录见 [工程状态](engineering-status.json) 和 [本轮验证清单](/root/redis_dev/.build-fbthrift-lab/process-pool-validation/validation.json)。

Native shim 在每种模式的 25 次短连接测试中检查到：同一进程池只创建 1 个 context；SEND 注册 1 次，READ/WRITE 注册 2 次；同一远端池的大块传输 segment 只导入 1 次。这些是 SDK 调用次数断言，不是设备耗时测量。195 组计划目前仅完成生成与参数校验，所用 base 是本地验证 fixture；在目标机执行前，必须从该机已经成功的双机计划重新生成。

## 15.10 20261023 池数值与退役诊断

[30章](30-20261023-focused-performance-analysis.md)补回旧54项池数值。共享pool的context=1、SEND注册1/bulk注册2，
bulk 20次建链仅一次成功segment import、19次cache hit；prepared连接将后续setup降到约0.67–0.72ms。
该计时不包含进程prewarm，setup也不等于首RPC。不同peer/权限域仍需独立导入。

churn K4末快照`receive_windows_in_use=20`、`quarantined_receive_windows=16`，
不能从关闭成功判定全部内存已回收，也不能只凭末态判永久泄漏。
`Resources`首次retire失败会增加隔离窗口数，成功retire后若外部lease/IOBuf引用仍在，窗口直到最终析构才归还。

[NativeProvider](../../thrift/transport/urmalab/NativeProvider.cpp)和[benchmark输出](../../thrift/benchmark/transport_lab/TransportConfig.h)
新增进程池冷路径诊断：

```cpp
retire_attempts++;                     // 含重试；成功后再次调用不累加
stage(delete_jetty);                   // 进入可能同步等待的SDK调用前发布阶段
if (delete_jetty(...) != success) {
  retire_blocked_delete_jetty++;        // 事件累计，不是失败连接数
  return false;                       // 保留DMA隔离，不假装资源已经安全
}
// 所有原有条件满足：清除pending阶段，retire_completions++，只记首次成功。
```

阶段覆盖peer quiescence、异步事件消费者、jetty转ERROR、通知排空、CQ排空、flush、unbind和各SDK对象删除。
`retire_pending_*`是当前阶段gauge，既包括等待下一次重试，也包括正在SDK调用中；`retire_blocked_*`是返回false累计数。
completion包括未完成prepare的provider，因此不能直接与接收窗口相减。快照和状态迁移使用独立冷路径mutex；
post/poll热路径不增加锁或原子，原完成、ACK、故障隔离条件均保留。

[六条件工具](../../tools/fbthrift-lab/retirement_workflow.py)沿用旧K4共享池churn/churn-pause合同，
默认只生成，显式`--execute`串行运行并打印identity/pool。它用于确定阻塞阶段，不是长稳验收；
完成后再决定是否需要延长停止后观测或修复具体回收路径。操作与生命周期见[19章E](19-performance-diagnostics-workflow.md)。

## 15.11 20261023 六条件复测：通知门槛阻止退役推进

[1130-011](../../tmp_log/20261023/1130-011)完成 SEND / WRITE_IMM / READ、K4、5轮、
轮间暂停0 / 20ms共六项。1953–1956行身份记录覆盖这六项的全部12个端点：
server制品SHA256为`cfd1f45760ce16d15752dcaf19f758d8a6d5601acbb43a2ca6c2eab48bc53394`，
client为`98f8e93d28c4d756744592df4adce317712f73dc29184face6b7c2be76a01eb6`；
server checkout为`4302447dd47444a7130fccb5190439af50dad111`，工作树干净。
该制品已经包含15.10的诊断，**尚不包含下面的退役流程修复**。

六项的RPC执行均完成，但12个端点的`retire_completions`全为0。server末态均为
`connections_active=20`、`receive_windows_in_use=20`、`quarantined_receive_windows=20`、
`retire_pending_notification_empty=20`；通知阶段分别阻止了15,208–16,262次退役尝试。
client通常仍有16个窗口停在同一阶段，最后一轮的4个连接还受末快照时点影响。
`retire_blocked_peer_quiescence`、异步消费者死亡、flush和删除错误计数均为0。
详见[六条件逐端点证据](validation/20261023-retirement-progress/six-conditions.json)。

因此这些未完成退役的provider不能仅解释成“SDK对象已清理、应用引用还没释放”。
但原指标没有记录`wait_jfc`的返回值与errno，不能判断现场反复返回的是正数通知、
中断，还是负值EAGAIN。现有`pool_run.valid_for_comparison=true`描述连接/RPC采样合同，
**不代表资源生命周期验收通过**。[1107-008](../../tmp_log/20261023/1107-008)重打印的旧54项
没有新退役字段，不能用打印器更新把历史缺失指标变成0。

### 退役推进与删除条件分开

[NativeProvider::retire](../../thrift/transport/urmalab/NativeProvider.cpp)原先执行：

```cpp
modify_jetty(ERROR);
consume_and_ack_one_notification_batch();
if (!sdk_wait_returned_empty) return false;
poll_one_cq_batch();
flush_one_jetty_batch();
```

如果通知源持续活跃，且必须消费CQ才会安静，这个顺序将使CQ和flush始终得不到推进。
即使刚消费的是最后一个短通知批次，也必须多等一次后台退役轮次来取得SDK返回0。
本地回归可复现前者；它是已修正的进度缺陷，尚不能宣称是目标环境的唯一触发原因。

新流程保留每轮有界处理和原DMA安全条件，最后独立检查通知FD：

```cpp
require_peer_quiescence_if_bulk_region_was_exported();
require_shared_async_ack_consumer_alive();
modify_jetty(ERROR);
consume_and_ack_one_notification_batch(); // 致命错误仍停止退役

cq_drained = poll_one_cq_batch_is_short();
flush_drained = flush_one_jetty_batch_is_short();
// CQ满批时仍推进flush；每个来源最多一个有界批次。
// n < 0或n >调用者提供的容量均拒绝，不能解释为已排空。
if (!cq_drained || !flush_drained) return false;

pollfd notification{jfce_fd, POLLIN, 0};
int ready = poll(&notification, 1, 0);
if (invalid_fd || ready < 0 || unexpected_revents) return false;
if (ready != 0) return false;            // 下一轮由SDK取出并ACK
unbind_and_delete_native_objects();     // 此前条件全部满足才进入
```

`poll`在jetty进入ERROR、CQ和flush推进之后执行；flush可能产生新的通知，不能复用更早的
“空”观察。代码不直接`read(jfce_fd)`，不把SDK的负EAGAIN、EINTR或ERESTARTSYS当成空队列。
POLLERR、POLLHUP、POLLNVAL和无效FD均阻止删除。此前SDK返回的每条有效通知已执行ACK；
返回短批次后FD无可读事件，可以直接继续，而不强制再等一个返回0的SDK调用。

### FD判空的源码依据和适用边界

这是现有EventBase通知watcher使用的同一可读性合同。检查依据是以下固定版本的本地源码：

| 仓库与版本 | 源码与合同 |
|---|---|
| kernel `b4dd2fe430c3639bee54ae12d50b7db124211a04` | [uburma_event.c:263](/root/redis_dev/kernel/drivers/ub/urma/uburma/uburma_event.c:263)：非阻塞wait在`event_list`空时返回`-EAGAIN`；[297行](/root/redis_dev/kernel/drivers/ub/urma/uburma/uburma_event.c:297)的JFCE poll在同一锁下检查同一个列表，非空时报告EPOLLIN；343行在timeout=0时选择非阻塞路径。 |
| UMDK `adcf6e5c624a633aeff9df423c3458c822a55e28` | [urma_cmd.c:2557](/root/redis_dev/umdk/src/urma/lib/urma/core/urma_cmd.c:2557)：timeout=0/EAGAIN转为0；[urma_cmd_tlv.c:1284](/root/redis_dev/umdk/src/urma/lib/urma/core/urma_cmd_tlv.c:1284)执行并返回ioctl结果；[bondp_api.c:2383](/root/redis_dev/umdk/src/urma/lib/urma/bond/bondp_api.c:2383)通过嵌套epoll等待物理JFCE、读取并ACK物理通知。 |

FD无可读事件只证明检查时没有排队通知，不能单独证明远端不会继续DMA。peer quiescence、
ERROR、CQ/flush排空、异步ACK消费者存活和最后引用释放等条件仍分别执行。
以上是本地源码合同，不是部署SDK/驱动的二进制同源证明；设备故障、延迟通知以及SDK删除阶段
仍需目标验收。15.6说明的“SDK删除已经同步阻塞后无法安全取消”的边界没有因此消失。

### 新增九个冷路径累计计数

[NativePoolSnapshot](../../thrift/transport/urmalab/NativeProvider.h)和
[process_pool_snapshot输出](../../thrift/benchmark/transport_lab/TransportConfig.h)增加：

| 字段 | 含义 |
|---|---|
| `retire_wait_calls` | 退役阶段调用SDK wait次数。 |
| `retire_wait_events` | 健康正返回累计的通知记录数，不是调用次数。 |
| `retire_wait_empty` | SDK返回0且errno为0/EAGAIN的次数；与最终FD检查分开记录。 |
| `retire_wait_again` | SDK负返回且errno为EAGAIN的次数；只分类重试，不据此认定为空。 |
| `retire_wait_interrupted` | 非正返回、errno为EINTR/512的次数。 |
| `retire_wait_errors` | 该次SDK通知消费不健康，包括异常记录；继续隔离资源。 |
| `retire_notify_fd_empty` | CQ/flush推进后，最终FD检查没有就绪事件的次数。 |
| `retire_notify_fd_ready` | 最终FD检查仍可读，需再消费/ACK通知的次数。 |
| `retire_notify_fd_errors` | FD无效、poll失败或异常revents的次数。 |

errno在SDK wait返回后立即保存，避免ACK或其他调用覆盖。计数仅由`retire()`更新，
不在post/poll数据路径增加锁或原子。`retire_pending_*`仍是当前阶段数量，
`retire_blocked_*`仍是失败尝试累计，`retire_completions`仍不等于已经释放的RX窗口数。

### 本地回归与六条件目标复测

[验证清单](validation/20261023-retirement-progress.json)保存准确源码SHA256、Release Native 2/2、
ASAN/UBSAN Native 2/2及两项变异测试。三个传输模式均覆盖12类故障连续失败两次，另检查：
CQ推进前持续产生通知；flush之后到达通知；后台线程停在flush时由另一线程投递通知；
真实POLLNVAL；通知/完成记录越界；中断返回后仍须独立FD证据。将旧通知前置门槛放回，
或删掉最后FD检查，回归都会失败。ASAN关闭泄漏检查是因为既有末尾测试故意保留未ACK的
SDK对象到进程退出，不表示已经证明无泄漏。shim没有模拟真实DMA、网络或设备故障。

环境恢复后，按[19章](19-performance-diagnostics-workflow.md)的
[retirement_workflow.py](../../tools/fbthrift-lab/retirement_workflow.py)再次执行同六项，
沿用K4、5轮、暂停0/20ms、CPU/NUMA和内存配置；使用新输出目录，打印双端制品身份、
Native计数和每轮池快照。不要先扩大矩阵来掩盖资源未回收。

```text
运行合同：六项RPC/连接成功；注册/import复用仍成立。
资源合同：停止后provider完成退役；当前pending不持续增长；窗口最终可归还。
诊断合同：新九字段实际存在；缺失不能当0；SDK返回分类与FD判空分别解释。
```

server最终停止后应观察到active/pending/quarantine回到0；client末快照若仍处于最后4个连接
活跃或异步退休阶段，应先核对stage、时间和后续快照，不能机械要求每条快照为0。
若provider已退役而窗口仍在，才继续检查外部引用。若仍停在通知阶段，用新SDK返回分类和
FD结果确定下一步；不得为了通过验收强制归还窗口。六项成功之后仍需持续短链和故障测试，
不能从5轮推断网状拓扑和长时间运行已经通过。

## 15.12 F.2之后每次退役调用的通知排空限额

F.2 已执行 15.11 的六条件复测，目标制品来自 `89bd640bf3`。12 个端点均为
`retire_completions=0`，且 `retire_attempts == retire_wait_calls == retire_wait_events == retire_notify_fd_ready`。
server 的 20 个窗口全部仍在用/隔离；client 末快照仍有 20 个在用、16 个隔离。
该证据指向通知持续可读，不能改写为“provider 已退役，只等外部引用”；完整数据见[34.5](34-20261023-f2-performance-and-next.md#345-退役没有通过从cq推进收敛到通知积压)。

后续修改把每个 provider 的一次冷 `retire()` 调用从一个 SDK 通知批次改为最多 16 个，
每批请求上限仍为 16 条。短批次不等于已空；仅在返回正数且 FD 仍可读时继续下一次 wait。
用调用次数限额确保其他 provider 和 CQ/flush 得到推进，不修改热 `consumeEvents()` 的单次调用合同。

```cpp
// 伪代码：对应 NativeProvider::retire，非热路径轮询预算。
drain_and_ack_notifications(/*max_wait_calls=*/16, /*max_events_per_wait=*/16);
poll_cq_one_bounded_batch();
flush_jetty_one_bounded_batch();
if (!peer_quiesced || !cq_drained || !flush_drained || !notification_fd_empty())
  return retain_and_retry;
delete_in_dependency_order();
```

[本地验证](validation/20261023-retirement-notification-quota.json)包括 Release 与 ASAN/UBSAN 各 2/2，
35 条单次返回一条的积压分为 16+16+3 次调用排空；257 条积压仍允许另一 provider 在轮次间完成。
恢复旧限额 1 或扩大为 32 的变异均被回归拒绝。错误/重试返回、最终 FD 判空和 DMA 安全前提保留。
**这次修改尚未目标验收。** 下一步仍先运行原六条件并验资源回落，不据本地排空测试宣称短链长稳通过。
