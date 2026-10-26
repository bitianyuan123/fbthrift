# Q轮：SG8双端热点、等待边界与新候选验证

2026-10-26，输入[1700-010](../../tmp_log/20261026/1700-010)。**首版性能基线仍未验收。**
本轮已补齐P控制数据，新增TCP/SG8两对record。SG8仍有吞吐和平均RTT优势，但client CPU/RPC约为TCP的1.94倍。
本章把已测成本、源码因果边界和新候选分开；[结构化证据](evidence/20261026-q-results.json)、
[复算说明](validation/20261026-q-results/README.md)保存逐次数据和来源。

## 1. 采集状态：完成，无须重跑或再次完整打印

```text
旧P只读补证：control末3次 + control/gather共42对CPU + app2对阶段/线程
新增Q执行：  TCP record1对 + SG8 record1对 = 2对
四端decode：valid，约1秒/端；sampled TID库存覆盖完整
```

五个supplement section均complete。P0现在30/30详细指标齐全；连同P1的12次和P2的2次，
历史P共44条详细性能记录。新增record2条独立记账，不合并为control重复。
perf采样数TCP server/client为1165/369，SG8为1593/803，合计3930；TID库存13/6/16/10均覆盖。
解码耗时0.9997–1.1572秒，已打印表中lost samples为0；没有重现此前300秒children解码超时。
这只证明报告中的计数，不是对所有采样丢失源的证明。

现有输出保留Top8符号/Top4线程及所有TID份额，旧app线程主动省略21条生命周期记录。
self表有33–85行未解析地址，children有91–326行，`symbol_quality=not_assessed`，原始调用链留机。
打印完整不代表全部符号与调用关系都已解释。必要时只读筛选特定符号，无须增加全景采集。

record时server仓库HEAD已是417ed00899，但两端可执行文件SHA与P的33bb制品相同：
server `644a5255a47f1de2ae51ab6efd2ead64f16c68fadf4726a1938843baa662a1e9`；
client `64bf24ed5128dec232a0d3198e34524d2cce423c620019799de3d371de7c3af9`。
因此这是按指南保留旧制品、只更新工具后的采样，不能说417ed的空progress优化已经实测。

## 2. 性能与策略代价

负载保持64B `serialize_cpu`，闭环异步，总C64/K4；client1IO，server1IO+3CPU，
client CPU0–3/NUMA0、server48–51/NUMA1，2秒预热+15秒业务窗。record配置为两端99Hz采样10秒；实际采样起止未在终端返回，不等同于15秒业务窗。

| 条件 | QPS | 平均RTT µs | P99桶上界 µs | max ms | client CPU/RPC µs |
|---|---:|---:|---:|---:|---:|
| P0默认timer，三次中位 | 74,984.5 | 796.714 | 1064.959 | 1.725 | 5.121 |
| P0固定10µs，三次中位 | 112,104.1 | 513.702 | 712.703 | 9.203 | 6.682 |
| P0共享timer固定10µs，三次中位 | 121,764.9 | 459.515 | 655.359 | 5.139 | 5.849 |
| Q record TCP，单次 | 168,206.5 | 349.062 | 438.271 | 1.543 | 2.111 |
| Q record SG8，共享timer，单次 | 180,535.7 | 311.817 | 434.175 | 3.874 | 4.092 |

P0默认multi/timer缺项补齐后，明确它只达到同阶段TCP约45.1%的吞吐，CPU/RPC约2.44倍。
默认退避→固定10µs：吞吐+49.50%、平均RTT−35.52%，但CPU/RPC+30.48%；
默认退避→共享固定10µs：吞吐+62.39%、平均RTT−42.32%，CPU/RPC+14.21%。
这是唤醒/聚集/等待之间的代价，不能把固定短timer当作CPU问题也已解决。

Q同阶段TCP→SG8：QPS **+7.33%**、平均RTT **−10.67%**、CPU/RPC **+93.78%**。
P中三重复SG8的结论在新单次record下仍成立，但本次max更大；不承诺所有尾延迟更优。
记录器下的业务变化只用于观察扰动，不取代无采样重复对照，也不构成容量上限。

## 3. 热点告诉了什么

所有百分比是`cycles:P`事件的原始self份额，分母为各进程报告，不是线程利用率、RTT占比或CPU核数。
不同端、不同轮次不能直接相加；children包含下层调用，不与self列相加。
10秒record与15秒业务窗也不同，不能将self份额乘业务CPU/RPC得到精确函数耗时。

| 进程/位置 | TCP | SG8 | 判断 |
|---|---:|---:|---|
| client主IO线程self份额 | 约100% | 约100% | 主要执行集中在单IO线程 |
| client三个已打印vDSO偏移合计 | 11.59% | 16.72% | 与时钟路径一致，但无caller，不能全部归adapter |
| client `bondp_poll_jfc` | Top8未列 | 5.38% | provider轮询是明确成本；未列不是0 |
| client `pthread_spin_lock` | Top8未列 | 3.40% | 有锁函数成本，未证明竞争或全部来自SDK |
| client `Lease::reset()` | 不适用 | 2.80% | 需检查Part释放，包括空对象重置 |
| client `el0_svc` | Top8未列 | 4.01% | 系统调用入口；没有调用栈不能独占归于timer |
| server IO线程self份额 | 53.54% | 57.02% | 主要执行仍有IO部分 |
| server三个CPU worker self份额合计 | 46.46% | 43.01% | handler执行器/队列/唤醒也是成本，不能忽略Folly |
| server IO的`bondp_poll_jfc`/`pthread_spin_lock` | Top8未列 | 1.84% / 1.15% | 与client同方向，原始分母仍是server全进程 |

server还看到`PriorityUnboundedBlockingQueue::addWithPriority`、worker的`ThrottledLifoSem`、
`try_to_wake_up`、RequestContext、metadata包装与租约获取。它们存在于真实处理链，
不能把URMA与TCP差额全部叫作网络成本。Top8把很多children位置让给通用线程启动/EventBase函数，
新增字面量筛选可从已保存flat报告读取`Core::`、`poll`、`clock`、`Lease::`等行；不重解码、不另采样。

没有caller、争用次数或持锁时间，不能删除provider中的spinlock。
也不能把16.72%直接作为减少clock读取的预期收益：benchmark、Folly semaphore、EventBase和transport都会读时钟。
当前drive的每轮时间值参与硬turn预算及adaptive期限，稀疏读取会改变语义。

## 4. 时延与线程交接：业务计算很短，长区间仍需定位

旧P2 app是gather1，不是本轮SG8。以下样本独立选择；同列均值不构成一条可加的完整RPC时间线：

| server本机观测 | TCP均值 µs | URMA gather1均值 µs | 位置 |
|---|---:|---:|---|
| processor decode | 0.131 | 0.172 | `preRead→postRead` |
| processor中间段 | 0.614 | 1.001 | `postRead→preWrite`，非纯业务CPU |
| processor encode | 0.086 | 0.076 | `preWrite→postWrite` |
| executor排队 | 1.123 | 1.808 | task入队→开始 |
| executor执行wall | 1.963 | 2.569 | task开始→完成 |
| CallTimestamps处理段 | 103.925 | 123.084 | processBegin→processEnd |
| CallTimestamps写段 | 42.539 | 77.812 | writeBegin→writeEnd |

processor记录2849/2042，executor2850/2045，各自覆盖无丢弃。
不能拿123.084−1.808−2.569宣称得到精确IO排队，但这些量级已经否定“全部是handler计算”的解释。
源码明确长处理段跨越以下边界：

```cpp
// IO: ThriftRocketServerHandler::handleRequestCommon
call.processBegin = steady_clock::now();
// -> resource pool/executor -> CPU worker
// CPU: AsyncProcessorHelper::executeRequest重设processBegin（R审阅补齐）
call.processBegin = steady_clock::now();
// CPU: generated decode -> handler -> encode
HandlerCallbackBase::sendReply(response);
// CPU: putMessageInReplyQueue -> EventBaseAtomicNotificationQueue
// IO: ReplyInfoConsumer -> QueueReplyInfo::operator()
request->sendReply(...); // ThriftRequestCore::sendReply中才写processEnd
// IO: WriteBatcher::enqueueWrite -> sendQueued()写writeBegin
// 后续批次flush -> transport.writeChain
// writeSuccess -> messageSent()写writeEnd
```

源码：[HandlerCallbackBase](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp)、
[回复队列](../../thrift/lib/cpp2/server/IOWorkerContext.h)、[QueueReplyInfo](../../thrift/lib/cpp2/async/ReplyInfo.h)、
[ThriftRequestCore](../../thrift/lib/cpp2/transport/core/ThriftRequest.cpp)、
[WriteBatcher与完成回调](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp)。
R审阅补充：[AsyncProcessorHelper::executeRequest](../../thrift/lib/cpp2/async/AsyncProcessorHelper.cpp)在CPU实际执行入口重设processBegin；
上述IO赋值是初值，入CPU前的排队属于readEnd→processBegin，不能再次计入process段。原始阶段数值不变。
写段包含批次等待和传输完成回调，不能只解释为设备发送耗时。
因此CPU→IO返回及EventBase推进是需要实验验证的等待来源，不能仅凭函数名把process段当业务执行时间。
新版本app会导出上一轮已实现的Rocket channel计时；仍注明响应抢先时可合成写完成。
旧client requestSent在响应投递时补调，其45–46ns间隔不重新解释为网络。

app生命周期内client自愿切换TCP约3.96万、URMA约97.03万，server IO约4.45万/48.53万。
对应runqueue等待client约0.217/3.512ms、server IO约0.642/1.803ms。
这些是不同长度的采样生命周期，不能归一成同业务窗每RPC时间；自愿切换也不是CPU被抢占。
未具名server线程3344590另有3.30s CPU，缺少其职能/调用栈，不能认定为热路径主线程。

## 5. CPU、内存与设备边界

42对控制的双端proc补证齐全。SG1→8的server生命周期平均核数约1.174→1.311，
client约0.575→0.595；这是含预热/建链/排空的首末采样区间，不同于业务窗client约0.715→0.741核。
不能把两组数据混成资源回退，也不能用生命周期server CPU除以client业务窗RPC。
所有server CPU/RPC仍明确`not_computed`，原因是两端单调时钟域未验证一致。

**修正50章资源数：** small每连接映射2MiB；multi每连接逻辑3394560B、映射4194304B，
四连接每端合计16MiB arena。2MiB是HugeTLB页大小，不是multi单连接总容量。
该值不包含IOBuf元数据、队列、线程栈与其他进程映射。原始日志/证据不改写。

SG8 K4 server采样RSS峰值中位约135MiB，client约36.27MiB；不能用arena容量代替进程RSS。
已打印业务窗client minor fault为2–3、major0；生命周期server缺页包含准备阶段，不是每RPC热路径缺页证据。
adapter copy、池耗尽、信用停顿和不确定提交在本轮已打印计数范围内为0；普通对象分配/解码复制仍可能存在。
本轮没有新设备带宽、内存带宽、PMU分组或IRQ证据，不能声称已达到URMA硬件极限。

## 6. 工程处理与下一项验收

| 项目 | 本轮处理 | 验收边界 |
|---|---|---|
| 无工作时Core大栈帧/批次准备 | 上轮417ed已实现，当前保留 | Q运行仍是33bb二进制；本轮新候选才能测收益 |
| 未采样requestSent时钟 | 上轮已省去 | 只删除benchmark未使用读钟，不改变硬轮询预算 |
| Part移交后的空Lease重置 | 清空PendingWrite的本地leaseCount，再调用Core::write | 必须在可能同步回调前转移清理责任，不能回调后访问重用槽 |
| metadata中已移走的Lease | 与returnSlot一致，判空后才reset | RX或未发送TX真实租约仍须回收，不省略生命周期同步 |
| 已交付RX后继续空poll | 新增显式默认关闭的yield候选 | 只在当前策略仍Continue且真实appRxBytes增长时，让已有EventBase下一轮推进；不加timer或协议消息 |
| 高层children挤掉具体函数 | 保存报告按字面量筛选 | 原始百分比分母、完整TID排序和省略计数保留，未命中不是0 |
| provider锁/时钟周期采样 | 不直接删除或放宽 | 尚无caller/竞争证据；每poll时间同时控制turn上限和活动期限 |
| 更大SG、共享slice、线程扩展 | 仍保留明确问题，按新候选热点推进 | SG12未测更好；slice需引用/DMA退役合同；不同时改变线程/K/C掩盖因果 |

```cpp
// 适配器拥有leases；Core::write成功或拒绝都会消费输入，且可同步回调。
const auto used = pending->leaseCount;
pending->leaseCount = 0;
core_->write(pending->leases.data(), used, writeDone, pending);
// 返回后不再访问pending：callback可能已经释放并重用它。
```

RX让出改变推进时机，因此作为同制品开关对照；空Lease清理是所有权等价优化。
它们不能被记作硬件收益，不能用2.80%函数self作为全部可消除成本。
本地软件验证见[本轮集成记录](validation/20261026-q-integration.json)。

下一项只做新制品功能与定点候选：TCP、SG8、SG8+RX让出，在small/multi各三次，
再按需选择两臂app。硬件结果返回前默认yield保持关闭；新benchmark仪表仅在app启用。
[指南Q](19-performance-diagnostics-workflow.md#q-candidate)给出构建、部署、有限验证和打印命令。
无需重跑P0五策略、P1 gather1矩阵或全部record/BPF。SDK SEND旧10.71倍波动与容量曲线继续列为未关闭，
不能用“只做定点采样”替代最终基线验收。
