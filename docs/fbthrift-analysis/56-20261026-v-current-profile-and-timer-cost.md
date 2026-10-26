# 56. V轮：当前制品的CPU成本、写路径和timer证据

输入：[2230-015](../../tmp_log/20261026/2230-015)，633行、284121字节。
[逐次证据](evidence/20261026-v-results.json)、[复算与检查](validation/20261026-v-results/README.md)
保留源行号、参数、身份、统计人口、完整self分组及省略数量；上一轮为[U55](55-20261026-u-selected-turn-and-cost-attribution.md)。

**51对执行和要求的打印均已完成；首版性能基线仍未验收。** multi的URMA吞吐比TCP高6.63%、
平均RTT低10.41%，但client CPU/RPC高54.35%。相对U，URMA CPU/RPC仅−0.0845%、范围重叠，
吞吐下降2.28%；不能把RX relaxed和首个timer调度复用时间戳记为已实现整体收益。
本轮record已是当前制品、当前turn1，不再需要用旧turn8热点代替当前成本。

## 56.1 完成度和制品

| 内容 | 数量与状态 | 终端行 |
|---|---|---|
| 标准功能 | 22+7+2=31对，passed | 45–47 |
| 候选字节验证 | 4对，validated | 50 |
| control | small/multi × TCP/URMA × 3次，12对 | 67–225 |
| app及threads/CPU补印 | multi TCP/URMA各1对，完整 | 304–458 |
| record | multi TCP/URMA各1对，双端，完整 | 475–632 |

control/app/record共用server源码`fa3152d8088c3debef20407d54a37ff15da01266`，clean；
三阶段的两个可执行文件SHA一致：

```text
server acc34d4b5880f0645cb8fcbce506dc13d7d75cbb69c4dd1071f5a63d707acc5c
client 431527ae0841623f66d36ca7ad18db05440b295c94ed663c53417d57e48312f6
root   /home/bty/fbthrift_diag/urma-u-owner-060u568q
```

client checkout未打印；这不妨碍核对实测可执行文件一致，但不能另行宣称已检查client源码仓库。
runner再次打印的12条完成和24条原件获取完成事件不是新增测试。没有新PMU/BPF/IRQ和设备容量采集。

## 56.2 负载、性能与版本变化

```cpp
// 实测参数；所有URMA策略都是显式候选配置，不是新的全局默认值。
method = serialize_cpu;
payload_bytes = 64; work_iterations = 0;
load = closed_loop_async;
small = {inflight:1, connections:1, active_spin_ns:50000};
multi = {inflight:64, connections:4, active_spin_ns:8000};
client = {io_threads:1, cpus:"0-3", numa:0};
server = {io_threads:1, cpu_workers:3, cpus:"48-51", numa:1};
time = {warmup:2s, measure:15s, drain_limit:5s};
urma = {SEND, gather:8, shared_timer:true, idle_interval:10us,
        adaptive, timer_fallback, min_spin:8us, polls_per_turn:1,
        turn_budget:25us, post_batch:16, signal_every:16,
        yield_after_rx:false, callback_batch_writes:false};
```

三次control按repeat交错执行。CPU/RPC是client业务窗getrusage差值除以业务窗成功数；
各指标分别取中位，user/system中位不保证相加等于total中位。P99是直方图桶上界。

| 点/传输 | QPS中位［范围］ | mean RTT µs | P99 µs | client CPU/RPC µs［范围］ |
|---|---:|---:|---:|---:|
| small TCP | 17462.60［16724.27,17796.47］ | 56.915 | 62.975 | 7.129435［6.779241,8.776269］ |
| small URMA | 52456.33［52455.87,52545.20］ | 18.196 | 19.711 | 18.999386［18.967556,19.003128］ |
| multi TCP | 166600.40［165878.00,167224.87］ | 352.417 | 438.271 | 2.064700［2.060323,2.102640］ |
| multi URMA | 177646.40［176656.53,178407.73］ | 315.743 | 401.407 | 3.186947［3.167178,3.189173］ |

small吞吐约3倍TCP，CPU/RPC约2.665倍，client业务窗约0.997核；低并发成本仍待降低。
multi吞吐+6.63%、mean−10.41%、P99−8.41%，CPU/RPC **+54.35%**：user2.155349对1.649834µs，
system1.033824对0.429336µs。multi各次max中位URMA2.978ms/TCP1.790ms；三次max不能代表长期极端尾延迟。

U→V同turn1控制参数/绑定核/有效argv一致，制品和运行时段改变：

| 点/传输 | QPS变化 | CPU/RPC变化 | user/RPC变化 | system/RPC变化 |
|---|---:|---:|---:|---:|
| small TCP | +5.80% | −15.34% | +5.19% | −24.64% |
| small URMA | +0.18% | −0.16% | −1.70% | +3.31% |
| multi TCP | +0.09% | −0.13% | +1.20% | −2.22% |
| multi URMA | −2.28% | −0.08% | −6.47% | +16.80% |

multi URMA吞吐范围与U不重叠，CPU范围重叠；这是需要保留的退化迹象，不是单补丁因果实验。
TCP small自身也变化很大；同一boot ID不保证背景负载、调度或时段相同。

## 56.3 时延分解及线程交接

server同请求相邻steady-clock时间点，TCP2825、URMA3019个有效样本；丢弃、无效时间戳均0。
以下六段均值可以相加，P99不可以相加。

| server本地区间 | TCP µs | URMA µs | 对应处理 |
|---|---:|---:|---|
| readEnd→processBegin | 3.246 | 3.696 | 收到完整请求后，进入CPU处理 |
| processBegin→replyReady | 1.056 | 1.319 | 处理、构造回复至普通unary回复就绪 |
| replyReady→processEnd | 106.185 | 107.826 | 发布回复、线程/队列交接及IO消费 |
| processEnd→writeBegin | 1.504 | 1.520 | 开始对应Rocket写批 |
| writeBegin→writeSubmitted | 38.675 | 42.304 | WriteBatcher/IO安排，等待交给AsyncTransport |
| writeSubmitted→writeEnd | 4.724 | 14.036 | writeChain、传输队列、post、完成及回调安排 |
| readEnd→writeEnd | 155.391 | 170.701 | 上述同请求六段之和 |

测点位置见[RocketServerConnection::flushWrites](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp)
及[CallTimestamps](../../thrift/lib/cpp/server/TServerObserver.h)。`writeSubmitted`位于Rocket批次交给AsyncTransport之前，
不是SDK post；最后14.036µs不能称为URMA设备时延。replyReady之后约108µs也不是独占OS运行队列等待。

```cpp
// 流程示意；时间点来自本轮server样本，函数调用关系见源码。
IO: readEnd -> publish_request_to_cpu();
CPU: processBegin -> handler_and_reply_encoding() -> replyReady;
CPU/IO: publish_reply_and_consume_on_io() -> processEnd;
IO: writeBegin -> RocketWriteBatcher -> writeSubmitted;
IO: AsyncTransport::writeChain -> Core::write/progress -> post/CQE;
IO: write_callback -> writeEnd;
```

URMA写前42.304、写后14.036µs，合计56.340µs，写前占75.09%；仍高于TCP43.399µs。
相对U，URMA写前52.202→42.304、写后20.072→14.036，但回复交接93.966→107.826µs，
server总区间171.877→170.701µs。这种转移不能解释为总RTT按写路径减少量下降；
单次app的请求人口、制品、采样方式和时段改变，client全量RTT反而312.917→317.093µs。

client已实际输出`splitmix64_threshold_v1`，样本TCP2463/URMA2611，drop0、未触及cap200000。
样本RTT均值355.170/318.096µs，全量分别354.252/317.093µs，差+.259%/+.316%。
固定周期与4连接轮转共振的问题已在实现和运行策略上修正；当前打印不包含原始连接分布，
不能把这些均值接近当作所有连接或批次均匀覆盖的证明。采样源码见
[RequestSampling.h](../../thrift/benchmark/transport_lab/RequestSampling.h)、
[client.cpp](../../thrift/benchmark/transport_lab/client.cpp)。

client `requestSent`可在响应路径被补写，不能用`requestSent→replyReceived`解释网络往返；
processor/executor/EventBase是独立采样人口，不与server六段相减，也不以client RTT减server总区间计算网络时间。

## 56.4 轮询、提交及系统压力

以下为multi三次control的连接生命周期计数/逐次比值中位，包含初始化、预热与排空；不除以15秒成功数。

| URMA机制 | client | server |
|---|---:|---:|
| Core progress/policy poll观测 | 5967388 | 3534861 |
| empty poll比例 | 91.97% | 87.84% |
| timer settime | 1333638 | 490088 |
| timer dispatch | 3505433 | 1626370 |
| dispatch复用时间戳 | 1334686 | 480721 |
| SEND WR | 393498 | 381126 |
| accepted post/CQE | 286216 | 193296 |
| WR/post | 1.375 | 1.975 |
| Part/write | 10.540 | 15.656 |
| Part/gather WR | 7.683 | 7.935 |

poll观测计数不等于底层每次`poll_jfc`调用，详见[PollingPolicy](../../thrift/transport/urmalab/PollingPolicy.h)。
复用计数证明上一轮优化已执行，不证明节省了相同数量的syscall；读钟通常不等于系统调用。
client settime比U的1265153多5.41%，系统态CPU/RPC增加16.80%；支持继续检查timer安排，不能单凭相关性算出因果占比。
批量参数16没有形成每次16WR，低延迟推进、CQ进度和Rocket批次决定实际聚集；不得等满16再post。
SG命中，所有打印的copiedTX/RX、pool miss、credit stall、uncertain post、protocol/write error均0。
零计数只覆盖计数点，不代表全RPC没有分配、复制或所有路径都无慢操作。

| control | client业务窗约核数 | client/server生命周期约核数 | client/server RSS峰值中位 MiB |
|---|---:|---:|---:|
| small TCP | .1245 | .1247 / .3683 | 10.49 / 44.93 |
| small URMA | .9967 | .9275 / 1.3190 | 15.56 / 79.71 |
| multi TCP | .3453 | .3445 / 1.2258 | 10.49 / 107.93 |
| multi URMA | .5650 | .4558 / 1.1690 | 34.71 / 134.45 |

multi TCP client/server生命周期约16.14/17.07秒，URMA21.53/22.17秒；server平均核数较低不证明同窗CPU/RPC较低。
跨主机业务窗对齐未验证，server业务窗CPU/RPC继续不计算。server自己的同请求六段是本机时间，仍有效。
实际HugeTLB2MiB，small每连接映射2MiB，multi每连接4MiB、四连接每端合计16MiB；页大小不等于arena容量。
28条process记录major fault均0；生命周期minor fault/RSS包含准备，不用于推导稳态分配或泄漏。

app中client主IO线程TCP/URMA CPU5.08/9.10秒、runqueue等待0.129/5.500ms；
server IO CPU11.17/13.84秒、runqueue等待0.597/0.826ms。累计运行队列等待不能解释每个请求约108µs交接。
URMA client/server自愿切换1146284/478874次，不能直接当作timerfd或设备中断次数。
其余线程明细按Top4省略；完整线程人口计数仍打印，不把没展开的线程当0工作。

## 56.5 当前record：有界打印足以确定下一步检查位置

四端同制品、当前turn1，10秒、请求499Hz、`cycles:P`、DWARF8192、summary/no-inline。
TCP server/client样本10212/3349，URMA11783/3950，共29294；lost0，TID覆盖有效，
两张表都完整读取，解码1.36–2.18秒。完整读取不等于符号全部可解释：symbol_quality仍`not_assessed`，
原始callchain留在目标机，当前打印是flat self和children。

| 全部TID的self事件权重 | TCP server | TCP client | URMA server | URMA client |
|---|---:|---:|---:|---:|
| 四舍五入权重总和 | 99.51% | 100.05% | 99.36% | 99.88% |
| benchmark可执行DSO | 54.86% | 46.24% | 58.87% | 41.46% |
| kernel DSO | 14.00% | 22.23% | 11.53% | 24.57% |
| vDSO | 14.29% | 11.10% | 12.72% | 13.15% |
| SDK liburma各DSO | 0 | 0 | 1.22% | 3.62% |
| 未解析地址 | 23.40% | 23.19% | 20.67% | 23.40% |
| 字面`urmalab::` | 0 | 0 | 5.61% | 8.92% |
| 字面`timerfd` | 0 | 0 | .67% | 5.63% |
| 字面`pthread_spin` | 0 | 0 | .25% | .55% |
| 字面`malloc` | 4.14% | 5.48% | 3.70% | 2.27% |
| 字面`RequestContext` | 9.60% | 1.69% | 10.99% | 1.67% |
| 字面`ThrottledLifoSem` | 8.44% | 0 | 8.28% | 0 |

百分比是每端原事件分母，不是CPU利用率、不按打印子集归一。DSO、未知地址和字面组会交叉；
字面组还会互相重叠，不能把表中的行相加作模块账单。SDK DSO不含调用方、内联、内核和libc中的相关成本。
`ThrottledLifoSem`包含以它为模板参数的queue/mutex函数，不是全部信号量等待；`free`也可能匹配kernel/NIC函数。

client最忙TID的URMA self包括`el0_svc`4.07%、`do_timerfd_settime.part.0`3.50%、
`__wake_up_common_lock`1.49%、`Core::acquireTx`1.05%；`el0_svc`覆盖所有系统调用，不能全部算timer。
vDSO多个匿名地址合计很高，但未解析为具体函数前不得全部命名`clock_gettime`。
server两臂均出现`malloc`、`addWithPriority`、`RequestContext::saveContext`、keepAlive，表明公共RPC框架成本仍显著。
`Core::acquireTx`的1.05%是检查池访问路径的线索，不能据此承诺可回收1.05%整机CPU。

本轮新增[profile_focus.py](../../tools/fbthrift-lab/profile_focus.py)，从已有perf.data只读汇总选定函数的直接caller，
并将未知地址的文件偏移映射到匹配build-ID的ELF可执行段和有大小的函数区间；缺失时保留unknown，不猜最近符号。
具名perf符号的当前DSO身份单独核验，不能把缓存路径当匹配证据。输出按事件保留period，调用边可能重叠；
partial/超时无完整事件百分比。每端默认45秒流式预算、最多32KiB打印，不输出整棵树。
[专项验证](validation/20261026-v-measurement.json)包含24项正反例及真实本机旧RPC record，
后者664样本可完整读取且原证据/缓存未修改；这仅证明工具可用，不是ARM目标的地址归因结果。

Top8×Top4详细符号分别省略TCP server/client2568/1336行、URMA2964/1484行；
全部self汇总不受这些Top截断影响。需要更细符号时只读补印选定路径，不重跑全景。
Children包含下游调用，不能加和或当self；没有打印的栈不能凭函数名补出完整调用关系。

record相对同制品control中位：TCP QPS−1.07%、client CPU/RPC+.15%；
URMA QPS−2.61%、CPU/RPC+5.47%。一次稍晚的record与三次control不是严格采样开销实验，
但足以要求以control评价性能，不拿record吞吐代替业务基线，也不把record百分比乘control CPU/RPC计算可节省微秒。

## 56.6 优化判断和未关闭的问题

1. **timer/调度是当前URMA优先路径。** 证据同时包含高settime计数、系统态差额和当前timerfd self。
   检查[共享timer](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)的deadline有序树、重编程和本轮继续推进；
   保留已有更早唤醒、避免重复编程不能延迟应处理的连接，必须验证公平性、取消及回调重入。
2. **减少无效poll和重复读钟。** 空poll约92%/88%，但删poll或缩短活动窗会改变RTT；
   使用同制品策略对照，同时看CPU、吞吐、尾延迟和真实timer计数，不能只看poll数量。
3. **Core池与元数据仍可检查。** `acquireTx`当前self可见，源码入口见[Core.cpp](../../thrift/transport/urmalab/Core.cpp)。
   RX relaxed已命中现制品，但不能进一步删掉跨线程归还的release/acquire，也不能以CPU所有权替代DMA可见性要求。
4. **公共reply交接、RequestContext和分配仍需处理边界清晰的优化。** TCP同样出现，不能归为URMA独有；
   当前不能凭字面self删除请求上下文传播、改变业务executor语义或把handler搬到IO线程后宣称同负载收益。
5. **已知缺口继续保留。** small约一核、multi CPU+54.35%、写完成差距、双端同业务窗CPU、
   SDK原语波动/设备容量、最终制品大包READ/WRITE与规模复验均未关闭。

本轮已实施共享timer物理arm合并，详见[设计14.19](14-v2-transport-and-validation.md#1419-v在本轮事件循环结束时合并共享timer的物理设定)：
`schedule()`先更新绝对deadline，物理设定交给after-loop；同轮普通回调取消或替换的deadline不再立即引发settime。
最早deadline已到期且没有旧物理arm时，沿用有界next-turn续跑；已有物理arm仍遵守read/stale语义。
独立Release及ASan/UBSan各41场景通过，旧实现配新测试会在零arm断言失败；
详见[传输验证](validation/20261026-v-transport.json)。硬件CPU收益未在本机验证。

| 暂不直接采用的修改 | 具体原因和继续处理方式 |
|---|---|
| 每RPC立即flush | server实际15.66 Part/write，拆散批次会增加WR/post/CQE；先在不拆批的timer路径减少等待和系统调用 |
| 把处理器移入IO线程 | 当前负载是serialize_cpu，改变executor同时改变业务合同；不能作为同负载URMA收益 |
| 删除TX槽原子或提前归还 | 共享池及序列化分配可能跨线程，发送CQE/DMA寿命仍需保持；1.05% self不能证明同步冗余 |
| 把vDSO/libc匿名权重全部算作读钟 | 地址尚无匹配build-ID的区间证据；先从既有record做有限地址和caller归因 |
| 无上限busy或取消批尾CQE | 前者改变CPU预算，后者破坏低并发尾批与源内存寿命；不能靠这些方式绕过成本问题 |

下一步见[19.V](19-performance-diagnostics-workflow.md#v-timer-arm)：只读分析既有record，不重录；
新制品31标准+4候选功能+12control+2app，共49对，核验timer计数、总CPU及写路径/交接是否共同改善。
新制品需要新的性能对照，但不需要重复全景矩阵、BPF或旧record全树。
