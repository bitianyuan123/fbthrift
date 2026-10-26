# 53. 1915：轮询窗口收益、回复交接定位与写入段收敛

依据[1915-012终端](../../tmp_log/20261026/1915-012)、[S逐次证据](evidence/20261026-s-results.json)、
[复算与覆盖检查](validation/20261026-s-results/README.md)。本章S指这次分析，目标运行目录仍为上一版指南建立的
`/home/bty/fbthrift_diag/urma-r-cpu-l0u5yYQD`。[R报告52](52-20261026-r-candidate-costs-and-reply-handoff.md)保留1750原结果。

**首版性能基线仍未验收，但服务端process段的主要等待已得到同请求定位，缩短轮询窗口已有三次一致的CPU收益。**
多连接active窗口50→8µs使client CPU/RPC下降15.01%，吞吐没有明显变化，剩余CPU/RPC仍比同制品TCP高59.46%。
单连接同改动导致吞吐下降39.40%、均值时延上升69.35%，不作全局默认。
SG12实际减少WR，但整体收益小；本轮不再重复该对照。

## 53.1 已采集完整，接下来不补全量日志

| 输入 | 完成度 | 身份/范围 |
|---|---|---|
| 开头旧app补印 | app、threads、CPU三节完整 | R/e2a0fd旧app，不是新测试 |
| 新标准功能 | 31对通过 | 0a13aad制品，22+7+2功能汇总 |
| 四臂候选功能 | 8对通过 | TCP/SG8/SG12/SG8-spin8us，两工作点字节验证 |
| 新control | 24对完成，业务和双端CPU全部打印 | 8条件各3次交错，前后页合起来完整 |
| 新app | 2对完成，业务、同请求阶段、独立观测、线程及CPU完整 | multi TCP/SG8，50µs窗口；没有8µs app |
| 新record/PMU/BPF | 未执行 | 不把旧热点当本次优化后的函数份额 |

合计65个新进程对。control的`stdout_budget_exhausted`已由第二页续完；两个workflow均为
`capture_status=completed`、`reporting_status=complete`，末尾supplement也完整。
线程每端只展开最忙4条，库存与省略量保留；“完整打印”不等于所有原始线程明细都展开。

server源码`0a13aad013f9c9b7197cc279ca1433004e345071`、clean；server SHA
`d9b9ec4e1949a3211636402523d381d1f1c480955e5cd1dcf86ef3d674deae19`，client SHA
`6083f32aee07eb9c72abcc6e2acdd30318a09bcad0de2c8f79e4202b8081d180`。
client仓库身份仍未打印，不以server提交补造。业务对照、CPU与app均使用这对二进制。
本章新SGE和writeSubmitted修改不在这些目标结果中。

## 53.2 负载与同制品比较

```cpp
method = serialize_cpu; payload = 64_B;
load = closed_loop_async;
small = {maxInflight: 1, connections: 1};
multi = {maxInflight: 64, connections: 4};
client = {ioThreads: 1, CPUs: "0-3", NUMA: 0};
server = {ioThreads: 1, cpuWorkers: 3, CPUs: "48-51", NUMA: 1};
run = {warmup: 2_s, measure: 15_s, repeats: 3};
urma = {SEND, adaptive, sharedTimer: true, idleMin: 10_us, idleMax: 10_us,
        minSpin: 8_us, maxSpin: 50_us, pollsPerTurn: 8, turnBudget: 25_us,
        callbackBatchWrites: false, yieldAfterRx: false};
// SG12仅改gather上限8→12；spin8us仅改maxSpin50→8µs。
```

C是客户端总在途上限，不是线程数或恒定平均队列长度；连接持久复用。
以下各列分别取三次中位；P99是直方图桶上界，max列是各次max的中位，不是长期极限尾分位。

| 负载/臂 | QPS | mean RTT µs | P99 µs | max中位 ms | client CPU/RPC µs |
|---|---:|---:|---:|---:|---:|
| small TCP | 16,687.2 | 59.566 | 66.559 | 0.953 | 8.607750 |
| small SG8 | 48,951.8 | 19.269 | 20.991 | 0.847 | 20.368767 |
| small SG12 | 48,864.8 | 19.318 | 20.991 | 0.617 | 20.407187 |
| small SG8-spin8us | 29,667.2 | 32.632 | 38.911 | 0.395 | 17.512938 |
| multi TCP | 166,529.6 | 353.214 | 442.367 | 2.377 | 2.074843 |
| multi SG8 | 179,177.9 | 315.679 | 425.983 | 2.550 | 3.893024 |
| multi SG12 | 178,539.9 | 316.958 | 421.887 | 2.430 | 3.865754 |
| multi SG8-spin8us | 179,805.6 | 314.292 | 434.175 | 2.498 | 3.308616 |

multi SG8比TCP吞吐+7.60%、mean−10.63%，CPU/RPC仍+87.63%。8µs臂比TCP吞吐+7.97%、mean−11.02%，
CPU/RPC差距缩至+59.46%，仍是必须追查的显著差距。

SG8→8µs逐重复CPU/RPC下降14.82%、15.01%、15.11%，方向和量级一致；QPS中位仅+0.35%，范围交叠，
不能宣称显著吞吐提升。user/RPC下降22.99%，system/RPC上升18.02%，P99中位上升1.92%。
这项结果支持对multi选择8µs继续收敛；不能把“用户态下降”写成所有子系统都改善。

small的8µs臂虽降低CPU/RPC约14%，吞吐却下降39.40%、mean上升69.35%、P99上升85.37%。
它仍比TCP低延迟，但不是原19µs时延下的等效节能；下一轮small保留50µs，避免反复验证已知回退。

上一轮私有TX批量归还和Lease移动进入本次0a13aad制品，功能已覆盖；R→S同名SG8的CPU与吞吐有小幅变化，
同时TCP也变化，且没有bitmap RMW计数或当前record。不能把本次波动归因给单项补丁，不能声称已测得批量归还收益。

## 53.3 为什么8µs有效，SG12收益有限

multi的连接生命周期计数中位：

| 计数 | SG8 client/server | SG8-spin8us client/server | 含义 |
|---|---|---|---|
| provider poll | 约40.81M / 27.79M | 约13.06M / 7.15M | 明确减少空推进工作 |
| timer settime | 约1.045M / 281651 | 约1.315M / 532531 | 更多进入timer路径；系统态代价增加 |

这些计数含预热/排空，不能直接除以15秒业务窗成功数。空poll比例也不是CPU占比。
[PollingPolicy::afterPoll](../../thrift/transport/urmalab/PollingPolicy.h)在没有完成且active期限到期后转timer；
缩短期限减少忙轮询，更多timer唤醒与系统态CPU符合源码机制。它没有切换到CQ事件中断，也没有证明硬件IRQ为0。

SG12 multi client成功SEND WR中位506771→402904，post347999→336491，gathered WR平均Part数6.232→7.660。
server WR/Part中位下降4.37%，client下降19.38%。实际分桶和post分布支持以下解释，但没有逐write的精确Part关联：

```cpp
// SG仅聚集同一次write中已经就绪的Part，不跨write等下一条。
if (parts >= 13 && parts <= 16) { // 条件示例；日志只打印9–16桶，未直接计数13–16
  ceil(parts / 8)  == 2;
  ceil(parts / 12) == 2;         // 这类write提高上限后仍需两条WR
}
// 每个已提交批次仍保留尾signaled，CQE/post仍为1。
```

server分桶是9–16Part，实际post以两WR为主；这支持Part上限分割的解释，不证明桶内精确分布。
每个gather WR的平均字节数约800B，低于4072B上限；仅凭平均值不能排除个别WR达到字节上限。
small几乎每次write只有1Part，client只在初始化有1个2Part gather，SG12没有small业务聚集收益空间。

SG8→SG12 CPU/RPC仅−0.70%、QPS−0.36%、mean+0.41%。不能因WR减少就推广；继续用SG8定位占比更大的空poll和IO完成工作。
删除批尾signaled会使低并发末批失去完成/回收依据；旧callbackBatchWrites在真实Rocket路径不命中，也不再作为已实现收益。
扩大到12以上还需改变当前工作请求上限并核验设备SGE能力，当前日志只证明13个总SGE可用，不足以推断更大值。

## 53.4 同请求时延：回复交接已经测到

本次app是TCP/SG8各一次，均为50µs窗口。TCP2809条、URMA3056条server同请求样本全部有序，
replyReady无缺失/越界/丢弃。以下区间属于同一个server本地时间域，原四段可相加，新两段精确分割process。

| 同请求区间 | TCP均值 µs | SG8均值 µs | 范围 |
|---|---:|---:|---|
| processBegin→replyReady | 1.126 | 1.390 | CPU实际executeRequest起点到回复payload准备完成，含抢占 |
| replyReady→processEnd | 106.562 | 95.649 | 发布reply queue、排队及IO消费；非纯OS调度时间 |
| processBegin→processEnd | 107.689 | 97.039 | 上述两段之和 |
| writeBegin→writeEnd | 43.424 | 70.784 | 入WriteBatcher至完成回调，仍未拆开提交边界 |

交接占process均值TCP98.95%、URMA98.57%。因此可以排除“约100µs处理段主要是业务计算/编码”的解释。
它同时存在于TCP，且TCP更长，不能称URMA独有瓶颈。
独立executor样本wait约1.131/1.354µs、run约1.963/2.317µs；这些仅作交叉印证，不拿来从上表相减。

```cpp
// 既有CPU请求路径；不把Rocket入口初赋值误当最终processBegin。
ResourcePool -> AsyncProcessorHelper::executeRequest:
  processBegin = clock::now(); // 实际执行前重设
  decode(); handler(); encode(); // URMA使用注册TX内存；TCP不使用URMA内存池
  replyReady.store(clock::now());
  putMessageInReplyQueue(...);

// 所属EventBase消费：
  QueueReplyInfo -> request.sendReply();
  processEnd = clock::now();
  writeBegin = clock::now();
  WriteBatcher.enqueueWrite(...);
  // 后续loop callback才flush，随后传输推进和完成：
  writeEnd = clock::now();
```

[AsyncProcessorHelper](../../thrift/lib/cpp2/async/AsyncProcessorHelper.cpp)、
[回复交接](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp)、
[回复队列](../../thrift/lib/cpp2/server/IOWorkerContext.h)、
[Rocket WriteBatcher](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.h)。

本机Folly EventBase先处理backend事件，再运行loop callbacks；回复通知队列在backend阶段消费，
Rocket零interval的WriteBatcher仍使用loop callback聚集。URMA多个连接的drive也在loop callbacks中推进，
因此在该阶段到来的CPU回复及较早排队的flush可能等后续执行机会。这是源码支持的候选等待来源，
不是已测出的每个callback耗时，更不能把所有95.6µs直接归给URMA轮询。

[适配器drive](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)每轮最多8次`Core::progress(64)`，
25µs时间预算在调用返回后检查。一次provider调用及其已取回CQE回调不能被该预算中途抢占；
“配置25µs”不保证任意一次drive墙钟≤25µs。下一轮用每轮8→1次progress作为单变量，保持每次最多64CQE，
检验早点交回EventBase是否改善交接/flush等待及CPU代价，不先改Folly通用队列或减少DMA完成要求。

## 53.5 本轮补齐写入段的精确边界

新增接口和采样字段见[MessageChannel](../../thrift/lib/cpp2/async/MessageChannel.h)、
[ThriftRequest采样回调](../../thrift/lib/cpp2/transport/core/ThriftRequest.cpp)、
[正常Rocket flush](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp)及
[refactored路径](../../thrift/lib/cpp2/transport/rocket/server/RefactoredRocketServerConnection.cpp)。

```cpp
// flushWrites收到本批次的确切WriteBatchContext。
for (auto& cb : context.sendCallbacks) cb->sendSubmitted();
inflightWritesQueue.push_back(std::move(context));
socket->writeChain(...);

// 仅采样的LogRequestSampleCallback读钟，写入IO线程独占的CallTimestamps副本。
writeSubmitted = clock::now();
before_transport = writeSubmitted - writeBegin;
after_transport = writeEnd - writeSubmitted;
assert(before_transport + after_transport == writeEnd - writeBegin);
```

前段为框架批次/IO安排到提交前的墙钟；后段包含writeChain内软件处理、provider提交、设备进展、轮询和完成回调。
两段均不命名为纯网络或DMA时间。新`write_split`只在同一有效子样本上统计三段、覆盖与和校验；
旧数据缺失不补零，原四段和replyReady拆分保持不变。FD拆分写路径暂不观测，因为一个RPC批次被拆成多次transport写，
不能拿最后子写的提交时间假装整批起点；当前SEND64普通Rocket负载不使用FD。

采用局部context，而不是`RocketServerConnection::writeStarting()`中的inflight队头，避免多个在途批次归属错误。
既有URMA适配器会在接收新write时调用writeStarting，Rocket此回调却按队头观察；并发多批可出现observer起点重复归属风险。
这不使本次replyReady或writeBegin/writeEnd证据失效，也没有证据把它当业务CPU根因；新增计量不依赖它。
该风险单独保留，不通过改成逐批等待设备完成来掩盖，否则会降低流水线并发。
仅扫描未设置`startRawByteOffset`的批次也不充分：refactored路径会预填该字段，且URMA的writeStarting发生在Core实际post之前。
后续修正需独立的FIFO started状态，并以Core首次接受提交通知定义实际起点；这属于observer字节偏移合同修正，
当前无证据表明它是CPU差距来源，不能用本轮提交前时间戳假装修好了设备起点。

新增回调默认no-op；未采样不增加读钟。结构/虚函数接口有变，完整重建RPC消费者；独立URMA Core SDK ABI不变。
当前0a13aad目标没有新字段。下一轮新制品两对app使用multi的8µs配置，能判断该候选写入段的提交前/后占比；
不能据新制品、新窗口的分解倒推本轮50µs配置下70.8µs的精确组成。

## 53.6 系统成本、已实施优化与剩余问题

| multi三重复中位 | TCP | SG8 | SG12 | SG8-spin8us |
|---|---:|---:|---:|---:|
| client业务窗近似核数 | 0.3455 | 0.6972 | 0.6902 | 0.5969 |
| client生命周期核数 | 0.3445 | 0.5597 | 0.5535 | 0.4814 |
| server生命周期核数 | 1.2318 | 1.2897 | 1.2653 | 1.2291 |
| client RSS峰值 MiB | 10.49 | 36.17 | 35.23 | 36.11 |
| server RSS峰值 MiB | 110.23 | 133.81 | 136.34 | 133.92 |

每列独立取中位，不能用中位数相乘重建另一个中位。业务CPU使用同机getrusage；生命周期proc窗口还含准备、预热和排空。
server业务窗CPU/RPC仍无法计算，不能跨机器单调时钟直接裁剪，也不能除以client成功数冒充同窗。

app的server IO线程TCP/SG8 CPU为11.04/15.53秒，采样runqueue等待仅0.733/1.420ms。
IO线程在各自观察窗内都是主要CPU消耗线程，但TCP和URMA的线程采样窗长度及完成业务量不同，
不能将11.04与15.53秒直接相减作为同窗额外CPU。上述调度等待量也不足以把约100µs回复交接归给OS调度；
等待还可能发生在用户态队列及事件循环安排。
app RSS高于control（TCP client/server31.40/162.25MiB、SG852.46/187.38MiB），含仪表存储，不能当作传输池新增泄漏。
新旧app相近。已打印copy、pool miss、credit stall和协议/不确定提交等错误计数为0；不意味着原子、锁或框架分配成本为0。

本轮源码优化有明确的工作量消减，而目标收益仍需实测：

| 修改 | 删除的工作 | 保留的合同 |
|---|---|---|
| Native SGE校验后完整构造 | 原先先清零32B再覆盖字段；同flags本地O2反汇编由5次52B存储降为4次28B最终字段存储 | user_tseg等未显式字段为0；WR完整清零、union/flag、注册范围、长度、失败与Uncertain语义不变 |
| 私有TX不再写txSafe=false | 该原子仅进程池Lease回收读取，私有分支无读取方 | 共享池txSafe、DMA隔离、完成前持有、错误退役不变 |
| 同请求writeSubmitted | 补可归因的框架/传输提交边界 | 不把独立采样均值相减，不增加未采样读钟 |
| 显式每轮8→1 progress候选 | 使用已有预算参数，验证减少占住EventBase的连续推进 | 保留64CQE单次边界、arm后重查、完成前缀、FIN和退役；未改全局默认 |

[NativeProvider](../../thrift/transport/urmalab/NativeProvider.cpp)、[Core](../../thrift/transport/urmalab/Core.cpp)、
[本地描述符/Native验证](validation/20261026-s-native-work.json)、[整合验证](validation/20261026-s-integration.json)。
SGE存储字节不是网络字节，也不是可直接换算的CPU周期；没有减少通信轮次、没有新增内存注册或复制。

provider内部锁、CQ检查和clock不能因旧flat热点就直接删除：共享context、通知/退役和预算仍有并发及时间约束。
当前只有旧record，需当前较低CPU候选的定点函数证据判断剩余成本；不能将“忙轮询天然耗CPU”当验收理由。

## 53.7 下一步缩小到IO安排和剩余CPU

执行[19.S](19-performance-diagnostics-workflow.md#s-io-turn)：新制品31标准功能，6候选字节验证和18交错control。
small选50µs、multi选8µs；每个点对比TCP、已选SG8、仅改progress次数为1的SG8。
随后multi TCP/SG8-spin8us两对app，读取新write_split；同制品两对record用于追查当前约59%CPU差距的函数和线程来源。
合计59对，即55对功能与control（31+6+18）+2对app+2对record，取消SG12、small8µs和全景重复；日志都有限打印，缺页只续游标。

若提交前主导，结合turn1对照评估EventBase/WriteBatcher安排；若提交后主导，再看实际post、poll和完成调用链。
若turn1只增加调度/系统态成本则保留8，不能仅凭让出次数命中推广。最终仍需同制品全负载及容量范围复验，
SDK SEND64历史波动、双端业务窗成本和设备层证据未关闭；[基线状态](performance-baseline-acceptance.json)继续未验收。
