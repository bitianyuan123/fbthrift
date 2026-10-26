# T 轮：每轮推进预算、写入边界和当前制品 record

输入：[2020-013](../../../../tmp_log/20261026/2020-013)，750 行。输出：[20261026-t-results.json](../../evidence/20261026-t-results.json)。
只解析用户保存的终端，没有访问测试机或启动负载。结果保存逐次值、源行号、合同、身份、窗口、机制分布和 profiler 省略量。
S1915 仅通过[既有证据](../../evidence/20261026-s-results.json)进行标明跨版本的比较，不将旧结果混入新重复。

```bash
python3 -B docs/fbthrift-analysis/validation/20261026-t-results/test_analysis.py
PYTHONHASHSEED=73 python3 -B docs/fbthrift-analysis/validation/20261026-t-results/analyze.py --check
```

依赖 Python 标准库及 S/R/Q 分析脚本的公共解码、算术和采样检查函数。22 项测试覆盖精确复算、执行数、分页、
制品、QPS/CPU 分母、实际 flag、单变量、同样本 write 分割、missing、跨机归一、profile 丢样/TID/符号省略及 self/children 列。
`manifest.json`记录日志、先前证据、3 个 helper、本文、脚本、测试和输出的 SHA256。

## 完成度、身份和负载合同

新执行 **59 对 = 31 标准功能 +6 候选字节验证 +18 control +2 app +2 record**。

- 标准 22+7+2 功能在第 45–47 行通过，6 候选在第 51 行 validated；这里只打印汇总，没有逐次功能原件。
- 18 control 第 77 行执行完成，业务第 78–121 行分 15+3 次续完，双端 CPU 第 123–312 行分 5+1 条件续完。
  第一页 `stdout_budget_exhausted` 是打印边界，不是业务失败。
- app 第 425–439 行完成两对业务、同请求阶段；第 440–580 行 app、threads、CPU 三节完整。
- record 第 596–749 行完成两对、四端采集/解码；两页各一对，无未完成游标。
- 三个 workflow 均 `capture_status=completed/reporting_status=complete`。runner.log 又打印的 18 个 control 完成事件、
  36 个 endpoint 原件获取结束事件不计入新执行数。没有新 PMU、BPF 或设备容量采集。

目标 server HEAD **bb29b00d4d4012701a2ebb61d14460d2338a9964**，clean；不是分析时工作区的 d87458d439。
server SHA `7b990e0e74493f36760c7ee8b4325ad352c3e67fe122b6d765eaf6920e87175f`；
client SHA `83a41594e7481f7f637da0096752211f30a18c150569fa0988f0553a9ee8a937`。
本轮 control/app/record 双端 SHA 相同，client 源仓库身份仍未打印。两主机 boot ID 与 S 相同，不能据此证明背景负载相同。
执行命令将构建 jobs 从指南的 8 改为 128；没有展开构建日志，不能据它推断运行期 CPU 配额变化。

```cpp
method = serialize_cpu; payload = 64_B; load = closed_loop_async;
small = {inflight:1, connections:1}; multi = {inflight:64, connections:4};
client = {ioThreads:1, cpuSet:"0-3", numa:0};
server = {ioThreads:1, cpuWorkers:3, cpuSet:"48-51", numa:1};
timing = {warmup:2_s, measure:15_s, drainLimit:5_s};
urma = {SEND, SG8, adaptive, timer, sharedTimer:true, idleMin:10_us, idleMax:10_us,
        minSpin:8_us, turnTimeBudget:25_us, yieldAfterRx:false, callbackBatchWrites:false};
small.maxSpin = 50_us; multi.maxSpin = 8_us;
// 每点 TCP、URMA turn8、URMA turn1，各3次，按repeat交错。
// 仅改变 --urma_polls_per_turn=8→1；单次 Core::progress(64) 的完成数上限不变。
```

参数和有效 argv 均核对 `urma_spin_ns/min_spin_ns/polls_per_turn/poll_turn_ns`；目标 feature-validation 为 valid。
有限打印没有再次展开每连接 raw summary 中的实际 turn/spin 字段和 turn-yield 计数，故不能声称对原件又做了独立读取。
实际 hugetlb 页 2MiB，small arena 每连接 2MiB/K1；multi 每连接 4MiB/K4，每端 16MiB，页大小不等于 arena 容量。

## control 业务：三次中位与范围

| 负载/臂 | QPS 中位 [最小, 最大] | mean RTT µs | P99 桶上界 µs | max 中位 ms | client CPU/RPC µs |
|---|---:|---:|---:|---:|---:|
| small TCP | 16,374.93 [16,284.87, 17,721.20] | 60.715 | 67.583 | 0.572 | 8.427987 |
| small turn8 | 48,824.00 [48,763.47, 48,910.33] | 19.303 | 21.247 | 0.660 | 20.425528 |
| small turn1 | 52,182.73 [52,086.80, 52,311.27] | 18.297 | 19.711 | 0.436 | 19.104464 |
| multi TCP | 164,698.20 [164,352.87, 164,720.67] | 359.307 | 442.367 | 2.100 | 2.045511 |
| multi turn8 | 181,585.13 [179,622.07, 182,926.67] | 311.856 | 434.175 | 3.199 | 3.318758 |
| multi turn1 | 178,580.40 [178,476.80, 179,819.67] | 314.653 | 409.599 | 2.432 | 3.196214 |

small turn8→1：QPS **+6.879%**、mean **−5.214%**、P99 **−7.229%**、CPU/RPC **−6.468%**，三次方向一致。
按相同 repeat，QPS +6.691/+6.683/+7.276%，CPU/RPC −6.269/−6.322/−6.853%，mean −5.067/−5.037/−5.588%。
但 client 近似业务窗核数仍 0.99723→0.99664，基本占满一个核；CPU/RPC 降低伴随同核完成更多 RPC，不等于闲置 CPU 减半。
user/RPC −22.650%、system/RPC **+87.853%**，减少连续 poll 并不意味着所有成本都下降。

multi turn8→1：QPS **−1.655%**、mean **+0.897%**、CPU/RPC **−3.692%**、P99 **−5.660%**、max 中位 **−23.957%**。
逐 repeat QPS −1.655/−0.638/−1.698%，CPU/RPC −3.692/−4.259/−3.487%，P99 都下降；mean 第二次略降，另外两次上升。
CPU/P99 范围分离，QPS/mean 范围仍有交叠；三次不能保证长期极端尾部。
user/RPC −7.694%、system/RPC +8.111%。这是 CPU/尾部和吞吐之间的取舍，不能将 turn1 宣称全面胜出。

multi turn8 比 TCP CPU/RPC **+62.246%**，turn1 仍 **+56.255%**；turn1 QPS 高 TCP 8.429%、mean 低 12.428%。
small turn1 CPU/RPC 也高 TCP 126.679%。本轮有可重复改进，仍不满足“相对 TCP 无显著 URMA 额外瓶颈”的首版目标。

S→T 同配置 turn8：small SG8 QPS −0.261%、CPU/RPC +0.279%；multi spin8us QPS +0.990%、CPU/RPC +0.307%。
TCP multi QPS −1.100%、CPU/RPC −1.414%。这些跨制品、跨时段数字不能证明 Native SGE/txSafe 某个补丁的单独效果。

## 机制：短 turn 也改变 write 聚集

以下为各连接生命周期计数的三次中位，含预热、排空和连接控制活动，不除以 15 秒业务窗成功数。

| 负载/端 | turn8 poll→turn1 | turn8 post→turn1 | turn8 SEND WR→turn1 | turn8 timer_settime→turn1 |
|---|---:|---:|---:|---:|
| small client | 125,613,080→32,029,261 | 829,638→886,691 | 829,638→886,691 | 5,307→6,368 |
| small server | 86,066,301→19,966,439 | 829,639→886,692 | 829,639→886,692 | 575→418 |
| multi client | 13,280,182→6,148,338 | 349,634→305,593 | 505,240→455,894 | 1,295,001→1,291,856 |
| multi server | 7,375,312→3,414,658 | 230,892→204,980 | 416,827→391,617 | 569,076→561,105 |

small CPU 近似一核不变，provider poll 大幅减少而 system/RPC 增加，timer settime 没有成倍增加；
应继续查事件循环回合、backend syscall 和框架安排，不能将系统态变化全归给 timer。
small 业务 write 仍主要为一个 Part，client 只有初始化的 1 个 2-Part gather，server 没有 gather。

multi 每次 write 的平均 Part 从 client **8.835→9.925**、server **13.379→14.796**；
每个 gather WR 的 Part 从 client 6.245→6.758、server 7.468→7.763。
因此 turn1 不仅减少 poll，还改变在上层已经就绪的一次 write 的聚集，post/WR 也减少。
这些计数不能定位聚集在具体哪个回调发生；不能声称 transport 跨 write 等待凑批。
SEND WR/CQE 比、accepted-post 和两种分桶均保存在 JSON；selective completion 和 SG 可查，未发生复制、pool miss、
credit stall、uncertain/protocol/write error，RX-yield 关闭且计数 0。

## CPU、内存和线程观察窗

| control | client 近似业务窗核数 | client / server 生命周期核数 | client / server RSS 峰值中位 MiB |
|---|---:|---:|---:|
| small TCP | 0.1380 | 0.1383 / 0.3468 | 10.49 / 44.16 |
| small turn8 | 0.9972 | 0.9287 / 1.2793 | 16.11 / 75.04 |
| small turn1 | 0.9966 | 0.9279 / 1.3151 | 16.96 / 78.55 |
| multi TCP | 0.3362 | 0.3351 / 1.2105 | 10.49 / 108.92 |
| multi turn8 | 0.6026 | 0.4859 / 1.2436 | 34.71 / 133.77 |
| multi turn1 | 0.5708 | 0.4606 / 1.1895 | 36.12 / 133.58 |

client 业务 CPU 来自 getrusage，仍保留读数边界偏移。TCP 生命周期约 16.1/17.1 秒、small URMA18.3/18.5 秒、
multi URMA21.5/22.2 秒，不能把这些过程核数当同窗 RPC 代价。
20 组 client CPU 边界 13 bounded/7 partial_bounds；20 组 server 都 `not_computed`，跨机单调时钟未验证。
JSON 的 `cross_host_business_window_alignment_verified=false` 仅指 server proc 与 client 业务窗的跨主机对齐。
server 同请求各阶段使用本机 steady-clock，`server_local_same_request_partition=validated`；不能将前者误解为本机阶段不同钟。
40 个 process 记录 major fault 全 0；minor fault 含准备阶段，不是稳态每请求分配量。

app top4 线程中 TCP server `ThriftIO0` 10.87s，URMA14.50s；runqueue wait 0.184/0.762ms。
client 主工作线程 5.23/9.78s，runqueue wait 0.076/3.644ms；URMA client voluntary context-switch 1,152,216。
各线程首末采样窗和完成业务不同，不能将 CPU 秒直接相减为同窗额外成本，也不能把 voluntary switch 逐个当作 timer 唤醒。
TCP client/server 分别省略 3/12 个线程生命周期，URMA 6/15，均有库存说明。

## 新 app：turn8，不能代表 turn1

TCP/URMA app QPS 166,127.73/182,136.27；完整业务均值 352.297/311.493µs，CPU/RPC 2.089170/3.337629µs。
比各自 control 中位，CPU/RPC +2.134/+0.569%；TCP app CPU 高于本轮 control 范围。
这是一对后来 app 对三次 control，不是配对仪表开销测量。

client 保留 TCP2,492/URMA2,732 个有效样本，channel missing/invalid 均 0。
sampled RTT 336.058/316.705µs，相对完整 cohort **−4.610/+1.673%**；不能换用样本人口。
Rocket request_write 为 46.162/50.534µs，response-round-trip 288.913/265.217µs；
first-frame 288.832/265.138µs 属于 response interval 内部，不能再次相加。
legacy requestSent 仍可由响应补调；channel 写完成也可能合成，均不能当网络或设备时延。

server 同请求 TCP2,826/URMA3,097 个样本，replyReady/writeSubmitted 全部有效覆盖，无丢弃。

| 同请求 server 区间 | TCP mean µs | URMA mean µs |
|---|---:|---:|
| readEnd→processBegin | 3.728 | 3.760 |
| processBegin→replyReady | 1.094 | 1.405 |
| replyReady→processEnd | 105.844 | 83.297 |
| processEnd→writeBegin | 1.375 | 1.412 |
| writeBegin→writeSubmitted | 40.315 | 59.142 |
| writeSubmitted→writeEnd | 4.706 | 24.907 |
| readEnd→writeEnd | 157.062 | 173.924 |

processBegin 在实际 CPU executeRequest 入口重置，incoming CPU 排队在第一段。
replyReady→processEnd 含回复发布/排队及 IO 消费，分别占 process 总和 98.977/98.341%，TCP 仍更长。
writeSubmitted 是 exact Rocket batch 交给 AsyncTransport 前的本机时刻。
写段提交前占 TCP **89.546%**、URMA **70.366%**；URMA 提交后仍有 24.907µs，不能只盯框架排队。
后段含 writeChain 软件处理、队列、post、设备进展、CQ 消费和回调安排，不是纯 DMA/网络时间。
各本地分段在同一样本上精确相加；P99 不相加，不从 client RTT 减 server total。

S 的 app 是 50µs/旧制品，本次为 8µs/新制品，不能将 process 段变短或 write 段变长孤立归给一个参数。
turn1 没有本轮 app，不能拿上表证明 turn1 减少了哪个阶段。

独立 executor wait TCP/URMA1.434/1.337µs，run-wall1.886/2.302µs；processor decode 0.120/0.121µs，
postRead→preWrite 0.638/0.895µs，preWrite→postWrite0.091/0.076µs。
EventBase busy-wall76.197/15.188µs、idle-wall43.639/3.903µs，样本122/853。
这些是独立人口，不能从同请求 process 阶段相减或用循环均值反推每次请求等待。

## 新 record：已完成，有效性与解释范围分别保留

两对都是 multi turn8，使用本轮同一制品；99Hz、10s、DWARF8192、summary/no-inline，解码预算60s/端。
四端解码实际0.949–1.108s，无失败步骤、inventory complete；self/children 表完整读入，未被文件读取上限截断，
报告均打印 lost samples=0。`symbol_quality=not_assessed`；零报告丢样不证明所有硬件事件完整。

| 端点 | 样本数 | sampled/reported TID | 展开 TID | self/children 原始符号行 | 未解析地址行 self/children |
|---|---:|---:|---:|---:|---:|
| TCP server | 1,143 | 13/13 | 4 | 399/1,049 | 63/210 |
| TCP client | 305 | 6/6 | 4 | 151/437 | 24/76 |
| URMA server | 1,389 | 16/16 | 4 | 476/1,243 | 74/277 |
| URMA client | 623 | 10/10 | 4 | 253/670 | 58/209 |

总计3,460样本。各展开 TID 只保留 Top8，长符号截断标志保留；原件存在不等于终端已包含全部调用链。
原始调用链仍是 `raw_only`，flat children 表不能证明某把锁的实际调用祖先。
打印 self 份额仅 TCP server38.56%、client32.19%、URMA server33.40%、client20.42%，不能用这些部分解释全部 CPU 差距。

可核对的线索：

- server IO TID 的全 self 表份额 TCP53.14%、URMA54.05%，其余主要分散在三个 CPU worker；这是本端 cycles 事件份额，不是利用率。
- TCP server IO 的队列 `addWithPriority` self2.20%、malloc1.90%、keepAliveAcquire1.49%；
  URMA 对应1.84%、2.07%、1.48%。worker 可见 ThrottledLifoSem/RequestContext/调度；URMA 还出现 acquireTx0.84%、MetadataPool::wrap0.60%的单个 worker 行。
  这些分散份额不能跨线程或跨端直接归一为每 RPC 时间。
- URMA client self Top8 有 malloc2.92%、do_timerfd_settime1.99%、el0_svc1.96%、pthread_spin_lock1.50%；
  vDSO 地址0x49c/0x4bc/0x4cc/0x490分别4.83/3.19/2.31/1.72%。这些未知地址先保留，不能未经符号映射直接命名clock函数。
- URMA client children 的 EventBase::loopBody/loopForever各88.42%，event_base_loop51.20%；是包含份额并相互重叠，不能相加。
- TCP client malloc self7.42%；RequestCallback::onResponse self5.25%但 Samples列仅1。
  这说明 Samples 计数与按采样 period 加权的事件份额不等价，不能按1/305重算成0.33%。

record TCP/URMA QPS167,464.13/177,422.13，CPU/RPC2.062970/3.422576µs。
URMA 比 control 中位 QPS−2.293%、CPU/RPC+3.128%、system/RPC+38.001%；不可把 record 业务成绩替代无采样 control。
CPU份额也不能乘另一个15秒业务窗CPU，得出绝对函数耗时。

## 后续证据应聚焦什么

不需要重采全矩阵证明本次打印完整。现有 record 原件可先按 Core/NativeProvider、poll/timer、clock、malloc/free、
RequestContext/队列和 WriteBatcher 等符号筛选打印，同时保留端点、TID、self/children 和原始分母；未知 vDSO/DSO 地址需匹配原件符号。
决定采用 turn1 前，针对所选负载增加 turn1 的同请求 app 与必要定点 record，才能解释机制和 CPU/吞吐取舍。
当前仍有显著 CPU 差距、写提交后等待及共同回复交接成本；大包READ/WRITE、连接规模、开环负载、容量和双端同窗成本尚未闭环。
