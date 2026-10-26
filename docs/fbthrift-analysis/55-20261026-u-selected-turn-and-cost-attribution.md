# 55. 2058：已选轮次的实测、CPU归属与采样修正

依据[2058-014终端](../../tmp_log/20261026/2058-014)、[逐次证据](evidence/20261026-u-results.json)和
[复算表与边界](validation/20261026-u-results/README.md)。上一轮见[54章](54-20261026-t-turn-budget-and-write-stages.md)。

**64B/C64/K4的URMA吞吐比同制品TCP高9.22%，mean RTT低12.07%，但client CPU/RPC仍高54.28%。**
小并发仍以约一核维持18.24µs均值。六段观测表明提交前等待和提交后完成均存在差距；
回复交接在TCP也很长，不能一概归给URMA。首版性能验收仍未完成。
本次还发现client固定间隔采样与4连接轮转重合，已在新源码改为确定性hash取样；旧app不能代表所有连接。

## 55.1 执行完成度与制品

新执行49对：31标准功能、4候选字节验证、12次control、2次app，全部执行和打印完成。
control四条件各三次交错，业务和双端CPU均完整；app的同请求阶段、CPU与线程节无剩余游标。
没有新增record。终端开头是旧T的两对record四端的只读补印，两页已结束，不需要重复采集或补同样的页。

新server HEAD为`271e498dd6e556d5900df1da9e96e2bbba7a1cf3`且clean；client源码提交没有打印。
control/app实际二进制SHA保持一致：

```text
server 4b43e861a7a217c87772ff38cd49884da7aeccc46ad68de5b8694e2e945cf155
client daacab186bff2a5c0101e644cbc3a58e2785d2df0802b39c11cdaea9c19bf8d2
```

这次已包含共享timer常态保活引用消减。下文新的RX状态内存序、首次dispatch读钟复用与hash采样不在该制品中，
本地测试通过不等于目标性能收益。旧record仍是`bb29b00`、turn8，不能移作271e/turn1的CPU份额。

## 55.2 负载和性能

```cpp
method = serialize_cpu; request_bytes = response_bytes = 64;
work_iterations = 0; mode = closed_loop_async;
small = {inflight:1, connections:1, activeSpinNs:50000};
multi = {inflight:64, connections:4, activeSpinNs:8000};
client = {ioThreads:1, cpuSet:"0-3", numa:0};
server = {ioThreads:1, cpuWorkers:3, cpuSet:"48-51", numa:1};
timing = {warmup:2_s, measure:15_s, drainLimit:5_s, repeats:3};
urma = {SEND, gatherParts:8, adaptive, sharedTimer, idleMin:10_us,
        idleMax:10_us, minSpin:8_us, pollsPerTurn:1, turnBudget:25_us,
        batchSize:16, signalEvery:16, yieldAfterRx:false, callbackBatchWrites:false};
// TCP沿用相同业务、线程、绑定核；不执行URMA策略。
```

这是固定槽数的闭环负载，连接轮转，完成后下一EventBase轮补发；不是固定到达率或开环容量试验。
64B是业务payload而非wire包长；序列化、帧头和批量聚集仍存在。下表各列独立取三次中位，范围不是置信区间。

| 条件 | QPS [范围] | mean RTT µs | P99桶上界 µs | client CPU/RPC µs |
|---|---:|---:|---:|---:|
| small TCP | 16,505 [16,433–17,802] | 60.227 | 66.559 | 8.421024 |
| small URMA turn1 | 52,360 [52,304–52,393] | 18.241 | 19.711 | 19.029121 |
| multi TCP | 166,453 [164,448–166,779] | 352.250 | 438.271 | 2.067483 |
| multi URMA turn1 | 181,795 [181,296–182,902] | 309.730 | 413.695 | 3.189642 |

small相对TCP QPS+217.23%、mean−69.71%，CPU/RPC却+125.97%。multi相对TCP QPS+9.22%、mean−12.07%、
P99−5.61%，CPU/RPC+54.28%。multi user/RPC为TCP1.630286、URMA2.304496µs，system/RPC为0.439073、0.885146µs。
两部分都存在差距，不能只归因用户态poll。max波动较大：本轮small URMA最大1.086ms、multi TCP最大4.291ms；
三次短运行不证明极端尾部已收敛。

与T的**相同turn1配置**跨版本比较，small URMA QPS+0.341%、CPU/RPC−0.394%；multi QPS+1.800%、CPU/RPC−0.206%。
TCP也有变化、CPU范围重叠，且制品和时段一起改变，不能称共享timer补丁已带来确定的0.206%收益。
本轮没有重跑turn8，不撤销T轮观察到的吞吐与CPU取舍。

## 55.3 同请求六段与各自总体

app为multi、turn1各一次；TCP/URMA完整业务mean351.452/312.917µs，QPS167,210/180,252，
CPU/RPC2.021481/3.176337µs。与各自control中位的差不是严格配对的仪表成本试验。

server分别保留2847/3060条，同请求基础时间点、replyReady、writeSubmitted全部有效，没有容量丢弃。

| server同请求区间 | TCP mean µs | URMA mean µs | 包含内容 |
|---|---:|---:|---|
| readEnd→processBegin | 4.128 | 3.563 | CPU处理开始前的调度 |
| processBegin→replyReady | 1.129 | 1.372 | 解码、业务、编码、payload准备 |
| replyReady→processEnd | 106.837 | 93.966 | 回复发布/排队和所属IO消费 |
| processEnd→writeBegin | 0.678 | 0.701 | 回复元数据、帧构造到入写批 |
| writeBegin→writeSubmitted | 40.808 | 52.202 | WriteBatcher等待、IO安排到本批交给传输 |
| writeSubmitted→writeEnd | 4.636 | 20.072 | writeChain、软件队列、提交、完成与回调 |
| readEnd→writeEnd | 158.215 | 171.877 | 上面六个相邻区间之和 |

```mermaid
sequenceDiagram
    participant CPU as CPU worker
    participant Q as IO回复队列
    participant IO as 所属EventBase
    participant B as Rocket WriteBatcher
    participant T as AsyncTransport / Core
    CPU->>CPU: processBegin → 解码/业务/编码
    CPU->>Q: replyReady → 发布已准备payload
    Q->>IO: 消费回复；processEnd
    IO->>B: 构帧；writeBegin
    B->>T: 本批flush；writeSubmitted
    T-->>IO: 满足原寿命合同；writeEnd
```

来源：[HandlerCallbackBase](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp)、
[IOWorkerContext](../../thrift/lib/cpp2/server/IOWorkerContext.h)、
[RocketServerConnection](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp)、
[ThriftRequest](../../thrift/lib/cpp2/transport/core/ThriftRequest.cpp)。
writeSubmitted遍历实际本批context，不使用旧inflight队头；FD拆分和未覆盖路径继续missing。

URMA写段72.275µs中52.202µs在提交前、20.072µs在提交后；两段都高于TCP，后段不是纯设备或网络时间。
回复交接TCP更长，不能称URMA独有瓶颈。与T旧制品turn8相比，URMA写段84.050→72.275µs，
交接却83.297→93.966µs；改变了turn、制品、时段和样本总体，不能隔离补丁或轮次因果。
六段均值可以相加，P99不可相加；不能用client RTT减server合计推算网络。

独立executor wait TCP/URMA1.889/1.360µs、run-wall1.952/2.240µs；processor decode0.133/0.119µs、
业务/准备区间0.661/0.861µs、编码0.089/0.076µs。EventBase busy-wall93.877/15.665µs，样本122/1016。
这些不是上述同请求总体，不相减、不估算某请求等了几轮loop。短业务不是当前几十微秒写等待的证据来源。

## 55.4 client取样与连接轮转的确定性重合

已测源码的次序是：

```cpp
requestId = (workerId << 48) | ++sequence;
sampled = sample_every && sequence % sample_every == 0;
client = clients[nextConnection++ % clients.size()];
// N=1000、K=4、连续issue：被采连接=(1000*n-1)%4==3。
```

这是固定提交与实际参数的源码推导；终端未打印原始request_id，不能声称已独立检查目标的每条样本。
TCP/URMA client保留2509/2704条，sample RTT366.987/315.046µs，比完整cohort均值高4.420%/0.680%。
因此这些channel/callback样本不能代表四条连接；内部同样本计数、时戳及求和仍有效。
server observer另有采样机制，不能从client推导它也只覆盖某条连接。

新[RequestSampling](../../thrift/benchmark/transport_lab/RequestSampling.h)在issue、尚未知完成结果时选择：

```cpp
seed = splitmix64(fixedBase ^ workerId ^ (uint64_t(round) << 32));
sampled = N == 0 ? false : N == 1 ? true
    : splitmix64(sequence ^ seed) <= UINT64_MAX / N;
// N>1预计约1/N；固定输入可复现，不保证每N条恰好一条或各连接严格均匀。
// 完成后仍按业务cohort和原每worker cap保留，超限只增加samples_dropped。
```

control的`sample_every=0`先短路，无逐请求hash、读钟或外部随机调用；N=1仍全采。
`sample_policy`输出版本名、预计比例、seed范围、selected_in_cohort、retained、cap与drop；
旧文件无此对象时打印not_available，不能按相同N补造新算法。
cap仍按完成顺序保留前若干条，短窗口和截断都可能产生偏置；消除固定连接重合不等于证明统计代表性。
后续仍需比较sample RTT与完整cohort，并检查连接/批次覆盖。
百万序列回归验证N1000/K4各连接278/247/267/223条，旧算法为0/0/0/1000；这仅是固定输入回归，非均匀性保证。
实际TCP回归另验证hash覆盖、N1/cap7丢弃计数和N0禁用，见[采样验证](validation/20261026-u-sampling.json)。

## 55.5 系统和实际传输机制

| control三次中位 | client业务窗近似核数 | client/server生命周期核数 | client/server RSS峰值 MiB |
|---|---:|---:|---:|
| small TCP | 0.1390 | 0.1388 / 0.3455 | 10.49 / 43.36 |
| small URMA | 0.9964 | 0.9284 / 1.3169 | 17.07 / 77.13 |
| multi TCP | 0.3435 | 0.3430 / 1.2242 | 10.48 / 108.88 |
| multi URMA | 0.5783 | 0.4656 / 1.2264 | 34.61 / 135.84 |

TCP生命周期约client16.15/server17.08秒，multi URMA约21.52/22.21秒；server核数接近不能证明同业务窗每RPC成本接近。
server跨机业务窗对齐均not_computed，但server同请求steady-clock区间仍有效。28个进程记录major fault全0；
minor fault/RSS含初始化，不能认定稳态泄漏或推算完整HugeTLB预算。multi每端arena映射16MiB应单独计量。

app中TCP/URMA client主线程CPU5.09/9.20s、runqueue等待0.120/2.879ms；server IO线程CPU11.12/14.13s、
runqueue等待0.339/1.182ms。当前证据不支持把百微秒交接主要归于OS抢占。
URMA client/server IO voluntary switch分别1,129,691/524,113；它们不等于timer唤醒次数，观察窗也不同。
没有新的PMU、BPF、IRQ、网卡容量数据，不能排除cache或硬件瓶颈，更不能凭空给出占比。

multi URMA client/server provider poll中位6.236M/3.375M，空poll91.36%/86.10%，timer settime1.265M/0.581M。
Part/write9.519/13.989，WR/post1.425/1.851，Part/gather WR6.778/7.591；SG和选择性完成实际命中。
copy、pool miss、credit stall、不确定提交和协议/write error均0；这不代表框架malloc或原子成本为0。
small基本1Part/write，不能将其优势归给SG。全部是连接生命周期计数，不除以15秒业务成功数。

## 55.6 旧record归属与剩余优化

旧T record为10秒99Hz cycles:P/DWARF8192，四端3460个样本，lost=0，全self读入完整。
以下保留原事件分母，不能乘新制品的业务CPU求绝对成本：

| 全self权重 | TCP server | TCP client | URMA server | URMA client |
|---|---:|---:|---:|---:|
| kernel DSO | 17.95% | 17.65% | 11.40% | 19.73% |
| libc | 14.15% | 22.41% | 13.76% | 17.80% |
| vDSO | 13.23% | 11.80% | 11.67% | 13.87% |
| SDK liburma各DSO | 0 | 0 | 1.20% | 3.17% |
| 未解析地址 | 23.47% | 24.32% | 19.99% | 25.08% |
| 字面urmalab:: | 0 | 0 | 6.60% | 9.76% |
| 字面timerfd | 0 | 0 | 0.59% | 3.60% |
| 字面pthread_spin | 0 | 0 | 0.12% | 1.50% |

unknown与DSO/符号组重叠，不是可相加的新分区；vDSO匿名地址不能命名为clock。
SDK DSO不含内联、caller、libc或内核成本；3.17%不是SDK全路径成本。
ThrottledLifoSem字面组还含模板队列/分布式锁，free字面组还含内核和网卡函数，不能等同专属等待/分配器成本。
Children包含祖先与回调，不能相加；Core::deliver inclusive还含合法RPC解析和应用回调，不是Core自身耗时。

具名client self包括acquireTx1.01%、complete0.92%、SharedPollTimer::schedule0.83%、MetadataPool::wrap0.77%、
progressWithCompletions0.76%、ProgressBatch析构0.73%、Lease::reset0.56%；server IO有finish0.69%、complete0.33%。
这些可指导检查所有权与重复工作，但不是新制品收益证据。filter Top16仍省略client self18/server self13项，
全self汇总已覆盖其权重；本轮不继续反复打印旧record。

本轮新源码只改变可证明冗余的操作，传输协议、批量、完成和内存寿命保持：

| 变更 | 所有权/时序依据 | 需验证的边界 |
|---|---|---|
| Core RX状态原子改relaxed | RX状态只有Core owner读写；异线程Lease归还通过releaseHead的release/acquire交接，原同步保留 | SEND/WRITE_IMM/READ、跨线程归还、代际、关闭和uncertain安全 |
| shared timer首次dispatch复用cutoff读钟 | 第一个owner之前无其它owner回调；复用更早的批次cutoff开始预算，后续owner重新读钟 | 到期公平、重入/关闭；计数poll_timer_dispatch_clock_reuses证明命中，不推算CPU收益 |
| client hash采样 | 避免已确认的sequence与连接轮转公因子 | N0/N1、复现、cap/失败cohort；只修测量，不记作control性能优化 |

来源：[Core](../../thrift/transport/urmalab/Core.cpp)、[SharedPollTimer](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)、
[client](../../thrift/benchmark/transport_lab/client.cpp)。本地验证与目标结论分开，见
[本轮整合验证](validation/20261026-u-integration.json)。
新增adapter计数改变C++对象布局，须一并重编框架、adapter、benchmark及相关消费者；
独立Core SDK仍为0.2.0/ABI2，不由这个内部counter推造新的wire协议或SDK ABI。

| 没有直接实施的改法 | 明确原因 |
|---|---|
| 每RPC立即flush/拆掉WriteBatcher | server约14Part/write的聚集真实有效，拆批会增加WR/post/CQE；不能只优化等待均值而丢掉合批收益 |
| 将poll直接搬到runAfterLoop | after-loop回调本身不保证backend保持非阻塞，且RX触发的新写可能跨轮；不是安全单行替换 |
| 改reply queue每轮上限 | 当前0消费进入drive时的快照，非无限吸收；TCP交接更慢，缺少队列独占loop证据 |
| 删除批尾CQE/提前归还 | 破坏低并发末批完成证明和DMA源内存寿命，20µs区间不足以取消正确性边界 |
| 移除SDK锁或改CPU池 | pthread_spin、ThrottledLifoSem字面份额没有独占调用链所有权，且仍是旧turn8；不能据此取消同步 |
| 将整段write时间归设备后继续加宽窗口 | 提交前占URMA写段72.23%，提交后也含软件；扩大忙轮询可能进一步增加已高54.28%的CPU/RPC |

## 55.7 下一步只测新制品和当前两点

执行[19.U定点指南](19-performance-diagnostics-workflow.md#u-owner-cost)：同一新制品31标准功能、4字节验证、
12次交错control、multi TCP/URMA各1次app、各1次record，共51对。small保留50µs、multi8µs，均turn1；
不重跑turn8、SG宽度或RX-yield矩阵，不再打印旧record页。

control继续同时评价每次吞吐/尾/业务CPU及批量、空poll、timer实际计数；app核验新sample_policy及六段覆盖。
新record请求499Hz、运行10秒，实际event以输出perf表为准。提高频率增加仪表干扰，不能与control混为同一次性能。
当前turn1制品的有限输出保留双端TID/全self、所选函数和unknown分母；
只有当前CPU份额与明确源码所有权相符，才推进下一项锁、分配或队列改动。
若CPU/RPC仍显著高于TCP，功能通过和吞吐领先均不能关闭问题。大包READ/WRITE、规模、开环、双端同业务窗成本
仍不在这两个64B闭环点的验收范围内。
