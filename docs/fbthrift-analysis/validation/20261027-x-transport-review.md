# 1009-002：流程测点、资源代价与基线判断的源码审阅

本次为只读实现审阅，输入为[1009-002](../../../tmp_log/20261027/1009-002)，前一轮数字见
[57章](../57-20261027-w-timer-results-and-baseline-gaps.md)，验收合同见[49章](../49-performance-baseline-acceptance.md)。
没有修改Core、adapter、测量点或Part/Flight寿命。本文件不把本地类型大小推算当成目标allocator实测。

## 1. 六段究竟覆盖哪段执行

```text
IO接收/解析完整请求
  readEnd
  → 请求选择资源池、交给CPU处理
  processBegin
  → 解码、handler、编码及payload准备
  replyReady
  → reply queue发布、等待IO消费、调用sendReply、取消超时
  processEnd
  → 构造回复metadata、Rocket响应处理、WriteBatcher.enqueueWrite
  writeBegin
  → 当前队列消费、IO loop安排、批处理及flush前框架处理
  writeSubmitted
  → AsyncTransport.writeChain、软件提交、传输推进、完成回调
  writeEnd
```

以上都是服务端同请求、本机steady-clock的墙钟边界。它们可以在同一有效样本内做区间守恒，
不是六段CPU用时，不能和不同样本的P99或跨机单调时钟相加。

| 测点 | 确切源码和含义 | 不能据此推出 |
|---|---|---|
| `processBegin` | CPU排队请求由[AsyncProcessorHelper::executeRequest](../../../thrift/lib/cpp2/async/AsyncProcessorHelper.cpp#L45)在实际执行入口重置；旧RequestTask路径也在run入口重置 | Rocket IO入口曾初始化同名字段，不应把初始化位置误当最后测量位置；EVB路径和CPU路径的线程边界不同 |
| `replyReady` | [HandlerCallbackBase::sendReply](../../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp#L173)中，普通unary响应完成extractPayload及同步transform后记录；随后检查是否已经在目标IO线程，否则发布reply queue | 不保证所有异常/stream/异步压缩路径都有该测点；不是设备提交 |
| `processEnd` | [ThriftRequestCore::sendReply](../../../thrift/lib/cpp2/transport/core/ThriftRequest.cpp#L354)中，`tryTerminate`与`cancelTimeout`之后、回复metadata与发送处理之前记录 | `replyReady→processEnd`不能称handler计算或纯OS调度；metadata及后续某些压缩处理不在此段之前 |
| `writeBegin` | [LogRequestSampleCallback::sendQueued](../../../thrift/lib/cpp2/transport/core/ThriftRequest.cpp#L184)，由[WriteBatcher::enqueueWrite](../../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.h#L292)调用 | 不是transport入口；不是WR post |
| `writeSubmitted` | [RocketServerConnection::flushWrites](../../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp#L205)遍历此次批次回调，在`socket_->writeChain`前记录 | 含少量后续回调遍历/入队才到transport；不是纯DMA起点；FD拆批路径未覆盖 |
| `writeEnd` | [LogRequestSampleCallback::messageSent/messageSendError](../../../thrift/lib/cpp2/transport/core/ThriftRequest.cpp#L202)在发送完成或错误回调记录 | 不是client收到回复的时间；必须核对成功及覆盖，不能直接等同远端ACK |

Linux CPU→IO路径是`putMessageInReplyQueue()` →
[IOWorkerContext::ReplyQueue](../../../thrift/lib/cpp2/server/IOWorkerContext.h#L32) →
`EventBaseAtomicNotificationQueue` → [QueueReplyInfo::operator()](../../../thrift/lib/cpp2/async/ReplyInfo.h#L29) →
`req_->sendReply()`。这是TCP和URMA共用的路径。

`IOWorkerContext::init()`显式`setMaxReadAtOnce(0)`。本地Folly
`folly/io/async/AtomicNotificationQueue-inl.h:303`以`maxReadAtOnce_ == 0 || numConsumed < maxReadAtOnce_`
控制消费，即0表示不以条数限制本次消费；不能误解为一次只读0条。
`EventBaseAtomicNotificationQueue-inl.h:290`消费后通过next-iteration callback重新arm/激活。
`WriteBatcher`在配置interval为0时仍使用`runInLoop(this, true)`，而不是在每次enqueue时同步flush。
所以最早进入WriteBatcher的回复可能等待当前队列消费及其他IO工作。这里只定位机制，
并未测得103µs中的每项分量，不能仅据默认配置宣布无限消费就是全部根因。

## 2. 共同框架成本与URMA额外成本

前轮W的`replyReady→processEnd`为TCP/URMA约102.548/103.159µs，提示共同回复交接值得优先隔离；
两者接近不能排除URMA的poll/timer竞争影响IO消费。`writeBegin→Submitted`同属Rocket排队边界，
URMA的注册IOBuf、IO推进和批次构成可以改变其时间，不能将公共函数中的全部时间都从URMA账上剔除。

`writeSubmitted→End`还存在完成语义差别：

- TCP [Folly AsyncSocket::writeImpl/handleWrite](/root/redis_dev/folly/folly/io/async/AsyncSocket.cpp:2156)在`performWrite`已接受全部字节时即可调用`writeSuccess`。普通TCP路径不要求在这次回调前等待远端应用接收。
- URMA [Core::finish](../../../thrift/transport/urmalab/Core.cpp)要求相应Part完成，再通过[UrmaAsyncTransport::writeDone](../../../thrift/transport/urmalab/UrmaAsyncTransport.cpp#L535)回调。SEND包括被poll观察的本地完成及源内存寿命；READ/WRITE还受各自信用和源寿命合同约束。

因此URMA写后段长于TCP，既可能包含可避免的软件排队/轮询延迟，也包含两种提交完成边界的区别。
不能把差额直接标为“URMA网络更慢”，也不能用语义不同为全部差额免责。
端到端成功RPC的RTT、QPS、单位业务CPU与资源规模仍可公平比较；局部transport段则需继续拆出
`writeChain entry→post accepted→CQE observed→write callback`，其中`post→observed`仍包含设备与轮询观察等待，
不是纯DMA时间。

## 3. 容量轮的RSS增量已有具体结构来源

日志中C64的URMA RSS峰值中位为client285.60MiB、server385.38MiB；W分别34.71/135.82MiB，
增量约250.89/249.56MiB。容量轮把每连接参数固定为`maxWrites=512,maxParts=1040,txSlots=rxSlots=1040`；
W为`128,272,272`。这同时放大了两套按乘积预分配的普通堆元数据：

```cpp
// Core.cpp，启动期
operations_(config.maxWrites);
for (auto& op : operations_) op.parts.resize(config.maxParts);

// UrmaAsyncTransport.cpp，启动期
pending_(config.maxWrites);
for (auto& pending : pending_) pending.leases.resize(core->maxParts());
```

源码：[Core构造](../../../thrift/transport/urmalab/Core.cpp#L322)、
[Part/Operation定义](../../../thrift/transport/urmalab/Core.h#L299)、
[adapter构造与pending初始化](../../../thrift/transport/urmalab/UrmaAsyncTransport.cpp#L387)。
这是未使用的空operation也获得满长vector的预留，不随当前C16/64/256的实际占用减少。

本机x86-64/GCC、C++20测得`sizeof(Lease)=40, sizeof(Core::Part)=88, Operation=80, Flight=72`。
按该LP64布局，两份矩阵如下：

| 两份矩阵合计，不含arena | W旧参数 | 新容量参数 | 增量 |
|---|---:|---:|---:|
| 每连接`maxWrites×maxParts×(88+40)` | 4.25MiB | 65.00MiB | 60.75MiB |
| K4每端 | 17.00MiB | 260.00MiB | **243.00MiB** |

[MetadataPool](../../../thrift/transport/urmalab/UrmaAsyncTransport.cpp#L267)还分配
`2×(txSlots+rxSlots)`个IOBuf元数据槽。根据源码字段建立的本地Slot布局模型为592B，
K4由约2.457MiB变9.395MiB，再增6.938MiB。两项理论增量合计**249.938MiB**，
与两端观测约250MiB吻合；其余向量、provider资源、allocator及统计窗口仍须分开核对。
这不是已经证实的泄漏，也不是“RSS增加但原因未知”。

注册arena从每端16MiB变56MiB应另记。当前RSS来自
[analyze.py](../../../tools/fbthrift-lab/analyze.py#L590)的`/proc/PID/stat.resident_pages×page_size`，
工程[connection_pool_lab.py](../../../tools/fbthrift-lab/connection_pool_lab.py#L667)已明确RSS/PSS不包含全部
HugeTLB内存，需另读`HugetlbPages`/smaps大页字段。不能先从RSS增量减去40MiB再寻找“剩余210MiB”。
独立峰值也不能相加称为同一时刻物理峰值；这里区分的是计账口径。

### 本地sizeof的测量方法与限制

在`/tmp`创建小型C++程序，先包含Core.h依赖的标准头，随后仅对该验证翻译单元用
`#define private public`包含Core.h并立即undef，然后输出上述`sizeof`；用
`c++ -std=c++20 /tmp/urma-layout-review.cpp -o /tmp/urma-layout-review`编译运行。
生产头文件和实现没有修改，未实例化Core或运行RPC。MetadataPool::Slot在cpp内部，
模型保留同样的`pmr::memory_resource`基类、Lease、两个owner指针字段、两个bool及16字节对齐的512B数组，
本地模型测得592B；它不是对目标真实Slot直接执行的sizeof。

目标为AArch64，需在目标制品编译器/标准库下补同类sizeof或allocator分类计数，才能将理论字节数当作
精确目标分项。现有字段布局和双端RSS增量提供很强的来源证据；它们尚未证明新增RSS导致了CPU回退、
cache miss、TLB miss或调度等待。`pool_miss=0`只说明已计数的池借用未失败，不排除这一容量设计问题。

### 必须进入后续实现的总Part预算

这是已确认应处理的主要内存优化，不能以预注册/池化是高性能要求为由保留`maxWrites×maxParts`的
无条件乘积，也不能以实现有难度将它排除在基线之外。可将Part描述符改为启动期有界总池，
Operation持有区段或索引，adapter staging使用明确的总预算。当前数据arena的池化并没有完成此项工作。

不能只凭“Lease是move-only”断言任何未来实现都可固定成`txSlots`个Part。此次源码检查还确认：

- [Lease move/trimStart](../../../thrift/transport/urmalab/Core.cpp#L231)转移唯一resources引用，`trimStart`在同一个lease上改偏移，不构造第二个lease。
- `MetadataPool::owns`要求本池、可写TX且`!IOBuf::isSharedOne()`；只有此路径的`take()`移动lease。
- IOBuf clone共享元数据/数据并不自动创建独立注册TX lease。共享或非本池输入在严格零拷贝模式被拒绝；非严格模式通过重新借TX槽进行staging，见[writeChain](../../../thrift/transport/urmalab/UrmaAsyncTransport.cpp#L591)。
- [Core::write](../../../thrift/transport/urmalab/Core.cpp#L473)拒绝RX lease和其他Resources的lease；本地TX申请通过free-slot位图和可选进程池配额。

这些约束支持按实际受配额约束的在途Part总量建池，但新池仍须明确计入：adapter预提交暂存、
Core已接收但未完成、取消后仍可能DMA、不确定提交隔离、重入期间临时借用、分片/gather引用和控制保留。
`Flight::part`及gather引用需要稳定地址，在CQE/退役条件满足前不能把描述符交给新write。
应预分配、耗尽时明确背压/拒绝，不在热路申请或注册，也不能用新池削弱现有寿命测试。
本轮只记录待实现合同，没有在用户询问判定标准时静默引入这类布局改造。

## 4. 下一项因果验证应有判定结果

| 要回答的问题 | 有界实验或观测 | 支持/否定条件 |
|---|---|---|
| 大部分reply交接是否来自CPU→IO | 同制品TCP/URMA各对比现有`serialize_cpu`与`serialize_evb`，固定64B、work=0、K/C/绑核；[server.cpp](../../../thrift/benchmark/transport_lab/server.cpp#L150)两方法共用`fillSerialized` | EVB后交接段与RTT同时下降，说明这段公共跨线程路径有实质代价；如果只timestamp边界变化而RTT不变，不能记成收益。此实验不建议把重计算永久移入IO。 |
| 回复在等IO调度，还是等同线程队列处理 | 在有界样本补reply入队/出队及消费批次大小、EventBase轮次；必要时定点sched_wakeup→sched_switch | IO已运行时的队列等待不属于runqueue等待；纯off-CPU工具不能解释全部排队。0无限消费的预算候选必须同时测CPU、批大小、RTT与公平。 |
| Rocket等待的主要来源 | 同请求batch enqueue/flush时间与同批回复数/bytes；核对实际batch interval | 不为凑满post而增加等待；只有已就绪工作合并/调度变化造成可复测改善才纳入。 |
| URMA额外CPU是否主要来自timer/poll/post | 当前制品平台附近一个点，用匹配build-ID的self/直接caller，加实际poll/empty、settime、post、CQE；只做两个明确策略对照 | 计数减少且单位CPU下降、不以显著尾部/吞吐回退换取，才支持该原因；旧profile权重不能乘新CPU。 |
| 预分配矩阵是否造成250MiB增量 | 先目标sizeof/各类冷分配预算；后续总Part池实现前后同资源业务对照 | 内存应按预测下降且无热路分配/池耗尽/寿命错误；CPU收益另测，不从RSS自动推出。 |

现有`serialize_evb`和`serialize_cpu`只需切方法，线程模型的对照不要求新增生产接口。
对工作量更大或业务需要CPU隔离的负载，不把EVB实验当作通用部署方案。

## 5. CPU差距、容量瓶颈和“主要问题收敛”是不同结论

单位成功RPC的CPU高于TCP，证明了当前配置下的效率差距；它本身不证明这个CPU差距已经限制吞吐。
容量瓶颈还需固定资源下C增加后QPS趋于平台、排队/时延上升，结合最忙线程、设备吞吐和资源背压
定位限制环节。进程未占满所有核不能排除单个IO线程或串行队列瓶颈；QPS更高也不能让较高CPU和
乘积内存自动通过验收。

固定C256预算的三点是同配置容量对照；不同于W的小预算旧C64。跨版、跨预算的差额不能全部解释为
RX握手优化。若最高C仍明显增吞吐，当前只找到受测范围内的曲线，尚未证明设备或框架极限。
闭环负载可用`在途均值≈吞吐×RTT均值`检查一致性；配置的最大C不等于每个时刻实际C。

“无显著瓶颈”不应被理解成有限机器没有任何最终限制，或每条指令都不可能再优化。可执行的停止标准是：

1. 明确同一最终制品、业务范围与资源预算，功能和寿命通过，采集缺项/误归因不会左右结论。
2. 达到平台时能指出受限阶段，主要时延区间、两端CPU与内存成本有因果证据；高占比残差不能只用术语命名。
3. 相对TCP的显著URMA吞吐/时延/CPU/内存回退均有具体处置；可行的主要优化已经实现并复测，不能只列为“后续工作”。
4. 剩余差异是已隔离的必要语义或约定资源取舍，而不是未知慢路径；不得自行降低用户“无显著URMA引入瓶颈”的目标。
5. 新池、策略和框架改动后，最终制品再覆盖小包、中大包SEND/WRITE/READ与连接规模，保留重复性和尾部。

三次范围可用于定位，但不自动证明统计显著性；不另造5%或10%阈值来关闭仍有业务影响的问题。
当前有可定量解释且尚待实现的乘积元数据问题，CPU差距与回复交接也仍需要上述因果验证，
因此“不验收”有具体原因，不是单纯等待更多日志。

分析确有困难：最近几轮机制计数变化尚未充分解释端到端成本，完成语义不对齐、共同队列与传输推进
竞争同一个IO线程、目标只回传有限终端文本都限制归因。但现有源码和数据已能确定下一步的边界与反例，
应从重复广泛采集转向上述少量有预测、有否定条件的实验及总Part池工程，不能继续以微改次数作为收敛证明。
