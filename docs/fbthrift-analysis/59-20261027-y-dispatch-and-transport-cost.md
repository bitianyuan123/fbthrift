# 1055-003：执行位置对照、C256热点和描述符内存优化

2026-10-27。来源[1055-003](../../tmp_log/20261027/1055-003)，
复算见[逐次证据](evidence/20261027-y-results.json)、[校验说明](validation/20261027-y-results/README.md)。
**20对测试已完成，打印无缺页。CPU→EVB对照确认公共执行/回复交接路径代价很大；
在EVB方式下，URMA吞吐稳定低于TCP约24%–25%，因此URMA自身剩余路径仍未收敛。**
本轮继续保持性能基线`not_accepted`，不将采集成功、切换方法或新的本地实现当作通过。

## 1. 覆盖、身份与比较口径

日志包括C256的2app＋2record，以及C64的4对字节正确性验证＋12control。
三phase均`capture_status=completed/reporting_status=complete`，所有业务、CPU、app及profile续页游标为空。
Top线程/符号有意省略明细，不影响已打印全self汇总的分母；不需要再次打印全量或重录。

运行文件仍是a8cb制品，与1009一致；server checkout已经更新至clean `9f041b9ec4`，只是工具/文档更新，
不能把checkout当成新的benchmark二进制。两端文件已独立保存到
`/home/bty/fbthrift_diag/urma-x-causal-6BJDK7ra/elf`及其专用build-ID缓存。

```text
server SHA256 68037ade8026fbb16af971ba73ce701fcbb90851ea192b47fbed0035d9b3ea1e
client SHA256 40dfffbbd18d21c3aa0b3edad3cb09998b82efd2e04467096d5c69cf39854af2
```

负载为64B请求/64B响应、work_iterations=0、闭环异步、K4；client1IO、server1IO＋3CPU worker，
CPU/NUMA及资源保持1009配置。C64执行位置对照只改变生成方法`serialize_cpu/serialize_evb`：
两者都调用[server.cpp](../../thrift/benchmark/transport_lab/server.cpp)的`fillSerialized`。
EVB方法让handler在IO线程执行，不删除配置中的CPU线程；该实验包含执行分发、回复交接、IO竞争、
RequestContext和批处理变化，不能把净差值称为纯回复队列等待。

## 2. C64：执行位置对照的效果很明确

每个条件三次交错重复，下表为各列独立中位数；CPU是client本机近似业务窗getrusage。

| 方法 / 传输 | QPS | 平均RTT µs | P99桶上界 µs | client CPU µs/RPC |
|---|---:|---:|---:|---:|
| CPU / TCP | 167991 | 349.815 | 442.367 | 2.04524 |
| CPU / URMA | 181388 | 308.859 | 401.407 | 3.16013 |
| EVB / TCP | 334111 | 176.507 | 299.007 | 2.23703 |
| EVB / URMA | 252460 | 212.319 | 307.199 | 2.72385 |

CPU→EVB：TCP吞吐+98.89%、平均RTT−49.54%，client单位CPU反而+9.38%；
URMA吞吐+39.18%、平均RTT−31.26%，client单位CPU−13.81%。
client单位CPU不能代替双端合计成本，吞吐更高时相同时间做了更多RPC，不能用进程CPU总量单独否定优化。

EVB同方法下URMA相对TCP：QPS−24.44%、平均RTT+20.29%、client CPU/RPC+21.76%。
逐次QPS差为−24.438/−24.866/−24.536%，均值时延差为+20.289/+20.631/+21.399%，
CPU差为+19.218/+21.484/+25.817%；重复范围分离。这是稳定的剩余差距，不是只选一次慢结果。
CPU方法相对TCP的CPU差仍为+54.51%，与1009同配置重复范围重叠。

这组实验支持两项判断：

```text
共同CPU worker/跨线程回复路径：应优化；短handler使用现有EVB方式有明确效果。
URMA剩余IO/传输路径：仍需独立优化；去掉上述交接后仍落后TCP。
```

不将所有IDL或重计算handler统一改成EVB。长任务阻塞IO会影响其他连接和完成处理；本轮只支持
64B/work=0这个短任务场景。RPC框架层的队列与flush预算仍有价值，必须保留CPU方法作为验收条件。

## 3. C256：长区间主要在回复交接和flush周围

本轮C256 app仅各一次，有仪表；不替代1009三重复control。
TCP/URMA QPS222633/203811，RTT1047.569/1120.321µs，client CPU1.940815/2.991342µs/RPC。
本机同请求server六段如下，样本3765/3456、drop0：

| 阶段 | TCP µs | URMA µs |
|---|---:|---:|
| readEnd→processBegin | 2.957 | 2.930 |
| processBegin→replyReady | 1.076 | 1.284 |
| replyReady→processEnd | 275.200 | 345.931 |
| processEnd→writeBegin | 0.701 | 0.681 |
| writeBegin→writeSubmitted | 177.254 | 186.535 |
| writeSubmitted→writeEnd | 10.065 | 61.705 |
| 同请求六段合计 | 467.252 | 599.065 |

executor独立采样wait为0.879/0.738µs、run为1.861/2.114µs。不能把数百微秒的回复交接解释为
CPU worker执行前排队，更不能以executor wait小就称没有队列问题。

```text
CPU worker准备好回复
  → replyReady → putMessageInReplyQueue
  → server IO消费通知队列 → req.sendReply → processEnd
  → WriteBatcher.enqueueWrite → writeBegin
  → 当前IO工作与loop callback → flushWrites → writeSubmitted
  → transport.writeChain → post/完成推进 → write callback → writeEnd
```

`IOWorkerContext`回复队列的`setMaxReadAtOnce(0)`取消固定条数上限，但单次drive仍受开始时的队尾快照约束，
不是无界追赶新生产的消息。WriteBatcher即使interval=0仍通过loop回调flush。
增加在途后批次、IO工作和完成安排改变，符合交接/写等待增长的表现；但目前还没有同请求reply入出队和
batch flush的更细边界，不能断言某一个预算就是全部原因。

URMA提交后61.705µs与TCP10.065µs的完成语义不同：TCP通常以全部字节被内核接受为写完成，
URMA SEND等待CQ完成及源lease寿命。需要分别检查软件post、CQE观察和回调，不能直接命名为设备差额。
局部阶段不能跨机相减重建RTT，不能将不同总体的P99相加。源码语义延续[58章](58-20261027-x-capacity-bottlenecks-and-acceptance.md)
和[本轮流程审阅](validation/20261027-y-transport-review.md)。

## 4. record已可使用：主要缺口缩小到调用关系和EVB场景

四端新record共29841样本，解码1.36–2.17秒；self/children表完整、坏行0、原表报告lost0。
每对业务15秒＋预热2秒，perf请求499Hz/10秒，实际事件`cycles:P`。
应用DSO匿名self为0；四端总体匿名地址权重仍为21.82%–29.23%，主要是libc和vDSO。
保存的应用ELF不等于保存了匹配vDSO，不能给匿名地址凭经验命名。

| self指标 | TCP client | URMA client | 解释 |
|---|---:|---:|---|
| kernel DSO | 8.69% | 21.78% | 系统态热点的采样权重，不是CPU利用率 |
| `timerfd`字面 | 0 | 5.46% | 真实具名热点，仍须查调用关系 |
| `urmalab::`字面 | 0 | 8.58% | 不涵盖全部传输成本，模板/内联边界不同 |
| SDK四个DSO合计 | 不适用 | 2.40% | 不能据此排除设备等待或间接开销 |
| 匿名地址 | 29.23% | 21.82% | 不重新归一化为具名符号比例 |

URMA client首IO线程占本端self99.72%，TCP为99.93%。URMA的`do_timerfd_settime.part.0`自身3.55%，
`el0_svc`3.51%、`malloc`3.40%。该次record业务窗client total/system为3.128625/0.947351µs/RPC，
TCP为1.862970/0.171041µs；自愿切换1136432次与13962次。
这些共同指向client IO的系统调用、休眠唤醒、时钟及内存管理路径，尚不能把所有切换或全部kernel权重归给timer。

server两传输都有RequestContext和线程池任务队列热点：RequestContext TCP/URMA11.79%/11.63%，
`ThrottledLifoSem`字面9.24%/7.37%，`CPUThreadPoolExecutor`字面4.03%/3.25%。
后两组包含模板类型名，不能分别当作信号量阻塞或独占CPU成本；组间可能重叠。
Children不可相加，self百分比也不能乘control CPU/RPC换成函数时间。

完整测量边界和一个端点的补印命令见[profile审阅](validation/20261027-y-profile-review.md)。
当前C256是CPU方法，不能拿它的热点比例定量解释C64 EVB的24%吞吐差。
下一项应是**当前制品C64 EVB的两对app和两对record**，以及一次已有URMA client的有限caller补印；
不重做全景、C256 record或已完成的12次control。

## 5. 本轮工程处理：总描述符池

1009已定位Core与adapter按`maxWrites×maxParts`预留两份描述符矩阵。
1055仍使用同样的容量预算和旧二进制，没有消除这一开销；EVB降低其他server开销也不代表矩阵已不存在。
这项修改独立于CPU原因调查，不等待更多profile才能推进。

设计将Core的Part存储和adapter暂存lease改为连接内的有界总池，按本连接TX配额预分配：

```cpp
// 结构示意，寿命和重入约束见本轮源码/测试。
Part parts[txSlots];                // 固定地址；Operation保存区间
Operation operations[maxWrites];  // 不再各自拥有maxParts个Part
LeaseNode staging[txSlots];        // PendingWrite持有链，不共用单scratch
PendingWrite pending[maxWrites];
```

本连接`freeTx`先限制TX租约，即使注册内存来自进程池也不能绕过本地配额；Core拒绝RX与foreign lease。
Part由FIFO完成边界回收，Flight/gather引用在对应DMA安全前保持稳定；FIN独立持有TX lease。
adapter必须支持`releaseIOBuf`和`writeStarting`重入，不使用会被内层写覆盖的共享scratch。
预算不足明确返回`Status::Exhausted`并进入`writeErr`，本轮没有新增等待式背压；不在热路径malloc、扩容或注册。

该实现和本地验证完成状态以[整合验证](validation/20261027-y-integration.json)为准；
目标机仍运行旧a8cb制品，本轮1055成绩不含它的收益。修改后需重建Core/adapter消费者，
目标内存下降、吞吐、CPU和尾部必须独立复测，不能从减少预留字节推导CPU必然改善。

本地x86_64构造分配探针拦截当前线程普通`operator new/new[]`，相同txSlots/maxParts1040、maxWrites512：

| 构造分配请求 | 旧实现 bytes | 新实现 bytes |
|---|---:|---:|
| Core（含fake provider） | 47481744 | 706872 |
| adapter（含metadata等） | 23797232 | 2535736 |
| 合计 MiB/连接 | 67.9769 | 3.0924 |

本地每连接减少64.8845MiB分配请求；按4连接线性估算为259.538MiB。
探针使用slotBytes64和FakeProvider，目标为slotBytes8192；不含mmap/posix_memalign、后台线程和native provider。
这不是连接总内存、allocator实际保留或RSS，也不是aarch64目标测量；不与X的sizeof推算混为同一精确数值。
SDK升级0.3.0/ABI3，安装库使用`_v3`和SONAME3，0.1/0.2 EXACT请求拒绝。

增强回归还发现旧实现的关闭问题：WRITE_IMM/READ、零业务、4槽，两端drain后反向消费CQ，
QUIESCED可能先于已发送的STOP被软件观察，旧Core立即报ProtocolError。
新实现只缓存一个提前QUIESCED的最终offset，等待相同offset的STOP后才调用`peerQuiesced()`和继续关闭；
重复、不匹配、尚未发送本端STOP的QUIESCED仍拒绝。保留原反例和非法输入回归，没有用预先清CQ绕过。
该反例在软件provider中复现；没有证据本轮硬件发生此顺序，也不用于解释SEND性能差距。

未直接修改CQ/回复消费预算或强制逐条flush：当前外层turn1并不限制`progress(64)`内的RPC解析数量，
更小批次也会改变WR/post、CQE及唤醒成本。先用EVB场景的定点证据选择内层边界，
再做可回退单变量对照；不把尚无净收益证据的策略改动作为默认优化。

## 6. 收敛判断和下一步

本轮分析有实质推进：公共执行/回复路径代价被对照确认，剩余URMA差距在EVB下被暴露，record已成功。
尚未达标的具体原因是：

- CPU方法下client额外CPU仍约54.51%；EVB下额外CPU约21.76%，吞吐低约24.44%。
- C256回复交接和flush周围的长等待，及EVB中剩余差距，需要完成当前场景的因果归因。
- 描述符池改造尚无目标复测，双端同吞吐成本、连接扩展和最终全负载仍未闭合。
- C1近一核、SDK历史波动等保留各自证据边界，不能由本轮K4测试自动关闭。

先按[19.Y](19-performance-diagnostics-workflow.md#y-evb-and-descriptors)完成旧制品的定点解释，再部署描述符优化候选。
新制品复用旧实验的负载合同，但必须重新通过31标准功能，并以新SHA运行4对字节验证＋12次CPU/EVB control；
共47对，明确区分新门禁和旧对照，不能复用旧制品功能结论。
主要问题收敛后才进入[49章验收](49-performance-baseline-acceptance.md#operational-acceptance)，不扩大为新一轮全量采集。
