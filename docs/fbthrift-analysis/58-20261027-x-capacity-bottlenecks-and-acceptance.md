# 1009-002：为什么尚未达到性能基线，如何收敛

2026-10-27。输入为[1009-002](../../tmp_log/20261027/1009-002)，
数字可由[逐次证据](evidence/20261027-x-results.json)和[28项复算检查](validation/20261027-x-results/README.md)复核。
**当前不能验收性能基线。原因已经具体到小包多连接的单位CPU、回复调度和容量资源设计，
不是笼统的“采集还不够”。主要CPU差距尚未闭合，且本轮发现了必须处理的预分配内存放大。**

## 1. 已经完成什么，成绩如何

31标准功能＋6对容量字节正确性验证＋18交错control＋2个C64 app，共57对完成。
业务、CPU与app有限分页全部结束；线程Top4有36条明细按上限省略，不称全线程逐条打印完整。
本轮没有新record、PMU或BPF。旧V的四端只读focus成功读出29294个样本头，调用栈仍为partial。

server源码为clean `a8cb96776672e606f0564ccabae908036647f847`；两端运行文件SHA一致于control/app，
client checkout未独立打印：

```text
server 68037ade8026fbb16af971ba73ce701fcbb90851ea192b47fbed0035d9b3ea1e
client 40dfffbbd18d21c3aa0b3edad3cb09998b82efd2e04467096d5c69cf39854af2
```

负载为64B请求/64B回复、`serialize_cpu`、work_iterations=0、闭环异步、K4连接；C是客户端总在途。
client为1个IO线程、CPU0–3/NUMA0；server为1个IO＋3个CPU worker、CPU48–51/NUMA1。
URMA为SEND/SG8、active/min8µs、shared固定10µs、turn1/25µs、CQ budget64、post/signal16。
三个并发点统一采用C256资源预算，运行中不扩池。下表均为各条件三次中位数。

| 总在途C | TCP / URMA QPS | TCP / URMA平均RTT µs | TCP / URMA client CPU µs/RPC | URMA变化：QPS / CPU |
|---|---:|---:|---:|---:|
| 16 | 117265 / 126090 | 129.19 / 110.57 | 2.855 / 4.283 | +7.53% / +50.00% |
| 64 | 166230 / 181547 | 353.68 / 308.82 | 2.084 / 3.130 | +9.21% / +50.17% |
| 256 | 211854 / 206693 | 1095.33 / 1105.82 | 1.864 / 2.994 | −2.44% / +60.68% |

C64的CPU逐对差距为+52.54/+50.17/+48.78%，C256为+56.92/+60.68/+61.07%，不是只选中位数才出现。
C16有一次TCP慢且CPU高，不能将50%当成所有小包的固定系数。
C256逐对QPS变化−8.57/−2.44/+0.04%，TCP/URMA范围有少量重叠：应说**吞吐优势消失**，
不应说三次均稳定慢2.44%。三重复的范围不是置信区间。

C64→256时URMA吞吐只增13.85%，RTT从308.82增至1105.82µs，说明新增在途主要增加等待，
但吞吐还在增长，不能宣布找到平台或设备极限。CPU/RPC差距证明效率问题，不能单独证明它正限制QPS。
client CPU为本机getrusage近似业务窗口；server现有生命周期CPU不按客户端窗口硬算每RPC成本。

## 2. 哪个场景、哪个流程、哪些瓶颈

### 2.1 SEND64、K4、C64/256：额外CPU尚未归因完成

```cpp
EventBase
  -> shared timer / active continuation
  -> UrmaAsyncTransport::drive()
  -> Core::progress(64) -> progressInBatch / progressWithCompletions
  -> Provider::poll / NativeProvider::poll -> poll_jfc
  -> 完成处理、lease归还、后续post、IOBuf回调
  -> Rocket响应解析 / 下一个请求
```

C64的client user/system CPU分别为TCP1.641/0.441、URMA2.271/0.859µs/RPC；
C256分别为TCP1.694/0.178、URMA2.127/0.892µs/RPC。各列独立取中位，不能相加重建总中位。
C256的系统态单位成本约为TCP的5.02倍，差距同时涉及用户态和系统态。
按QPS与单位CPU粗估，URMA client在C64/C256分别消耗约0.57/0.62核，不能据此说client已吃满一核。
低于一核仍可能因等待、串行调度或设备观察间隔限速；server最忙线程和设备是否饱和需要分别验证。

URMA client/server空Core poll比例在C64为91.93%/87.88%、C256为95.85%/92.62%；
client settime约124.65万/151.23万次。它们指向poll、timer唤醒及重复推进的候选成本，
但计数含预热/排空，不能作为15秒精确速率，更不能把空poll比例称为CPU占比。

此前共享timer等修改已有收益，最近几轮微改却未消除约50%–60%的主要CPU差距。
因此停止“省一个原子操作→再跑完整功能与两点矩阵”的主线，先在当前制品C256补具名self/caller，
再用有明确分母的策略或隔离对照确认成本。没有该证据，不能把全部差距归给SDK、内核或硬件。

### 2.2 C64公共回复路径：交接与批处理等待大，回复准备区间短

同请求server阶段均值，TCP/URMA有效样本2808/3094、observer cap200000、drop0：

| 本机墙钟区间 | TCP µs | URMA µs | 解释 |
|---|---:|---:|---|
| readEnd→processBegin | 2.969 | 3.340 | 收包后框架分发与执行前等待 |
| processBegin→replyReady | 1.105 | 1.393 | handler、编码及payload准备 |
| replyReady→processEnd | 104.017 | 93.357 | CPU→IO回复交接、等待消费及sendReply前处理 |
| processEnd→writeBegin | 0.687 | 0.690 | 回复框架处理至WriteBatcher入队 |
| writeBegin→writeSubmitted | 36.668 | 46.025 | WriteBatcher及IO loop安排至flush |
| writeSubmitted→writeEnd | 4.558 | 18.135 | 传输调用、推进及完成回调，语义见下文 |
| 同请求六段合计 | 150.004 | 162.940 | 服务端局部区间，不能替代端到端RTT |

该app轮客户端完整RTT为TCP360.156、URMA307.469µs。不能用异样本、跨机区间相减给“网络剩余时间”命名。
executor采样wait约0.815/1.232µs、run约1.908/2.317µs；主要长区间不在这段CPU executor排队里。

```text
CPU worker: fillSerialized → replyReady → putMessageInReplyQueue
                                                   ↓ 异步交接
server IO: EventBaseAtomicNotificationQueue → sendReply → processEnd
          → WriteBatcher.enqueueWrite → writeBegin
          → runInLoop/flushWrites → writeSubmitted → transport.writeChain
          → write callback → writeEnd
```

`IOWorkerContext`将回复队列`setMaxReadAtOnce(0)`，Folly中0表示本次不按条数限制消费；
WriteBatcher即使interval=0仍使用loop callback。队列批次和IO其他工作都可能让已准备好的回复等待。
这是已定位的公共路径，**还不是已经证实的唯一根因**。需要现有`serialize_cpu/serialize_evb`四条件对照，
再按结果决定是否增加reply入队/出队和批次边界测点。方法切换同时改变IO负荷与批处理，不能把差值称纯队列时间。

**写完成不能直接横比成设备耗时。** TCP普通AsyncSocket在内核接受全部字节时即可writeSuccess；
URMA SEND要等CQ完成、源lease可释放后回调。因此18.135−4.558µs并不等于“URMA网络慢13.577µs”。
后续应分`writeChain→post accepted→CQE observed→callback`；post到observed仍含设备和观察等待。
语义差别也不能为整个区间免责，端到端RTT、同吞吐CPU和可避免的软件等待仍须优化。
源码逐点审阅见[流程与资源审阅](validation/20261027-x-transport-review.md)。

### 2.3 容量参数：池化描述符的乘积放大是明确的工程问题

```cpp
// 两处均在初始化阶段分配；不是每RPC申请。
operations.resize(maxWrites);
for (auto& op : operations) op.parts.resize(maxParts);       // Core
pending.resize(maxWrites);
for (auto& write : pending) write.leases.resize(maxParts);   // adapter
```

C256统一预算为maxWrites512、maxParts1040；W旧C64为128、272。
本地LP64测得Core::Part88B、Lease40B，两份矩阵K4从17MiB增至260MiB，差243MiB；
IOBuf metadata槽模型再增6.94MiB。合计约249.94MiB，与client/server RSS增加250.89/249.56MiB吻合。
目标AArch64类型大小尚需核验，因此这是有源码支撑的分项推算，不冒充目标allocator精确实测。

新的URMA client/server RSS为285.60/385.38MiB。注册arena另外为14MiB/连接、K4每端56MiB，
此前每端16MiB；HugeTLB没有完整包含在当前RSS字段中，不能从RSS差额再减40MiB。
这是预留策略的放大，未证明泄漏，也未证明它已造成cache/TLB或QPS瓶颈。

应将描述符改为**启动期固定总Part/lease池**，Operation只保留稳定索引/区段，
按在途总资源预算，而不是给每个空operation预留最坏maxParts。
预算必须覆盖adapter暂存、已post未完成、取消/不确定DMA、重入和控制保留；Flight引用不能悬空。
不能靠运行时malloc/注册减小静态账，也不能仅因Lease可移动就假定总上限严格等于txSlots。
这项主要优化尚未实现，列为基线阻塞项；没有因实现难度将其延期到“基线后”。

### 2.4 尚缺的证据有边界，不再要求全量采集

当前打印的pool miss、credit stall、adapter copy、协议错误为0，major fault为0；这些已计数慢路径没有出现。
它们不证明全框架零分配/零复制、无缓存问题、无轮询成本或无设备限制。
还没有当前C256的阶段与具名CPU归因，也没有同吞吐下完整双端单位成本。
C1约一核、全负载READ/WRITE及连接扩展的历史结论不能由本轮K4容量结果自动关闭。
SDK SEND64的历史10.71倍波动尚未解释，不能将该波动结果用作设备上限；原语问题与RPC各自建账。

## 3. 分析是否陷入困难

**主要CPU归因阶段确实出现了停滞，需要纠正推进方式。** 已实现的SG8、轮询策略、timer合并等有实测价值，
但最近几轮局部改动＋重复验收没有关闭主要成本；不能用迭代次数替代因果证据。
旧record又遇到选项兼容、缺栈以及不匹配应用ELF，反复重解不能恢复已经缺失的旧文件。

1009这次四端perf均返回0，解码约0.54–1.86秒，样本头与原inventory完全匹配。
4913个样本无法作为完整有效栈使用；另3180个有效解析栈达到127帧边界，是否实际截断未证实。
新分类只能在后续解码时区分空栈、坏行或超过上限等原因。不能称录制失败，也不能抹掉缺失给出完整调用链归因。
perf帮助文本`dsoffaddr`的拼接导致能力识别遗漏，已增加有界真实参数探针和坏行分类，
但旧应用ELF与build-ID不符仍无法由工具修复。见[测量修复验证](validation/20261027-x-measurement.json)。

当前不是找不到方向：CPU效率、公共回复调度、描述符内存都有明确入口。
下一步每项实验应能排除或支持一个原因；若C256 app/record和CPU/EVB仍无法区分，
下一项是增加缺失边界测点或Core/adapter隔离，不再回到全量BPF/record和无依据微改。

## 4. 什么标准可以达成基线

基线不等于“在任何并发都没有排队”，也不要求数学上证明永远没有优化空间。
必须在冻结的负载和资源范围内，说明性能、成本与容量限制，关闭已发现的显著额外开销。
[49章](49-performance-baseline-acceptance.md#operational-acceptance)给出可执行门槛，核心是：

1. 同最终制品完成小包、中大包SEND/WRITE/READ、约定连接规模、功能与资源寿命验证。
2. 固定线程/绑核/内存，增加在途确定吞吐平台及RTT拐点；独立改变线程或连接确认限制来源。
   平台本身不是失败，无法解释的URMA特有提前平台、单位CPU或内存放大不能通过。
3. 在相同业务吞吐和SLO下比较双端CPU、RSS＋HugeTLB、错误及尾部；另外报告最大吞吐曲线。
   仅闭环QPS较高不足以接受50%–60%的CPU增加，低延迟策略也不能自动成为豁免理由。
4. 完成主要RTT阶段和CPU成本归因；公共框架等待与URMA附加等待各自处理。
   有明确收益依据的候选须实测命中/收益，未实施或无效者给源码和结果依据。
5. 在至少两个独立测试时段复验稳定性，保存范围、运行级统计与尾部；未知比例和未归因差额不能盖过结论。

建议最终冻结前采用5%吞吐/均值/双端单位CPU、10%P99的非劣化评估界限作为**待固定的工程判据**，
不是行业标准或用户已同意的目标，也不能拿它掩盖已知结构性问题。
应在最终验证前按业务SLO与测量误差固定，不能看完结果再选界限。
每时段至少5次配对，使用运行级区间判断；波动跨界则判证据不足并修复干扰，不能调宽界限自动通过。
当前50%–60%CPU和约250MiB放大，无论是否采用这些建议数字都不能验收。

## 5. 本轮工程产物与下一项

本轮不更换C++制品。新增`reply-dispatch`工具阶段：复用已完成capacity reference，
锁定双端SHA、资源与绑核，只改变`serialize_cpu/serialize_evb`，4对字节正确性验证＋12交错control＝16对；
防止method模板固定导致伪对照，并拒绝未完成的reference。
随后仍可只选两个条件做app/record。测量工具修复保留原件和partial状态。

按[19.X](19-performance-diagnostics-workflow.md#x-causal-attribution)先保留当前ELF，
保持已安装a8cb制品、更新Python工具；C256只补2app＋2record，C64做16对回复执行位置对照，
共20对，不重建、不重复31功能门禁或55对容量。打印上限与运行预算见指南。
总Part池作为已确认待实现的资源优化并行推进；其寿命重构未在本轮完成，不能记成已交付收益。

[本地整合验证](validation/20261027-x-integration.json)区分工具测试、历史日志复算与目标实测；
新工具和新实验尚未在目标执行。首版状态继续为`not_accepted`。
