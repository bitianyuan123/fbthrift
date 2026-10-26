# 54. 2020：轮次预算、实际写入边界与剩余CPU成本

依据[2020-013终端](../../tmp_log/20261026/2020-013)、[逐次证据](evidence/20261026-t-results.json)及
[复算程序](validation/20261026-t-results/analyze.py)。此前1915结果保存在[53章](53-20261026-s-spin-window-and-write-handoff.md)。
本章T指本次分析；目标目录仍沿用上一版指南的`urma-s-io-IDtVBSLA`，不能按目录字母判断版本。

**单连接每轮一次progress同时改善吞吐、均值和CPU/RPC；多连接则以约1.65%吞吐换取约3.69%CPU/RPC及5.66% P99改善。**
多连接候选的client CPU/RPC仍比同制品TCP高56.26%，首版性能基线尚未验收。
新同请求观测确认：URMA写段84.05µs中，提交前59.14µs、提交后24.91µs；不能把整段当作URMA设备传输时间。
当前app和record仍为每轮8次，下一步用选定的每轮1次补两对app，不重复原三臂矩阵或全量record。

## 54.1 采集和打印已经完整

| 项目 | 完成数 | 范围 |
|---|---:|---|
| 标准功能 | 31对 | 22+7+2，目标二进制及传输校验通过 |
| 本轮候选字节验证 | 6对 | small/multi各TCP、URMA turn8、URMA turn1 |
| control | 18对 | 六条件各三次交错，业务、双端CPU及机制计数齐全 |
| app | 2对 | multi TCP / SG8-spin8us，turn8；包含新writeSubmitted |
| record | 2对 | 同制品、同两臂，四端采集与decode均完成 |

合计59个新进程对。control首屏只打印15次，第二页已续完最后3次；两页record也到达`next_offset=null`。
三个workflow最终均为`capture_status=completed`、`reporting_status=complete`，无须重跑或再补同样的页。
“打印完整”指计划要求的摘要与覆盖计数完整；Top4线程/Top8符号仍有明确省略，原始明细保存在目标机。

server源码`bb29b00d4d4012701a2ebb61d14460d2338a9964`且clean；两端SHA在本轮一致：

```text
server 7b990e0e74493f36760c7ee8b4325ad352c3e67fe122b6d765eaf6920e87175f
client 83a41594e7481f7f637da0096752211f30a18c150569fa0988f0553a9ee8a937
```

client仓库提交没有打印，不从server推造。上轮Native SGE构造、私有TX省去无读取方的txSafe写入、
writeSubmitted观测已经进入本次制品；本轮新增共享timer保活消减尚不在这些结果中。
两端boot ID与1915相同不代表背景负载相同；跨版本变化不能拆算成单项补丁收益。

## 54.2 固定负载和三次对照

```cpp
method = serialize_cpu; payload_bytes = 64; work_iterations = 0;
load = closed_loop_async; // 成功/失败释放槽，下一EventBase轮补发
small = {inflight: 1, connections: 1, activeSpinNs: 50000};
multi = {inflight: 64, connections: 4, activeSpinNs: 8000};
client = {ioThreads: 1, cpuSet: "0-3", numa: 0};
server = {ioThreads: 1, cpuWorkers: 3, cpuSet: "48-51", numa: 1};
run = {warmupMs: 2000, measureMs: 15000, drainMs: 5000, repeats: 3};
urma = {SEND, adaptive, sharedTimer: true, idleMinNs: 10000,
        idleMaxNs: 10000, minSpinNs: 8000, turnBudgetNs: 25000,
        sendGatherParts: 8, batchSize: 16, signalEvery: 16,
        callbackBatchWrites: false, yieldAfterRx: false};
// 两URMA臂仅比较pollsPerTurn=8/1，不改Core单次64CQE上限。
```

各列独立取三次中位；P99是延迟直方图桶上界，max中位也不是长期极限尾分位。
client CPU/RPC来自同机业务窗口附近的getrusage，保留读取偏移，不能与server生命周期CPU混用。

| 负载/臂 | QPS | mean RTT µs | P99 µs | max中位 ms | client CPU/RPC µs |
|---|---:|---:|---:|---:|---:|
| small TCP | 16,374.9 | 60.715 | 67.583 | 0.572 | 8.427987 |
| small SG8 turn8 | 48,824.0 | 19.303 | 21.247 | 0.660 | 20.425528 |
| small SG8 turn1 | 52,182.7 | 18.297 | 19.711 | 0.436 | 19.104464 |
| multi TCP | 164,698.2 | 359.307 | 442.367 | 2.100 | 2.045511 |
| multi SG8-spin8us turn8 | 181,585.1 | 311.856 | 434.175 | 3.199 | 3.318758 |
| multi SG8-spin8us turn1 | 178,580.4 | 314.653 | 409.599 | 2.432 | 3.196214 |

small turn8→1：QPS +6.88%、mean −5.21%、P99 −7.23%、CPU/RPC −6.47%，三次方向一致。
但业务窗client仍约0.997核，CPU/RPC仍是TCP的2.27倍；改善包含相近CPU时间内完成更多RPC，
不能写成占用核数已明显下降。user/RPC −22.65%，system/RPC却+87.85%。
少做CQ空poll、更多进入EventBase/backend轮次符合源码方向，但没有逐系统调用CPU分解，不能把系统态增加全归给timerfd。

multi turn8→1：QPS −1.65%、mean +0.90%，CPU/RPC −3.69%、P99 −5.66%。
三次CPU与P99方向一致，QPS范围有交叠；这是有限重复下的成本取舍，不是所有指标都改善。
user/RPC从2.451670降到2.263038µs，system/RPC从0.863333升到0.933359µs。
所选turn1相对TCP仍有QPS +8.43%、mean −12.43%、P99 −7.41%，但CPU/RPC +56.26%；这一差距不能关闭。

## 54.3 轮询减少之后，成本去了哪里

计数为连接生命周期中位，包含准备、预热及排空。下表只比较其量级，不除以15秒业务成功数。

| 计数 | small turn8→1 | multi turn8→1 |
|---|---|---|
| client provider poll | 125.61M→32.03M | 13.28M→6.15M |
| server provider poll | 86.07M→19.97M | 7.38M→3.41M |
| client timer settime | 5,307→6,368 | 1.295M→1.292M |
| server timer settime | 575→418 | 569,076→561,105 |
| client Parts/已接受write | 约1→约1 | 8.835→9.925 |
| server Parts/已接受write | 约1→约1 | 13.379→14.796 |
| client已接受WR/post | 1→1 | 1.445→1.461 |
| server已接受WR/post | 1→1 | 1.805→1.911 |

multi client空poll比例95.73%→91.76%，server93.42%→87.15%；空poll比例不是CPU百分比。
provider poll次数约减半，CPU/RPC仅下降3.69%，说明剩余成本不能再只用“空poll次数高”解释。
timer系统调用量几乎不降，框架解析、队列/上下文、分配、完成回调及更多EventBase轮次仍存在。
turn1的Part聚集更大，已接受write/post更少，证明更早让出没有在当前负载中破坏SG；
这也提醒不能仅凭poll次数预测吞吐，轮次安排会改变后续批次分布。

small几乎每write只有1Part，SG8仅在client初始化出现一次2Part合并，不能把small收益归给scatter-gather。
multi的SG实际命中；本轮copied TX/RX、pool miss、credit stall、协议错误、不确定提交和write error均为0。
这排除了已记录的复制/池耗尽/credit阻塞异常，不等于框架malloc、原子或SDK锁为0。

## 54.4 同请求六段：等待主要落在交接和实际提交前

app为multi TCP / SG8-spin8us，各一次，**均为turn8**。
server TCP 2826条、URMA 3097条同请求样本的基础时间点、replyReady和writeSubmitted全部有序；无缺失、越界或容量丢弃。
原始样本的相邻差可相加；均值也来自同一有效样本集。不同阶段P99不能相加。

| 同请求区间 | TCP均值 µs | URMA均值 µs | 主要包含 |
|---|---:|---:|---|
| readEnd→processBegin | 3.728 | 3.760 | 收到请求后的调度/实际processor开始前 |
| processBegin→replyReady | 1.094 | 1.405 | 解码、业务、编码和payload准备，含抢占 |
| replyReady→processEnd | 105.844 | 83.297 | reply发布、排队、IO消费与sendReply前部 |
| processEnd→writeBegin | 1.375 | 1.412 | 回复元数据/帧构造到入写批 |
| writeBegin→writeSubmitted | 40.315 | 59.142 | 本批等待/IO安排，到交给AsyncTransport前 |
| writeSubmitted→writeEnd | 4.706 | 24.907 | writeChain、Core/provider推进、完成回调及其等待 |
| readEnd→writeEnd合计 | 157.062 | 173.924 | server本地同请求观察区间 |

```cpp
// CPU worker，已启用采样时才新增读钟。
processBegin = existing_execute_timestamp;
decode(); handler(); encode(); prepare_payload();
replyReady.store(clock::now());
putMessageInReplyQueue(...);

// server所属EventBase，普通unary路径。
consume_reply();
processEnd = existing_sendReply_timestamp;
prepare_response_frame();
sendQueued();                        // writeBegin
WriteBatcher::enqueueWrite(...);      // interval=0仍按loop聚集
// 到本批flush时，不从先前尚未完成的inflight队头取context：
for (auto& cb : thisBatch.sendCallbacks) cb->sendSubmitted(); // writeSubmitted
socket->writeChain(...);
// 按原传输寿命完成，可能在后续EventBase轮次：
messageSent();                       // writeEnd
```

源码：[实际处理起点](../../thrift/lib/cpp2/async/AsyncProcessorHelper.cpp)、
[回复发布](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp)、
[回复队列](../../thrift/lib/cpp2/server/IOWorkerContext.h)、
[WriteBatcher](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.h)、
[精确batch提交](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp)、
[采样回调](../../thrift/lib/cpp2/transport/core/ThriftRequest.cpp)。

URMA写段84.050µs中约70.37%在传输交接前；交接后的24.907µs也明显高于TCP的4.706µs。
前段是当前明确的框架/事件循环等待区间；后段仍包含软件与轮询，不能命名为硬件或网络时间。
回复交接在TCP也达105.844µs，且高于URMA；不能称为URMA独有问题。
本轮没有turn1 app，不能据此宣称turn1已把哪一段减少了多少。

独立executor wait约TCP1.434µs/URMA1.337µs、run约1.886/2.302µs；
独立EventBase busy均值约76.197/15.188µs。它们的样本、窗口和单位对象不同，
不从上表逐项相减，也不据此判定reply queue恰好等了几个EventBase轮次。
client完整业务mean为TCP352.297µs/URMA311.493µs，保留样本mean却为336.058/316.705µs；
这两个总体不能替换。channel request_write均值46.162/50.534µs、response_round_trip 288.913/265.217µs；
first_frame 288.832/265.138µs位于response interval内部，不能再相加。
兼容回调的`requestSent`仍可能由响应入口合成；channel timing也可能合成写完成，
二者不构成跨机网络拆解。server样本ID不是client请求ID。
旧数据/FD拆分写没有writeSubmitted时保持missing；本轮未发现新增计量的覆盖或配对错误。

## 54.5 CPU、调度和内存的压力范围

以下为multi三重复中位。业务CPU与proc生命周期分别保留，不把server全生命周期CPU除以client业务成功数。

| 指标 | TCP | URMA turn8 | URMA turn1 |
|---|---:|---:|---:|
| client业务窗近似核数 | 0.3362 | 0.6026 | 0.5708 |
| client生命周期核数 | 0.3351 | 0.4859 | 0.4606 |
| server生命周期核数 | 1.2105 | 1.2436 | 1.1895 |
| client RSS峰值 MiB | 10.49 | 34.71 | 36.12 |
| server RSS峰值 MiB | 108.92 | 133.77 | 133.58 |

URMA观测生命周期约client21.53秒/server22.19秒，TCP约16.15/17.07秒；包含的建链/预热/退出工作不同。
因此server平均核数更低不能直接证明server每RPC成本更低。RSS是采样峰值，
不是完整注册内存预算；实际HugeTLB arena、锁页及其他映射应分别读其字段，不能据RSS差推导泄漏。
20组client CPU边界中13组bounded、7组partial_bounds；20组server跨机业务对齐均not_computed。
这不影响server同请求本机时间分割的有效性。40条进程记录major fault均0，minor fault包含准备阶段。

app的server IO线程TCP/URMA累计CPU为10.87/14.50秒；同观察窗runqueue等待仅0.184/0.762ms。
client主IO线程voluntary context switches为39,183/1,152,216，server IO为44,111/514,900；
各自观察时长与完成业务量不同，不作同窗差值，但URMA高频轮询timer/事件循环的系统成本仍需追查。
累计runqueue等待不能解释数十微秒的用户态交接区间；当前证据也未显示由CPU抢占主导。
本轮没有新的PMU、BPF、IRQ或链路容量测量，不能断言cache/带宽/硬件中断已经排除。

## 54.6 新record有效，Top8不能回答所有函数成本

新record为10秒、99Hz、`cycles:P`、`dwarf,8192`，四端解码有效、报告lost=0。
TCP/URMA client分别305/623个样本，server分别1143/1389；四端合计3460个采样记录。
这些样本只支持目前的热点定位，不足以稳定分摊很小的符号差值。

| 观察 | 当前证据及边界 |
|---|---|
| server线程分布 | TCP ThriftIO0占self事件权重约53.14%，URMA约54.05%；其余主要为三个CPU worker |
| server IO self | 两端均有队列addWithPriority、malloc、keepAliveAcquire、请求处理/上下文；URMA另有onEnqueued |
| server worker | 两端有ThrottledLifoSem及clock路径；URMA出现Core::acquireTx、MetadataPool::wrap，不能据一个Top8行推整个模块占比 |
| URMA client self | malloc2.92%、do_timerfd_settime.part.0 1.99%、el0_svc1.96%、pthread_spin_lock1.50%；多个vDSO地址未解符号 |
| inclusive children | EventBase主循环祖先占高位，不等于它自身耗时，也不证明某一未展开的调用链归属 |

百分比保持perf原事件分母，不是该线程内部归一化；不同符号的Children重叠，不能累加。
同名函数也可能分布于多个TID，Top4线程、Top8符号会漏掉低排名项。未解地址不强行命名为clock函数。
当前展开self权重仅TCP server/client的38.56%/32.19%、URMA的33.40%/20.42%，还不能分摊完整CPU差距。
新打印增加`perf_self_totals`：对已读取self表的全部TID按单event归并DSO及字面filter，
保留原百分比、过滤重叠的union、源截断和unknown；不把Children相加或拿profile份额乘15秒业务CPU。
下一步只读原文件输出这一汇总以及Core/poll/timer/clock/Lease/MetadataPool相关行，无须重新record或decode。

## 54.7 本轮实施范围与未实施原因

本轮只在[共享timer](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)减少常态保活引用操作：
常态schedule/armNext路径不再每次`shared_from_this()`；可能回调关闭所有连接的`failPending()`保留强引用保护。
共享timer仍由每个attached transport持有，owner线程、到期续跑、错误与销毁合同不变；没有新分配、复制、注册或通信。
这是明确删除重复引用计数的源码优化，不是根据1.50%的spinlock行宣称可回收对应CPU份额。
本地检查见[共享timer验证](validation/20261026-t-shared-timer.json)，完整检查见
[T整合验证](validation/20261026-t-integration.json)；目标性能收益待下一轮。

| 暂不实施的改法 | 明确原因 |
|---|---|
| 每RPC直接flush、关闭Rocket批量 | 本轮server app约12.95Parts/write、1.77WR/post，合批真实有效；逐响应flush会拆SG并增加post/CQE，不能为缩短等待盲目引入新开销 |
| interval=0时仅调batchingSize | 当前条件只在非零interval触发threshold，不会实现期望的即时flush；改语义还需覆盖requestComplete与重入顺序 |
| 直接把drive移到runAfterLoop | EventBase用普通loopCallbacks是否为空决定backend阻塞；after-loop队列本身不保证继续推进。client RX产生的新写还会跨轮，不能作单行替换 |
| 缩小reply queue的maxReadAtOnce | 当前0表示消费进入drive时的快照，不是无限吞入新请求；限制可能降低聚集、增加通知，尚无它独占loop的证据 |
| 合并activeRequests完成计数 | 可减少同批逐RPC虚调用/原子减，但当前无该路径的显著self证据，涉及TCP共用的限流计数语义；先补已有record汇总，不据可读源码就扩改范围 |
| 删除批尾CQE或提前回调 | 破坏低并发末批完成/源内存释放依据；后段24.91µs不是安全提前释放的证明 |
| 继续盲加时间戳/用残差估网络 | 当前六段已可加；剩余函数成本可先读现有record。跨窗均值、跨机时钟或独立采样相减不能建立因果 |

既有writeStarting的FIFO/字节偏移observer风险见[53.5](53-20261026-s-spin-window-and-write-handoff.md#535-本轮补齐写入段的精确边界)。
新writeSubmitted遍历本批context，不依赖该风险路径；本轮不串行化流水线来规避observer身份问题。

## 54.8 下一步只验证选定配置和具体成本

执行[19.T](19-performance-diagnostics-workflow.md#t-selected-turn)，先只读补原record的定点行及全self汇总。
新的运行只保留以下内容：

1. 同一新制品先过31项标准功能；随后small/multi各TCP和URMA共4项字节验证。
2. 两工作点各TCP与turn1，三次交错，共12项control。small保留50µs活跃窗口，multi保留8µs，其他条件保持。
3. 从已验证control派生multi TCP/turn1两对app，检查replyReady和writeSubmitted的同请求覆盖、六段和、CPU及批量机制。

前两步47对，含app共49对；不重跑turn8、SG12、RX yield或全量record。
control判定时同时保留每次QPS/尾/CPU、实际WR/post与Part分布，不因功能通过自动标记性能验收完成。
若turn1 app显示写前/交接下降，仍需同时检查QPS与CPU取舍；若主要差距落在timer/SDK或分配，
再对实际占比大的代码修改，不能把“新制品通过”或“日志已经齐全”代替URMA成本收敛。
