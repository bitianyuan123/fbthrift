# 14. URMA v2：大块传输、完成与资源寿命

2026-10-27定版复核：标题中的v2是本章开发阶段名，当前控制握手/Endpoint采用wire v3，独立SDK为0.3.0/ABI3。
首版按[62章](62-20261027-ab-final-baseline.md)保留AA带已知缺陷制品；原严格性能目标未通过，本版不再新增候选或采集。
最后的server共享timer派发16→1确实缩短提交前等待，但P99回退22.37%，不采用；默认16不变。
以下各带日期段落是当时的实施/验收记录，“待测”不构成本版新待办；新应用实际接入入口见[64章](64-urma-sdk-application-integration.md)。

### 当前架构与修改边界

| 层次 | 实际实现及修改作用 | 独立交付/北向边界 |
|---|---|---|
| 字节流和资源 | [Core](../../thrift/transport/urmalab/Core.h)、[ProcessMemoryPool](../../thrift/transport/urmalab/ProcessMemoryPool.h)：lease、流顺序、credit、SEND/WRITE/READ和关闭 | 独立core，无RPC方法、消息边界和认证 |
| 设备 | [NativeProvider](../../thrift/transport/urmalab/NativeProvider.h)：注册、import、post、CQ及安全退役 | 独立native；不提供业务连接或任意地址零拷贝API |
| Folly连接 | [UrmaAsyncTransport](../../thrift/transport/urmalab/UrmaAsyncTransport.h)：进展、fd/timer、IOBuf寿命、背压 | 依赖Folly和Thrift，未进入独立SDK；不是已发布的通用ConnectionDriver |
| Rocket接入 | [TransportFactory](../../thrift/transport/urma_rpc/TransportFactory.h)：异步setup、URMARPC3、routing和可选prepared pool | 现有RPC服务方法/IDL保持；应用显式选择传输和资源配置 |
| 缓冲/编码 | [BufferedTransport](../../thrift/lib/cpp2/transport/core/BufferedTransport.h)、[ResponseIOBufFactory](../../thrift/lib/cpp2/transport/core/ResponseIOBufFactory.h)：可选egress能力和注册输出factory | 直接把序列化最终输出放入TX lease；普通业务对象的分配/反序列化不自动消失 |

`Core::Config`默认SEND、batch/signal16、gather1、callbackBatchWrites=false、system内存。
RPC `Options`的polling默认为adaptive/timer，直接构造`UrmaAsyncTransport`不传策略时是event；
shared timer默认false，process pool默认空、prepared默认未启用、strictZeroCopy默认false。
AA的gather8/8µs spin/10µs timer/turn1等是显式实测配置，不是所有应用和负载的新默认。
业务代码不用改成读写URMA对象；仍需要框架层注册输出factory、接收IOBuf寿命、连接初始化和错误处理的改动。
普通堆buffer、别的Core的TX和RX lease均不能直接冒充本Core可发送TX。
具体编码接点包括client的[RequestChannel输出queue](../../thrift/lib/cpp2/async/RequestChannel.h:328)、
server的[HandlerCallback同步factory作用域](../../thrift/lib/cpp2/async/processor/HandlerCallback.h:560)与
[GeneratedAsyncProcessorBase最终输出分配](../../thrift/lib/cpp2/async/processor/GeneratedAsyncProcessorBase.h:281)。
这些是框架修改，不能表述为“只换传输、序列化路径完全未改”；也没有把业务IDL替换为免序列化协议。

2026-10-27 Y：[1055分析59](59-20261027-y-dispatch-and-transport-cost.md)区分当前目标性能与新代码。
Core使用按txSlots预分配的固定Part环，Operation持区间，FIFO整体释放；Flight/SG引用不因环复用失效。
adapter使用独立在途staging链，回调重入及部分借用失败先回收节点，避免假耗尽；不足仍明确拒绝，不热路扩容。
新增bulk关闭修复：提前观察到QUIESCED时保存offset，匹配STOP到达后才确认对端静默，
重复/不匹配/未发本端STOP仍报错。原反例在旧Core软件provider中也复现，并非本轮SEND瓶颈证据。
SDK0.3.0/ABI3要求C++消费者重建，wire v3不变；本地软件验证与目标复测分别记账。

2026-10-26 T更新：[2020结果54](54-20261026-t-turn-budget-and-write-stages.md)已验证`bb29b00d4d`的
31标准功能、6候选功能、18control、2app及2record。small turn1同时改善吞吐和CPU/RPC；multi turn1
以QPS−1.65%换CPU/RPC−3.69%、P99−5.66%，仍比TCP多56.26% client CPU/RPC，不能称基线收敛。
实际写入段已分成提交前与提交后；本轮仅消减共享timer常态保活引用，设计与边界见14.17，目标收益待测。

2026-10-26 R历史：[1750结果52](52-20261026-r-candidate-costs-and-reply-handoff.md)已验证`e2a0fd296e`制品的
31项标准功能、6项候选功能、18项control与2项app。SG8小包多并发仍有约1.89倍TCP的client CPU/RPC，
接收后让出已命中但没有消除这一差距。本轮在成功TX回收处增加按位图word合并归还，并直接移动构造Lease，
见14.15；两项仅有本地软件验证，1750不是其性能结果。普通unary回复增加采样`replyReady`，用于拆开原
`processBegin→processEnd`，见[流程26](26-current-flow-and-load-model.md#31-r新增回复准备完成观测)。
以下带日期的段落保留各轮实现和验证状态。

2026-10-26 M新增：[Core](../../thrift/transport/urmalab/Core.cpp)在`progressWithCompletions()`的`finish()/deliver()`
同步回调范围内暂存写请求，退出范围即沿用原pump提交；独立write及显式递归progress仍立即推进，
peer FIN前先flush已接受的响应。`Config::callbackBatchWrites`当前默认false，benchmark可0/1消融；
`callback_batched_writes`计接受并延后即时pump的写次数，不等同WR/post。
同批首响应可能等待后续同步回调，需一并测尾延迟。53个Core场景及28个adapter场景通过Release与ASAN/UBSAN，
[本地验证](validation/20261026-callback-write-batching.json)、[设计与实测边界45](45-20261026-m-analysis-and-optimizations.md)。
Config/Counters布局变化，SDK消费者需重编译。1200的31功能通过，但本RPC的callback计数全部0，
未证明收益，现恢复默认关闭；[结果46](46-20261026-m-results-and-order.md)与[默认变更验证](validation/20261026-m-default-off.json)。

2026-10-23 I更新：31功能、六项双端退役、两项record全部通过；退役收尾降到30.5–46.3ms而通知数量级不变。短周期timer系统调用得到采样支持，本轮新增可选同EventBase共享timer，目标收益待J；详见[37章](37-20261023-i-retirement-and-timer-profile.md)。以下H/G/F.2状态按各自版本保留，当前步骤为19.J。

2026-10-23 H更新：六项双端退役终态已通过，SEND K4的10µs cap提高吞吐并增加系统态CPU；本轮新增退役调度/时钟修改尚待设备验收，见[36章](36-20261023-h-retirement-and-idle-cap.md)。Provider新增默认false的重试提示，旧二进制SDK/派生provider消费者须重新编译。

2026-10-23 G轮更新：原16次通知quota已使server六条件全部回收；client需新增冷终态等待验收。本轮仅跳过MetadataPool中已空lease的重复reset，保留真实释放/同步合同。详见[35章](35-20261023-g-retirement-and-timer.md)；当前操作见19章H。

批量提交、选择性 CQE、通知合并、忙轮询/自适应轮询、大块 WRITE/READ、业务 payload 直接编码到注册内存，均属于本轮实现范围。这里替代第 6、10 章早期方案中“先 staging、以后再做直接传输”的实施顺序。真实 UB 双机性能仍以目标环境的原始测量为准。

实现入口：[Core.h](../../thrift/transport/urmalab/Core.h)、[Core.cpp](../../thrift/transport/urmalab/Core.cpp)、[NativeProvider.cpp](../../thrift/transport/urmalab/NativeProvider.cpp)、[UrmaAsyncTransport.cpp](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)。

**2026-10-23 F.2 状态更新：** `89bd640bf3` 的 owner-turn、RX 合链和退役推进修改已完成目标构建、31 项功能及定向性能采集，详见[34 章](34-20261023-f2-performance-and-next.md)。SEND 组合修改在四类负载的吞吐中位提高约 3.3%–3.6%，不能拆分成各补丁独立收益；六项短链实验的 12 个端点仍为 `retire_completions=0`。随后新增的 Native 冷退役通知排空，在每个 provider 的一次 `retire()` 调用中最多执行 16 次 `wait_jfc`，继续推进 CQ/flush，最终独立判空后才允许删除。该新增修改仅完成[本地验证](validation/20261023-retirement-notification-quota.json)，目标验收待执行；资源合同补充见[15.12](15-process-pool-and-short-connections.md#1512-f2之后每次退役调用的通知排空限额)。以下各节保留各自开发时的测量与验证状态。

2026-10-22 在已有批量/预注册合同上增加提交游标、常驻 scratch 和 CQ 通知消费优化，见 14.7；[该轮测量](24-20261022-performance-analysis.md)属于改前二进制，不是这些改动的收益验证。

## 14.1 配置、建链与内存布局

```cpp
enum class TransferMode { Send, WriteImm, Read };
// 省略其他配置字段
uint32_t batchSize = 16;       // <= 32
uint32_t signalEvery = 16;     // 每批末尾另强制signal
uint32_t maxParts = 0;        // 0选择txSlots，启动时固定分配
uint32_t sendChunkBytes = 4072;
```

`slotBytes` 是注册输出容量，`sendChunkBytes` 是 SEND 单帧 payload 上限。SEND 的 TX 大槽和 RX 小槽独立计算 stride；WRITE/READ 使用大块目标槽。另有固定控制槽和在途描述符。内存在连接交给 owner EventBase 前分配和触页。

```text
SEND:  [TX large slots][RX small frame slots][fixed control/header slots]
WRITE: [TX serializer output][alignment gap][RX exported write windows][fixed control slots]
READ:  [TX exported serializer output][RX read destinations][fixed control slots]
```

Native 冷路径注册本地 arena；WRITE/READ 再注册需要暴露给远端的窗口，权限限制在相应区域。建链交换固定 160 字节 Endpoint，包含模式、容量、会话代次、Jetty 和 segment/token/window 描述；使用网络字节序，不传 C++ struct 布局。当前外部控制握手为 `URMARPC3`，旧版本不会被当作新 Endpoint 解析；本次对齐修复不改变协议版本。[TransportFactory.cpp](../../thrift/transport/urma_rpc/TransportFactory.cpp)。

WRITE_IMM 的 RX 导出区起点必须满足本地审查到的默认 UDMA TABLE 模式 4 KiB 对齐要求。[MemoryLayout.h](../../thrift/transport/urmalab/MemoryLayout.h) 只在 TX 区之后补齐起点，不改变槽 stride 或 RX 长度；填充计入 arena 预算但不属于远端导出范围。READ 的 TX 导出区仍从已对齐的 arena 基址开始。2026-10-21 双机 64 KiB WRITE_IMM 用例停在 `register_exported_window`，旧 `262208×32` 偏移余 2048 字节；现场、SDK/kernel 参照 commit 及诊断边界见[故障说明](16-two-host-troubleshooting.md#64-kib-write_imm客户端退出-1服务端正常退出)。这些本地源码版本不等同于测试机安装版本。

```cpp
// setup executor：可能阻塞，只在冷路径运行
prepare_arena_and_queues();
register_local_arena();
register_exported_window_if_bulk();
exchange_fixed_endpoint_over_control_connection();
validate_mode_capacity_generation_and_rights();
import_remote_segment_and_jetty();
bind_and_prepost_receives();
handoff_to_connection_eventbase();

// owner EventBase：无按请求注册/import
acquire_preallocated_lease();
serialize_into_registered_output();
post_prepared_work();
```

`max_msg_size`、CTP SEND 完整帧上限、`max_read_size`、`max_write_size` 分别核对。MTU 不能当作 WRITE/READ 总长度上限。实现不修改全局 provider 参数或系统库。

### 14.1.1 注册对齐、ARM 页大小与大页

本次 **4 KiB 足以满足已核查 UDMA TABLE 路径的注册地址对齐约束**，不是“4 KiB 对齐即可保证任意设备注册成功”。设备能力、权限、pin 内存资源以及 SDK 版本仍需满足各自条件。当前 allocator 提供 `system`、`hugetlb`、`prefer_hugetlb` 三种模式，分别是普通分配、强制显式大页、大页优先并允许记录后回退。已完成的软件测试不证明 ARM 不同页配置或大页硬件验收；配置与生命周期见[内存分配说明](17-memory-allocation.md)。

| 层次 | 作用及约束 | 当前处理 |
|---|---|---|
| UMMU MAPT 权限表 | `MAPT_VPAGE_SHIFT=12`；TABLE grant 起始 VA 按 4096 对齐 | arena 基址对齐；WRITE_IMM 的 RX 导出起点再补齐 |
| ARM Linux 基本页 | 内核配置可为 4/16/64 KiB；GUP 按系统页固定整个覆盖范围 | 不把基本页大小当作 MAPT 粒度；驱动自行按 `PAGE_MASK` 处理 pin 起点 |
| 显式 HugeTLB / hugetlbfs | 整块分配、映射及释放遵守实际大页粒度 | `ArenaMemory` 保存实际映射长度，使用对应的 `munmap` 释放；预算计入向大页取整的容量 |
| 透明大页 THP | 内核可提升或拆分底层页，应用可不感知 | 不据此强制所有通信槽或子窗口按大页对齐 |

源码依据为[故障说明中的固定版本](16-two-host-troubleshooting.md#64-kib-write_imm客户端退出-1服务端正常退出)：kernel `drivers/iommu/hisilicon/perm_table.c:37,506` 使用固定 4 KiB 权限粒度，`drivers/iommu/hisilicon/sva.c:225` 另外选择 4/16/64 KiB 地址翻译粒度。`drivers/ub/urma/hw/udma/udma_common.c:86` 从 `va & PAGE_MASK` 开始 pin，并未要求用户传入的 VA 必须等于这个页起点。因此，不能仅因 ARM 基本页为 64 KiB，就推导出 TABLE 注册必须按 64 KiB 对齐。

显式大页应让内核返回适当对齐的映射，保存实际映射长度；`mmap` 文件 offset 和 `munmap` 地址/长度须遵守所选大页粒度。**整块映射的大页对齐，不等于每个注册子区域、每条 SGE 或每个消息都要大页对齐。** 当前路径的子区域仍遵守 TABLE 的注册要求；以后若切换 provider 或引入更严格的注册接口，应同时满足它们的约束，不能只把 4096 替换成 2 MiB。ARM 支持的大页尺寸还随基本页配置而异，不能固定假定 2 MiB。[Linux mmap 手册](https://man7.org/linux/man-pages/man2/mmap.2.html)、[ARM64 HugeTLB 文档](https://docs.kernel.org/arch/arm64/hugetlbpage.html)、[THP 文档](https://docs.kernel.org/admin-guide/mm/transhuge.html)。

后续大页工程验收需记录 `getconf PAGESIZE`、`/sys/kernel/mm/hugepages/` 支持的尺寸及实际 arena 的 `/proc/<pid>/smaps` 映射证据；覆盖普通页、THP 开/关、所选显式大页，尤其检查“4 KiB 对齐但不在基本页/大页边界”的注册子区域、非整页长度、多个窗口、失败清理和原授权边界。增加填充只应计入容量，不能为获得对齐而扩大对端访问权限。注册/传输硬件通过后再评估大页对 pin 时间、建链延迟、RSS/锁页量和稳态性能的影响。

## 14.2 批量 post 与选择性完成

```cpp
// 控制逻辑伪代码；实际字段布局见NativeProvider。
for (i = 0; i < batch.count; ++i) {
  wr[i].next = i + 1 == batch.count ? nullptr : &wr[i + 1];
  wr[i].complete_enable =
      (i + 1) % signalEvery == 0 || i + 1 == batch.count;
  wr[i].comp_order = 1;
}
post_jetty_send_wr(batch.head);
```

每个 signaled WR 关联其覆盖的同批前缀。只有成功的顺序完成才释放该前缀。READ 使用相应 fence，不能用后续控制 SEND 的完成提前回收仍被 READ 使用的源。

批尾强制 signal，所以低并发可能仍然每 WR 一个 CQE。这是完成和资源释放的要求，不能为了降低统计比值而让最后一个请求等待下一批。接收 repost 也使用 WR 链。

```cpp
switch (post_result) {
  case Accepted:  keep_all_sources_until_completion(); break;
  case Unposted:  roll_back_only_proven_unposted_work(); break;
  case Uncertain:
    stop_new_posts();
    fail_callbacks_exactly_once();
    retain_dma_resources();
    // bad_wr不是通用的已接受前缀凭证；不重放业务字节。
}
```

错误 CQE 即使对应 unsignaled WR，也必须进入失败路径。重复或不属于有效在途记录的完成不能再次归还 lease。native 通知合并与选择性 CQE 是两个不同控制，见[第 12 章](12-v2-performance-design.md)。

## 14.3 三种传输路径

| 模式 | 热路径数据操作 | 远端信息来源 | 源内存可复用条件 |
|---|---|---|---|
| SEND | 注册大 buffer 子区间与预注册 header 组成 SGE，分片 post | 建链 Jetty | 覆盖所有片段的本地成功完成 |
| WRITE_IMM | header + 注册 payload 两个源 SGE，直接写入既有远端窗口并通知 | 建链 segment/window，运行时计算槽偏移 | 本地写完成；远端窗口复用另需接收方归还 credit |
| READ | offer 携带源 offset、length、source ID、session；接收方直接 READ 到注册 RX 目标 | 建链 segment + 当前 offer | 本地 offer 完成且对端累计 READ 完成确认 |

WRITE_IMM 不在每个大块发送前请求目标地址或申请目标内存。credit 表示可以使用的既有目标窗口，只有上层释放 RX lease 后才能归还；收到 CQE 不等于应用已经用完数据。

```mermaid
sequenceDiagram
    participant S as 发送方 owner EventBase
    participant N as URMA设备
    participant R as 接收方 owner EventBase
    participant A as Rocket与业务
    Note over S,R: 建链已完成窗口注册、描述交换与import
    S->>N: batch WRITE_IMM(header SGE, registered payload SGE, window offset)
    N-->>S: selected TX CQE
    N-->>R: WRITE_IMM notification
    R->>A: movable IOBuf(RX lease)
    A-->>R: 最后一个引用释放
    Note over R: 归还连续已释放窗口的credit
    R->>S: 反向数据header捎带credit；无反向数据时控制帧
```

READ offer 已携带本次读取所需信息，不再查询 descriptor。READ 本身仍有控制发送、远端读取和源释放确认几个阶段，不能描述成与 WRITE_IMM 相同的通信次数。累计确认优先捎带反向消息，没有反向流量时单独发送，保证单向流量能继续。

```mermaid
sequenceDiagram
    participant S as 发送方 owner EventBase
    participant R as 接收方 owner EventBase
    participant N as URMA设备
    participant A as Rocket与业务
    S->>R: OFFER(source offset, length, ID, session, watermark)
    R->>N: batch READ(remote source, registered RX target)
    N-->>R: successful ordered CQE
    R->>A: movable IOBuf(RX lease)
    R->>S: 累计READ完成确认，优先捎带反向消息
    Note over S: offer本地完成且remoteDone，才能复用TX源
    A-->>R: 业务引用释放，复用本地RX目标
```

READ 源释放与接收侧业务释放是两个事件。READ 完成后数据位于本地目标，源可以释放；业务仍可持有本地 RX lease。WRITE 则覆盖对端窗口，须等对端业务释放才可再次使用该槽。

模式由 `--urma_transfer_mode=send|write_imm|read` 选择，双方一致。目前没有按消息长度自动混用三种模式；对比测试分别记录模式和实际 WR 计数。

## 14.4 关闭、错误与隔离

SEND 收到对端 FIN 后禁止新业务发送，只等待本地**已经发布**的 TX WR 完成。
对端读完响应与本地应用取到发送 CQE 不是同一事件，不能在 FIN 到达时直接取消尚未取到 CQE 的成功发送。
正常顺序为本地 TX CQE、write success、EOF；期间保留注册 lease。不向已经发出终止通知的对端补发 FIN 或新业务数据。
未发布完的业务数据明确失败，错误 CQE 仍报错；迟迟没有本地 CQE 时由 adapter 的发送超时终止，未设置时使用 5 秒上限，并沿退役路径保留不确定 DMA 的资源。

Rocket 收到 EOF 时也必须遵守注册分配器生命周期：传输已不可接受新发送，就不再为可选关闭通知申请注册缓冲区；关闭通知分配失败不得越过 `noexcept` 读回调终止整个进程。
这不改变普通业务响应的失败语义，也不采用普通内存/TCP 回退。标准 TCP 半关闭及背压路径保持原有逻辑。
本次现场、源码链路和回归入口见[故障说明](16-two-host-troubleshooting.md#urma-首项完成收发后服务端-bad_alloc--sigabrt)。

正常大块关闭分成 STOP 和 QUIESCED。一个 FIN 不足以证明安全：本地暂时没有工作时，对端仍可能有 READ offer 在途；若 FIN 后继续处理该 offer，会在已宣称停止后发起 DMA。

```cpp
drain() {
  stop_accepting_new_application_writes();
  finish_existing_outbound_data_and_source_release();
  send_STOP(final_stream_offset);
}
on_peer_STOP(final_offset) {
  finish_receiving_and_reading_through(final_offset);
  wait_until_no_data_or_read_flight_remains();
  send_QUIESCED();
  prohibit_all_subsequent_dma_posts();
}
on_peer_QUIESCED() {
  provider.peerQuiesced();
  // 本地QUIESCED完成后，才能完成双方正常关闭。
}
```

取消、超时、设备错误和不确定 post 不会产生远端停止证明。退役线程执行 ERROR/flush/unbind/delete/unimport/unregister；失败的资源闭包保留在有界隔离容量中，不释放仍可能被 DMA 访问的内存，也不重新发请求。

正常关闭使用 adapter graceful 路径，继续驱动 EventBase 直至停止协议结束；客户端性能窗口结束后再做该步骤，单独记录关闭成功/失败。`closeNow()` 是中止路径。业务仍持有的 IOBuf lease 也会延长 arena 寿命。

## 14.5 资源与验证

SEND 2 MiB 以 4072 字节分片，协议开销前需要 516 个接收片段。当前计划以 1024 个小 RX 槽做 C1 功能验证，要求硬件 JFR/CQ 深度允许；不满足时明确记录该计划跳过。WRITE/READ 的 2 MiB 用 4 MiB 槽容纳编码/headroom，并配置较少大槽。

固定容量限制仍存在，超过配置就返回明确容量错误；消除硬编码 16 节点上限不等于无限链、无限并发。容量、连接数、应用持有时间和回调进度共同决定峰值内存。

```text
Core FakeProvider:
  批量/选择性完成/部分提交、SEND分片/WRITE/READ
  credit和源寿命、交叉关闭、重复与错误CQE
  WRITE窗口对齐、填充计入预算、私有/共享池实际槽映射
Folly + generated Thrift:
  注册输出来源、超过16节点、64KiB/2MiB逐字节校验
  strict adapter、EVB公平性、callback和关闭寿命
Native SDK shim:
  C ABI参数、WR链、操作/权限、moderation、import/cleanup
  远端注册4KiB起点、导出范围不扩张、NULL/扩展拒绝诊断
  不证明真实设备行为与硬件性能
UB server1 + agent1:
  实际native功能、压力、TCP对照和perf/BPF
```

上列是分层验收内容，执行状态以[工程状态](engineering-status.json)及原始日志为准，不能把测试目录存在当作测试已通过。

入口 [run-server1.sh](../../tools/fbthrift-build/run-server1.sh) 继承 Redis 双机环境，运行新功能计划后运行短 TCP/URMA 对比。[v2_plans.py](../../tools/fbthrift-lab/v2_plans.py) 另提供并发扫描、轮询/batch/signal/moderation 消融及应用/perf/BPF 计划。验收检查真实 transport、模式、两端复制计数、错误和完整捕获；缺证据记 unverified。

`send_wrs` 是 Core 所有 TX 提交 WQE 总数，需结合 `write_wrs/read_wrs/control_wrs` 分解；`send_cqes` 同理。`raw_*_bytes` 是传输逻辑数据及控制字节，不能当作 NIC 线上字节或 UB 协议头开销。

## 14.6 全景实验后的热路径改造

[全景结果](22-panorama-results-and-optimization.md)同时显示大消息 SEND 和小消息多连接的扩展问题。本轮先改造能从源码确认的重复工作；不修改 wire 协议、不扩大硬件队列默认值，也不据本地测试宣称双机吞吐收益。

- **RX 顺序和重叠检查**：只维护尚未交付的有序接收区间，按字节偏移查询；交付最早区间。索引在连接创建时预留，数据路径不扩容。它仍可能移动实际驻留的索引项，不宣称任意乱序下恒定成本。
- **释放与重投**：最后一个 IOBuf 引用释放时，把确切槽号发布给 owner。owner 消费后才改变可复用状态、推进 WRITE credit 或重投 SEND；保持“应用已释放→owner 已接收释放→允许远端覆盖”的顺序。arm/disarm 使用 acq_rel 交换与释放线程同步；尾部消费释放后再次推进 bulk，避免 READ 目的地或 WRITE credit 已可用却进入等待。
- **READ 与批量压力**：offer 按流偏移处理，缺少前缀时不让后续 READ 占满目的地；整批未提交时回滚偏移、索引和状态。需要对端接收槽的提交批限制为对端声明容量，纯 READ 提交保留本地批预算。
- **TX 与元数据空位**：使用预分配的原子位图，每次检查一组 64 个槽；满池继续返回容量不足，不新增隐式分配。跨线程 release/acquire 保留内存发布关系。PMR 元数据释放通过地址计算块号，不再遍历整个元数据池；末次释放保留 pool 的局部强引用。
- **完成和回调**：本地 WR 标识携带槽号与代际，先验证当前活跃记录，再遍历该 signaled 完成覆盖的同批成员。旧完成、错误完成、不确定提交不会因索引优化而获得提前释放权。owner 内的 pending callback 复用空闲索引，完成时只清理本次使用的 lease。
- **READ 固定连接信息**：Native session 在 prepare 时生成，运行期间不变；Core 在 connect 时缓存一次用于 READ offer。公开 endpoint() 仍按原接口返回完整描述，不把新缓存暴露为额外协议字段。
- **Native 提交**：只初始化本次提交的 WR/SGE 条目；每个实际使用条目仍完整清零，未使用数组尾部不会交给 SDK。字节统计复用已校验的合计。

`rx_scan_steps` 现在统计检查/消费的索引项及二分比较，不统计 vector 移动、全部指令或设备工作。旧版全表扫描与新版索引的该计数可用于解释算法工作量，不能直接换算 CPU 时间。注册、IOBuf 引用、选择性 CQE、READ 源确认、正常关闭及错误隔离仍遵守本章原有合同。

验证覆盖有序与乱序 RX、重叠拒绝、重投未提交重试、跨线程释放、槽/代际复用、过期 CQE、部分分配失败和回调重入；分层结果和待做的目标机对照见[优化台账](22-panorama-results-and-optimization.md)。

## 14.7 提交游标与常驻临时存储（2026-10-22）

观察到单个 EventBase 的高 CPU 和长回复区间后，继续删除 `pump/pumpBulk` 的重复扫描与初始化。算法仍在连接 owner 上执行，保持顺序和确定的容量限制：

```cpp
// Core，省略校验、信用及错误隔离；示意源码中的状态推进。
write(...) {
  op.nextUnsubmittedPart = 0;
  ++unsubmittedOperations_;
}
pump() {
  for (operation : operations_from(submissionHead_, unsubmittedOperations_)) {
    for (part : operation.parts_from(operation.nextUnsubmittedPart)) {
      prepare_into(submissionScratch_); // 连接创建时一次初始化
      result = post_batch();
      if (result == Unposted) rollback_prepared_bytes_and_flights();
      else if (result == Uncertain) fail_without_replay();
      else advanceSubmission();       // 只跨过全部已被接受的 part
    }
  }
}
```

此前每次空 poll 后可再次扫描所有尚未完成、但已全部提交的 operation/part。现在提交游标与完成游标分离：等待 CQE 不阻止提交游标前进，失败未提交也不能使它跳过数据。SEND 分片、WRITE、READ offer 共用该不变量；READ 的入站 read WR 不冒充出站 operation 已提交。环复用测试包含多 part、Unposted 恢复和 data CQ 乱序。选择性完成每批读取一次 provider 能力，递减计数替代每 WR 的虚调用/取模，批尾仍强制 signaled。

`Core::submissionScratch_` 与 `NativeProvider::completions_` 在创建对象时初始化；空轮询不再清零整个数组。Native 仅处理 SDK 返回的 `[0,n)` 条目，IMM 仅在接收 WRITE_WITH_IMM 时读取。它不是把未初始化数组交给解析器，也不跳过真实 WR 的必要初始化。成本是每连接常驻固定大小的两个数组；没有按 RPC 新增内存注册、额外控制消息或复制。

`finish()` 遇首个未完成 part 即返回；READ ACK watermark 依据递增 id，在首个超界 part 停止。lease 原子发布、CPU worker 唤醒及 SDK lock_free 标志未削弱：前者关系到丢唤醒，后者还涉及 bonding 内部恢复线程，单一应用 owner 不能证明 SDK 内部无并发。

本轮 CQ 订阅与通知 ACK 合并见[12.0](12-v2-performance-design.md#120-cq-事件订阅与批量消费2026-10-22)。目标验收需要同版两端功能与三次重复性能，尤其检查小包 K4、高并发、大包 SEND、busy/adaptive/event、背压、关闭和资源退役；本地测试不能替代 ARM/UB 实测。

## 14.8 根据 1356 热点消除扫描与重复推进

[1356 日志](../../tmp_log/20261022/1356-004)中，64 B/C64/K4 的服务端
`Core::retainedWriteBytes()` self 分别为 SEND 32.22%、WRITE 35.89%、READ 30.68%。
旧 getter 每次遍历 `maxWrites × maxParts` 个 lease，基础配置为 64×32，
上述 C64 实验实际扩为 128×272；成本与当前实际在途数量无关。
[Core 源码](../../thrift/transport/urmalab/Core.cpp)现在维护 owner 线程计数：

```cpp
// 伪代码：字节数是被 Core 持有的注册槽容量，不是尚未发送的 payload。
write(parts) { take_leases(parts); retainedWriteSlots_ += parts.size(); }
finish(op) {
  advance(op.nextIncompletePart); // 仅跨过 completed && successful
  if (!all_completed(op)) return;
  release_leases(op);
  retainedWriteSlots_ -= op.count;
  callback();                    // 扣除先于回调；回调可能再次 write
}
retainedWriteBytes() {
  return (retainedWriteSlots_ + bool(finLease_)) * stride;
}
// close/fail 不清计数；成功 retire 才释放不确定 DMA 并清零。
```

`nextIncompletePart` 与提交游标独立。完成标记单调，但 CQE 可以乱序；遇到第一个未完成或失败 part
立即停止，下一次不用从 0 再扫。READ 的 pending offer 按 stream offset 排序且互不相交，
新范围只需 `lower_bound` 和前后相邻区间检查；已有溢出、重复、跨界校验保留，区间端点相接合法。
插入有序数组仍可能移动元素，不声称所有 READ 操作都成为 O(log N)。

[适配器](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)合并 drive 内的本地推进请求：

```cpp
scheduleProgress() {
  if (driving_) progressRequested_ = true;
  else runInLoop(this);
}
drive() {
  cancel_already_queued_callback();
  do {
    progressRequested_ = false;   // 即将 progress，消费此前请求
    core.progress();             // 回调可重新置 true
    if (must_arm_event()) { arm(); continue; } // arm 后必须重查
  } while (polling_budget_allows());
  updateBufferState();           // 回调也可能写入
  if (yield || progressRequested_) runInLoop_next_turn();
}
```

不能直接写 `if (driving_) return`：最后一次空 poll 或 BufferCallback 内的写入可能得到
`Unposted`，既没有已投递 WR，也没有将来的 CQE。必须保留下一轮重试。新测试故意删除 pending
标记会确定失败，覆盖这一漏推进路径。`writeChain()` 还将链长、节点数、注册归属校验合为一次遍历。

本轮不增加 post/控制消息、内存注册或 payload 复制，线协议与默认轮询策略不变。
软件验证和可复现 getter 微基准见[验证记录](validation/20261022-os-record-optimization.json)；
目标 ARM/UB 当前不可用，性能收益未测。[25 章](25-20261022-os-record-analysis.md)记录测量依据与未优化原因。

## 14.9 20261023 空轮询与 IOBuf 元数据

[29章](29-20261023-performance-analysis.md)的当前record仍将`Core::progress`列为热点，
典型条件全连接生命周期空poll比例约98%–99%。原`Completion completions[16]`在每次poll前执行成员默认初始化，
即使返回0也清空数组；[NativeProvider::poll](../../thrift/transport/urmalab/NativeProvider.cpp)与FakeProvider均覆盖返回前缀全部字段。

```cpp
// 伪代码，对应Core.cpp；仅owner线程允许调用progress。
progress(budget) {
  if (not_ready_or_draining()) return 0;
  if (budget == 0) return progressWithCompletions(0, nullptr);
  if (completionScratchInUse_) return progressReentrant(budget);
  completionScratchInUse_ = true;
  done = progressWithCompletions(budget, completionScratch_.data());
  completionScratchInUse_ = false;
  return done;
}
[[gnu::noinline]] progressReentrant(budget) {
  Completion nested[16];  // 回调重入不能覆盖外层尚未处理的CQE
  return progressWithCompletions(budget, nested);
}
```

每Core增加16个完成项的常驻存储（本地ABI384bytes），没有增加WR、注册或传输次数。
`noinline`用于防止编译器把重入数组的初始化上提到普通路径，局部反汇编及微基准见
[Core验证](validation/20261023-core-progress/README.md)。仍保留预算、releaseArmed RMW、队列发布、错误和完成语义。
零预算依然排空释放/推进既有语义，不能直接返回0。三层重入回归覆盖SEND/WRITE/READ，错误共享scratch的变异会失败。

[MetadataPool](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)把Holder与512-byte PMR块合并成Slot。
旧方案有Holder位图和Block位图两次申请/两次归还，新方案只需要一组；storage容量仍为
`2 * (txSlots + rxSlots)`，冷路径增加有界lease/PMR bookkeeping，不减少节点容量。

```cpp
// PMR storage包含Folly IOBuf node + SharedInfo，payload仍是注册arena。
wrap(lease): acquire_slot(); retain_pool(); slot.lease = move(lease);
releaseData(slot): slot.lease.reset();             // data-free != metadata-free
pmrDeallocate(slot): return_slot_after_last_storage_reference();
returnSlot(slot):
  keepAlive = move(slot.pool_reference);
  slot.lease.reset();
  bitmap.release(index);                         // 此后不能再访问slot
```

原IOBuf node可在reserve/unshare之后继续活着；也可先销毁node而clone仍持有SharedInfo/payload。
因此不能在data-free回调提前复用PMR块。构造失败时`constructing`防止allocator回滚先发布槽、catch再次碰已被其他线程复用的对象。
跨线程位图原子、pool强引用和lease发布顺序均保留。Folly升级若改变单次PMR分配尺寸/次数，会显式失败，不隐式回退到热路径heap。
两个新增寿命回归及错误提前发布变异见[本地验证](validation/20261023-targeted-optimization.json)。

这两项不改变Rocket帧、SEND/WRITE/READ控制消息、信用、池注册和默认轮询。0925/0949已完成目标功能及定向对照，
小包C1改善、K4 SEND基本不变，见30章；不能借旧制品的record百分比推导独立收益。IRQ解析目标已有效，旧partial原件仍保留原状。

## 14.10 20261023 定向验收后的协议字段读写

[30章](30-20261023-focused-performance-analysis.md)的新制品record显示2MiB SEND的`get64`仍占client5.53%、server3.79% self。
SEND每个小片段都要解析协议头；批量post和选择性CQE减少提交/完成次数，但不消除逐片头部处理。
[Core](../../thrift/transport/urmalab/Core.cpp)将固定宽整数读写改为以下形式：

```cpp
// 代码节选；mixed-endian保留原逐字节回退。
uint64_t n;
std::memcpy(&n, p, sizeof(n));  // 允许非自然对齐，不把byte*强转为uint64_t*
if constexpr (std::endian::native == std::endian::little)
  n = __builtin_bswap64(n);
return n;
```

32位及put方向同理。读取宽度仍严格为4/8字节，没有改变wire格式、校验、消息次数或payload拷贝。
这不是免序列化；普通Thrift对象仍按协议编码。`memcpy`在此是固定宽安全访问的C++表达，不是新增大块staging。
[测试](../../thrift/transport/urmalab/tests/CoreTest.cpp)使用文字黄金字节、16种偏移、边界值和写入哨兵，不只检验互逆round-trip。
[局部微基准](validation/20261023-core-wire-integers/README.md)在x86上减少helper成本；不作为ARM/UB或RPC收益证明。
上一14.9补丁已由0925/0949目标日志验收；本节字段读写修改由1115/1130目标构建及定向完成验证。
wire前后2MiB control三重复未显示端到端收益；get64未出现在新record的top3不能证明成本为0，见31章。

## 14.11 20261023 轮次级释放通知与连续 RX 合链

[31章](31-20261023-poll-wire-retirement-analysis.md)中的新目标制品仍有高比例空poll；2MiB SEND的server IO线程
`Core::complete/deliver/progressWithCompletions`分别占该record的self 6.03%/2.97%/2.55%，
worker `Lease::reset`为5.72%。这些是同端点、同record的观察，不把跨线程百分比相加。
本节是这些记录之后的开发版本；1130中的目标制品没有下述两项修改。

`Core::ProgressBatch`在一个有界owner轮次中摊薄RX释放通知的原子操作。
接口见[Core.h:224](../../thrift/transport/urmalab/Core.h#L224)，实现见
[Core.cpp:1271](../../thrift/transport/urmalab/Core.cpp#L1271)，使用点见
[UrmaAsyncTransport.cpp:705](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp#L705)。

```cpp
// 伪代码。所有progress与scope必须位于同一owner线程，scope跨越的工作有界。
{
  Core::ProgressBatch turn(core); // outer entry: exchange(false, acq_rel)
  while (polling_budget_allows()) {
    done = core.progress(64);     // 有外层scope：不重复depth增减/arm RMW
    // CQ仍按既有策略poll -> arm -> poll；不能省略arm后的CQ重查。
  }
}                                // outer exit: exchange(true, acq_rel)
                                 // 然后repostReleased；bulk再pumpBulk
updateBufferState();
if (yield || progressRequested_) schedule_next_turn();
```

独立调用`progress()`仍建立自己的scope；0预算仍消费释放并推进可提交的READ/credit。
显式嵌套scope计深度，回调内的同步`progress()`借用仍在调用栈上的外层scope。
最终drain期间深度保持1，重入不能再把`releaseArmed`设回false；之后才退出外层scope。
最后一次释放发生在arm前，由RMW acquire其发布，再由最终drain消费；发生在arm后，生产者观察true并写eventfd。
`Lease::reset`先发布MPSC节点、再RMW通知的顺序、跨线程原子及DMA安全条件保持。
不能用普通load/store替代这些RMW。Core增加一个owner深度字段，不增加payload申请或注册。

`drive`在scope析构和`updateBufferState`之后再次检查`progressRequested_`。
即使最终bulk推进/错误回调或buffer回调写入新请求且provider返回`Unposted`，仍保留下一轮重试；
不能因为while内部已经决定等待而忽略回调中新提交的工作。`ProgressBatch`必须在返回事件循环或睡眠之前析构。
默认`maxPollsPerTurn=8`、时间上限和CQ/Timer策略未改。D的32/64单连接退化不能用本地空循环的结果覆盖。

接收优化只作用于movable ReadCallback。`hasContiguousRead()`是owner对当前队首的只读判断，
要求offset正好连接已交付前缀、状态为Ready且不是FIN；不poll、不等数据、不消费槽。
[readDone:477](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp#L477)在同一次`Core::deliver`内合并已就绪连续片：

```cpp
buffer = metadata.wrap(move(rx_lease));   // 每节点继续持有原注册RX lease
chain.appendToChain(move(buffer));       // 只链接节点，不拼接/复制payload
if (++nodes < 16 && core.hasContiguousRead()) return;
auto delivered = move(chain);
nodes = 0;                              // 先清内部状态，再调用可重入的业务代码
readCallback->readBufferAvailable(move(delivered));
```

末片、空洞或FIN之前立即flush，不等16片、不跨后续CQ poll保留待交付链。
这把可用连续片的多次Rocket读取回调合为一次；Folly的IOBuf链长度与Rocket parser链输入已有支持，
参见[FrameLengthParserStrategy.h:236](../../thrift/lib/cpp2/transport/rocket/framing/parser/FrameLengthParserStrategy.h#L236)。
单个到达片仍立即交付；若已就绪的多个RPC帧被合在一起，最早帧会多等最多其余15个节点包装的同步计算，
因此必须复测尾时延。上限是节点数，不是16个RPC，也不是固定字节数。

回调可以暂停/替换ReadCallback、close或销毁transport；外层DestructorGuard和Core dispatching守护继续有效。
error路径释放尚未交付链；普通不可移动读回调仍走原`getReadBuffer`同步copy和暂停/恢复逻辑。
每片lease、IOBuf元数据、RX信用与worker最后引用释放的成本仍然存在，READ ACK仍由本地READ完成决定，
不等待业务释放；WRITE信用仍等待业务引用归还。SEND WR/CQE数、批尾signal、控制消息和线上格式未改。

[验证记录](validation/20261023-owner-rx-optimization.json)包括Core45场景、适配器20场景、
跨线程释放/arm竞争、bulk最后释放推进、逆序CQ、33节点边界、暂停换回调、回调销毁和不足16片的FIN交付。
Release与ASan/UBSan均通过，Folly依赖仍不是全库sanitizer构建。
[微基准](validation/20261023-progress-batch/README.md)显示独立单次API约增加6ns，
8次/轮的空FakeProvider中位改善不足1ns且有主机噪声；RMW次数减少不等于全场景CPU或RPC性能改善。
上述为 F.2 前的软件验证记录。F.2 已补 adaptive/timer 下 C1、K4 与大包的组合收益/退化，见[34.2](34-20261023-f2-performance-and-next.md#342-吞吐时延与cpu代价)；独立 idle 恢复、event 策略和各补丁消融不因此视为已验收。


## 14.12 2026-10-26：同一已就绪链的SEND scatter-gather

这是待双机性能验收的候选，默认`sendGatherParts=1`保留原行为。
显式`--urma_send_gather_parts=8`允许同一次`Core::write`的最多8个连续注册Part进入一个SEND WR，
上限12个payload SGE加一个24字节头。它不跨连接、不等下一次write、不等待满批、不增加控制通信。

```cpp
// 简化语义，实际实现见Core::pump；全部元数据在启动阶段分配。
for (already_ready_parts_in_this_write) {
  spans = {wire_header};
  while (parts_available && spans.payload_count < sendGatherParts &&
         payload_bytes < min(sendChunkBytes, slotBytes)) {
    spans.push(part.next_registered_range(remaining_frame_bytes));
    flight.record(part, used_bytes); // 一个Flight可覆盖多个Part
  }
  post_existing_batch(spans);       // 不合并或复制payload内存
}
// CQE确认该Flight时逐一计入各Part.completedBytes；所有Part完成才完成write。
```

[Core](../../thrift/transport/urmalab/Core.cpp)保留流offset与原wire头，远端仍收到连续帧，
因此不需要新增segment交换或新往返。payload总长受原SEND chunk与RX容量限制；
不因SGE增加突破CTP4096字节（含头）的限制。

[NativeProvider](../../thrift/transport/urmalab/NativeProvider.cpp)校验设备JFS能力，
按`1 + sendGatherParts`申请并核实创建后的Jetty能力；不支持即失败，不隐式拷贝回退。
接收仍是一个连续范围，不把perftest共用TX/RX参数产生的JFR4限制误用到本实现的TX源列表。
WRITE/READ要求gather=1，保持原语义。只初始化实际使用的Span/SDK描述符前缀，
避免扩大WorkRequest容量后给默认SEND或bulk路径增加无用清零。

寿命规则：Unposted必须回退Flight涉及的全部Part；不确定的部分提交使整批失败并保留DMA可能访问的租约，
直到退役证明安全；不能只保留第一个Part。CQE逆序、选择性完成前缀、C1、跨chunk、关闭和回调重入均需测试。
新的`gatheredSendWrs/Parts/Bytes`验证命中；`acceptedBatchWrs/acceptedBatchPosts`单独度量成功提交，
不混入Unposted重试和独立SEND FIN。bulk成功post计数仍含其控制WR，不能叫作纯data-post。

这实现已有注册输出链的设备gather，尚未实现任意共享业务字段的注册slice接口、按字段copy/gather阈值或免反序列化。
Config/WorkRequest/Counters布局改变，SDK升至0.2.0/ABI2并采用带`_v2`的库名；独立消费者必须一起重编。
CMake目标名保持`UrmaLab::core/native`，wire兼容不等于C++ ABI兼容。
目标功能、吞吐/CPU/尾延迟收益与最终基线验收分别记录，见[49章](49-performance-baseline-acceptance.md)。

## 14.13 P目标验证与空推进轻入口

[1621结果50](50-20261026-p-results-and-convergence.md)证明gather8在small/multi功能通过、multi业务收益成立。
仍保留显式配置和SGE能力检查；CPU差距未关闭，不升级为所有模式默认。下列优化仅本地验证：

```cpp
// Core::pump；WRITE/READ原分支不变。
if (state == Ready && unsubmittedOperations == 0) return;
pumpSend(); // noinline重体，确保编译器不把批次栈帧提到轻入口

// Core::repostReleased
if (pendingReposts.empty() && releaseHead.load(relaxed) == empty) return;
repostReleasedSlots();
```

已有未提交数据或接收重投仍进入重体；Draining仍推进FIN。
释放与快照竞争由原末轮arm/drain及eventfd协议处理，不能去掉最后一次队列检查。
本轮加强`progress(0)`数据/接收/FIN重试，保留跨线程释放竞态验证；不改变CQ预算、退避或完成语义。
验证记录见[集成检查](validation/20261026-p-results-integration.json)。

## 14.14 Q热点后的空lease回收与接收后让出候选

[1700结果51](51-20261026-q-profile-and-candidate.md)的目标仍是33bb；client record中
`Lease::reset` self为2.80%，`bondp_poll_jfc`为5.38%，`pthread_spin_lock`为3.40%。
这些热点支持检查实际调用路径；不能把整个函数百分比都计为可消除成本，也不能把新源码视为已经产生目标收益。

[UrmaAsyncTransport::writeChain/MetadataPool](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)
保留原注册槽所有权，只省去空lease上的重复调用：

```cpp
// writeChain伪代码；分配失败、writeStarting关闭仍由PendingWrite清理。
if (!good()) { writeDone(pending, Closed); return; }
pending->leaseCount = 0; // 紧挨Core::write之前；之后可能同步回调并重用pending
core->write(leases, count, writeDone, pending);
// Core成功接管或拒绝清理全部输入后，才调用writeDone。

// IOBuf payload free回调：take()已移走TX lease时不再调用空reset。
if (slot.lease) slot.lease.reset();
```

真实TX完成回收、RX最后引用释放、元数据PMR归还和不确定DMA隔离均保留。该修改不减少注册槽数量，
不改变同步回调的时序，也不等于免除每个Part/IOBuf的所有管理成本。

另有默认关闭的`--urma_yield_after_rx`，只改变Folly适配器让出事件循环的位置，
不修改独立SDK的`PollingConfig`、Core公共类型或0.2.0/ABI2：

```cpp
rxBefore = core.counters().appRxBytes;
done = core.progress(64); // 保留64 CQE上限；未触顶时仍处理到首个空poll
decision = polling.afterPoll(monotonicNs(), done); // 仍读取新时钟，预算优先
if (decision == Continue && yieldAfterRx && appRxBytes != rxBefore) {
  ++rxProgressYields;
  yield = true;
  break; // 退出ProgressBatch仍执行最后release arm/drain
}
// 原有收尾：合并progressRequested，再runInLoop(this, false)。
```

`ArmEvent`后的强制CQ重查、次数/时间预算、adaptive活跃截止时间以及关闭/FIN判断保持。
该开关省去接收交付后适配器继续发起的progress调用，让Rocket或应用已排队的工作先运行；
不新增计时器、控制消息、拷贝或等待满批。它可能增加EventBase轮次，所以必须用吞吐、RTT、
client CPU/RPC、双端生命周期CPU和poll/timer调用一起评价，不能仅凭空poll下降接受。

`transport_summary.yield_after_rx`记录实际配置；`rx_progress_yields`只统计该候选额外让出，
不包含原策略预算让出，零值表示未观测到命中。测试覆盖和当前执行状态见
[Q传输验证](validation/20261026-q-transport.json)；新修改尚无目标性能收益证据。

## 14.15 R：成功TX按位图word归还与Lease移动

[Core::finish](../../thrift/transport/urmalab/Core.cpp)只有在队首operation的所有Part均为
`completed && successful`时才进入归还路径。本轮把连接私有TX arena的逐Part位图原子更新合并为
同word的连续Part掩码更新；一个word含64个槽。这里的批量是**已完成槽的归还**，与post批量、SGE数量和CQ通知无关。

```cpp
// Core::finish，伪代码；不排序、不等待更多完成、不申请临时容器。
if (resources->pool) {
  for (Part& part : operation.parts) {
    txSafe[part.slot].store(true, release);
    part.lease.reset(); // 保留进程池归还/隔离合同
  }
} else {
  word = invalid;
  mask = 0;
  for (Part& part : operation.parts) {
    nextWord = part.slot / 64;
    if (mask && nextWord != word) {
      freeTx.releaseMask(word, mask); // fetch_or(mask, release)
      mask = 0;
    }
    word = nextWord;
    tx[part.slot].store(kFree, release);
    part.lease.clearOwnership(); // 实际代码清除resources、length和offset
    mask |= uint64_t{1} << (part.slot % 64);
  }
  if (mask) freeTx.releaseMask(word, mask);
}
update_operation_and_retained_counters();
writeDone(Status::Ok); // 此时所有槽已发布，可同步重入并再次借出
```

[FreeSlotBitmap::releaseMask](../../thrift/transport/urmalab/FreeSlotBitmap.h)检查范围与重复归还，
使用一次release `fetch_or`发布掩码。借槽沿用acquire CAS；发布前完成该掩码内的状态/Lease清理。
其他CPU worker可借用已发布word，owner随后继续清理剩余word。若Part顺序重新访问同一word，
会发布新的、不重叠的掩码；收益取决于实际槽分布，不保证每operation只做一次原子更新。
每个Part的状态和所有权清理仍在；末尾非满word立即发布，没有延迟回调或满批等待。

未完成、失败、取消及不确定DMA访问不走这个成功回收分支。进程池继续逐槽设置`txSafe`并使用完整
`Lease::reset`，RX最后引用归还、MPSC队列、eventfd、CQE顺序和READ远端完成证明保持原合同。
私有arena不再作仅被进程池分支读取的`txSafe`写入。这些修改不增加通信、注册、拷贝或热路径分配，
也不提前释放设备可能访问的内存。

`Lease(Lease&&)`改为直接初始化`resources_ / slot_ / receive_ / length_ / offset_`，
避免先构造空对象再进入移动赋值的`reset()`。源对象的资源所有权为空；移动赋值仍须归还目标原有Lease，
trim后的长度/偏移和最后引用释放语义不变。独立URMA SDK仍为0.2.0/ABI2，本轮这两项不改变公共布局或配置。

[本地验证](validation/20261026-r-tx-batch.json)包含65个Core场景、跨/重访word、部分末word、
逆序CQE、回调中重借、并发借槽及进程池隔离；Release、Native和ASAN/UBSAN检查通过。
1915的`0a13aad013`已包含这两项修改，但没有分别开关的目标对照；不能用旧`Lease::reset`热点百分比
或跨版本总CPU变化估算两项各自收益。最新结果见[53章S](53-20261026-s-spin-window-and-write-handoff.md)。

## 14.16 S：活跃窗口、IO让出边界与Native描述符

[1915日志](../../tmp_log/20261026/1915-012)的新control为`0a13aad013`，不能与日志开头补印的旧R app混用。
SEND64B/C64/K4、shared timer、gather8下，活跃轮询窗口从50µs减到8µs，
client CPU/RPC中位从3.893024降到3.308616µs（−15.01%），QPS从179177.9到179805.6（+0.35%）。
同一修改在C1/K1使QPS从48951.8降到29667.2（−39.40%）、mean RTT从19.269升到32.632µs。
因此按负载保留显式选择，不能把8µs改成全局默认。SG12虽降低实际WR数，multi CPU/RPC只下降约0.70%，
每post仍有尾CQE，不能通过删除尾完成来换取计数改善。

下一项[19.S IO轮次对照](19-performance-diagnostics-workflow.md#s-io-turn)固定small活跃窗口50µs、
multi为8µs，比较`--urma_polls_per_turn=8/1`；gather8、RX yield关闭和其他条件保持。
这里的次数是每个适配器turn调用`Core::progress`的次数，不是每次provider只取一个CQE：

```cpp
// UrmaAsyncTransport::drive的预算边界，伪代码。
Core::ProgressBatch scope(core);
do {
  completed = core.progress(64); // 内部每批最多16个CQE，总上限64不变
  decision = polling.afterPoll(monotonicNs(), completed);
} while (decision == Continue); // 8→1使已有next-turn continuation更早运行
// 最后release arm/drain、event模式arm后重查、关闭和FIN规则保持。
```

`maxTurnNs=25000`在一次`Core::progress`返回后检查；它不是provider调用或用户回调中的硬抢占。
一个progress内的批量处理、回调重入或SDK调用可以跨过25µs。改变次数预算可能增加EventBase轮数和唤醒成本，
需同时比较吞吐、RTT、client CPU/RPC、双端生命周期CPU及实际策略计数；该候选尚无目标结果。

本轮[NativeProvider::postBatch/receiveBatch](../../thrift/transport/urmalab/NativeProvider.cpp)减少的是描述符重复写入：

```cpp
if (!contains(span.data, span.size) || span.size > UINT32_MAX)
  return PostResult::Uncertain;
sge = {.addr = address, .len = length, .tseg = registered_segment};
// 未指定成员包含user_tseg，值初始化为零；不是先清零再重复写addr/len/tseg。
wr = {}; // 完整保留未使用union字段和reserved flag的零值
```

本地clang19/O2反汇编确认local SGE的5次写入变为4次，指令写入字节从52到28；
这不是设备流量、cache流量或目标CPU收益。Core::write同时仅在`resources_->pool`存在时写`txSafe=false`，
私有arena没有该位的读取方；进程池仍依它选择归还或DMA隔离。WR顺序、最后signaled、Uncertain前缀保护、
租约与关闭合同不变，无新注册、分配、复制或通信。两项只完成
[本地Core/Native及sanitizer验证](validation/20261026-s-native-work.json)，SDK保持0.2.0/ABI2，目标收益待新制品实测。

时延定位也更新到回复交接：当前TCP/SG8同请求样本中`process_begin→reply_ready`为1.126/1.390µs，
`reply_ready→process_end`为106.562/95.649µs；后者含队列与IO消费，不是纯handler或独占队列等待。
原写段43.424/70.784µs仍含WriteBatcher等待。新增`sendSubmitted`在实际batch的
`flushWrites`入口、`socket_->writeChain`前观察该batch的采样回调，以拆分提交前/后的写段；
FD拆分路径不补造时间点，保留missing。该字段须用新制品采集，细节见
[流程与测量边界](26-current-flow-and-load-model.md#7-时延事件在哪里哪些数字可以一起看)。

## 14.17 T：已测轮次取舍与共享timer保活范围

[2020证据](evidence/20261026-t-results.json)只改变每个适配器turn的progress次数8→1，
没有减少每个progress最多64CQE、provider单批最多16CQE的上限。small仍保留50µs活跃窗口，
multi保留8µs；25µs时间预算仍在progress返回后判断。small QPS+6.88%、CPU/RPC−6.47%；
multi QPS−1.65%、CPU/RPC−3.69%、P99−5.66%。保留显式参数，不据两个点修改全局默认。

本轮multi client poll中位13.28M→6.15M，timer settime仍约1.29M。
因此新源码只移除[SharedPollTimer](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)正常schedule/armNext路径的
重复`shared_from_this()`，不改变deadline、设备提交或轮询策略：

```cpp
// 伪代码：普通路径由调用方transport的sharedPollTimer_保持所有权。
schedule(node, deadline) {
  cancel(node); insert(node, deadline);
  if (failed) failPending();
  else if (!dispatching) armNext();
}
failPending() {
  auto keepAlive = shared_from_this(); // 失败回调可能关闭全部连接，必须保活
  unregister(); cancel_continuation();
  while (pending) remove_one_then_call_owner_error();
}
// handlerReady/runLoopCallback会调用owner逻辑，仍保留各自强引用保护。
```

普通插入/设定timer没有业务回调；失败分支返回后不再访问成员。错误、关闭、同owner最后连接销毁及
到期next-turn续跑仍保留原合同，不增加线程、通信、注册或复制。源码减少引用计数不等于已测得同额CPU收益；
不能把record中的pthread_spin_lock百分比归给这一调用。验证见
[共享timer验证](validation/20261026-t-shared-timer.json)及[整合验证](validation/20261026-t-integration.json)。

2020的multi turn8 app已测到URMA写前59.14µs、写后24.91µs；TCP为40.32/4.71µs。
原先的整个write段不能再标作设备耗时；新字段的同请求范围、缺失和FD边界保持14.16及流程26的定义。
直接每RPC flush会拆散当前约13Part/write的有效聚集；直接把poll搬到after-loop又不能保证backend不阻塞，
本轮不以此替代有证据的定点修改。下一步[19.T](19-performance-diagnostics-workflow.md#t-selected-turn)
只复测选定turn1对TCP，并用两对app验证六段，不重复turn8/SG12全矩阵。

## 14.18 U：owner状态内存序、timer读钟与可复现采样

[2058实测](55-20261026-u-selected-turn-and-cost-attribution.md)在turn1下仍有multi client CPU/RPC高TCP54.28%的差距。
旧record给出Core、timer、分配和SDK等线索，但它属于旧turn8制品；不能用其百分比换算本轮可回收CPU。
新修改限于可证明不承担跨线程发布的状态和重复读取，不改传输协议、零拷贝或完成合同。

```cpp
// Core.cpp：RX状态只有Core owner读写。
rx[slot].store(kHeld, std::memory_order_relaxed);
// 异线程Lease销毁仍通过原releaseHead发布归还；这里不弱化release/acquire。
producer: releaseHead.compare_exchange(..., std::memory_order_release);
owner:    head = releaseHead.exchange(..., std::memory_order_acquire);
owner:    rx[slot].store(kReleased, std::memory_order_relaxed);
```

relaxed用于owner内部状态检查，不作为DMA可见性证明；provider完成顺序、内存租约、TX跨线程同步、
WRITE_IMM连续credit及READ ack保持原边界。不能从“RX状态只由owner访问”推导整个内存池无须同步。

```cpp
// SharedPollTimer一次dispatch有一个新cutoff。
for (due_owner : due_snapshot) {
  if (first_owner) {
    ++poll_timer_dispatch_clock_reuses;
    due_owner.drive(notification, cutoff);
  } else {
    due_owner.drive(notification); // 之前的回调可能耗时，必须读新clock。
  }
}
```

首次使用稍早的cutoff开始预算，不延后预算；后续owner不能复用过期时间。命中计数仅说明省去一次读取的路径发生，
不能乘旧clock百分比估计收益。adapter新增计数改变C++布局，需重编相关消费者；独立Core SDK仍0.2.0/ABI2。

测量侧同时修正client周期采样：N1000与K4导致固定命中同一连接，不能靠指南改成997作为工程修复。
[RequestSampling](../../thrift/benchmark/transport_lab/RequestSampling.h)以worker/round稳定seed混合sequence，
阈值选择预计1/N，N0的issue热路无hash，N1全采；不分配、不调用系统随机源。
完成后的业务cohort与每worker cap不变，输出selected/retained/dropped；cap仍按完成顺序截断，
hash也不保证短运行严格均匀。旧summary无sample_policy时不补造新策略。
验证见[采样测试](validation/20261026-u-sampling.json)和[本轮整合](validation/20261026-u-integration.json)。
下一步只按[19.U](19-performance-diagnostics-workflow.md#u-owner-cost)验证同版两点，不把本地通过记作目标收益。

## 14.19 V：在本轮事件循环结束时合并共享timer的物理设定

[2230实测](56-20261026-v-current-profile-and-timer-cost.md)已覆盖U的功能、control、app及当前turn1 record。
首次dispatch读钟复用已命中，但multi client CPU/RPC仍比TCP高54.35%。本轮把优化移到物理系统调用：
原`schedule()`立即尝试`armNext()`，没有更早的物理deadline覆盖时执行`timerfd_settime`；
同一轮后续普通回调却可能取消、替换deadline，或运行到deadline已经到期。
这些调用不承担新的业务进展，却可能带来额外timerfd就绪、read和调度。

```cpp
// 伪代码；实现位于UrmaAsyncTransport.cpp::SharedPollTimer。
schedule(node, deadline) {
  replace_pending_deadline(node, deadline);
  request_after_loop_once();
}
after_loop() {
  if (pending.empty()) return;
  if (!physical_timer_armed && earliest_deadline <= monotonic_now()) {
    eventBase.runInLoop(dispatch, false); // 下一轮推进；不在after-loop内poll
  } else {
    arm_earliest_if_needed();
  }
}
```

共享timer的after-loop回调位于本轮实际执行的普通loop回调之后；它本身按队列快照顺序运行，排在合并回调之后的其他after-loop回调
仍可能改变deadline。因此本次消除的是合并回调之前的临时arm，不承诺同轮所有临时arm都消失。
逻辑deadline仍在schedule时记录，不能把10µs改成“after-loop之后再等10µs”。已有物理deadline仍按原规则保留，
较早的有效物理deadline不重复设置，过期就绪仍需要read确认；pending变空时取消排队的用户态回调。
下一轮到期派发继续采用固定cutoff、最多16个owner；`runInLoop(..., false)`承担下一轮可运行性，
不能只把poll搬到after-loop然后允许backend无限阻塞。错误回调保活、连接迁移/销毁、CQ重新检查与DMA寿命不变。

这是共享timer内部的合并，不改变active/idle预算，不引入周期性常驻timer，不创建新线程，也不改变单连接私有timer。
控制实验检查`settimeCalls/readCalls/dueContinuations`和业务CPU、吞吐、尾部是否同时改善。
系统调用数量降低并不自动证明总CPU降低；新增实现的目标收益仍待[19.V](19-performance-diagnostics-workflow.md#v-timer-arm)复测。

## 14.20 W：没有未归还RX lease时省去通知握手RMW

[0845实测57](57-20261027-w-timer-results-and-baseline-gaps.md)确认共享timer合并已部署，但multi CPU仍比TCP高54.02%。
本轮审阅[Core](../../thrift/transport/urmalab/Core.cpp)发现：外层progress batch无条件对`releaseArmed`
做false/true两次exchange，即便没有任何应用持有或已发布待消费的RX lease。

私有`Resources::outstandingRxLeases`只由owner读写，`deliver()`交付lease前增加；
`collectReleased()`取得releaseHead的acquire发布后减少。因此生产者只负责原队列和通知，不修改此计数。
它包括已经发布到releaseHead、但owner还没有collect的lease；计数为0时不存在新的lease归还节点发布者。

```cpp
beginProgressBatch() {
  if (outermost && (outstandingRxLeases || releaseArmed.load(relaxed)))
    releaseArmed.exchange(false, acq_rel);
  consume_pending_release_events_if_needed();
}
endProgressBatch() {
  if (outermost) {
    if (outstandingRxLeases) releaseArmed.exchange(true, acq_rel);
    repostReleased(); // 保留最终drain；无lease也可能有背压/READ/WRITE控制工作
    retry_pending_data_or_control();
  }
}
```

真实lease存在时仍使用原acquire/release握手；RX归还的releaseHead发布、eventfd、最后复查、
READ源寿命、WRITE信用、CQ/DMA条件不变。producer可能在节点已被collect后才完成旧exchange/eventfd写，
因此原有通知计数与eventfd消费保留。end先arm、随后final drain将计数降为0时可能留下true，
begin仍执行一次exchange清理这个旧armed状态。nested batch只在最外层处理。
`setReadCallback()`恢复读回调时可能在`progress()`之外直接交付缓存RX；这一路径在存在ready数据时
也建立外层ProgressBatch，从而在返回前arm并复查。空安装、暂停和已经嵌套的交付不增加scope。
测试已使遗漏此入口的中间补丁在外线程归还后的releaseFd可读性断言失败；最终实现保留该回归用例。
计数位于cpp私有Resources，公开Core配置、计数和ABI不变，Core SDK仍0.2.0/ABI2。

[本地传输验证](validation/20261027-w-transport.json)包含空scope、真实lease、归还并发压力、直接交付入口反例、跨线程归还、
close/retire、SEND/WRITE_IMM/READ及sanitizer检查；并发压力不是CAS后/RMW前暂停的穷举。
独立测试副本统计原交换次数，生产代码没有新测量开销。
减少指令是本地结构证据，目标单项成本占比及整体收益待[19.W](19-performance-diagnostics-workflow.md#w-capacity-cost)验证。
同EventBase再加共享active driver没有采用：Folly已有批量loop callback和RequestContext保存，新增一层并无已证成本收益。

## 14.21 2026-10-27：共享timer每次派发的连接数

AA已有计数证明C64 EVB server每个非空共享timer callback实际推进2.35–2.46个连接。
`UrmaAsyncTransport`构造参数`sharedTimerDispatchLimit`默认为16，经RPC `Options`透传；
benchmark使用`--urma_shared_timer_dispatch_limit=1..16`，实际值进入每连接`transport_summary`。
同EventBase共享timer必须使用同一预算，混合配置和不兼容迁移在挂接之前拒绝。

```cpp
for (size_t n = 0; n < dispatchLimit_ && due(fixedCutoff); ++n)
  removeFirstOwner()->drive();
// 剩余到期owner沿现有after-loop / next-turn机制继续；普通WriteBatcher回调可在批次之间运行。
```

limit1不拆Core的一次progress，不改变64CQE预算，不复制RX，不改变完成、lease或退役条件。
默认16不变，只测试server1/client16；独立SDK Core/native导出接口及ABI3不变，fbthrift适配器消费者须重编。
[生命周期/公平性验证](validation/20261027-aa-transport.json)、[源码审阅](validation/20261027-aa-transport-review.md)、
[有限验收](61-20261027-aa-baseline-closeout.md)保留预定规则；[最终结果62](62-20261027-ab-final-baseline.md)
已完成15control＋2app。候选QPS+16.40%、mean RTT−11.14%，但P99+22.37%违反上限，选择原AA并结束本版实验。
