# U 轮：已选 turn1、新制品与旧 record 全 self 补印

输入：[2058-014](../../../../tmp_log/20261026/2058-014)，580 行；输出：[20261026-u-results.json](../../evidence/20261026-u-results.json)。
本目录只读取已保存终端及已提交源码，没有访问测试机、启动负载或回写原件。
T 的 [2020 证据](../../evidence/20261026-t-results.json)用于核对旧 record 身份和同配置跨版本趋势。

```bash
python3 -B docs/fbthrift-analysis/validation/20261026-u-results/test_analysis.py
PYTHONHASHSEED=73 python3 -B docs/fbthrift-analysis/validation/20261026-u-results/analyze.py --check
```

26 项测试覆盖执行/补印区分、身份、窗口、实际 flag、同样本阶段、采样连接偏置、self 分母、DSO 分区、
未知地址、筛选重叠和省略。依赖 Python 标准库、Git 及 T/S/R/Q 分析 helper。
采样推导读取固定提交 `271e498:thrift/benchmark/transport_lab/client.cpp`，保存内容 SHA256 和源行号，
不依赖正在改动的工作树。`manifest.json`记录所有输入、helper 和交付件 SHA256；Git blob 另列。

## 1. 新执行与旧打印必须分开

新执行 **49 对 = 31 标准功能 +4 候选字节验证 +12 control +2 app**，没有新 record。

| 终端行 | 已完成内容 |
|---|---|
| 28–122 | 旧 T 两对 record、四端的只读补印；两页 `next_offset=1/null` |
| 167–169 | 标准功能 22+7+2，全部 passed |
| 171–189 | 4 候选字节验证、12 control 执行及分析 validated |
| 190–217 | 4 条件×3 重复业务，一页完整 |
| 219–344 | 12 control 的双端 CPU，一页完整 |
| 345–346 | control `capture_status=completed/reporting_status=complete` |
| 421–438 | 2 app 的业务、同请求阶段完整 |
| 439–579 | app、threads、CPU 三节完整，无剩余游标 |

runner.log 再次打印的 12 个完成事件、24 个 endpoint 原件获取结束事件不算新增执行。
功能部分仅打印汇总与核验状态，没有逐次功能原件。四端旧 profiler 的 `lost=0`、完整 TID 库存仍有效，
本次没有重新采集或解码。没有新增 PMU、BPF、IRQ、设备容量数据。

新 server HEAD **271e498dd6e556d5900df1da9e96e2bbba7a1cf3**，clean：

```text
server SHA256 4b43e861a7a217c87772ff38cd49884da7aeccc46ad68de5b8694e2e945cf155
client SHA256 daacab186bff2a5c0101e644cbc3a58e2785d2df0802b39c11cdaea9c19bf8d2
```

control/app 两端 SHA 均稳定。client 源提交没有打印；两端 boot ID 与 T 相同不等于背景负载相同。
旧 record 仍为 **bb29b00、turn8**：run `0000-e2506c7483`/`0001-d3a235d32e`。
其参数、采集/解码状态、文件大小、self/children 表及 TID 份额与 T 证据逐项核对；不能归到新制品。

## 2. 控制对照：速度领先，CPU 差距仍显著

```cpp
method = serialize_cpu; payload_bytes = 64; work_iterations = 0;
load = closed_loop_async;
small = {inflight:1, connections:1, maxSpin:50_us};
multi = {inflight:64, connections:4, maxSpin:8_us};
client = {ioThreads:1, cpuSet:"0-3", numa:0};
server = {ioThreads:1, cpuWorkers:3, cpuSet:"48-51", numa:1};
timing = {warmup:2_s, measure:15_s, drainLimit:5_s};
URMA = {SEND, SG8, sharedTimer, idleMin:10_us, idleMax:10_us,
        adaptive, timerFallback, minSpin:8_us, pollsPerTurn:1, turnBudget:25_us,
        batchSize:16, signalEvery:16, yieldAfterRx:false, callbackBatchWrites:false};
// 每点 TCP、URMA 各3次，repeat外层交错；TCP不使用URMA策略参数。
```

参数、有效 argv、CPU/NUMA、线程及目标 feature-validation 均核对。有限输出没有展开每连接原始 turn/spin
观测，不能称已独立重读 raw summary。实际 HugeTLB 页 2MiB；small 每连接 arena2MiB/K1，multi4MiB/K4，
每端总 arena16MiB。页大小不是 arena 容量。

| 条件 | QPS 中位 [范围] | mean RTT µs | P99 桶上界 µs | max 中位 ms | client CPU/RPC µs [范围] |
|---|---:|---:|---:|---:|---:|
| small TCP | 16,505.47 [16,432.87,17,801.87] | 60.227 | 66.559 | 0.563 | 8.421024 [6.432067,8.587558] |
| small URMA turn1 | 52,360.47 [52,304.33,52,393.33] | 18.241 | 19.711 | 0.592 | 19.029121 [19.021840,19.047955] |
| multi TCP | 166,452.60 [164,448.00,166,778.67] | 352.250 | 438.271 | 2.049 | 2.067483 [2.038898,2.088695] |
| multi URMA turn1 | 181,795.47 [181,296.13,182,901.93] | 309.730 | 413.695 | 2.446 | 3.189642 [3.157291,3.195013] |

small 比 TCP：QPS +217.23%、mean −69.71%、CPU/RPC **+125.97%**；client 仍约0.996核。
multi 比 TCP：QPS **+9.218%**、mean **−12.071%**、P99 **−5.607%**，CPU/RPC **+54.277%**。
multi user/RPC2.304496/1.630286µs（+41.36%），system/RPC0.885146/0.439073µs（+101.59%）。
独立中位列不保证 user 中位+system 中位恰好等于总 CPU 中位。

三重复范围不是置信区间；max 尤其不稳定：small URMA 本轮最大1.086ms、multi TCP最大4.291ms。
不能拿某个 max 宣称极端尾部已收敛，也不能以吞吐优势关闭 CPU 问题。

与 T **相同 turn1 配置**跨版本比较：

| 条件 | QPS 变化 | mean 变化 | CPU/RPC 变化 | system/RPC 变化 |
|---|---:|---:|---:|---:|
| small TCP | +0.797% | −0.804% | −0.083% | +4.425% |
| small URMA | +0.341% | −0.306% | −0.394% | −5.470% |
| multi TCP | +1.065% | −1.964% | +1.074% | +1.851% |
| multi URMA | +1.800% | −1.565% | −0.206% | −5.166% |

跨版本控制参数/argv/绑定核一致，但制品和时段改变。multi CPU 范围仍重叠，TCP吞吐也改变；
不能将 −0.206% 单独记作共享 timer 去除保活引用的收益。上一轮 turn1 相比 turn8 的吞吐代价保留，
本轮未重测 turn8，不能称该取舍已消失。

## 3. 机制和系统观察窗

各项是连接生命周期计数的逐次比值或计数中位，包含准备/预热/排空；不除以15秒业务成功数。

| multi URMA | client | server |
|---|---:|---:|
| provider poll | 6,236,264 | 3,375,480 |
| empty poll 比例 | 91.360% | 86.100% |
| timer settime | 1,265,153 | 580,798 |
| accepted post | 326,431 | 222,128 |
| SEND WR | 463,627 | 410,086 |
| CQE | 326,431 | 222,128 |
| Part/write | 9.519 | 13.989 |
| WR/post | 1.425 | 1.851 |
| Part/gather WR | 6.778 | 7.591 |

SG 和选择性完成命中，copy、pool miss、credit stall、uncertain post、protocol/write error 全0。
registration_calls 为每端small1/multi4（连接计数相加口径），不据此推导进程实际注册区域个数。
small业务基本1Part/write；client仅1个初始化2Part gather，server无gather，不能将small收益归给SG。
本轮multi post/WR量与 T turn1不同，吞吐也不同；共享timer保活改动不等价于减少timer syscall。

| control | client 业务窗近似核数 | client/server 生命周期核数 | client/server RSS峰值中位 MiB |
|---|---:|---:|---:|
| small TCP | 0.1390 | 0.1388 / 0.3455 | 10.49 / 43.36 |
| small URMA | 0.9964 | 0.9284 / 1.3169 | 17.07 / 77.13 |
| multi TCP | 0.3435 | 0.3430 / 1.2242 | 10.48 / 108.88 |
| multi URMA | 0.5783 | 0.4656 / 1.2264 | 34.61 / 135.84 |

TCP client/server生命周期约16.15/17.08秒，multi URMA21.52/22.21秒；server均值核数相近不证明同窗每RPC成本相同。
14个client CPU记录7 bounded/7 partial_bounds，server14个全部not_computed：跨主机业务窗对齐未经验证。
server本地同请求steady-clock分段仍有效，两种时钟边界不能混为一谈。28个process记录major fault全0；
minor fault和RSS峰值含初始化，不据此推导稳态分配或泄漏。

app线程：TCP/URMA client主工作线程CPU5.09/9.20s、runqueue等待0.120/2.879ms，
server IO线程CPU11.12/14.13s、runqueue等待0.339/1.182ms。
URMA client/server IO voluntary context switches为1,129,691/524,113。
不同生命周期和业务量不能相减；voluntary switch不等于timer唤醒。
Top4线程之外TCP client/server省略3/12，URMA6/15；其库存保留。

## 4. 新 app：六段有效，client样本连接偏置须修正

app TCP/URMA QPS167,209.67/180,251.73，完整cohort mean351.452/312.917µs，CPU/RPC2.021481/3.176337µs。
比各自control中位，CPU/RPC −2.225/−0.417%；URMA app QPS −0.849%、system/RPC +9.221%，
不是严格配对的仪表开销试验。不能解释为仪表免费或产生性能收益。

client保留2509/2704条，callback/channel时戳均有序、无missing。sample RTT366.987/315.046µs，
比完整cohort +4.420/+0.680%；request_write49.733/47.091µs、response-round-trip316.309/266.997µs。
兼容requestSent和channel写完成可能由响应补调，不能把它们当作真实post或网络起点。

**源码推导：sample_every=1000与4连接round-robin有公因子。**
已测源码在issue递增sequence，再以`sequence % sample_every == 0`取样；connection为`nextConnection++ % 4`。
因此正常连续issue的保留样本连接序号为`(1000*n-1)%4==3`，不能代表四条连接。
本次终端没有逐条request_id，故这是固定源码与参数的推导，不是已独立检查原件的结果；server observer另有机制。
改为与连接数互素的间隔（例如997）可消除这一确定性重合，但仍需打印实际各连接覆盖；不能保证完全无时间相位偏置。

server同请求TCP2847/URMA3060条，基础时间点、replyReady及writeSubmitted全有效，无容量丢弃。

| server同请求区间 | TCP mean µs | URMA mean µs |
|---|---:|---:|
| readEnd→processBegin | 4.128 | 3.563 |
| processBegin→replyReady | 1.129 | 1.372 |
| replyReady→processEnd | 106.837 | 93.966 |
| processEnd→writeBegin | 0.678 | 0.701 |
| writeBegin→writeSubmitted | 40.808 | 52.202 |
| writeSubmitted→writeEnd | 4.636 | 20.072 |
| readEnd→writeEnd | 158.215 | 171.877 |

processBegin是实际CPU处理入口；replyReady之后包含回复发布/队列和IO消费，非纯OS排队。
writeSubmitted在本次Rocket batch交给AsyncTransport前，不是SDKpost。
写提交前占TCP89.798%、URMA72.228%；提交后仍含writeChain、软件队列、post、CQ消费及回调安排，不能叫DMA时间。
六段可以按同一样本相加；P99不可相加，不拿client RTT减server total算网络时间。

对T的URMA **turn8/旧制品**，本次turn1/新制品写前59.142→52.202µs、写后24.907→20.072µs，
但回复交接83.297→93.966µs；总区间173.924→171.877µs。
这不是timer单独效果，也不是“交接和发送都改善”；两轮单次app、不同人口且改了turn和制品。
TCP本轮交接106.837µs，仍比URMA更长，不能称为URMA独有瓶颈。

独立executor wait TCP/URMA1.889/1.360µs，run-wall1.952/2.240µs；processor decode0.133/0.119µs，
postRead→preWrite0.661/0.861µs、preWrite→postWrite0.089/0.076µs。
EventBase busy-wall93.877/15.665µs，idle-wall59.074/3.724µs，样本122/1016。
这些独立人口不从同请求阶段相减，不能反推某次请求等了几个loop。

## 5. 旧 record 的全 self 说明了什么

这四端仍是T的bb29/turn8，10秒、99Hz、cycles:P、DWARF8192，原样本数server1143/1389、client305/623，
总计3460。报告完整读入、lost=0、symbol_quality=not_assessed。全self汇总包含所有TID，
百分比保留原事件分母；舍入总和可能略大于100%，不重新归一。

| 旧事件self权重 | TCP server | TCP client | URMA server | URMA client |
|---|---:|---:|---:|---:|
| 总和 | 100.00% | 100.07% | 100.10% | 100.03% |
| benchmark可执行DSO | 53.87% | 47.91% | 60.82% | 43.90% |
| kernel DSO | 17.95% | 17.65% | 11.40% | 19.73% |
| libc | 14.15% | 22.41% | 13.76% | 17.80% |
| vDSO | 13.23% | 11.80% | 11.67% | 13.87% |
| SDK各liburma DSO相加 | 0 | 0 | 1.20% | 3.17% |
| 未解析地址权重 | 23.47% | 24.32% | 19.99% | 25.08% |
| 字面`urmalab::` | 0 | 0 | 6.60% | 9.76% |
| 字面`timerfd` | 0 | 0 | 0.59% | 3.60% |
| 字面`pthread_spin` | 0 | 0 | 0.12% | 1.50% |
| 字面`ThrottledLifoSem` | 9.43% | 0 | 7.64% | 0 |
| 所有筛选词去重union | 13.37% | 10.35% | 19.28% | 20.44% |

SDK DSO只有自身self，不含内联在可执行文件、caller、内核或libc中的相关成本，不能称SDK全路径仅3.17%。
unknown地址权重与DSO/筛选组不是互斥分区；不添加到总和，也不能强行将vDSO未知地址命名clock。
ThrottledLifoSem字面组还包含`addWithPriority<...,ThrottledLifoSem>`和distributed_mutex模板，非独占信号量等待。
`free`还匹配kernel `skb_attempt_defer_free`、网卡`hinic_get_sq_free_wqebbs`，不是分配器free专用组。
不同词可重复匹配；union按行去重。Samples计数与period加权的事件份额不同，不能互相替代。

新增具名线索（单个最忙TID的self，仍保留全端事件分母）：

- URMA client：acquireTx1.01%、complete0.92%、SharedPollTimer::schedule0.83%、MetadataPool::wrap0.77%、
  progressWithCompletions0.76%、ProgressBatch析构0.73%、Lease::reset0.56%、Slot::do_deallocate0.49%、ProgressBatch构造0.49%。
  另有malloc2.92%、do_timerfd_settime1.99%、pthread_spin_lock1.50%、epoll_pwait2 1.47%。
- URMA server IO：finish0.69%、complete0.33%、deliver0.31%、ProgressBatch构造0.30%、progressWithCompletions0.29%、
  Slot::do_deallocate0.28%；malloc2.07%、addWithPriority1.84%。

仅展开每端最忙1个TID的筛选Top16：URMAclient self/children仍省略18/34个匹配项，server13/39；
TCPserver children省略3，其他TCP匹配项完整。其他TID只进入self汇总，不能把未展开行当0。
Children为包含份额，不能相加、不能当调用栈；原始callchain仍未打印。
这些旧热点用于确定代码检查方向，不能乘新制品15秒业务CPU估计可回收时间。

## 6. 当前可下的判断

已完成本轮所要求的执行和有限打印，无需再跑全量矩阵补“完整性”。
仍有明确client CPU差距、公共回复交接等待、URMA提交后等待；不能以49对通过宣告性能验收。
后续先修正并验证client采样连接覆盖，再围绕已定位的定点路径安排同制品对照。
原record可按更具体符号继续只读展开；新的timer/内存/推进优化需新制品验证，不能用旧热点证明收益。
大包READ/WRITE、规模、开环容量、双端同业务窗成本仍未由这些小包闭环数据覆盖。
