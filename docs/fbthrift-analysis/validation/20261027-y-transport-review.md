# 1055-003：回复路径、事件循环与描述符存储审阅

2026-10-27。输入：[1055-003](../../../tmp_log/20261027/1055-003)，
本轮运行文件仍为 a8cb 的 C++ 制品；工具 checkout 更新不代表运行时修改。
本审阅先核源码和打印，不把后续描述符实现算成本轮目标收益。

## 1. 新对照支持什么

C64/K4、64B、work_iterations=0，三重复中位：

| 条件 | QPS | 平均RTT µs | client CPU µs/RPC |
|---|---:|---:|---:|
| TCP serialize_cpu | 167991 | 349.815 | 2.04524 |
| TCP serialize_evb | 334111 | 176.507 | 2.23703 |
| URMA serialize_cpu | 181388 | 308.859 | 3.16013 |
| URMA serialize_evb | 252460 | 212.319 | 2.72385 |

TCP改EVB吞吐约+98.89%，URMA约+39.18%。这支持“公共执行位置、线程交接和IO批处理组织是重大成本”的方向。
但EVB下URMA仍比TCP少约24.44%吞吐、client单位CPU多约21.76%；改成EVB没有消除URMA附加问题。
CPU方法切换改变了IO→CPU分发、CPU→IO回复、IO占用和成批方式，不能把吞吐差直接换算成回复队列等待。
该结果只适用于短且不阻塞的handler，不能据此将CPU重活或阻塞业务放进IO线程。

实现对应 [server.cpp](../../../thrift/benchmark/transport_lab/server.cpp:150) 的
`async_eb_serializeEvb` 与 `sync_serializeCpu`，两者调用同一个 `fillSerialized`。
[HandlerCallbackBase::sendReply](../../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp:175)
在payload准备后记录 `replyReady`；本线程就是IO时直接执行 `QueueReplyInfo`，否则发布到回复队列。
因此这里不是把同一队列换一个名字，而是确实绕过了跨线程回复发布。

## 2. C256的长区间与实际边界

本轮app每条件一次，TCP/URMA同请求有效server样本3765/3456：

| 墙钟区间 | TCP µs | URMA µs |
|---|---:|---:|
| readEnd→processBegin | 2.9565 | 2.9298 |
| processBegin→replyReady | 1.0761 | 1.2841 |
| replyReady→processEnd | 275.1998 | 345.9306 |
| processEnd→writeBegin | 0.7010 | 0.6811 |
| writeBegin→writeSubmitted | 177.2540 | 186.5352 |
| writeSubmitted→writeEnd | 10.0646 | 61.7048 |
| 同请求局部合计 | 467.2520 | 599.0655 |

executor独立采样wait为0.879/0.738µs、run wall为1.861/2.114µs。
这不支持“主要是worker执行前排队数百微秒”的解释。不同observer没有请求ID连接，不能把这些均值相减。
CPU回复交接后的等待仍是当前最需要细分的公共路径，URMA附加等待也不能豁免。

```cpp
// 位置示意，省略参数和错误路径。
CPU: sendReply -> replyReady -> ReplyQueue.putMessage(...);
IO:  EventBaseAtomicNotificationQueue::execute -> drive(ReplyInfoConsumer);
     QueueReplyInfo::operator() -> ThriftRequestCore::sendReply;
     tryTerminate(); cancelTimeout(); processEnd = now();
     WriteBatcher::enqueueWrite -> sendQueued(); // writeBegin
     EventBase::runInLoop(this, true);
     WriteBatcher::runLoopCallback -> flushWrites -> sendSubmitted();
     socket_->writeChain(...); // writeSubmitted已记，完成回调才记writeEnd
```

[IOWorkerContext](../../../thrift/lib/cpp2/server/IOWorkerContext.h:59) 设置 `setMaxReadAtOnce(0)`。
本地Folly `AtomicNotificationQueue-inl.h:303` 的0仅取消条数上限；仍以进入drive时的原子队列末尾为停止边界，
不是无限消费不断到来的生产者。队列回调也不能抢占正在执行的其他IO回调。
[WriteBatcher](../../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.h:292)
interval=0时仍通过本轮loop callback发送，所以一批回复尚在消费时，第一条回复不能立即flush。
`writeBegin→Submitted`很长证明这个安排之前有墙钟等待，不证明WriteBatcher自身计算昂贵。
新record里其self仅约0.07%，亦不能据此否定等待问题。

TCP writeSuccess表示内核接受全部字节；URMA SEND等待本地CQ完成且源lease可回收。
因此61.705−10.065µs不能命名为网络差。仍须区别post前、post后观察等待和完成回调安排。

## 3. URMA推进预算没有被CPU/EVB对照排除

[UrmaAsyncTransport::drive](../../../thrift/transport/urmalab/UrmaAsyncTransport.cpp:949)
每次调用固定 `Core::progress(64)`，之后才检查轮询时间和次数预算。
turn1限制的是一个drive内的progress次数，**不是每次只处理一个CQE或一个RPC**。
Core处理CQE时同步回调Rocket解析；一个数据块也可能携带多个RPC。
因而当前25µs预算不能中断单次Core推进中的长解析/分发；改小turn不会直接限制这部分工作。
现有 `yieldAfterRx` 仅在策略返回Continue时作用，当前turn1正常首先返回Yield，不能靠打开该开关解决此边界。

新record支持客户端timer/内核和URMA软件都有成本，但不能把所有额外CPU归给poll_jfc：
URMA client timerfd self5.46%、urmalab符号组8.58%、SDK DSO约2.40%，内核21.78%；
这些是record各自的事件权重，不乘独立control CPU，也不能累加重叠符号组。
CPU→EVB后的生命周期timer计数和批次大小会变化，工作总量也变化，不能直接当单位RPC改善。

当前证据尚不能决定“立即缩小CQ budget”“强制每条回复flush”或“减少回复队列消费上限”哪一个会提高净性能。
它们会同时改变WR合批、CQE数量和唤醒，直接改默认会混淆因果。
下一项应测缺失的回复发布/消费和IO callback边界，或做显式可回退的CQ/回复消费预算对照；
判定同时看吞吐、RTT、单位CPU与WR/post，不能仅看等待段变短。
不再需要对所有负载重复全量BPF；当前同制品record可继续定向解析。

## 4. 应立即实现的资源优化

已确认的 `maxWrites × maxParts` 两份矩阵与本轮CPU归因独立，不能继续仅列为待办。
设计采用Core固定Part环（容量txSlots）及adapter固定Lease链节点池（容量txSlots）；
Operation/Pending只保存起点与数量，不按每个空写操作分配最坏零件数。

容量依据不是单独的move-only：

1. `Core::acquireTx` 先取得本Resources的freeTx槽；process pool也必须先经过这层，至多txSlots。
2. write拒绝RX、foreign Resources和空lease；IOBuf的take移动唯一TX所有权，shared输入必须staging。
3. accepted Part在完整operation成功前不归还lease；成功按FIFO退役，因此Part环无外部碎片。
4. close/uncertain停止新提交；未确认DMA的Part和资源闭包不提前复用。
5. FIN单独持有TX lease，不占Part；它减少可用TX数量，不扩大Part需求。
6. adapter在releaseIOBuf和writeStarting回调前可能重入，必须保留每个在途暂存链，不能共用一个scratch。
   linked暂存节点与实际TX lease/已转移Core的同一个操作绑定，完成/错误先清理节点，再调用用户回调。

Flight和SEND gather保存的Part指针必须指向启动期固定数组；运行期不resize、malloc或注册。
公共Provider/Config和现有write(Lease*,n)接口应保留；私有adapter输入入口允许Core按链验证并搬移。
需要的回归包括：环跨尾、批次部分接受/uncertain、所有三种模式、FIFO及乱序CQ、取消/退役、
writeStarting/releaseIOBuf/完成回调重入、池满和复用、process pool隔离，以及sanitizer。
源码落地和目标机RSS/性能验证分别记账；本报告数字不包含尚未运行的新池收益。

## 5. 本轮实现及本地验证

上述环与链已经实现，未改Provider/Config或wire格式；私有对象布局改变，SDK改为0.3.0/ABI3，
C++消费者必须重新编译，不能把新库与旧头文件混用。
Core在写入前额外检查 `n <= parts_.size() - retainedWriteSlots_`；输入拒绝仍先消费所有lease再回调。
adapter失败暂存可能包含尚未借到TX的空节点，因此必须在 `releaseIOBuf` 回调之前归还整个失败链与已借lease。
正常链在 `writeDone` 开始释放，之后才调用用户完成/错误回调，支持立即借满全部TX的重入。

本地release五项、Core/native ASAN+UBSAN+LSAN七项通过，Core含72个入口场景；
adapter ASAN+UBSAN含43个入口场景通过。Folly静态依赖未插桩，adapter的LSAN关闭，不能称全依赖内存检查。
新增压力实际覆盖SEND单段/SG8、WRITE、READ各512轮混合大小、非2次幂Part环、有限CQ预算、乱序CQ和未post回退。
暂存链另覆盖12种模式/输入/回调组合各128轮，以及三种模式的部分申请失败后用户立即借满TX。
结果与源哈希见[验证清单](20261027-y-transport.json)。

[StorageBudgetProbe.cpp](20261027-y-transport/StorageBudgetProbe.cpp)链接包装真实`operator new/new[]`，
统计构造时本线程的C++分配请求；包含FakeProvider、metadata和其他辅助对象，不是sizeof模型、RSS、
allocator实际保留、HugeTLB或目标AArch64结果。固定txSlots/maxParts1040、maxWrites512：

| 构造分配请求 | 旧实现 B | 新实现 B |
|---|---:|---:|
| Core | 47481744 | 706872 |
| adapter | 23797232 | 2535736 |
| 合计 | 71278976 | 3242608 |

本机每连接减少64.8845MiB；K4算术投影为259.5381MiB，不能冒充目标RSS下降。
相同txSlots下maxWrites128→512，新Core分配次数始终26，字节只增加24576；旧次数153→537。
adapter首轮含Folly冷初始化，所以不把18→10次称为写容量增加导致更少分配。
该探针旧实现预期触发总量上限、新实现通过；未用减少arena大小制造结果，探针使用的64B槽只影响独立数据arena。

## 6. 压力测试发现并修复的旧关闭顺序问题

原混合压力未清空/重排末尾CQ，WRITE析构交叉drain会报ProtocolError。
相同新测试链接旧HEAD实现同样失败；独立审阅将其缩为
[零业务最小反例](20261027-y-transport/BulkCloseReproduction.cpp)：4 TX/RX槽，左侧反向观察CQ，
两端drain和三轮progress。WRITE/READ旧版均left Failed/right Draining。
原因是同一个CQ中QUIESCED先于STOP被观察，旧代码要求 `peerStop_ == true` 才接收QUIESCED。

修复只暂存一个提前QUIESCED的最终offset；在匹配STOP到来前，不调用provider的`peerQuiesced()`，
也不据此完成关闭/授权退役。重复通知、不匹配offset、未发送本端STOP时的QUIESCED仍拒绝。
新回归分别以CQ预算1/64验证两模式正常关闭，并对两模式的上述三个非法条件验证不提前授权退役。
原512轮混合反例保留且通过，没有通过取消乱序或先清CQ规避。
最小反例本地新实现两端Closed、protocolErrors0；这证明软件状态机修复，不证明目标设备实际CQ重排概率。
