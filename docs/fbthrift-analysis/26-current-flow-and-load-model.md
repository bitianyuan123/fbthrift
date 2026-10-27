# 当前处理流程、线程交接与负载模型

最新[61章AA](61-20261027-aa-baseline-closeout.md)：新制品描述符RSS下降约256MiB/端，C64 EVB仍有吞吐/用户态CPU差距。
实际server共享timer每非空批次推进2.35–2.46个owner，普通WriteBatcher loop callback在整个批次返回后才有机会flush。
唯一最后候选是server派发16→1，client不变；区别于Core CQ预算64、owner turn1及已测RX yield。
[源码/验证](validation/20261027-aa-transport-review.md)解释返回边界和生命周期；[19.AA](19-performance-diagnostics-workflow.md#aa-final-dispatch)
完成固定对照后采用或回退AA带缺陷基线，不再追加泛化采集。旧Z阶段仍是旧制品，不与AA RTT相减拼接。

以下各日期保留当时结果，不作为当前执行任务。

1055历史[59章Y](59-20261027-y-dispatch-and-transport-cost.md)：1055的20对和C256四端record完整。
CPU/EVB执行位置对照确认公共交接代价；EVB的URMA QPS仍低24.44%、client CPU/RPC高21.76%。
C256的同请求回复交接TCP/URMA275.200/345.931µs、写提交前177.254/186.535µs，
提交后10.065/61.705µs；executor wait不足1µs。队列/flush等待是墙钟区间，不是handler CPU。
当前Core的每turn外层次数不能中断一次progress(64)内部的CQE→Rocket工作；
不凭turn1就称每turn只处理一个CQE。详见[流程审阅](validation/20261027-y-transport-review.md)。
总Part/lease池替代每操作最大分片矩阵，保留FIFO、DMA寿命和回调重入；目标仍旧a8cb，不混入新实现收益。
[19.Y](19-performance-diagnostics-workflow.md#y-evb-and-descriptors)先补EVB定点证据，再验证新内存候选。
[58章X](58-20261027-x-capacity-bottlenecks-and-acceptance.md)及以下保存各版本历史。

T历史见[54章](54-20261026-t-turn-budget-and-write-stages.md)：2020目标`bb29b00d4d`已完成
31标准功能、6候选功能、18control、2app和2新record。每turn的progress次数8→1在small使QPS+6.88%、
client CPU/RPC−6.47%；multi使CPU/RPC−3.69%、P99−5.66%，同时QPS−1.65%。multi候选CPU/RPC仍高TCP56.26%。
新app为multi turn8，首次给出同请求六段：URMA写段84.05µs由提交前59.14µs和提交后24.91µs组成，
TCP为40.32+4.71µs；回复准备/交接分别1.41/83.30µs与1.09/105.84µs。不能将提交后叫作纯硬件时延。
下一步[19.T](19-performance-diagnostics-workflow.md#t-selected-turn)只读补现record的全self/定点汇总，
随后新制品31标准功能+4字节验证+12control，再做2对turn1 app，共49对。共享timer正常路径保活引用消减
是新源码优化，目标收益待测；不重复turn8全矩阵。

S历史见[53章](53-20261026-s-spin-window-and-write-handoff.md)：1915新control为`0a13aad013`。
SEND64B/C64/K4、gather8的活跃窗口50→8µs，使client CPU/RPC中位3.893→3.309µs（−15.01%），
吞吐约持平（179.18k→179.81k RPC/s）；C1/K1吞吐却下降39.40%，不能全局采用8µs。
新app已把回复准备与交接分开，TCP/SG8准备1.126/1.390µs、交接106.562/95.649µs，
写段43.424/70.784µs仍含batch等待。下一步[19.S](19-performance-diagnostics-workflow.md#s-io-turn)
固定small50µs/multi8µs，单独比较每turn的progress调用次数8→1，配合新`sendSubmitted`观测；
Native SGE构造与private txSafe消减只完成本地验证。

R历史为[52章](52-20261026-r-candidate-costs-and-reply-handoff.md)：1750日志的`e2a0fd296e`完成
31项标准功能、6项候选功能、18项control和2项app。64B/C64/K4下SG8吞吐中位177.66k RPC/s、
TCP166.81k RPC/s，但client CPU/RPC为3.866µs与2.045µs，约1.89倍差距尚未关闭。
接收后让出已实际命中，CPU/RPC约3.856µs，没有解决该成本问题。新私有TX按word归还、Lease直接移动
和`replyReady`观测当时仅本地验证，后续S已部署；不能混入1750目标结果，设计见本章3.1、5和[14.15](14-v2-transport-and-validation.md#1415-r成功tx按位图word归还与lease移动)。

2026-10-26 Q历史：热点与时延审计见[51章Q](51-20261026-q-profile-and-candidate.md)；
[50章P](50-20261026-p-results-and-convergence.md)已验证同链SG8在SEND64/C64/K4的收益，
但约1.94倍TCP的client CPU/RPC差距仍未关闭。33bb目标尚不含Core空progress轻入口，
本轮另省去空lease回收并增加默认关闭的接收后让出候选，见下文4.1、5及[14.14](14-v2-transport-and-validation.md#1414-q热点后的空lease回收与接收后让出候选)。
client旧requestSent由响应兼容层补调，不能标成真实发送边界；
新Rocket channel统计也可能合成写完成，详细时延定义以51章和benchmark测量参考为准。


2026-10-26目标纠正：历史参考归档不表示首版性能基线完成。
[49章](49-performance-baseline-acceptance.md)明确继续关闭URMA小包吞吐/CPU差距和定量时延/系统缺口；
局部测量必须同请求、同端时间域，不用TCP热点或跨轮旧span替代当前URMA归因。

2026-10-26 1421更新：[48章](48-20261026-baseline-v1-and-bottlenecks.md)汇总RPC v1、N热点及源码处理路径。
TCP64KiB的client系统态CPU占82.82%–83.97%，采样主要落在IO线程内核复制/收发；
TX池消除大量minor fault却无稳定CPU/QPS收益。URMA仍以注册lease、CQE及异步交接解释，
没有新增同请求阶段数据，不能用TCP热点比例或SDK原语时间相减构造RPC可加拆解。
当前[19.O](19-performance-diagnostics-workflow.md#o-baseline-v1)仅选做SDK SEND三次资源诊断；以下按日期保存历史。

2026-10-26 M结果：[46章](46-20261026-m-results-and-order.md)记录31功能+12control与SDK order诊断。
Core回调合批在当前Rocket负载未命中：实际写入经过next-turn/FlushManager，已离开同步回调范围。
当前默认callbackBatchWrites=false，保留显式true。TCP编码池使minor/RPC降99.909%，未证实CPU/QPS收益。
当时下一步19.N现已完成，见48章；不重复全景。

2026-10-26 L更新：[44章](44-20261026-l-baseline-results.md)给出同一6dec运行时的默认adaptive/1ms参考表，48次已采完，1040已补齐全部数值。2MiB WRITE/READ吞吐约TCP7.3倍；小包K4默认SEND仍有差距，不能混入K的fixed10µs/shared1调优组。TCP64KiB触页与system CPU需定向核对；L没有新app span或record，以下旧阶段数据不能填入L的RTT。1106已完成两端帮助核对，不再打印或重跑48次。

2026-10-26 K结果：[42章](42-20261026-k-results-and-baseline.md)确认新续跑31功能+6control完成，QPS+7.33%、client CPU/RPC−10.11%；client实际WR/post15.997→8.887、userCPU/RPC+5.10%，说明调度/聚集的成本取舍。K不含可加的app阶段拆解，不能把下述旧F.2数据填入459µs RTT。现固定实现，按[19.L](19-performance-diagnostics-workflow.md#l-baseline)/[43](43-urma-performance-baseline.md)建立有限分层基线；以下历史更新按当时状态阅读。

2026-10-26更新：[39章](39-20261026-j-review-and-timer-continuation.md)确认1800-019重复J，给出IO线程切换与时延边界。J旧共享timer已通过目标测试；本次新增next-turn到期续跑仅本地验证、待19.K，不重复全景。字段SG与生产/消费布局是独立方向，详见[40](40-cornflakes-scatter-gather-probes.md)/[41](41-rpc-evolution-on-fbthrift.md)；当前2SGE和单Part完成模型没有改变。以下按日期保留历史状态。

2026-10-23 I更新：31功能、六项双端退役、两项record全部通过；退役收尾降到30.5–46.3ms而通知数量级不变。短周期timer系统调用得到采样支持，本轮新增可选同EventBase共享timer，目标收益待J；详见[37章](37-20261023-i-retirement-and-timer-profile.md)。以下H/G/F.2状态按各自版本保留，当前步骤为19.J。

2026-10-23 H更新：六项双端退役终态已通过，SEND K4的10µs cap提高吞吐并增加系统态CPU；本轮新增退役调度/时钟修改尚待设备验收，见[36章](36-20261023-h-retirement-and-idle-cap.md)。Provider新增默认false的重试提示，旧二进制SDK/派生provider消费者须重新编译。

2026-10-23 G轮更新：busy小包K4的吞吐/CPU取舍已实测，新增client业务窗口之外的退役终态观察。G.2是旧F.2热点，不能用于新的busy阶段时延拆解。详见[35章](35-20261023-g-retirement-and-timer.md)；当前操作见19章H。

**2026-10-23 F.2 更新：** [34 章](34-20261023-f2-performance-and-next.md)给出目标 `89bd640bf3` 的同批 before/after 吞吐、RTT、阶段区间、线程和 OS 分析。31 项功能及定向采集完成，但六项短链的 12 个端点仍为 0 completion。K4 的 timer 安排/迟到与 IO/worker 交接需分别计量，不能把 EventBase children 百分比视为阻塞时间，也不能将跨窗阶段相加为 RTT。Native 后续冷排空每次 `retire()` 最多 16 次 `wait_jfc`，只完成[本地验证](validation/20261023-retirement-notification-quota.json)，目标待验。

此前 D/wire 更新：[31 章](31-20261023-poll-wire-retirement-analysis.md)覆盖 D 轮90项、wire前后12/20项及6项退役实验。
默认轮询预算保留8；小包C1增加预算退化，K4 SEND有局部改善，部分64KiB离群伴随调度等待。
2MiB wire局部优化未显示端到端收益。当时新增 owner-turn release 合并、已就绪RX链合并、退役通知/CQ进度修复，仅有本地验证；后续 F.2 的目标结果以上述 34 章为准。流程增补见本章8.2，源码合同见[14章](14-v2-transport-and-validation.md)和[15章](15-process-pool-and-short-connections.md)。

源码基准：`3626c9fe2c4c403dd33f66deed01b937d075c4dc`，2026-10-22；函数/行号按此版本核对，图表示代码语义。该版目标结果现已回传，见[29章](29-20261023-performance-analysis.md)；本轮空poll scratch和元数据合槽增补见[14.9](14-v2-transport-and-validation.md#149-20261023-空轮询与-iobuf-元数据)。图的协议/线程/寿命语义保持适用。

协议字段见[14 章](14-v2-transport-and-validation.md)，进程池容量见[15 章](15-process-pool-and-short-connections.md)，执行入口仍为[19 章](19-performance-diagnostics-workflow.md)。

## 1. 哪一层负责什么

| 层 | 输入 → 主要处理 → 输出 | 执行与寿命边界 |
|---|---|---|
| 生成客户端/processor | IDL 对象 → 协议编码/解码 → IOBuf 或业务对象 | 编解码是调用线程上的同步 CPU 工作 |
| Rocket | 帧/stream ID → 请求复用、路由、背压、响应匹配 → AsyncTransport 写入/读回调 | 多个 RPC 复用一条连接；一个连接归一个 EventBase |
| Folly | IOBuf、EventBase、Future、executor、队列与唤醒 | 不只是线程池；也决定缓冲引用、跨线程交接和事件循环 |
| `UrmaAsyncTransport` | IOBuf 链 → 注册 lease 校验或 staging → `Core::write` | 所属 EventBase 上运行；跨 CPU worker 可借 TX factory、释放 RX 引用 |
| `Core` | lease/WR/CQE → 流顺序、批量提交、credit、完成和回收 → 回调 | 单 owner 修改协议状态；跨线程 release 经原子队列交接 |
| `NativeProvider` / liburma | 预注册地址/WR → 设备提交、poll/arm/event → CQE | 普通 post/poll 不等于等 DMA；建链/退役驱动调用可能等待 |

当前客户端使用异步 callback；同步 handler 返回后仍可能等待回复队列、credit 或 CQE。CPU worker 空闲可自旋后进入 futex 等待，EventBase 可在 epoll 等待；不能把每个请求都算成一次 futex/eventfd 唤醒。

![建链、稳态与退役](diagrams/26-01-lifecycle.svg)

[图源](diagrams/26-01-lifecycle.mmd)。

## 2. 建链：注册和驱动操作交给 setup 线程

入口：[TransportFactory.cpp](../../thrift/transport/urma_rpc/TransportFactory.cpp#L80) 的 `startClient()`、`prepare()`、`bindPeer()`、`establish()`。

```cpp
// 伪代码：每次 then 回到本端连接 EventBase。
client: via(setupExecutor, prepare).then(TCP_connect_and_send_hello);
server: on_hello → via(setupExecutor, prepare_and_bind).then(reply_hello);
client: on_hello → via(setupExecutor, import_and_bind).then(install_transport);
server: on_hello_write_complete → install_transport;
```

hello 为 16 B magic/version + 160 B endpoint，内联队列、会话、能力和远端窗口描述，无须先查 pool ID 再补 segment。成功后关闭控制 TCP，数据走 URMA；失败不隐式转 TCP。liburma/驱动内部建链仍可能通信。[endpoint/connect](../../thrift/transport/urmalab/NativeProvider.cpp#L813)、[Core::connect](../../thrift/transport/urmalab/Core.cpp#L332)

`makePrepared()` 预留退役槽、创建 Core/Provider、分配/预触页/注册内存并创建队列。进程池复用 arena/context/segment，连接取得独占 RX/control window；预备池还提前创建未绑定队列。[冷路径入口](../../thrift/transport/urma_rpc/TransportFactory.cpp#L33)、[Native prepare](../../thrift/transport/urmalab/NativeProvider.cpp#L596)、[池布局](../../thrift/transport/urmalab/ProcessMemoryPool.cpp#L59)

`establish()` 仍在 EventBase 构造适配器、MetadataPool、pending 数组并注册 watcher；不能宣称所有建链分配都已移出 IO 线程。[适配器构造](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp#L152)

首次 peer import/bind 仍存在。短连接需分看 setup 排队、prepare/import 命中、绑定和首个 RPC。当前 benchmark 在时间线前建链，Rocket SETUP 随首个 warmup 请求发出；稳态 RTT 不含完整建链成本。

## 3. 单次 RPC：两个 EventBase 与 CPU worker 的交接

![请求响应时序](diagrams/26-02-rpc-sequence.svg)

[图源](diagrams/26-02-rpc-sequence.mmd)。READ offer/ACK 在下一节展开。

请求端 [issue](../../thrift/benchmark/transport_lab/client.cpp#L703) 记录 `start` 后编码。URMA factory 让输出队列借注册 TX；`writeChain()` 单遍检查长度、节点数和所有权，然后接管 lease。[RequestChannel](../../thrift/lib/cpp2/async/RequestChannel.h#L333)、[writeChain](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp#L349)

接收端处理 CQE、按流 offset 排序，以 RX lease 交付。movable read 路径包装 IOBuf 供 Rocket 解析；普通 `getReadBuffer` 路径仍可能复制。[Core::deliver](../../thrift/transport/urmalab/Core.cpp#L1351)、[deliverRead](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp#L489)

```cpp
// CPU 方法；每段代码在对应线程同步执行，队列箭头是异步交接。
server_EventBase:
  parse_Rocket_frame();
  ResourcePool::acceptAsync(request); // RequestPile 入队，返回 EventBase

CPU_worker:
  AsyncProcessorHelper::executeRequest(request); // 重设 processBegin
  deserialize_request();                        // preRead → postRead
  sync_serializeCpu(response, request);           // 业务计算 / string::assign
  serialize_response(response, registered_factory); // preWrite → postWrite
  HandlerCallbackBase::sendReply(...);            // 放入所属 IO worker reply queue

server_EventBase:
  consume_reply_queue();
  Rocket_write_and_backpressure();
  Core::write(leases); // 不等待远端业务，不等待本次 DMA
```

EVB 方法选 `defaultSync()` 并在当前线程执行；CPU 方法经 request pile/concurrency controller/executor。实际池/线程拓扑以 inventory 为准，不将 CPU 线程参数乘以资源池数量。[资源池选择](../../thrift/lib/cpp2/async/AsyncProcessorHelper.cpp#L80)、[accept](../../thrift/lib/cpp2/server/ResourcePool.cpp#L128)

响应 factory 随请求上下文传到生成 processor，CPU worker 可直接编码到注册 TX。阶段 `read_tid/write_tid` 用于确认实际线程。回复已在所属 EventBase 时直接处理，否则入 reply queue。[响应编码](../../thrift/lib/cpp2/async/processor/GeneratedAsyncProcessorBase.h#L265)、[回复交接](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp#L213)

### 3.1 R新增回复准备完成观测

1750的server同请求原始样本中，SG8的`processBegin→processEnd`均值97.862µs、TCP104.660µs。
这个区间跨越回复交接，不能把它叫作handler CPU耗时。新增时间点位于
[普通unary sendReply](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp)的payload提取/变换之后、
直接交给IO或发布reply queue之前；目标1750没有此字段，需要新制品app轮才能测得下列拆分。

```cpp
CPU_worker_or_current_EventBase:
  processBegin = existing_processor_timestamp;
  decode_request(); handler(); encode_response(); prepare_payload();
  if (timestamps.getSamplingStatus().isEnabled()) {
    timestamps.replyReady.store(steady_clock::now()); // 新点，relaxed atomic
  }
  if (already_on_owner_EventBase) QueueReplyInfo(... )();
  else putMessageInReplyQueue(...);                  // 既有异步交接

owner_EventBase:
  consume_QueueReplyInfo();
  processEnd = existing_reply_timestamp;
  send_reply();                                     // 后续仍有writeBegin/writeEnd

// 只对同一份有效、有序且观察到replyReady的server样本计算。
preparation = replyReady - processBegin;
handoff = processEnd - replyReady;
original_process_interval = processEnd - processBegin;
assert(preparation + handoff == original_process_interval);
```

前段含解码、handler、编码、payload准备以及这段时间内的抢占；后段含直接调用或投递、排队和IO消费至
既有`processEnd`记录点。后段不是精确的队列独占等待，两段都是墙钟而非CPU时间。
不把它们与独立采样的processor/executor区间再次相加，也不与client跨机时间戳相减。
`sample_id`仍只是server进程内序号，不是client request ID或processor root ID。

[PreHandlerTimestamps](../../thrift/lib/cpp/server/TServerObserver.h)使用可复制的原子时间戳包装类：
CPU回复准备可能与IO超时取得`CallTimestamps`副本并发，复制构造/赋值对新字段作relaxed原子快照，
副本不会随后跟随原对象变化。成功路径仍由原reply queue发布请求状态；该字段没有替代队列同步，
也没有宣称修复其他既有字段的同步合同。未开启原有采样时`sendReply`不新增读钟或时间戳store；
observer只在仍需保留样本时load，没有新增锁。
每请求结构仍新增一个时间戳存储及初始化成本，因此不称“完全零开销”。此C++结构布局变化要求完整重编fbthrift及benchmark，
不改变独立URMA Core SDK ABI。

当前只覆盖普通unary `sendReply`。异步CPU压缩分派、stream/sink、未经过该路径的异常回复均可能缺失；
不能把所有成功请求都视为已覆盖。`--observer_records`仍控制预分配容量，超过容量计drop，不热扩容。
原始`server_stage_sample.reply_ready_ns`缺失或0表示未观察到，`stage_samples.reply_ready`区分
有效、缺失、无序和原五点无效的样本。[分析器](../../tools/fbthrift-lab/stage_evidence.py)在
`server_local.process_split`保留同一有效子集的count/sum/mean/P99与覆盖核验；无有效样本时数值为null。
原五点四段及其`complete`含义不变，旧日志不能补零或倒推出新时间点。P99不能相加。
本地正常/并发复制、ThreadSanitizer及汇总校验见[验证记录](validation/20261026-r-reply-ready.json)。

## 4. SEND、WRITE_IMM、READ：提交与完成条件不同

![三种数据面时序](diagrams/26-03-transfer-modes.svg)

[图源](diagrams/26-03-transfer-modes.mmd)。单方向流程，请求/响应可交错，箭头数不能换算 RTT。

| 模式 | 输入 / 提交 | 接收与输出 | 发送源何时可释放；何时有新接收容量 |
|---|---|---|---|
| SEND | 注册源按 `sendChunkBytes` 分块，头与 payload 用 SGE，批量 post | 预投 JFR 接收 → CQE → 校验/按 offset 交付 | 所有分块本地完成才释放 TX；RX 最后引用释放后 owner 批量重投 |
| WRITE_IMM | 先检查 `bulkSequence < peerRxSlots + peerWatermark`，直接写远端已交换的 RX 窗口 | IMM 通知消耗接收控制资源；重建序列并校验目标槽/头/区间 | 本地完成可释放 TX；远端应用释放后仅连续前缀推进 credit，防止覆盖仍被引用槽 |
| READ | 发送 offer，含注册源 offset、长度、source ID、session | 接收端排序 offer，按最早流 offset 取得 RX 目的槽并 post READ；READ CQE 后可交付 | 发送端须同时有 offer 本地完成和远端连续 READ ACK；目的 RX 槽仍等应用最后引用释放 |

READ ACK 证明源已被读完，**不等待远端应用释放 RX**；WRITE credit 要等接收窗口可覆盖。没有反向数据捎带时发送独立 credit/ACK，稳态仍有控制通信。[pump](../../thrift/transport/urmalab/Core.cpp#L558)、[pumpBulk](../../thrift/transport/urmalab/Core.cpp#L734)、[completeBulk](../../thrift/transport/urmalab/Core.cpp#L959)

批量 WR 的每批尾部必定 signaled，低流量不依赖未来请求。Core 按代际 ID 和该批 `groupFirst/groupNext` 释放完成组，不跨 `postBatch` 合并前缀。`batchSize=16` 只是上限，实际数量受分块、flight、credit、peer RX 和积累量限制。

**选择性完成的 provider 边界仍需核验。** Native 当前无条件返回 `selectiveCompletions=true`，提交要求 RC/OL、strong placement、`comp_order=1`，READ 另加 fence。[Native](../../thrift/transport/urmalab/NativeProvider.cpp#L923) 本地 UMDK 的 [`bondp_post_send_wr_no_store()`](../../../umdk/src/urma/lib/urma/bond/bondp_datapath.c#L242) 对一批只调度一次物理路径，与 Core 不跨批分组共同约束正常路径；但这不等于已核验目标 SDK。bond 内部 `sqe_cnt` 每 WR 增加、每可见 CQ 减一的计量，以及实际返回配置、故障/切换行为，尚无匹配版本的完整证明。既有短时功能通过不能升级为长期/故障安全结论；本轮文档核查不修改在途程序。

```cpp
switch (provider.postBatch(wrs)) {
  case Accepted:  commit_submission_cursor(); break;
  case Unposted:  rollback_local_reservations(); retry_on_progress(); break;
  case Uncertain: fail_callbacks(); retain_DMA_sources(); /* 不重放 */ break;
}
// 不确定状态不能把 bad_wr 当成可移植的已提交前缀凭据。
```

### 4.1 CQ 推进、等待与同步工作

`drive()` 每次调用有界 `Core::progress(64)`；Core 内按 `kPollBatch=16` 取 CQE。处理包括释放队列、重投 RX、提交待写、完成回调和有序交付。它不是一个只调用 `urma_poll_jfc` 的循环。[drive](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp#L652)、[progress](../../thrift/transport/urmalab/Core.cpp#L1230)

| 策略/事件 | 线程实际做什么 | 等待的位置 |
|---|---|---|
| busy | 有界连续推进，到 `maxPollsPerTurn/maxTurnNs` 后安排下一 EVB turn | 消耗 CPU，仍让出其他连接/事件，不是独占线程无穷循环 |
| adaptive + timer | 活跃时忙轮询，根据完成观察间隔调整；闲时 timerfd 退避 | 定时器等待；请求 deadline 不等于实际唤醒精度 |
| event / adaptive + event | poll → arm → 再 poll，确认空后允许等待 | CQ fd readiness；Native 批量 `wait_jfc` 与 ACK，不直接 read JFCE |
| CPU 归还 RX | 最后引用发布 release 队列，必要时 eventfd 唤醒 owner | 不等待 provider；owner 消费后才归还协议容量 |
| credit / 未完成 CQE | 保持待处理状态，下次事件或轮询继续 | 协议等待，不调用阻塞式等答复；该连接其他操作仍受容量约束 |

busy/adaptive-timer 不订阅 CQ fd，保留 error/release/timer。重入 `scheduleProgress()` 只记请求，由后续 progress 消费；末尾 callback 新写保留下一 turn，防止 Unposted 无 CQE 可唤醒。[策略](../../thrift/transport/urmalab/PollingPolicy.h#L38)、[afterPoll](../../thrift/transport/urmalab/PollingPolicy.h#L148)、[scheduleProgress](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp#L634)

本轮`--urma_yield_after_rx=1`候选在同一位置增加下面的提前让出；默认0保持原路径：

```text
Core::progress(64)
  → 处理已取CQE、finish/deliver、repost/pump；未到64 CQE上限时继续到首个空poll
  → afterPoll(新时钟, done)：先执行原次数/时间预算和arm/recheck决策
  → 若仍为Continue且appRxBytes增加：记录rx_progress_yields，结束当前drive
  → ProgressBatch最后release arm/drain → 既有next-turn continuation
  → Rocket/应用已排队工作有机会先于下一次Core::progress运行
```

只完成TX CQE、不交付RX数据时不触发；不会跳过Core内部排空或最后事件重查。
`rx_progress_yields`与策略`poll_policy.yields`分别计数，配置开启且命中为0不能解释成收益。
Q中SDK poll/锁热点是提出候选的依据。R的同制品开关对照已证明机制命中；multi吞吐中位约提高2.61%，
各轮范围重叠且client CPU/RPC基本不变，small仍接近占满一个核。不能仅凭让出计数或该吞吐中位接受CPU优化，
逐轮和边界见[52章](52-20261026-r-candidate-costs-and-reply-handoff.md)。

S的下一项只调整每个适配器turn的`Core::progress`调用上限8→1；small仍用50µs活跃窗口，multi用已测的8µs。
每次progress最多64个CQE、每批provider poll最多16个CQE的上界不变；未触顶时仍推进到首个空poll。
原25µs turn时间预算在progress返回后检查，不能中断正在执行的provider调用或回调。
更早让出可能缩短Rocket回复队列等待，也可能增加EventBase开销，必须测同版吞吐/RTT/CPU与实际预算命中，
不能仅按配置次数认定改善。完整操作见[19.S](19-performance-diagnostics-workflow.md#s-io-turn)。

## 5. 内存寿命、零拷贝与关闭

![内存归属和复用条件](diagrams/26-04-memory-lifetime.svg)

[图源](diagrams/26-04-memory-lifetime.mmd)。`--urma_process_pool` 默认关闭；TX factory 可跨线程借用，RX window/credit/队列按连接管理。

```cpp
// 编码输出直接借已注册内存；不是每 RPC register。
Lease tx = factory.acquire();
encode_to(tx);
Core::write(move(tx));              // Core 接管；调用者不再修改原指针
on_proven_complete: release(tx);    // READ 还须 remoteDone

// 接收存储先于普通业务对象存在。
IOBuf rx = wrap(receive_lease);
decode(rx, object);                 // string 可分配/复制；IOBuf 可保留 backing
on_last_reference:
  releaseHead.publish(slot);
  if (releaseArmed.exchange(false)) eventfd_write();
owner.collectReleased();           // owner 执行重投/credit/目的槽回收
```

`writeChain`在所有预提交失败检查后、紧邻`Core::write`之前将`PendingWrite::leaseCount`清零：
Core在成功和拒绝路径都先消费全部lease，再调用可能同步重入的完成回调。
这样`releasePending`不会重复遍历已转移的空lease；分配到一半失败或`writeStarting`关闭时仍按原计数归还。
`MetadataPool::release`也仅在lease仍存在时调用`reset`，避免注册TX经`take()`移走后再作空回收。
两项都保留真实DMA完成、RX最后引用和IOBuf元数据的寿命；不以Q的`Lease::reset`全函数self百分比推算收益。
[源码与验证](validation/20261026-q-transport.json)

R新增修改进一步作用于**成功完成后**的私有TX归还：相邻且属于同一64槽位图word的Part先清理状态/所有权，
再用一次release `fetch_or`发布掩码；换word或operation结束立即发布，回调之前全部可再次借用。
它不等更多完成、不延迟回调，不改变进程池隔离路径。Lease移动构造改为直接移动成员，移动赋值仍释放原目标。
具体伪代码、并发发布边界和本地验证见[14.15](14-v2-transport-and-validation.md#1415-r成功tx按位图word归还与lease移动)；
S的0a13aad已包含这两项，但没有单项开关对照，不把跨版本变化归为各自收益。
S另把Native SGE改为校验后一次完整构造，并省去private Core::write中只被进程池读取的`txSafe=false`写入。
进程池隔离、WR完整清零与DMA安全寿命保持；这两项新改动只有[本地验证](validation/20261026-s-native-work.json)。

“零拷贝”消除的是上述 staging；string 解码物化、响应 `assign`、编码写入和元数据成本仍在。复制计数为零不证明整个 RPC 零复制/分配。严格模式拒绝需 staging 的外部/shared IOBuf；非严格模式及 ReleaseIOBuf callback 路径允许 staging。[factory](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp#L219)、[Lease::reset](../../thrift/transport/urmalab/Core.cpp#L203)、[string 构造](../../thrift/benchmark/transport_lab/server.cpp#L186)

`retainedWriteBytes()` 统计 Core 仍持有的注册 TX **槽跨度**，不是 payload 字节数，也不包含尚未交给 Core 的 factory lease。现在增量计数；write 接管时增加，安全释放时减少，并在回调前更新。close/cancel 不能把 DMA 仍可能访问的槽减掉。[finish](../../thrift/transport/urmalab/Core.cpp#L1383)、[retainedWriteBytes](../../thrift/transport/urmalab/Core.cpp#L1509)

关闭先停止新写。SEND 接收 peer FIN 后仍等待本地已接受 WR 的 CQE；WRITE/READ 用 STOP/QUIESCED 证明不再有后续远端访问。异常关闭失败回调并交后台 RetirementService；provider 退役成功且最后资源引用释放后才归还容量，失败保持隔离。[startDrain](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp#L577)、[finishPeerFin](../../thrift/transport/urmalab/Core.cpp#L711)、[退役线程](../../thrift/transport/urmalab/Core.cpp#L1556)

## 6. 负载模型决定时延和 CPU 分母

| 参数 | 当前实现的含义 | 不应作的推断 |
|---|---|---|
| `connections=K` | 持久 Rocket 连接总数，静态分到客户端 IO worker | 不是每 RPC 建链；K 增大不自动增加 IO 线程 |
| `inflight=C` | 全客户端在途上限，按商和余数分给 IO worker | 不是每连接 C，也不是 C 个阻塞线程 |
| client `io_threads=Ic` | 每 worker 一个 EventBase，拥有自己的连接和请求槽 | 空闲 worker 不把槽动态借给繁忙 worker |
| server `io_threads=Is` | 接收/回复及每连接 Core 的所属 EventBase | 与客户端线程数/连接分配没有一一对应保证 |
| server `cpu_threads` | CPU executor 配置，需结合资源池 inventory | 增加 CPU worker 不直接分摊单连接 EventBase 的扫描 |
| `serialize_*` / `echo_*` | 普通 binary/string 与 IOBuf 字段路径；handler 位置另由 cpu/evb 决定 | echo 并非免协议；换字段类型不是公平的纯传输替换 |

`serialize_*` 请求字符串按槽复用，响应逐次构造。`echo_*` 的 `serialize_copy` 编码到最终输出，`shared` 可共享 backing。`work_iterations` 是整数计算，没有数据库/磁盘/下游 RPC。[分配](../../thrift/benchmark/transport_lab/client.cpp#L256)、[IDL](../../thrift/benchmark/transport_lab/TransportLab.thrift)、[负载参考](../../thrift/benchmark/transport_lab/README.md)

闭环完成后下一 EVB turn 补发，该间隙不进 RTT，`C / QPS` 不是精确平均 RTT。开环按 `scheduled(k)=warmup_begin+floor(k*1e9/rate_rps)` 的固定间隔到达，不是 Poisson；满槽计 `dropped_inflight`，到结束未处理的到达计 `dropped_generator_late`。同时报告 scheduled RTT、generator lag、丢弃/错误/超时，未提交请求没有 RTT。[补发/完成](../../thrift/benchmark/transport_lab/client.cpp#L756)、[开环](../../thrift/benchmark/transport_lab/client.cpp#L631)

## 7. 时延事件在哪里，哪些数字可以一起看

| 指标 | 起点 → 终点 | 包含/不包含 |
|---|---|---|
| client RTT | `issue.start` → 响应解码/检查/释放后的 `complete.end` | 含客户端编码和回调；不含预建 payload、连接与下一次补发间隙 |
| `pre_read→post_read` | processor 协议解码回调 | 不是 socket/URMA 收包时间 |
| `post_read→pre_write` | 解码结束 → 响应开始编码 | 含 handler 与中间路径；不是独立纯业务 CPU 时间 |
| `pre_write→post_write` | 响应协议编码回调 | 不是 post WR→CQE |
| `read_end→process_begin` | Rocket 请求接收标记 → processor 实际启动 | 框架入队/调度区间，不等于任一单 executor 队列指标 |
| `process_begin→process_end` | processor 启动 → 回复路径记录 processEnd | 可跨线程/异步队列；不是 handler 独占 CPU 时间 |
| `process_begin→reply_ready`（R新增） | processor 启动 → 普通unary payload准备完成、交给IO之前 | 含解码/handler/编码/变换与抢占；仅已观察到该点的同请求子集 |
| `reply_ready→process_end`（R新增） | 准备完成 → 原回复路径processEnd | 含直接调用或投递/队列/IO消费，不是精确队列独占等待；旧数据缺失 |
| `write_begin→write_end` | `sendQueued` → `messageSent/messageSendError` | 含回压、分批、credit/CQE 或 READ ACK；不是纯链路延迟 |
| `write_begin→write_submitted`（S新增） | `sendQueued` → 实际batch的`flushWrites`调用`socket_->writeChain`前 | 含WriteBatcher排队及提交前框架工作；FD拆分路径缺失 |
| `write_submitted→write_end`（S新增） | 提交前观测 → 原完成回调 | 含transport同步工作、等待和完成派发；不是裸post→CQE或网络时间 |
| executor `wait/run_wall` | Folly 任务排队/运行墙钟 | 任务总体，不一定每个 RPC 恰好一个任务；run_wall 可含抢占 |
| EventBase `busy/idle` | 一次事件循环的忙/闲墙钟 | 包含多个连接、回调和 poll；不是逐 RPC latency |

源码：[StageProfile](../../thrift/benchmark/transport_lab/StageProfile.h#L59)、[SchedulingProfile](../../thrift/benchmark/transport_lab/SchedulingProfile.h#L68)、[observer 汇总](../../thrift/benchmark/transport_lab/server.cpp#L240)、[ThriftRequest 写事件](../../thrift/lib/cpp2/transport/core/ThriftRequest.cpp#L178)。

`window.success` 按完成入窗计 QPS；`cohort` 按 start（闭环）或 scheduled（开环）入窗，包含 drain 完成。服务端统计覆盖生命周期，10 秒 profiler 不能除以 15 秒 RPC 数。各层独立运行，P99 为桶上界；不同总体 P99 不相加，client RTT 减 server 阶段也不是网络时间。跨机 monotonic 不直接相减；逐次因果仍需同 ID 事件和时钟依据。

1915新app的TCP/SG8同请求样本均值如下，来自各自同端时钟，不与开头旧R补印混算：

| server局部区间 | TCP | SG8 | 归因边界 |
|---|---:|---:|---|
| `process_begin→reply_ready` | 1.126µs | 1.390µs | 回复准备及期间抢占 |
| `reply_ready→process_end` | 106.562µs | 95.649µs | 回复交接、队列及IO消费 |
| `write_begin→write_end` | 43.424µs | 70.784µs | 仍含WriteBatcher与完成回调等待 |

新`sendSubmitted`由[RocketServerConnection::flushWrites](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp)
和对应refactored实现对**本次传入的**`WriteBatchContext.sendCallbacks`调用。
不能读取`inflightWritesQueue_.front()`代替当前batch，前一个write可能尚未完成。
`LogRequestSampleCallback`记录自身IO线程快照的`writeSubmitted`；支持的同样本必须满足
`writeBegin <= writeSubmitted <= writeEnd`，两段逐样本之和等于原写段。
FD batch拆成多个write而回调在最后一段，当前不观测整条消息的提交时间，明确计missing。
1915制品没有新字段，不能通过重打印补齐；2020新app已覆盖，TCP2826/URMA3097条server样本均有序、无缺失/丢弃。

```text
2020 multi、turn8；同端同请求均值，单位µs：
                      readEnd → processBegin → replyReady → processEnd → writeBegin → writeSubmitted → writeEnd
TCP 相邻区间              3.728         1.094        105.844        1.375        40.315             4.706
URMA 相邻区间             3.760         1.405         83.297        1.412        59.142            24.907
TCP 合计157.062；URMA合计173.924。相邻差可相加，P99不可相加；不能与client RTT作差推网络。
```

普通`WriteBatcher`的interval=0仍用`runInLoop(this,true)`，并非立即提交；flush与URMA drive共享
EventBase的loop callback顺序。reply queue的`maxReadAtOnce=0`处理进入drive时的快照，
不无限消费其后到来的任务。两处共同形成用户态等待的候选来源，但不能用独立EventBase均值相减求队列时间。
现app没有turn1，需下一轮验证其六段变化；本轮writeSubmitted前后界限已经足够，不再增加未定义残差。

## 8. 旧热点在当前流程中的位置

| 旧采集证据，详见 25 章 | 流程位置 | `3626c9fe2c` 已有修改 / 尚待验证 |
|---|---|---|
| 64 B/C64/K4，retained getter self 30.68%–35.89% | 服务端 EVB：Rocket 背压查询；旧条件每连接 128×272 个 part | 精确槽计数 O(1)；10月23日打印Top已不再出现getter，端到端幅度仍受内核变更影响 |
| WRITE/READ `pumpBulk/progress` 热点 | owner 空轮询、待提交与完成扫描、WR/CQ 临时对象 | 提交/完成游标、常驻 scratch、READ 二分校验、重入推进合并；不删协议校验 |
| 非 event 下仍百万级 epoll/ioctl | CQ watcher → SDK wait_jfc；不是 DMA 必须的每次调用 | 按策略订阅 CQ fd、批量 wait/ACK；保留 release/async error |
| TCP 2 MiB 缺页、copy_to_user、页管理热点 | 普通对象、TCP 缓冲分配/触页及收包复制 | 分配器/缓冲复用是独立对照；不能把所有差异记为硬件链路收益 |
| CPU worker 的 Lease reset | 最后 RX 引用 → owner 归还队列 | 原子发布/唤醒合同保留；多核释放成本需新样本，不按热点删同步 |

旧数据支持先减单 EventBase 无用工作再测 IO 扩展。新二进制的 control/app/record/BPF/OS 身份与窗口对齐后，才能判断热点转移、QPS/P99 和内存代价。当前全景及A–E定向均已完成；按19章处理OS只读补打印和本轮补丁的定向验收，不重跑或覆盖原件。

### 8.1 10月23日更新：热点已经转移

旧getter不在当前打印Top中；busy/adaptive-timer的CQ arm/event为0，不能继续把所有epoll/read解释为旧CQ watcher问题。
当前空poll约98%–99%，Core/SDK poll仍有成本；本轮新增scratch复用。IOBuf元数据分配约0.7%–2.69%的具体Top记录，
本轮合并元数据位图操作。64B/K4 SEND进程平均CPU不高，应同时查推进等待、批量时机和回调，不能笼统说单IO满核。
TCP echo_evb的chain capacity/length热点属于TCP，URMA层不能消除它；高频sendto/getpid/gettid需要同进程用户栈和fd定位。
完整数值与时延区间见29–31章；scratch/元数据合槽已在C轮目标验收，后续wire优化也已验收但大包端到端无明确收益。图中等待/寿命边界不因此消失。

### 8.2 当前改动在流程中的位置

![本轮owner、RX与退役修改位置](diagrams/26-05-owner-rx-retire.svg)

[图源](diagrams/26-05-owner-rx-retire.mmd)。这张图表示本轮本地实现；不能把新流程的预期收益归给1130中的旧二进制。

```cpp
// EventBase：同一个有界turn，多次progress共用release通知守护。
{
  Core::ProgressBatch batch(core);
  while (policy.continueTurn()) core.progress(64);
} // 最外层重新arm release并重查归还，之后才返回事件循环。

// 每次Core::deliver的已就绪前缀：只合并元数据链，最多16个节点。
on_read(Lease rx) {
  append_iobuf_node_without_payload_copy(rx);
  if (nodes == 16 || !core.hasContiguousRead()) deliver_chain_now();
} // 不等下一poll、不引入聚合定时器；非movable读仍按原复制合同。

// 控制线程：退役时通知、CQ和flush都得到有界推进。
set_jetty_error();
consume_and_ack_notification_batches(/*max_sdk_calls=*/16); // F.2后的冷路径修改，目标待验
poll_cq_batch(); flush_jetty_batch();
if (cq_and_flush_drained && notification_fd_empty()) delete_resources_in_order();
else retain_and_retry();
```

| 修改 | 减少的工作 | 保留的合同 / 验收 |
|---|---|---|
| ProgressBatch | 同turn重复false/true原子RMW及最终归还检查 | producer仍原子发布，最外层退出acquire/recheck；单次scope额外成本单独测量，不宣称所有模式收益 |
| RX链合并 | 已ready多片逐片进入Rocket/应用回调 | 每片仍独立lease，跨线程最后引用才归还；FIN前交付，回调切换/close/重入有回归 |
| 退役有界推进 | 通知不空时无法poll/flush导致的重试 | 不把EAGAIN/EINTR/错误当空；JFCE只poll不read；DMA/peer/资源删除前提不放松 |
| OS打印分预算 | 大量veth占用core指标预算造成VM/TCP缺失 | 按窗口有效流量选Top16，输出省略量；真正身份预算溢出仍partial |

大包SEND仍约516 WR/transport write，实际post约15.6 WR/次；RX链合并并不减少WR/协议头/lease数量。
批量post、选择性CQE、直接READ/WRITE已经存在。自动按尺寸切mode会改变协议和资源承诺，当前仍按建链模式选择。
K4小包的延迟不能全归CPU计算；调度、事件循环推进、write区间和补发间隙分别看。旧 D/wire 数据见[31章](31-20261023-poll-wire-retirement-analysis.md)，本轮 F.2 的负载、阶段及 timer 计数见[34.2–34.4](34-20261023-f2-performance-and-next.md#342-吞吐时延与cpu代价)，两批不能合并成重复样本。

## 10. I之后：合并同owner的timer，协议状态仍归各连接

I观测及物理调用权重见[37.4](37-20261023-i-retirement-and-timer-profile.md#374-cpu热点与时延哪些得到证实哪些仍未知)。原图中的CQ、Rocket和worker交接不变，新增可选共享timer位于EventBase与`drive()`之间：

```text
连接A策略 → A绝对deadline ┐
连接B策略 → B绝对deadline ├→ owner有序节点 → 一个timerfd
连接C策略 → C绝对deadline ┘       ↓一次就绪读取
                           到期连接逐个drive（保留各自预算）
```

共享的是唤醒设施，不是CQ或协议状态；连接取消/关闭必须从到期安排中撤销，detach/attach不能留下旧owner回调。迟到仍在每个连接drive入口按原deadline计算，包含本次共享批次中前面的连接处理，不把它藏到共享层之外。计数区分逻辑请求、物理settime/read以及连接派发，避免把同一owner计数在K条连接上重复相加。默认false；J进行同制品0/1控制实验。
