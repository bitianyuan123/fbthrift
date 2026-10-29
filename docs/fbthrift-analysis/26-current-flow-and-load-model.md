# 当前处理流程、线程交接与负载模型

当前机制与接入边界见[72独立机制](72-independent-mechanisms.md)：通用Core/native、Folly驱动及Prepared资源已迁到独立库。本章的流程/历史性能证据保留；此前标为待提取的能力以72章和公开头为准，不作为新制品硬件结果。

2026-10-27源码核对。本文描述当前实现的执行、等待和内存寿命；选定AA制品的实测范围见
[基线性能总览63](63-baseline-performance-and-document-map.md)，最后候选的独立数据见[62章](62-20261027-ab-final-baseline.md)。
首版已按已知缺陷定版。当前源码含后来增加的显式派发预算选项，不能把重新构建当前源码等同于恢复AA二进制。

## 1. 哪一层负责什么

| 层 | 输入 → 主要处理 → 输出 | 执行与寿命边界 |
|---|---|---|
| 生成客户端/processor | IDL对象 → 协议编码/解码 → IOBuf或业务对象 | 编解码是调用线程上的同步CPU工作 |
| Rocket | 帧/stream ID → 复用、路由、背压、响应匹配 → AsyncTransport | 多个RPC复用连接；连接归一个EventBase |
| Folly | IOBuf、EventBase、executor、Future、队列与唤醒 | 包含缓冲引用、事件循环和交接，不仅是线程池 |
| UrmaAsyncTransport | IOBuf链 → lease校验/可选staging → Core::write | owner EventBase调用；factory借槽和RX最后引用可跨线程 |
| Core | lease/WR/CQE → 流顺序、批量post、credit和完成 → 回调 | 单owner修改协议状态；跨线程归还经原子队列 |
| NativeProvider/liburma | 注册地址/WR → post/poll/arm/event → CQE | post成功不等于DMA完成；建链和退役控制调用可能等待 |

[AsyncTransport](https://gitcode.com/m0_55516326/urmalib/blob/main/FollyTransport.cpp)、[Core](https://gitcode.com/m0_55516326/urmalib/blob/main/Core.cpp)、
[NativeProvider](https://gitcode.com/m0_55516326/urmalib/blob/main/NativeProvider.cpp)、[Folly边界](08-folly-boundary-and-wakeup.md)。
CPU worker可能进入futex等待，EventBase可能进入epoll等待；一次RPC不固定对应一次futex/eventfd唤醒。

![建链、稳态与退役](diagrams/26-01-lifecycle.svg)

[图源](diagrams/26-01-lifecycle.mmd)。图中启动/建链、稳态RPC、关闭退役是三个不同时间窗。

## 2. 建链的IPO与线程位置

| 输入 | 处理位置与操作 | 输出 |
|---|---|---|
| 设备/EID、队列、槽和页配置 | setup executor调用makePrepared，或取已准备的连接资源；分配/触页/注册、创建队列 | 尚未绑定的Core/Provider及本端endpoint |
| TCP控制连接、双方hello | setup executor校验协议和窗口、import segment/Jetty、bind | 可进行数据面的会话 |
| 已绑定Core | 回到所属EventBase构造适配器、metadata/pending池和watcher，关闭控制TCP | Rocket可使用的AsyncTransport |

[makePrepared/establish](../../thrift/transport/urma_rpc/TransportFactory.cpp)。进程池可复用arena/context/local segment，
预备连接池可提前建队列；首次peer import/bind仍是冷路径。适配器构造仍在EventBase上分配元数据，
不能说所有建链工作已移出IO线程。默认不启用进程池、预备连接数为0；容量与mesh成本见[15章](15-process-pool-and-short-connections.md)。

benchmark预先建链，Rocket SETUP随首个warmup请求发送。稳态RTT不包含完整建链、注册和退役成本。
短连接性能必须单独计量这些区间，不能从本版C64/K4稳态数据推导。

## 3. 单次RPC与线程交接

![请求响应时序](diagrams/26-02-rpc-sequence.svg)

[图源](diagrams/26-02-rpc-sequence.mmd)。实线操作在对应线程同步执行；异步提交/队列返回后，线程可继续其他工作。

```cpp
// 流程伪代码；各层真实函数见下方源码。
client_EventBase:
  start = now();
  generated_encode(request, registered_output_factory);
  transport.writeChain(chain); // 接管注册lease，不阻塞等答复

server_EventBase:
  core.progress(64);           // CQE、协议处理、RX交付和回调均在此栈上
  Rocket_parse_frame();
  if (CPU_method) ResourcePool_acceptAsync(request);
  else execute_request_here(); // EVB方法，不投CPU线程池

CPU_worker_or_server_EventBase:
  processBegin = now();
  deserialize_request(); handler(); serialize_reply();
  replyReady = now();
  if (on_owner_EventBase) consume_reply_directly();
  else publish_reply_to_IO_queue();

server_EventBase:
  processEnd = now();
  WriteBatcher_enqueue();      // sendQueued记录writeBegin
  // 返回当前调用栈后，排队的flush才有执行机会。
  flushWrites();               // sendSubmitted记录writeSubmitted
  transport.writeChain(reply);
  // DMA/协议完成 + owner观察 + lease释放 -> writeSuccess -> writeEnd

client_EventBase:
  decode_verify_release_response();
  complete();                 // 记录RTT终点
  refill_on_next_turn();       // 此间隙不在上一RPC RTT内
```

客户端入口[issue/complete](../../thrift/benchmark/transport_lab/client.cpp)、
[ResourcePool](../../thrift/lib/cpp2/server/ResourcePool.cpp)、
[回复交接](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp)、
[WriteBatcher](../../thrift/lib/cpp2/transport/rocket/server/detail/WriteBatcher.h)、
[flushWrites](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp)。
CPU方法通常经RequestPile/concurrency controller/executor，EVB方法使用同步资源池；
不能把server的3个CPU线程参数乘以资源池数，也不能把配置线程数当实际忙线程数。

### 3.1 R新增回复准备完成观测

该标题保留已有引用；`replyReady`已在后续S–AB观测中使用，不再是待部署功能。
它位于普通unary sendReply的payload提取/变换之后、直接处理或发布reply queue之前。

```cpp
preparation = replyReady - processBegin;
handoff = processEnd - replyReady;
assert(preparation + handoff == processEnd - processBegin);
```

preparation包含解码、handler、编码和可能的抢占；handoff含投递、排队、消费或同线程调用，
不是纯队列等待，也不是CPU时间。新字段使用可复制的relaxed原子时间戳，原reply queue继续负责发布同步。
只覆盖实际经过该测点的普通unary；stream/sink、异步压缩等分支不能假定覆盖。
[时间戳](../../thrift/lib/cpp/server/TServerObserver.h)、[同请求分析](../../tools/fbthrift-lab/stage_evidence.py)。

## 4. SEND、WRITE_IMM、READ的完成合同

![三种数据面时序](diagrams/26-03-transfer-modes.svg)

[图源](diagrams/26-03-transfer-modes.mmd)。这是单方向数据流，请求和响应可交错，箭头数量不等于RPC RTT。

| 模式 | 提交与接收 | TX源与RX容量何时可复用 |
|---|---|---|
| SEND | 注册头+payload；连续Part可gather入同一WR；预投JFR接收，CQE后有序交付 | 所有Part本地完成才释放源；RX最后引用释放后重投 |
| WRITE_IMM | 检查peer RX credit，直接写交换过的远端窗口；IMM通知并校验序列/区间 | 本地完成释放源；远端应用释放后推进连续credit前缀 |
| READ | 发送注册源offer；对端取得目的RX槽并post READ，READ CQE后交付 | offer本地完成且收到READ完成ACK才释放源；目的RX仍等应用最后引用 |

READ ACK证明读取完成，不等于远端应用释放RX。没有反向数据捎带时，credit/ACK会单独发送。
建链交换段和窗口避免热路径补查描述，不意味着READ没有控制通信。[Core::pumpSend/pumpBulk/completeBulk](https://gitcode.com/m0_55516326/urmalib/blob/main/Core.cpp)。

批次尾保持signaled，低负载也能完成；完成组不跨postBatch拼接。`batch_size=16`是上限而不是实际批量。
当前SEND gather最多12个已就绪注册payload Part，默认1，AA显式8；它不等待凑批、不跨write/连接，
也不自动接管任意外部业务内存。[注册输出与边界](13-serialization-and-registered-memory.md)。

```cpp
switch (provider.postBatch(wrs)) { // 返回类别的伪代码
  case Accepted: commit_submission_cursor(); break;
  case Unposted: rollback_local_reservations(); retry_on_progress(); break;
  case Uncertain: fail_callbacks(); retain_DMA_sources(); break; // 不重放
}
```

Native选择性完成依赖RC/OL、strong placement和completion order配置；本地provider源码、目标运行库与设备行为
应分别认定。短时成功不证明bond故障/切换的全部前缀完成语义，不能用bad_wr猜一个可重放前缀。
详见[14章](14-v2-transport-and-validation.md)。

### 4.1 CQ、定时器和同步工作

[drive](https://gitcode.com/m0_55516326/urmalib/blob/main/FollyTransport.cpp)调用有界`Core::progress(64)`，内部provider每批最多取16个CQE。
处理CQE时可能同步进入Rocket、EVB handler和回复编码。因此`maxPollsPerTurn=1`不是一个CQE或一个RPC，
25µs的turn预算也不能抢占正在执行的provider或业务回调。

| 策略/等待 | 线程行为 | 恢复条件 |
|---|---|---|
| busy | 有界连续progress，再安排下一EventBase turn | loop callback；消耗CPU但仍让出事件循环 |
| adaptive/timer | 活跃时轮询，空闲按deadline退避 | timerfd/共享timer或本地新工作 |
| event、adaptive/event | poll→arm→再次poll，确认空后返回事件循环 | SDK CQ通知消费/ACK，然后继续progress |
| worker释放RX | 发布归还队列，必要时eventfd通知owner | owner收集后重投或归还credit |
| credit/CQE等待 | 保留请求和lease，不阻塞线程等答复 | 对端credit、完成或后续progress |

busy和adaptive/timer不订阅CQ fd，但仍保留release/async error等必要来源；这不证明硬件不产生IRQ。
[PollingPolicy](../../thrift/transport/urmalab/PollingPolicy.h)的计数也不是IRQ数、CPU时间或线缆时延。
纯轮询不是免同步；lease发布、DMA寿命和错误处理仍需保留。

共享timer只合并同EventBase的唤醒设施，各连接保留CQ、状态和绝对deadline。
一次`dispatchDue()`可推进多个到期owner；返回后其他loop callback才能执行。
当前派发上限默认16，显式1的AB候选缩短提交前等待但损害P99，未采用。
计数区分逻辑timer请求、物理settime/read、owner派发和到期续跑，不能按连接重复累加同一物理FD计数。

## 5. 内存寿命、零拷贝与关闭

![内存归属和复用条件](diagrams/26-04-memory-lifetime.svg)

[图源](diagrams/26-04-memory-lifetime.mmd)。注册池按配置为连接私有或进程共享，RX/control窗口仍按连接承诺。

```cpp
// 伪代码：启动/prepare阶段分配、触页、注册。
Lease tx = factory.acquire();
encode_to(tx);                       // 编码写入仍存在
core.write(std::move(tx));           // 所有权转移，业务不得再改写
on_proven_complete: release(tx);     // READ还需remoteDone

IOBuf rx = wrap(receive_lease);
decode(rx, object);                  // string可分配/复制；IOBuf可保留backing
on_last_reference: publish_release_to_owner();
owner.collectReleased();            // 重投RX / 推进credit
```

严格模式检查注册域、独占权和生命周期；非严格模式允许外部/shared IOBuf staging。
`copiedTxBytes/copiedRxBytes=0`只约束适配器统计范围，不证明整个RPC零复制或零分配。
普通string解码物化、响应构造、编码写入和元数据成本仍存在。

当前Core以每连接txSlots配额限制Part环，适配器用总量受限的staging lease链，已消除`maxWrites × maxParts`
逐操作预留。AA每端RSS约下降256MiB，注册arena和容量保持；性能表见[63章](63-baseline-performance-and-document-map.md)。
回调可重入，归还必须在回调前完成且不能回收仍可能DMA访问的槽。
`retainedWriteBytes()`统计Core持有的槽跨度，不是payload字节，也不含尚未交给Core的factory lease。

本端SEND drain在已接受write完成后发送FIN；若先收到peer FIN，只等待已post的本地CQE，未post尾部按Cancelled结束。
WRITE/READ用STOP/QUIESCED证明peer不再访问。
异常路径失败回调后仍可能由RetirementService持有资源；provider安全退役和最后引用释放后才归还，失败则隔离。
RPC超时、回调完成、DMA安全、连接资源释放是不同事件。

## 6. 负载模型决定分母

| 参数 | 实际含义 |
|---|---|
| connections=K | 持久Rocket连接总数，静态分到client IO worker；不是每RPC建链 |
| inflight=C | 全客户端请求槽上限，按商/余数分给worker；不是每连接C，也不是C个阻塞线程 |
| client io_threads | 每worker一个EventBase和固定连接/槽；空闲槽不跨worker借用 |
| server io_threads/cpu_threads | IO owner与CPU executor配置；增CPU线程不分摊单连接CQ推进 |
| serialize_cpu/evb | 普通binary/string协议负载；cpu/evb只改变服务端执行位置 |
| echo_cpu/evb、iobuf_mode | IOBuf字段，serialize_copy或共享backing；不是免协议编码 |
| work_iterations | 人工整数计算；不包含数据库、磁盘或下游RPC |

[IDL](../../thrift/benchmark/transport_lab/TransportLab.thrift)、[client分配与发压](../../thrift/benchmark/transport_lab/client.cpp)、
[server handler](../../thrift/benchmark/transport_lab/server.cpp)。请求payload按槽复用，响应逐次构造。
连接选择round-robin不保证K4时每条连接硬性限制16个在途。

闭环完成后下一turn补发，间隙不进RTT，因此`C/QPS`不是精确平均RTT。Little定律需使用同总体平均实际在途，
不能拿最大配置C代替。开环按固定间隔`scheduled(k)=begin+floor(k*1e9/rate)`发到达，不是Poisson；
满槽记dropped_inflight，生成器未处理的到达记dropped_generator_late，并报告scheduled latency和generator lag。
测量窗完成QPS与测量窗发起后排空的请求cohort是不同样本总体，窗口边缘差异应保留。

## 7. 时延事件在哪里，哪些数字可以一起看

| 时间区间 | 解释与限制 |
|---|---|
| client issue.start→complete.end | 编码、排队/传输、服务器处理、响应解码/校验/释放；不含建链和下次补发 |
| readEnd→processBegin | server请求就绪到执行开始；CPU/EVB路径不同，不是纯内核调度等待 |
| processBegin→replyReady | 解码、handler、编码、payload准备和该墙钟区间的抢占 |
| replyReady→processEnd | 回复交接/消费；EVB通常直接处理，CPU可经reply queue |
| processEnd→writeBegin | Rocket回复准备至写入队回调 |
| writeBegin→writeSubmitted | 写入队至flush进入transport前；含当前栈、其他回调和batch等待 |
| writeSubmitted→writeEnd | transport工作、提交等待、设备/协议完成、CQ观察、按序完成和回调；不是纯DMA |
| processor pre/post read/write | 独立采样的编解码区间；不能再次叠加进上述六段 |
| EventBase busy/idle、executor wait | 独立线程/任务总体；不能把均值逐RPC相加 |

[时间记录](../../thrift/lib/cpp2/transport/core/ThriftRequest.cpp)、
[server采样](../../thrift/benchmark/transport_lab/ServerStageProfile.h)、
[stage_evidence](../../tools/fbthrift-lab/stage_evidence.py)。`writeSubmitted`当前覆盖无FD普通写批次；缺失值保持缺失。

```python
# 同一个server sample且所有端点有效、有序时：
points = [readEnd, processBegin, replyReady, processEnd,
          writeBegin, writeSubmitted, writeEnd]
segments = [b - a for a, b in zip(points, points[1:])]
assert sum(segments) == writeEnd - readEnd
# 同一有效总体的sum/count可加；各段P99不可相加。
```

client/server没有跨机同请求关联和共同时间域，不能相减得单向时延。
requestSent兼容回调/某些channel统计可能合成写完成，不能未经校验当作真实post边界。
AA没有新app六段；AB新制品的六段只解释该轮调度取舍，不回填AA RTT。

## 8. 当前瓶颈与历史定位入口

选定AA仍存在小包EVB吞吐/单位CPU差距；AB证明多owner派发影响写提交安排，但预算1导致P99恶化。
没有证据把剩余差距全部归于provider、硬件极限、futex、IRQ或网络。当前系统性结论与缺陷状态集中在
[63章](63-baseline-performance-and-document-map.md)，新专家手工观察入口为[65章](65-developer-performance-manual.md)。

| 历史证据 | 源码位置与处理 | 当前解释边界 |
|---|---|---|
| [25章旧getter热点](25-20261022-os-record-analysis.md) | Rocket背压查询改精确O(1)槽计数 | 旧self占比不是AA占比 |
| [31–34章](34-20261023-f2-performance-and-next.md) | Core scratch/游标、owner release合并、RX ready链合并 | 已ready合并不等批，不减少原协议WR数量 |
| [37–42章](42-20261026-k-results-and-baseline.md) | 非event CQ watcher限制、退役推进、共享timer与到期续跑 | timer计数不等于IRQ或全部CPU成本 |
| [50–54章](54-20261026-t-turn-budget-and-write-stages.md) | SEND gather8、spin8µs、progress turn1 | C1与C64收益不同，显式策略不提升为全局默认 |
| [59–61章](61-20261027-aa-baseline-closeout.md) | CPU/EVB分支、总Part/staging池、描述符RSS | 已测内存改善；未证明没有剩余CPU/等待瓶颈 |
| [62章](62-20261027-ab-final-baseline.md) | owner派发16→1 | 均值收益与尾部回退同时成立，候选未采用 |

本章替换旧的连续“下一轮”说明。各轮原值、当时假设、源码验证和失败仍保存在相应章节及git历史；
它们不再是本版必需执行步骤。[最终清单](baselines/fbthrift-urma-rpc-v1-final.json)保持不变。
