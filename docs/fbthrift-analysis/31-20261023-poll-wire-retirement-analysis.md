# 31. 2026-10-23 轮询预算、wire验收与退役阻塞

本章只读取[1102](../../tmp_log/20261023/1102-007)、[1107](../../tmp_log/20261023/1107-008)、[1113](../../tmp_log/20261023/1113-009)、[1115](../../tmp_log/20261023/1115-010)、[1130](../../tmp_log/20261023/1130-011)。目标环境被其他工作占用，本轮没有连接目标或执行负载。[结构化证据](evidence/20261023-poll-wire-summary.json)保留源文件SHA256、结束状态、每轮数字及各自观察窗；[30章](30-20261023-focused-performance-analysis.md)的原证据不回写。

结论分三项。**D的90轮执行完成，但23轮OS打印不完整；固定宽wire修改已通过目标功能，新大包三重复未显示明确吞吐收益；六项短链的RPC全部完成，provider退役在观察窗内却没有完成，阻塞集中在notification-empty阶段。** “任务完成”“打印成功”“资源已经回收”必须分别判断。

## 31.1 日志、版本和完成度

| 日志 | 工作与实际目录 | 完成度 |
|---|---|---|
| 1102 / D | `poll-budget-joWHMO8o/run`；hotpath、8/32/64、control三重复 | 30条件×3=90执行completed；identity/CPU/app展示/transport/threads打印0；OS打印2，23页警告 |
| 1107 / A补打印 | `panorama-MKmv3gTz/run` | 54旧池数值、936旧六层端点身份、16旧record展开完整；**没有新执行** |
| 1113 / wire-before | `wire-before-4rShLkrr/run` | 4个2MiB条件×3=12执行completed；OS打印2，12页警告 |
| 1115 / 构建与功能 | `focus-functional-A8NgudSs/run` | 22 v2 +7 v3 +2大包SEND，31项全部passed |
| 1130 / wire-after | `wire-after-IMxSl0k9/run` | 12control+4app+4record=20执行completed；各打印层均0；8个record端点decode valid |
| 1130 / retirement | `retirement-VdxAHlSw/run` | 6个独立进程对执行completed，identity及池打印0；这不等于退役验收成功 |

新执行90+12+31+20+6=159轮；重复展示同一run的CPU/transport/threads不重复计数。D只做control，没有独立app、record、PMU或BPF采样；输出中的app展示页不能当作专门启用app采样的实验。wire-before只有control，wire-after四个app和四个record各自独立。退役六条件只有一轮，pause=0/20ms是不同条件，不是两个重复样本。[D结束](../../tmp_log/20261023/1102-007#L8137)、[before结束](../../tmp_log/20261023/1113-009#L1163)、[after结束](../../tmp_log/20261023/1130-011#L1920)、[退役结束](../../tmp_log/20261023/1130-011#L1976)

| 身份 | D及wire-before | wire-after及retirement |
|---|---|---|
| server SHA256 | `46e7d5c910ddde6ab7310e4db9c1bc434310d3bf3cabd2d752058576219f46ee` | `cfd1f45760ce16d15752dcaf19f758d8a6d5601acbb43a2ca6c2eab48bc53394` |
| client SHA256 | `92fe543d94a621cf47827e077629b52f1bb053322457d2aed29636b028fbc031` | `98f8e93d28c4d756744592df4adce317712f73dc29184face6b7c2be76a01eb6` |
| server checkout | D为`58e4302bb4`；before为`4302447dd4` | `4302447dd4`；均报告clean |
| 两端内核 | `6.6.0-666.0.7.138.oe2403sp3.aarch64+` | 相同 |
| server boot UUID | `72547bba-d0d4-4aad-acef-a8e5ab542a51` | 相同，来自OS身份 |
| client boot UUID | `ed89d32c-26ea-477c-bb03-0c06572939fa` | 相同，来自OS身份 |

before在更新源码/工具后、重新构建前执行，仍是旧二进制；不能依据checkout较新认定wire修改已生效。新退役的12条host身份也已完整打印，与30章旧54池缺独立身份的边界不同。1107独立报表checkout `041306c31a`只代表打印工具，不能改变旧benchmark身份。[D身份](../../tmp_log/20261023/1102-007#L469)、[before身份](../../tmp_log/20261023/1113-009#L123)、[after身份](../../tmp_log/20261023/1130-011#L153)、[退役身份](../../tmp_log/20261023/1130-011#L1954)

完整进程argv、目标SDK共享库hash及频率/后台进程时间线没有在这些终端页展开。可确认的是启动命令、每run打印参数、二进制身份和实际poll/turn计数；不能声称所有未打印选项或共享环境都严格相等。内核/boot相同不代表没有并行任务。

## 31.2 D：扩大poll预算的代价与适用范围

统一`serialize_cpu`、adaptive/timer、batch16/signal16、serialize_copy。C为总在途数，K为连接数；每轮测量15秒、预热2秒。下表QPS是三个独立run中位数，P99也是单轮P99桶上界的中位数，没有合并请求分布或构造置信区间。TCP每业务点只跑一次三重复，没有32/64档的意义。

| 负载/传输 | QPS：8 / 32 / 64 | 单轮P99中位µs：8 / 32 / 64 |
|---|---:|---:|
| 64B/C1/K1 SEND | 46,297 / 33,271 / 24,041 | 22.527 / 31.999 / 44.543 |
| 同上 WRITE | 38,615 / 29,479 / 17,798 | 34.815 / 38.399 / 65.023 |
| 同上 READ | 37,397 / 26,567 / 21,716 | 31.743 / 41.983 / 50.687 |
| 64B/C64/K4 SEND | 73,317 / 74,474 / 78,966 | 1081.343 / 1097.727 / 1097.727 |
| 同上 WRITE | 115,427 / 112,029 / 106,109 | 745.471 / 761.855 / 794.623 |
| 同上 READ | 111,466 / 108,584 / 104,262 | 761.855 / 786.431 / 794.623 |
| 64KiB/C4/K1 SEND | 21,689 / 23,923 / 22,007 | 737.279 / 188.415 / 247.807 |
| 同上 WRITE | 50,498 / 45,355 / 35,786 | 80.895 / 91.135 / 123.903 |
| 同上 READ | 57,045 / 48,355 / 40,600 | 77.823 / 95.231 / 109.567 |

小包C1的8→64，SEND/WRITE/READ吞吐约降48%/54%/42%，三个预算的范围明显分离。以SEND为例，RTT均值20.313→27.590→37.718µs，客户端近似同窗CPU成本21.472→29.951→41.483µs/RPC；客户端进程生命周期CPU仍约0.925核。这是每次完成RPC需要更多owner工作，并非吞吐下降就代表CPU压力降低。WRITE对应CPU23.071→33.768→55.983µs/RPC，READ26.582→37.467→45.868。

实际每turn poll可以验证参数产生了行为变化。SEND C1 client为7.998/31.993/63.982，server为7.999/31.997/63.989；约99.9%的turn在次数预算处yield。源码另有默认25µs时间上限，K4和大包并非每turn都达到次数上限；例如SEND K4的client为5.826/14.983/24.298。次数限制和时间限制可同一次触发，不能把两个yield计数相加当互斥概率。[PollingPolicy](../../thrift/transport/urmalab/PollingPolicy.h)、[EventBase推进](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)

```cpp
// 概念路径；实际策略见PollingPolicy::budgetExhausted。
EventBase::run_one_loop_callback() {
  while (polls < maxPollsPerTurn && elapsed < maxTurnNs) {
    poll_cq(); process_cqes();  // 同一个owner占用本turn
  }
  yield_to_event_base();       // 其他连接、CPU回复交接、定时器获得执行机会
}
```

较大的空poll批次会延后EventBase其他工作，这是源码与C1统计共同支持的解释；D没有请求级交接trace，不能把全部RTT增量直接记为某一回复队列等待。K4 SEND的64档吞吐比8档高7.70%，但client CPU/RPC由5.166增至5.784µs，约升12%，P99也没有改善；其78,966QPS仍仅为本批TCP166,098的47.5%。WRITE/READ K4则更慢。因此保留默认8，不把一个点的吞吐峰值推广为全局最优。

### 64KiB SEND：调度干扰必须保留

8档的三次结果差异很大，不能只凭中位数宣布32档更优：

| D run | QPS | P99µs | server ThriftIO0累计runqueue等待 | client主线程累计runqueue等待 |
|---|---:|---:|---:|---:|
| `0066-3b2f253f6f` | 26,073 | 182.271 | 0.831ms | 1.545ms |
| `0068-72e659e73c` | 18,903 | 1359.871 | 1.177s | 1.875s |
| `0070-2131e862dc` | 21,689 | 737.279 | 1.705s | 0.749ms |

后两轮server worker各还有约0.41–0.70秒runqueue等待。它们是线程首末观测的累计值，不是每RPC阶段时间；但已直接证明这两轮存在明显的可运行线程调度等待。D末段同时出现大量临时veth接口，说明主机状态发生变化；尚无PID/容器/CPU亲和性证据能给干扰源命名。**保留全部样本，标记干扰，不删除离群值、不据它们改默认。** 在目标重新可用且CPU隔离条件明确后，只重验受影响条件，不重跑90轮作为修打印的前提。

## 31.3 wire三重复：局部优化未形成可确认的端到端收益

本批before/after都为2MiB/C1/K1，传输策略保持默认；源码更新与安装制品分别核对。两组顺序执行而非交替ABAB，且没有完整背景负载控制。

| 传输 | before QPS min/median/max | after QPS min/median/max | 中位变化 | RTT均值µs before→after | 单轮P99中位µs before→after |
|---|---:|---:|---:|---:|---:|
| TCP | 185.60 / 186.07 / 186.73 | 184.07 / 184.53 / 185.33 | −0.82% | 5373.658→5418.190 | 5636.095→5701.631 |
| SEND | 652.20 / 655.20 / 660.93 | 653.60 / 657.00 / 657.53 | +0.27% | 1480.278→1476.167 | 1802.239→1802.239 |
| WRITE | 1335.20 / 1358.40 / 1368.13 | 1318.47 / 1355.93 / 1358.07 | −0.18% | 733.950→735.249 | 1032.191→1032.191 |
| READ | 1345.40 / 1350.67 / 1354.87 | 1345.53 / 1347.67 / 1355.67 | −0.22% | 738.239→739.896 | 761.855→770.047 |

URMA三组范围均重叠。client近似同窗CPUµs/RPC：SEND545.197→542.278、WRITE342.172→342.451、READ364.192→364.149。不能将SEND的0.27%吞吐或0.54%CPU变化标为已证明的优化收益；TCP也有背景变化。目标功能通过确认新wire实现可运行，没有证明它是当前端到端关键路径的主要部分，更不能将此前x86 helper微基准幅度套到ARM RPC。

### 新app的处理区间

以下来自after独立app轮，不能拿before control RTT相减；server summary包括warmup/drain，processor样本、executor任务和EventBase循环也不是同一总体。

| after-app，均值µs | TCP | SEND | WRITE | READ |
|---|---:|---:|---:|---:|
| 客户端RTT | 5426.255 | 1485.273 | 731.417 | 737.430 |
| processor decode | 464.420 | 150.524 | 127.686 | 127.984 |
| processor handler区间 | 505.519 | 75.132 | 73.512 | 73.454 |
| processor encode | 552.026 | 105.069 | 104.177 | 103.801 |
| executor wait | 7.592 | 4.716 | 4.023 | 4.091 |
| executor run wall | 1554.459 | 436.291 | 314.688 | 312.380 |
| server writeBegin→writeEnd | 525.863 | 135.452 | 135.487 | 382.737 |
| server readEnd→writeEnd | 2120.549 | 523.741 | 460.496 | 704.843 |
| processor样本数 | 31 | 111 | 231 | 229 |

READ的server write完成仍明显晚于WRITE，而客户端RTT近似；这是本地完成/远端ACK/源内存寿命边界与客户端请求完成不同的表现。不要把server写区间差额加到RTT、把RTT减这些平均数的残差叫网络时间，或把handler区间全命名为纯业务CPU。普通string物化、序列化写入、对象与IOBuf寿命仍有成本，适配器copy计数为0并不消除这些成本。[计量定义](../../thrift/benchmark/transport_lab/measurement-reference.md)

### 新record：仍需减少逐片/完成路径工作

after四项record、八端点均decode valid；默认Top3/选中4TID。SEND2MiB server IO线程`Core::complete` self6.03%、`deliver`2.97%、`progressWithCompletions`2.55%；worker `Lease::reset`5.72%。client `Core::complete`6.35%，两个未解析libc地址30.68%/6.84%。`get64`没有进入新Top3只说明截断表未展示，不能视为成本为0。[server热点](../../tmp_log/20261023/1130-011#L1848)、[client热点](../../tmp_log/20261023/1130-011#L1890)

SEND的大块仍按约4KiB RX片拆分，每次2MiB transport write约516数据WR，批量post与选择性CQE已工作，机制边界见30章。后续方向是减少同一有界推进内重复release标志原子操作、合并**已经就绪**的相邻RX节点回调；不能等待下一块凑批、删除每片lease或放宽排序/重叠检查。WRITE/READ已经直接传大块，不通过把全部payload改回SEND来实现统一接口。新工程改动与本次cfd1/98f8目标测量必须分开记账。

## 31.4 OS：有效数据、报告缺口和计量异常

### D和before的partial不是IRQ再次失败

D有90条OS run、180端点；末23个run的31端点`omitted_metric_observations>0`。其中29端点已经缺少`host.vmstat.pgmajfault`、`host.Tcp.RetransSegs`和`host.TcpExt.TCPTimeouts`。before的12个run、24端点全部存在指标省略，且全部缺这三类指标。原件读取`read_truncated=false`、`read_errors={}`；IRQ仍valid。报表结束的`read_errors`包含`run_partial`，不等同读取proc文件失败。[首个D partial](../../tmp_log/20261023/1102-007#L8024)、[before partial](../../tmp_log/20261023/1113-009#L1105)

原报表把网络每接口8个字段与CPU/内存/VM/TCP放在同一个512项series池中，`/proc/net/dev`又先于VM/TCP解析。大量veth接口占满容量后，后续指标被省略；before首轮两端分别省略38,542/38,541次指标观测。这是报告结构缺陷，不能把缺字段补0，也不应只把退出码改为成功。

本轮修复[os_terminal.py](../../tools/fbthrift-lab/os_terminal.py)：网络独立追踪最多1024接口，按**有效rx+tx增量**选Top16；核心指标仍独立512项预算。输出保留总追踪数、选择理由、省略数、缺完整delta的接口数和追踪上限溢出原因；真正超过追踪上限仍报告partial。网络排名只描述本接口自身观察窗，不对重复计量的虚拟/物理接口求和，不声称UB端口流量。核心预算异常也增加按prefix省略计数。29项本地OS测试通过，包括500个veth不挤掉核心指标、晚出现高活跃接口、计数重置与单样本窗口；**修复没有重写已收到的旧打印**，未来只读重打印原proc.jsonl即可补回，无需重跑RPC。

### 内存与系统压力

wire-after的12个OS run、24端点无报告省略；已打印的swap、major fault、direct/kswapd scan与allocstall为0。TCP server的process minor fault中位仍约471.8万（before476.0万），URMA约4.6千–5.3千，说明TCP大包复制/触页工作仍值得独立allocator实验。普通RSS/PSS与HugeTLB保持分开，不能将进程注册池容量全部算进RSS。

**after全部24端点的`MemAvailable`在终端表内恒为0，同时`MemFree`仍约180–208GiB。** 原数字保留，并标为需核对原meminfo的计量异常；既不能据0宣布内存耗尽，也不能悄悄用MemFree替换Available。D/before MemAvailable最低分别约210.88/209.95GiB，但before的VM/TCP字段已被挤掉，不能将两轮写成完整同口径内存压力A/B。PSI继续not_found；不补成零stall。

业务进程IO与全主机磁盘/网络分开：终端文件写入和其他进程磁盘IO不代表RPC数据走磁盘。新after所见TCP retrans/timeout为0，before未知项保留未知。没有新PMU/BPF或UB带宽/retry/congestion计数；29章旧制品的BPF/PMU只能作为调查线索，不能冒充新版本指标。

### CQ event为0仍不等于无设备IRQ

after 2MiB三重复中，主机`ubase2-ceq-0`中位server/client：SEND424,973/497,984、WRITE114,777/114,779、READ137,441/137,442，约18.4–18.7秒主机窗。before同数量级。软件CQ event/arm仍不能代替设备IRQ计数。TCP同负载主机softirq CPU约server7.30秒/client4.79秒；URMA约0.36–0.41秒/0.25–0.29秒，均为全CPU主机累计，含其他工作，不能直接除15秒业务请求数当RPC CPU。

IRQ仅Top16、主机共享、没有本进程JFC到CEQ/IRQ的路由证据；未知libc符号、sendto目的FD/用户栈也未补齐。暂不能删SDK日志、关闭设备中断或盲开CQ `lock_free`；SDK后台恢复线程并发清理CQ的安全合同仍成立。

## 31.5 退役：从“可能外部引用”收敛到通知阶段

1130的六项为SEND/WRITE/READ各自K4×5轮，pause=0/20ms；每端点独立进程。38个新退役/池字段完整，无missing counter；12个host身份与新wire制品一致。应用执行成功和传输关闭结果保留原状态，但以下资源指标不通过持续短链回收验收：

- 十二端点`retire_completions`在最后观察值均为0。六个server的20个provider全部停在`retire_pending_notification_empty=20`，active/window/quarantined也为20；attempt与blocked约15,208–16,262次，说明反复推进仍未成功。
- client主要有16个待退役provider停在notification-empty；WRITE无pause快照还观察到jetty-error阶段1个、notification-empty17个，不能将不同快照强行拼成同一原子状态。
- peer-proof、async-consumer-dead、flush/delete等blocked计数为0，不能将它们当本批已确认阻塞点。相反，尚未有任何provider retire成功，已足以排除“这些窗口只是成功退役后外部引用未释放”作为唯一解释。

这修正30章仅凭末态quarantine时的多种可能性，**不证明通知队列的具体SDK返回值或硬件故障原因**。旧日志没有wait返回值/errno、FD可读状态；`retire_blocked_*`为失败尝试次数，不是失败连接数。当前阶段gauge、缓存、窗口计数也不是全局原子快照，不能直接相减。[六组counter](../../tmp_log/20261023/1130-011#L1958)

后续轮setup均值ms（pause0/20）：SEND11.550/10.093、READ7.991/9.307、WRITE8.176/8.348；相应p50约2.93–3.05ms，最大值约43.8–58.6ms。均值明显受尾部影响，不能用一次条件推出稳定短链接建链延迟。注册/import复用继续存在，但没有安全退役则容量终将受限，不能用128个预留窗口掩盖无界增长。

`HugetlbPages`此次两端都有实际值：共享SEND12MiB、WRITE/READ20MiB。client的smaps `Private_Hugetlb/Shared_Hugetlb`显示0，两组字段的快照覆盖可能不同，不能据smaps一列否定注册大页；需要保留快照时点与作用域。1107把旧54池的正确字段重新打印，仍不是新二进制池测试，旧缺失的退役字段也不能补成0。

本地已针对顺序问题修复：不能要求通知先彻底为空才开始推进CQ和flush，否则通知持续可读可能让推进永远无法完成。调整为有界ACK通知后继续CQ/flush，设备ERROR、CQ和flush满足安全条件后再非阻塞检查通知FD；FD错误或无法证明为空继续隔离。新增wait/事件/empty/again/interrupted/errors及FD状态冷路径计数，保持无热路径注册、无强制释放、不把EINTR/EAGAIN负返回当空。**这是基于源码的候选修复，尚未在目标重测，不能宣布1130唯一根因或窗口已经回收。** [退役软件验证](validation/20261023-retirement-progress.json)与[owner/RX软件验证](validation/20261023-owner-rx-optimization.json)分别保留故障变异、sanitizer和局部微基准边界。

## 31.6 当前工程判断与下一步

| 项目 | 证据/落地 | 边界 |
|---|---|---|
| 默认poll预算8 | D支持C1与WRITE/READ多数点保持8 | K4 SEND较大预算有吞吐/CPU取舍，不选全局64；SEND64KiB8受调度干扰 |
| 固定宽wire get/put | 新目标31功能通过，2MiB三重复与record已验收 | 未显示明确端到端收益，保留真实结果，不套用x86局部倍数 |
| owner release标志与ready RX合链 | 本轮继续软件优化，保留MPSC发布/最终重查及每片lease | 不在本章已测制品中；不得等待未到达数据凑批、不得删除跨线程同步 |
| Native退役推进/诊断 | 本批已定位通知阶段，本地修推进顺序与诊断 | 新返回值/FD计数及资源回收仍待目标验收，不能取消quarantine |
| OS网络独立预算 | 已实现、29项本地测试通过 | 旧D/before的省略仍在；恢复后只读补打印原件 |
| 大包普通对象、TCP复制/触页 | 阶段和record继续支持独立allocator/对象路径实验 | 不删业务校验/字节，不把unknown libc直接命名memcpy |
| CEQ、SDK锁/日志 | 保留已有安全条件，仍需队列/栈/FD归因 | 软件event=0不证明无IRQ，单owner不排除SDK恢复线程 |

目标占用期间仅推进本地代码、测试、模块交付和文档。恢复后按照[19章](19-performance-diagnostics-workflow.md)执行有限验收：先补旧D/before OS投影与meminfo异常证据；再测试新退役修复是否产生completion、窗口/导入引用是否回落；最后在清晰CPU隔离条件下复验受干扰点与新热路径变更。一次只改变一个假设，保存二进制/SDK/内核/boot/argv与独立窗口；不为补打印重采553全景，也不将待测项目写成收益。

离线复现本章证据（输出必须新建）：

```bash
python3 -B tools/fbthrift-lab/poll_wire_terminal_analysis.py \
  tmp_log/20261023/1102-007 tmp_log/20261023/1107-008 \
  tmp_log/20261023/1113-009 tmp_log/20261023/1115-010 \
  tmp_log/20261023/1130-011 --output /tmp/20261023-poll-wire-summary.json
```

`sources`分开保存工作执行与打印结束标记；`poll_conditions/poll_runs`保留三重复和线程累计值；`wire`保留control/app/record；`os_projection`保留缺字段、窗口及数据异常；`retirement`保存新六项，`saved_old_pool`只作旧打印记录。`issues=[]`表示离线解析无语法/身份冲突，**不表示原OS打印或资源退役全部成功**。
