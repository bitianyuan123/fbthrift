# 52. 1750：SG8候选的CPU成本、回复交接与下一轮收敛

依据[1750-011终端](../../tmp_log/20261026/1750-011)、[逐次结构化证据](evidence/20261026-r-results.json)与
[可复算检查](validation/20261026-r-results/README.md)。本章把这次结果记为R；目标目录沿用上一版指南的`urma-q-candidate-N9OUXzfi`。
此前P/Q见[50章](50-20261026-p-results-and-convergence.md)、[51章](51-20261026-q-profile-and-candidate.md)。

**首版性能基线仍未达到。** 64B多连接SG8吞吐已超过TCP，但客户端CPU/RPC仍高89.05%；
单连接URMA业务窗接近占满一个客户端核。接收后让出确实执行，多连接CPU/RPC仅下降0.24%，不能关闭这两项问题。
本轮已实现私有TX槽批量回收和直接Lease移动，补齐同请求回复交接观测；性能收益等待新制品对照。
下一步执行[19.R](19-performance-diagnostics-workflow.md#r-cpu-candidates)，无需重采全量矩阵或全量record/BPF。

## 52.1 完成度与制品

| 项目 | 本次状态 | 能证明什么 |
|---|---|---|
| 标准功能 | 22+7+2=31对通过 | 当时部署制品的标准功能汇总通过 |
| 三臂字节验证 | 6对通过 | TCP、SG8、SG8+RX让出，small/multi输入输出校验 |
| 三重复control | 18对完成，指标及双端CPU已打印完整 | 同制品、同资源、交错顺序的业务及成本对照 |
| app | TCP/SG8 multi各1对 | 当前channel及server局部时延；非额外control重复 |
| record | 没有新增 | 日志末尾重新筛选旧Q四端热点；仍是旧33bb制品 |
| 独立processor/executor/EventBase与线程 | 当前app已保存，终端未展开 | 按19.R.0只读补印，不重跑旧app |

合计57个新进程对。control第一页`stdout_budget_exhausted`后已续完6次，CPU末条件也已续完；
`runner.log`再次打印的完成事件不重复计数。没有此次record解码失败证据。

server记录源码`e2a0fd296e582baedba16d1383d77f8f50c4e332`且clean；server二进制SHA为
`e508e6b5deff4d88873cf4046d2e248fccdfb6c172d3e7f2c90be49dbe606f8a`，client为
`2b2ceab520bdbf4649655beb9a8e83fa99b93163fb35314fc845cbdeb636b75b`。
client仓库提交未打印，不用server提交补造；两端二进制在本轮control/app一致。
本地后续提交及本章新改动没有进入1750结果。

## 52.2 负载和性能

```cpp
// 两台机器，持久连接，闭环异步调用；不是每次RPC新建链。
method = serialize_cpu;
payload = 64_B;
small = {maxInflight: 1, connections: 1};
multi = {maxInflight: 64, connections: 4};
client = {ioThreads: 1, cpus: "0-3", numa: 0};
server = {ioThreads: 1, cpuWorkers: 3, cpus: "48-51", numa: 1};
run = {warmup: 2_s, measure: 15_s, repeats: 3};
urma = {mode: SEND, gatherParts: 8, sharedTimer: true,
        idleMin: 10_us, idleMax: 10_us, minSpin: 8_us, maxSpin: 50_us,
        pollsPerTurn: 8, turnBudget: 25_us, callbackBatchWrites: false};
```

C是全客户端在途上限，不是线程数，不代表平均占用始终等于C。完成后继续发起的开销、测量窗人口和排空边界
使QPS与RTT不能机械互换。框架线程数也不意味着每个线程固定绑到一个CPU。

以下各列分别取三次中位；P99为直方图桶上界，max列为三次各自最大值的中位，不是长期极限。

| 负载/臂 | QPS | mean RTT µs | P99 µs | max中位 ms | client CPU/RPC µs |
|---|---:|---:|---:|---:|---:|
| small TCP | 16,550.9 | 60.054 | 66.559 | 0.631 | 8.585 |
| small SG8 | 48,847.7 | 19.318 | 20.991 | 0.747 | 20.414 |
| small SG8+yield | 49,462.3 | 19.370 | 20.991 | 0.307 | 20.157 |
| multi TCP | 166,807.9 | 352.469 | 434.175 | 1.851 | 2.044868 |
| multi SG8 | 177,659.9 | 317.887 | 430.079 | 2.474 | 3.865754 |
| multi SG8+yield | 182,293.7 | 310.558 | 430.079 | 2.221 | 3.856457 |

multi SG8相对TCP：QPS **+6.51%**、mean **−9.81%**、CPU/RPC **+89.05%**、max中位 **+33.66%**。
三次QPS范围TCP164059–168761、SG8177194–183010，CPU/RPC分别2.023–2.082、3.829–3.868µs。
吞吐和CPU差距都有明确方向；三次结果不足以断言极端尾部概率或设备容量极限。

SG8→yield的multi QPS中位+2.61%、mean−2.31%，按repeat逐对也是同向；CPU/RPC中位仅−0.2405%，
逐对却为+0.631/−0.308/−0.227%。两URMA臂范围重叠，不能把该候选当作主要CPU问题已解决。
small QPS略升但各次mean也略升；它主要改变发起/交接时机，没有降低接近一核的忙轮询占用。
因此保留yield默认关闭，不删除这项可用候选，也不把它与下一轮两个单变量混合。

对比历史P同名SG8，R multi CPU/RPC中位低5.05%，QPS低2.53%、mean高2.57%；CPU范围不重叠，后两项重叠。
期间TCP也变化，且新制品同时包含空progress、Lease及计时修改。这个比较支持继续降低成本，不足以给每项补丁分配收益。

## 52.3 从线程流程解释时延

源码入口：[HandlerCallbackBase](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp)、
[Rocket连接](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp)、
[Core](../../thrift/transport/urmalab/Core.cpp)、[适配器](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)。
当前普通CPU unary路径如下；箭头表达执行交接，不表示同一线程连续执行。

```cpp
// client EventBase                       server EventBase / CPU executor
encode_into_registered_TX();
RocketClient::writeScheduledRequestsToSocket -> Core::write();    // 已准备的Part按gather上限装入WR
NativeProvider::postSend();              // 不等满批，不额外注册
progress -> pollJfc();
                                        pollJfc -> Core::deliver -> Rocket parser;
                                        readEnd;
                                        dispatch_to_cpu();
                                        processBegin; // CPU executeRequest重设IO入口初值
                                        decode -> handler -> encode_registered_reply;
                                        // 新增：replyReady，交给IO之前；旧日志无此点。
                                        QueueReplyInfo -> IOThreadReplyQueue;
                                        // EventBase处理队列后：
                                        processEnd;
                                        writeBegin -> WriteBatcher -> Core::write;
                                        post -> CQE -> writeDone -> writeEnd;
poll -> parse response -> complete();
```

`IOThreadReplyQueue`是异步交接。CPU线程提交后不等待网络完成；IO线程忙于轮询时，回复仍可能在队列里等待。
`writeBegin`位于加入WriteBatcher之前，`writeEnd`是完成回调，区间包含发送聚集、调度与完成推进，不能命名为设备线速传输。
CQE表示对应设备操作的完成，RPC响应还要经过解析及回调；客户端响应先到也可能提前合成channel写完成。

app仅一次，TCP/SG8全业务mean355.617/316.829µs；保留的client样本mean378.694/323.237µs，人口不同。
新channel记录有效且首帧非零，request_write为53.868/48.745µs，response_round_trip为323.918/273.555µs，
first_response_payload_frame为323.837/273.470µs。后者包含在响应区间中，不能相加；channel区间也不是完整RTT分解。
legacy `requestSent`仍可能由响应入口补调，原45–46ns区间不代表硬件或网络时延。

server同请求四段可以相加，TCP2828条、SG83028条有效样本，无容量丢弃：

| server区间 | TCP µs | SG8 µs | 解释 |
|---|---:|---:|---|
| readEnd→processBegin | 3.371 | 3.599 | 请求入口、派发/排队至CPU执行开始 |
| processBegin→processEnd | 104.660 | 97.862 | CPU处理、回复准备及回到IO的交接 |
| processEnd→writeBegin | 0.695 | 0.761 | IO内回复处理至写入入口 |
| writeBegin→writeEnd | 41.867 | 69.717 | WriteBatcher至传输完成回调 |
| readEnd→writeEnd | 150.593 | 171.939 | 四段的同样本总和 |

URMA整体客户端RTT更低，server局部总段却更长，二者不矛盾：采样人口和端点覆盖不同。
不能用客户端mean减server mean给出“网络耗时”，也不能用历史独立handler均值减当前process得到准确排队时间。

本轮新增的实际时间点与统计合同为：

```cpp
// 仅普通成功unary且命中采样；payload变换完成后，direct/queue交接前。
if (timestamps.getSamplingStatus().isEnabled()) {
  timestamps.replyReady.store(steady_clock::now());
}
// 只用同时满足processBegin <= replyReady <= processEnd的同一组记录：
prepare = replyReady - processBegin;
handoff = processEnd - replyReady;
process = processEnd - processBegin;
assert(sum(prepare) + sum(handoff) == sum(process));
```

普通CPU ResourcePool路径由[AsyncProcessorHelper::executeRequest](../../thrift/lib/cpp2/async/AsyncProcessorHelper.cpp)
重设`processBegin`，不能只看Rocket入口的初次赋值。`prepare`为此点至回复准备完成的墙钟，含抢占，并非线程CPU时间；
`handoff`包括发布、排队、IO消费至processEnd，仍不是纯队列时间。独立输出覆盖/缺失/越界；旧记录缺失不填0，
不污染原四段。replyReady使用可复制的原子快照处理CPU写入与IO超时快照并发；成功路径仍依赖原队列发布。
未采样请求不增加读钟。stream/sink、异常和异步压缩不伪装为同一覆盖，见[阶段实现](../../thrift/benchmark/transport_lab/ServerStageProfile.h)。
框架时间戳布局有变化，RPC消费者需完整重建；URMA独立SDK公共ABI没有改变。

## 52.4 CPU、内存、调度和网络

| multi成本，中位 | TCP | SG8 | SG8+yield |
|---|---:|---:|---:|
| client近似业务窗核数 | 0.342 | 0.687 | 0.702 |
| client生命周期核数 | 0.341 | 0.553 | 0.564 |
| server生命周期核数 | 1.227 | 1.273 | 1.315 |
| client RSS峰值 MiB | 10.49 | 36.11 | 34.61 |
| server RSS峰值 MiB | 108.49 | 133.50 | 135.04 |

client业务CPU来自同机getrusage，保留采样边界偏移；生命周期来自首末proc快照，TCP约16.1/17.1秒，
URMA约21.5/22.2秒。不能用同一分母混算。server业务窗CPU/RPC仍未获得，不能拿client单调时钟跨主机裁剪。
36个端点记录major fault全0；client业务窗minor约2–3。生命周期minor包括启动，不能据此推断每RPC分配。
K4每连接4MiB预注册arena、每端16MiB；small每端2MiB。RSS还含框架、线程栈、元数据、其他堆对象。
这些工作点未显示进程总CPU占满全部可用核，但不能据此排除单IO线程瓶颈。

SG8 multi连接生命周期计数中位：

| 机制 | client | server |
|---|---:|---:|
| provider poll调用 | 40,913,859 | 28,016,964 |
| 空poll | 40,365,671（98.66%） | 27,559,194（98.29%） |
| 物理timer settime | 991,844 | 308,854 |
| 成功post / send CQE | 331,746 / 331,746 | 231,308 / 231,308 |
| send WR | 486,629 | 410,608 |
| 平均Part/write | 9.11 | 13.06 |
| gather WR中的Part/WR | 6.32 | 7.43 |

表内每个数和括号比例分别取逐次中位，不能用两个中位数相除重建比例。
计数包括预热/排空，不直接除以15秒业务窗RPC。RX让出client/server命中234586/87535次，却增加post到354422/256827，
聚集变小；settime下降不能等同总CPU下降。选择性完成必须保留批尾信号，否则低并发末尾可能无法回收，不能只按配置16推算CQE减少16倍。

已打印copy、pool miss、credit stall、uncertain/protocol/write error均0。它排除了这些计数定义下的故障或慢路径，
没有排除池原子操作、引用计数、编码写入、空poll和框架排队。没有本轮IRQ/设备端口/PMU或容量曲线，
不能断言链路饱和、设备等待为0、NUMA最优或调度成本已完整解释。

旧Q self中的Lease::reset2.80%、Core::pump1.32%、ProgressBatch析构/构造0.88/0.69%、provider poll5.38%、spin_lock3.40%
用于定位源码。children的drive45.75%、progress41.93%、clock18.53%重叠，不可相加，也不可乘当前CPU/RPC当成新制品耗时。
当前空poll比例和两端阶段已经足以继续两个定点候选，不需要先打印所有旧栈。

## 52.5 本轮优化、未实施项和验证判断

| 问题/候选 | 本轮落实 | 边界或未直接修改原因 |
|---|---|---|
| 已安全完成Part逐个归还位图 | 私有TX在同一bitmap word内合成mask，一次release `fetch_or`；callback前全部发布 | 仅完成成功的私有池；保留逐slot状态、shared_ptr释放；共享进程池DMA隔离合同不变 |
| Lease移动构造进入空reset | 直接移动各字段 | 不改变移动赋值覆盖旧所有权时的reset，也不延迟归还 |
| 已有SG8仍每write约9/13Part | 增加显式SG12候选，对照SG8 | 已支持最多12；设备需header+12的13个SGE能力；门禁拒绝不足，不等待、不复制、不偷偷降级 |
| 空poll占98%–99%、small近1核 | 增加active窗口50→8µs单变量候选，min仍8µs、timer仍10µs | 不改全局默认；较短轮询可能增加唤醒和RTT，必须同时看CPU、均值、尾部 |
| process段未分开回复准备与交接 | 增加replyReady同请求观测 | 不依据不同总体均值强行归因；先分清CPU处理与IO交接，随后才能改正确路径 |
| RX让出CPU收益很小 | 保留显式开关，默认关闭 | 命中不等于收敛，不能因为QPS微增推广为CPU优化 |
| provider锁、poll、时钟 | 本轮不删除保护或跳过硬预算检查 | 共享context/provider内部并发及退役仍在；flat热点不证明单所有者，直接删锁有正确性风险；先降低实际poll/WR数量 |
| WRITE/READ/2MiB、进程池、短连接 | 本轮不修改其协议和默认 | 本日志64B SEND不足以选择其最佳配置；最终候选须回到L覆盖范围复验，不能当作已通过 |

批量归还的简化伪代码：

```cpp
if (!resources_->pool && operation.allPartsCompletedSuccessfully()) {
  for (Part& part : operation.parts) {
    if (part.slot / 64 != previousWord) publish_previous_mask();
    tx[part.slot].store(kFree, release);
    clear_lease_resources_and_length(part.lease);
    mask |= 1ULL << (part.slot % 64);
  }
  publish_previous_mask();   // release; 其他CPU可重新获取，先清理再发布
  callback.writeDone();      // 此时所有本次槽均已发布，不等待凑满64槽
}
```

真实实现见[Core::finish](../../thrift/transport/urmalab/Core.cpp)、[FreeSlotBitmap](../../thrift/transport/urmalab/FreeSlotBitmap.h)。
跨word、非连续slot、末尾不满word、callback内重新申请、共享池及错误退役单独验证。
没有新增热路径申请、内存注册、复制、通信轮次；它减少位图原子RMW数量，不承诺消除所有原子/锁成本。

本地验证见[整合记录](validation/20261026-r-integration.json)、[Core/Native/sanitizer](validation/20261026-r-tx-batch.json)、
[replyReady记录](validation/20261026-r-reply-ready.json)。本机TCP和Native shim不代替双机URMA。
独立Core SDK版本仍0.2.0/ABI2，消费者要更新实现并重建；不因公共ABI未改而继续测试旧二进制。

## 52.6 如何尽快到达基线

第一步读取已保存app的独立执行器、处理器和线程，补足这次阶段上下文；不等待它才能构建新候选。
第二步新制品31标准功能、8候选字节验证、24交错control：TCP、SG8、SG12、SG8+8µs窗口，均覆盖small/multi。
第三步只加TCP/SG8 multi两对app，读取同请求replyReady拆分；若新候选有效，再只补该候选app。
这些步骤分别验证代码正确性、实际配置、业务收益、CPU代价及等待位置，不自动追加全量perf/BPF。

若SG12减少WR/CQE而CPU不降，就转向当前制品的poll/provider/时钟调用链；若8µs降低空poll却升高系统态CPU或尾延迟，
保留其取舍并按实际唤醒路径调优。若replyReady→processEnd占主要时长，则定点处理IO交接；若写段占主要时长，
再把WriteBatcher→post与post→完成分开，不能提前把69.7µs全部归给硬件。

最终仍需同制品全负载复验、资源成本与容量边界说明、SDK SEND64波动解释。
[逐项验收](performance-baseline-acceptance.json)保持未通过；完成这一次采集、实现优化或报告完整都不代替性能问题收敛。
