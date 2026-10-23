# 30. 2026-10-23 定向验收：同内核三重复、连接池与有效 IRQ

本章读取 [0906](../../tmp_log/20261023/0906-003)、[0921](../../tmp_log/20261023/0921-004)、[0925](../../tmp_log/20261023/0925-005)、[0949](../../tmp_log/20261023/0949-006)。[结构化证据](evidence/20261023-focused-summary.json)保留源 SHA256、各阶段完成标记、逐次结果、独立窗口、IRQ 及新 record 热点。上一轮完整全景见[第29章](29-20261023-performance-analysis.md)。

**A 补打印、B 改前对照/构建功能、C 改后定向采集均完成。D 的 8/32/64 轮询预算实验由操作者报告仍在执行，本章没有它的结果，不判完成或收益。** 新二进制的小包 C1 吞吐有约1%–4%的改善；小包 K4 SEND基本不变，64KiB WRITE/READ在本轮波动内。两项局部优化没有解决全部性能差距，不能因全部运行通过就宣布总体优化完成。

本轮最重要的新系统证据是：**IRQ 已可用；adaptive/timer 的软件 CQ event=0，主机 `ubase2-ceq-0` 仍有大量中断计数。** 另一项新边界是连接池 churn 中客户端末快照仍有16个quarantined窗口，不能将连接关闭成功等同资源已经全部退役。

## 30.1 四份日志的身份与完成度

| 日志/阶段 | 保存目录 | 实际动作与完成证据 |
|---|---|---|
| 0906 / A | `panorama-MKmv3gTz/run` | 只读补打印：六层身份936端点；54池场景数值；首control双端IRQ失败原因；16旧record扩展Top。`pool_end invalid_runs=0`、`focused_saved_end found=16 missing=0` |
| 0921 / B-before | `focus-before-0PjmbwzL/run` | hotpath12条件×control3次=36轮，capture completed、print0；无新app/stat/record/BPF |
| 0925 / B-build/function | `focus-functional-8rugtkKQ/run` | 构建、部署与31项功能：22 v2 +7 v3 +2大包SEND；三个plan passed |
| 0949 / C-hotpath | `focus-after-jluEgSmn/run` | 12条件：36control+12app+12record=60轮，全部完成且打印0 |
| 0949 / C-large | `focus-after-m6lUcdtF/run` | 4条件：12control+4app+4record=20轮，全部完成且打印0；不是hotpath重复打印 |
| D / poll预算 | 本章无保存目录/结果 | 操作者报告运行中；不能凭C结束推断D结束，也不并行重启一套 |

A没有新执行54池或16record。B/C新执行36+31+80=147轮；CPU/app/transport/threads反复展示同run已按身份去重。C的80轮含48control、16app、16record；本章CPU/阶段解析共有B36+C64=100个唯一run，record16项另记。新record32端点均解码valid；不存在旧children超时或漏打印的证据。[B结束](../../tmp_log/20261023/0921-004#L3295)、[C两个结束](../../tmp_log/20261023/0949-006#L5738)、[large结束](../../tmp_log/20261023/0949-006#L7650)

| 项目 | B-before | C-after |
|---|---|---|
| server benchmark SHA256 | `d5646f1b5b97571d6a3e3aef70d26545745acd762b19ac500d4d349c68725713` | `46e7d5c910ddde6ab7310e4db9c1bc434310d3bf3cabd2d752058576219f46ee` |
| client benchmark SHA256 | `445aefe29559c3d3bd56f02fc4ff2f4a9bd056c54971772c6d4fb9af42d7ff13` | `92fe543d94a621cf47827e077629b52f1bb053322457d2aed29636b028fbc031` |
| server checkout | `58e4302bb4d96f3aee7df4fe0300103d2282a564`，clean | 相同 |
| 两端内核 | `6.6.0-666.0.7.138.oe2403sp3.aarch64+` | 相同 |
| server boot ID | `72547bba-d0d4-4aad-acef-a8e5ab542a51` | 相同 |
| client boot ID | `ed89d32c-26ea-477c-bb03-0c06572939fa` | 相同 |

B已更新源码/采集工具，但未重建安装二进制，SHA与29章相同；C部署后SHA改变。**HEAD相同不能把B误归为新实现，二进制不同也不能据HEAD忽略构建配置。** 两组control使用相同新采集工具、同内核/启动实例和打印业务配置，较跨日全景更适合评价本次修改；它们仍是先B后C的顺序实验，未做ABAB交替，也未逐个隔离Core与IOBuf修改。打印没有完整SDK共享库hash/频率/其他进程时间线，不声称所有背景条件严格相等。[B身份](../../tmp_log/20261023/0921-004#L240)、[C身份](../../tmp_log/20261023/0949-006#L426)

A补回的936身份属于旧全景六个v2诊断层，已覆盖原来缺少的BPF身份；它不包含54个v3池场景的独立制品清单。A展开的record是旧d564/445a，C的record是新46e7/92fe；不能把两者合为同一采样，更不能用不同Top限制判断函数消失。

## 30.2 三重复control：收益、波动和未改善项

统一`serialize_cpu`，URMA为adaptive/timer、batch16/signal16、serialize_copy。C为**总**在途上限，K为连接数。每次预热2秒、测量15秒；QPS为窗口成功计数。下表是三个独立run的中位数，范围为实际最小/最大，**不是置信区间**；P99列是“三个单轮P99桶上界的中位数”，没有合并请求分布。

| 负载 | 传输 | B QPS中位 | C QPS中位 | 变化 | B→C RTT均值 µs | B→C 单轮P99中位 µs |
|---|---|---:|---:|---:|---:|---:|
| 64B/C1/K1 | TCP | 16,595.5 | 17,581.0 | +5.94% | 59.882→56.510 | 67.583→63.487 |
| 同上 | SEND | 44,672.9 | 46,325.9 | +3.70% | 20.932→20.279 | 23.295→23.039 |
| 同上 | WRITE | 37,668.0 | 38,918.0 | +3.32% | 24.400→23.675 | 35.327→34.815 |
| 同上 | READ | 36,898.9 | 37,271.7 | +1.01% | 25.019→24.745 | 32.255→31.487 |
| 64B/C64/K4 | TCP | 168,428.1 | 168,320.6 | −0.06% | 348.293→348.604 | 434.175→434.175 |
| 同上 | SEND | 73,161.9 | 73,150.7 | −0.02% | 818.039→818.499 | 1081.343→1081.343 |
| 同上 | WRITE | 113,916.0 | 114,996.0 | +0.95% | 496.065→491.143 | 753.663→745.471 |
| 同上 | READ | 110,012.7 | 111,483.9 | +1.34% | 518.075→512.245 | 778.239→761.855 |
| 64KiB/C4/K1 | TCP | 13,827.4 | 13,803.0 | −0.18% | 285.141→285.871 | 380.927→385.023 |
| 同上 | SEND | 25,085.4 | 25,582.1 | +1.98% | 146.131→143.420 | 186.367→180.223 |
| 同上 | WRITE | 50,543.2 | 49,750.3 | −1.57% | 66.578→67.324 | 79.871→80.895 |
| 同上 | READ | 57,224.1 | 57,507.1 | +0.49% | 61.903→61.834 | 77.823→78.847 |

重要范围如下，其余逐次值见机器证据`comparison`及`run_tables.rpc`：

- 小包C1 SEND：B44,275–44,827，C46,251–46,648；WRITE B37,663–37,743，C38,687–38,948；READ B36,728–37,017，C37,243–37,304。新旧范围不重叠，支持这些条件有小幅改进，但不能分别分配给scratch或MetadataPool。
- 小包C1 TCP：B16,497–17,618，C16,567–17,943，范围重叠且中位也上升5.94%。TCP不是本轮URMA热路径修改的直接受益对象，这提醒我们背景/运行次序波动仍存在，不能把任意百分比都标为补丁收益。
- 小包K4 SEND：B73,011–73,680，C73,105–73,577，吞吐和尾延迟基本不变。其QPS仍只有TCP的约43.5%，这是未解决问题，不应以CPU稍降掩盖。
- 64KiB WRITE：B49,682–50,579，C49,576–50,310，范围重叠；READ B56,759–58,536，C57,427–58,526，同样重叠。保留WRITE中位下降和P99上升，不将它们强行解释为收益或已证实回归。

### CPU成本与大包边界

客户端近似同窗`getrusage` CPU µs/成功RPC，三个run的中位：

| 负载 | SEND B→C | WRITE B→C | READ B→C |
|---|---:|---:|---:|
| 64B/C1/K1 | 22.269→21.457 | 23.568→23.091 | 26.932→26.652 |
| 64B/C64/K4 | 5.261→5.149 | 7.303→7.181 | 7.255→7.119 |
| 64KiB/C4/K1 | 26.373→26.042 | 18.714→18.911 | 16.909→16.771 |

每个resource保留边界offset和读取耗时；proc首末观察另有CPU上下界，未以另一窗口的CPU总量除以15秒请求数。server/client单调时钟没有跨机对齐认证，不能给出同一RPC严格双端CPU和网络时间分解。

C另外采了2MiB/C1/K1三重复，但B没有同批大包三重复：

| 传输 | C QPS min / median / max | RTT均值中位 µs | 单轮P99中位 µs |
|---|---:|---:|---:|
| TCP | 185.2 / 185.7 / 186.4 | 5385.871 | 5636.095 |
| SEND | 653.9 / 657.1 / 660.0 | 1476.101 | 1802.239 |
| WRITE | 1356.5 / 1358.7 / 1361.5 | 733.662 | 1032.191 |
| READ | 1342.7 / 1344.3 / 1349.7 | 741.710 | 827.391 |

这与29章早先单轮大体同量级，不构成3对3收益结论。WRITE/READ仍约为TCP的7.3倍QPS，但普通对象物化和串行C1的工作依赖仍存在。

## 30.3 app阶段与线程交接：K4等待仍然存在

B没有app采样，以下全为C的独立app轮；不能用B control RTT减C app区间。server summary包含warmup/drain，processor、executor、EventBase与客户端总体不同。

| C-app小包C64/K4，均值µs | TCP | SEND | WRITE | READ |
|---|---:|---:|---:|---:|
| 客户端RTT | 347.727 | 819.154 | 487.929 | 513.388 |
| executor wait | 1.583 | 1.681 | 1.624 | 1.228 |
| executor run wall | 1.978 | 2.479 | 2.497 | 2.385 |
| processBegin→processEnd | 104.864 | 148.577 | 101.486 | 84.269 |
| writeBegin→writeEnd | 44.449 | 63.217 | 112.991 | 248.288 |
| readEnd→writeEnd | 153.470 | 216.074 | 218.729 | 336.371 |
| EventBase每轮busy / idle | 87.991 / 51.246 | 12.345 / 13.917 | 7.820 / 0.732 | 9.959 / 1.147 |

SEND app轮ThriftIO0只有8.60 CPU秒，worker各约1.75–1.78秒；client主要线程6.05秒，server/client进程观察包含约22秒生命周期。其worker runqueue累计约5.3–5.9ms，主IO约0.43ms；这不是每请求延迟，也不证明没有个别尾部，但不支持用持续可运行队列拥堵解释约819µs RTT。worker执行短而处理observer长，说明回复交接/批处理/传输推进必须继续调查；不能把148µs全命名为handler计算。

```cpp
// URMA路径，按线程与所有权区分。墙钟等待不是一段同步阻塞CPU函数。
EVB:       decode_frame(); enqueue_cpu_work();       // 异步交接
CPUWorker: wait_in_executor(); decode(); handle();
           encode_to_registered_output();
           enqueue_reply_on_EVB();                  // 业务线程可以继续下一任务
EVB:       prepare_and_post();                      // 热路径有限工作，不等待所有设备完成
           process_other_connections_and_CQEs();
           on_safe_write_completion();             // 本地CQE/远端ACK/引用合同决定完成
ClientEVB: decode_validate_release(); complete_rpc();
```

阶段边界来自[计量定义](../../thrift/benchmark/transport_lab/measurement-reference.md)、[server observer](../../thrift/benchmark/transport_lab/server.cpp)、[executor采样](../../thrift/benchmark/transport_lab/SchedulingProfile.h)。P99不相加，异步server write完成不等于客户端收到，EventBase每轮busy不是每RPC成本。

64KiB C4的WRITE/READ：客户端RTT66.417/61.674µs，executor wait4.251/3.880、run8.593/8.815，processor decode3.414/3.448、encode1.202/1.280；server write完成11.237/29.483µs。与29章的结构一致，READ的较长源缓冲保留/ACK区间不能解释成较慢客户端RTT。SEND客户端141.689µs，executor run13.295、server write17.109；仍不能把剩余值都叫网络时间。

2MiB READ的processor decode/handler/encode为128.722/74.004/104.077µs，executor run313.103，server write382.585，客户端738.494。SEND decode150.706、encode107.471、executor run434.562；TCP decode/handler/encode464.497/500.680/544.022µs，且只有31个processor样本。大包热路径中对象分配、读写和触页不可忽略；小样本尾部不能推广为稳定P99。

## 30.4 新旧record：采样份额与实际代码归属

A扩展旧record到每端最多8TID、每张self/children表Top20；C仍为默认Top3/选中4TID。旧样本不重新采，百分比分母保留原事件，不能用“新Top里没有”宣布某项成本为0。

| 条件/端点 | 旧A `Core::progress` self | 新C `progressWithCompletions` self |
|---|---:|---:|
| SEND64B/C1 client | 17.09% | 16.22% |
| WRITE64B/C1 client | 14.19% | 11.67% |
| READ64B/C1 client | 14.09% | 13.60% |

函数拆分改变了归属，独立采样还有频率/周期权重波动；这些数字不能量化“省了几ns”或隔离scratch收益。新C仍见CQ轮询、时间读取、框架调度和系统调用热点，符合小幅优化而非彻底消除owner工作量。[新SEND](../../tmp_log/20261023/0949-006#L4825)、[新WRITE](../../tmp_log/20261023/0949-006#L4724)

C的2MiB SEND还有明确可优化点：`get64` client5.53%、server3.79%；A同条件旧扩展值为2.74%/2.28%。它是线协议固定宽字段解码，不是普通应用大块payload复制。当前本地进一步把固定宽get/put改为安全的memcpy+字节序转换，需保持任意对齐、别名规则和wire字节一致；**该新修改不在46e7/92fe测量中**。[新get64](../../tmp_log/20261023/0949-006#L7622)

TCP64KiB `copy_to_user` server/client19.57%/30.70%；TCP2MiB14.03%/32.83%，仍有`copy_from_user_opt`和worker页异常。URMA2MiB worker/client的未解析libc地址继续占很高份额，例如READ server两个地址31.21%/25.38%，client32.77%/18.27%。缺符号时不猜为memcpy，也不据地址偏移跨build-ID硬配函数。[TCP2MiB](../../tmp_log/20261023/0949-006#L7383)、[READ2MiB](../../tmp_log/20261023/0949-006#L7477)

C没有新perf-stat/BPF层；29章的PMU、syscall/offcpu属于旧二进制。A只是补展旧record和身份，不能把它当新版本完整系统调用证明。sendto/getpid/gettid来源、SDK日志和CEQ归属仍需定向FD/栈证据。

### 批量、选择性完成与SEND分片

下表为C各条件三个control中，**每端自身transport生命周期计数之比的中位数**。计数含warmup/drain，不拿它们除以15秒成功RPC数；TX CQE不含RX CQE，空poll比例也不等于空转CPU占比。

| 条件 | client/server WR每post | client/server TX CQE每WR | client/server 空provider poll比例 |
|---|---:|---:|---:|
| SEND64B/C1/K1 | 1.000 / 1.000 | 1.000 / 1.000 | 98.48% / 97.80% |
| SEND64B/C64/K4 | 15.474 / 14.425 | 0.0646 / 0.0693 | 98.48% / 98.34% |
| WRITE64B/C64/K4 | 5.225 / 4.396 | 0.1914 / 0.2275 | 97.77% / 97.06% |
| READ64B/C64/K4 | 6.335 / 6.622 | 0.1579 / 0.1510 | 97.20% / 96.56% |
| SEND64KiB/C4/K1 | 13.600 / 11.655 | 0.0735 / 0.0858 | 96.43% / 96.27% |
| SEND2MiB/C1/K1 | 15.636 / 15.636 | 0.0640 / 0.0640 | 89.79% / 89.85% |
| WRITE2MiB/C1/K1 | 1.000 / 1.000 | 1.000 / 1.000 | 99.52% / 99.68% |
| READ2MiB/C1/K1 | 1.000 / 1.000 | 1.000 / 1.000 | 99.46% / 99.55% |

batch16/signal16已经生效，但C1小请求没有积压可合批；强等16条会增迟，甚至下一请求依赖当前响应而不能成批。SEND2MiB客户端三轮`send_wrs/write_successes`分别为5797777/11236、5743597/11131、5768365/11179，均约516WR/transport write。4KiB左右的RX分片把一块大数据放大为数百次头字段解码、RX lease、IOBuf节点和释放操作，解释了`get64`与`Lease::reset`继续成为热点。[计数原文](../../tmp_log/20261023/0949-006#L6652)

相同大包WRITE/READ每次transport write约一个数据WR；WRITE控制WR占总WR约1/2，READ约2/3，对应信用/offer/ACK等控制路径，**不是控制字节占payload带宽比例**。大块直传已工作，不能误诊为仍用SEND搬运整个payload。READ ACK保护源内存寿命，WRITE信用取决于接收应用释放；没有反向数据时控制帧不能无条件取消，延后必须有有界flush和进度保证。选择性CQE的批尾也不能因小批而省略，否则改变完成回收与关闭合同。[Core协议推进](../../thrift/transport/urmalab/Core.cpp)

本次B/C全部URMA control端点的适配器`copied_tx_bytes/copied_rx_bytes`和`remote_credit_stalls`为0，范围仅对应staging和该信用判断点；普通对象编解码、SDK复制和其他等待仍未被排除。SEND64B/C1 client每WR poll由旧120.54增到新131.99，CPU/RPC同时下降：较快的空轮询可以执行更多次，不能只按poll次数判断开销恶化。D需要同时评价吞吐、尾延迟、CPU和每turn有效工作量。

## 30.5 OS：IRQ修复生效，也暴露设备中断问题

### 完整读取与中断边界

A首control保存的是稀疏IRQ格式，双端192CPU、1981行、实际读取4,275,103bytes，`truncated=false`，失败原因为`malformed_per_cpu_counts`。因此不是这批又撞到旧1MiB截断。没有保存失败行原文，不能倒推必定是哪一行。B36/C48个control共168端点OS段，IRQ均valid，并保留non-per-CPU scalar；兼容修复已有目标行为证据。[旧原因](../../tmp_log/20261023/0906-003#L210)

下面是C三次control中`ubase2-ceq-0`这一主机IRQ行的计数中位数，不是benchmark独占计数；观察窗含建链、暖场、退出和其他主机进程。每段观察1981个IRQ身份，终端只打印Top16；没有逐CPU计数明细，不能推断某一核中断亲和性。

| 条件 | server CEQ IRQ中位 | client CEQ IRQ中位 | server/client主机窗约秒 |
|---|---:|---:|---:|
| SEND64B/C64/K4 | 200,083 | 234,653 | 22.19 / 22.26 |
| WRITE64B/C64/K4 | 933,014 | 977,816 | 22.30 / 22.36 |
| READ64B/C64/K4 | 877,244 | 968,658 | 22.28 / 22.35 |
| SEND64KiB/C4/K1 | 825,952 | 753,378 | 18.68 / 18.75 |
| WRITE64KiB/C4/K1 | 2,925,966 | 2,832,580 | 18.50 / 18.57 |
| READ64KiB/C4/K1 | 2,941,144 | 2,839,086 | 18.54 / 18.61 |

这几组软件`cq_arm_calls/cq_event_calls`仍为0，但CEQ计数显著非零，且B同条件相近。必须分开四个量：`post/WR/CQE`、应用调用`arm/wait/ACK`、SDK/驱动CEQ事件、设备/CPU IRQ。关掉CQ fd订阅只排除对应应用通知处理，不保证设备不产生中断。当前尚不知道这些IRQ是否来自本测试JFC、其他队列/后台服务、SDK自动arm或设备配置；也不能直接认定CQ moderation无效。先追溯JFC/Jetty到CEQ/IRQ的路由和控制方式，再决定硬件级优化。

全CPU合计的主机softirq CPU也补全了进程口径：64KiB TCP server/client三轮中位17.55/11.79CPU秒，主机窗约17.1秒；URMA SEND/WRITE/READ分别server0.39/0.41/0.44、client0.23/0.21/0.22秒。这说明仅看业务进程CPU会漏掉TCP网络工作，但这些主机CPU秒含其他流量，不能直接加到每RPC CPU里，也不是一个核的百分比。

### CPU、内存、I/O和网络

- TCP2MiB C的server minor fault三轮为4,739,343–4,766,210，中位4,751,406；system CPU中位8.50秒。URMA大包server约4.5千–5.3千。复制/页处理仍是明确方向；尚不能将所有fault归到一个malloc阈值。
- B/C的swap-in/out、主机major fault均为0；未出现直接回收/kswapd/allocstall证据。C主机MemAvailable最低约211.95GiB，不支持容量耗尽主因。PSI仍不存在，不能补成零stall。
- 2MiB SEND每端HugeTLB70MiB、WRITE/READ130MiB，和旧配置一致；普通RSS/PSS之外的预注册容量仍在。不要拿RSS下降解释全部注册内存减少，也不跨时刻相加不同指标峰值。
- 业务进程read_bytes全部为0，write_bytes最多32KiB；主机采集文件与磁盘IO不等同RPC数据通路。B主机窗口少量TCP重传（单段最多2）和timeout（2个端点段各1），C全部0；均不能直接归给RPC连接，且业务错误仍为0。
- C没有UB端口带宽、retry/congestion计数；`/proc/net/dev`仍只给主机IP接口视图。有效IRQ不自动补齐设备带宽证据。

## 30.6 54项池实验：建链改善与资源回收边界

A现在提供真实数值，修正29章“只有状态”的缺口；这些仍是旧panorama原件，不是本轮新二进制池验收。setup边界为transport ready + Rocket channel构造，不包括进程预热，也不是首个成功RPC或SDK register/import各阶段耗时。

| 旧池条件 | SEND setup均值ms | WRITE setup均值ms | READ setup均值ms |
|---|---:|---:|---:|
| private C1 | 243.933 | 235.197 | 256.130 |
| process pool C1 | 约5.180 | 约5.205 | 约5.171 |
| process pool C4 | 约3.59 | 约3.50 | 约3.57 |
| prepared=4，后续轮，pause=0 / 10ms | 0.717 / 0.669 | 0.692 / 0.720 | 0.680 / 0.680 |

prepared=0的相应后续轮约3.26–3.41ms；表中pause=0/10ms是不同条件，不是两个重复样本，每个later_round均值来自其自身4轮。进程池/预备资源明显把成本移出连接setup区间，但启动prewarm、预留容量和空闲资源不是免费；不能说所有应用从进程启动到首RPC也只需0.7ms。不同peer/权限域仍须import，不能外推完全网状拓扑已验证。[prepared原始数值](../../tmp_log/20261023/0906-003#L176)

churn和churn-pause C4的client末快照出现：`receive_windows_in_use=20`、`quarantined=16`，bulk `imported_active_refs=20`；contexts=1、SDK注册SEND1/bulk2维持，bulk `import_successes=1`、cache hits=19。重复建链的注册/import复用有实际计数支持，**但末态资源没有全部释放，不能标记为稳定回收或无增长**。这些快照不证明永久泄漏：首次`retire()`失败会标记quarantine，随后退役成功仍可能因`Resources`外部引用未消失而无法析构，直到最终引用释放才归还窗口。因此必须区分SDK/硬件退役仍受阻和退役成功但CPU引用仍存活；仅看`quarantined`不能任选其中一个归因。当前新增退役阶段与重试计数，保持所有安全条件，目标尚待运行。[churn末态](../../tmp_log/20261023/0906-003#L147)

active C1每端`Private_Hugetlb`：私有SEND/WRITE/READ各2MiB，共享SEND12MiB、WRITE/READ20MiB；共享按128个RX窗口预留，K1并不保证省内存。需要同时评价容量、连接复用率、预热成本和setup时延，不能只看注册次数；VmRSS/PSS也不覆盖同口径的全部HugeTLB。

后续新计数也须按定义解释：`retire_pending_*`是当前阶段，采样时可能正在SDK调用中；`retire_blocked_*`累计返回false的尝试，同一连接可以贡献多次。`retire_completions`按provider计数并包含prepare失败后的清理，不能直接从quarantined窗口数中相减推导外部引用数。诊断不修改对象安全释放条件。

A的pool_memory使用旧`VmHugetlb`键，显示not_collected；真实`/proc/status`字段为`HugetlbPages`，不能据旧列认为无大页。`Private_Hugetlb`已有实际值可用。本轮只修分析字段并按需只读重打已有pool memory，无需为报表字段重采54项。

## 30.7 工程判断：还不能声称没有同步慢路径

`58e4302bb4`中的常驻Completion数组和MetadataPool合槽已由新制品功能/性能实际执行。前者减少每次推进的数组初始化，后者减少IOBuf元数据一次槽申请/释放；不改变协议、CQE排序或资源安全寿命。小包C1的改善与这个方向一致，K4/SEND和大包差距表明后续仍有工作。

```cpp
// 要区分的三类成本；前两类不能靠“copy计数为0”合并消失。
cold_start: allocate_prefault_register_pool(); prepare_connection_resources();
per_rpc:    encode_registered_output(); decode_application_object();  // 仍可能物化string
transport:  borrow_prepared_lease(); post_bounded_batch();
            wait_asynchronously_for_safe_completion();
retirement: if (!dma_quiesced || references_remain) quarantine_with_reason();
```

当前适配器copy计数为0/池miss为0，不证明整个RPC零分配、零复制、零futex或零内核路径；普通string编解码、SDK内部工作、元数据寿命仍需准确归属。池注册发生于冷初始化是设计事实，本轮没有覆盖所有SDK分配/注册调用的热路径探针，因此不能发布“已实测完全没有同步慢路径”的结论。

| 事项 | 本轮状态 | 不跳过的限制 |
|---|---|---|
| Completion scratch、IOBuf合槽 | 新制品31功能与C80定向已执行；真实收益见本章，不扩大宣称 | 小幅改善不能替代DMA故障/长稳/所有连接规模验收 |
| 8/32/64轮询预算 | D正在执行 | 不提前选默认、不更改活动工具/二进制、不将未完成轮次补成成功 |
| 固定宽get/put32/64 | 本轮新增本地实现/软件验证 | 保持wire、非对齐和别名安全；不在C目标制品中 |
| pool退役原因计数 | 本轮新增冷路径可观测性 | 不放宽quarantine/强行回收，不把末快照积压直接判定永久泄漏 |
| HugetlbPages字段修正 | 本轮分析工具修复 | 原采集继续复用；不回填旧未知为0，不据not_collected认定设备没大页 |
| CEQ中断与SDK日志 | 新证据已明确需要定向定位 | 无队列/IRQ路由和FD/stack证据前，不删除通知/错误日志或盲开SDK lock_free |
| 大包普通对象/TCP allocator | 原有独立实验仍适用 | 不减少业务字节/校验，不将unknown libc地址当已确认memcpy |

本轮新实现的软件检查与微基准见[验证记录](validation/20261023-focused-optimization.json)，它与B/C目标结果分开记账。SDK `lock_free`仍不启用：单EventBase拥有poll不能排除bond恢复线程并发删除Jetty、清理同一CQ；RX lease/IOBuf跨CPUworker的最后引用释放也不能删除必要原子。缺少并发合同不能以吞吐目标代替安全条件。

## 30.8 下一步只追尚未解决的问题

先让D结束，按[第19章](19-performance-diagnostics-workflow.md)只打印该实际目录的控制重复、CPU、transport/poll策略和OS；核对是否包含完整30条件×3=90轮以及全部结束状态，再评价预算。若D采用其他层或条件，以保存计划为准。**C已完成不需要重跑，A的原件补打印也不重复执行全部。**

随后按证据分别处理：CEQ/IRQ到本测试队列的归因、sendto的FD/调用栈、pool退役末态原因与停止后释放、固定宽wire字段解码验收、未知libc符号及allocator对照。新本地传输修改在同内核/SDK条件下用必要的相同业务点验证，不同时修改预算、协议、工作量和allocator；没有结果的项目继续标待验收。

离线复现本章结构化证据：

```bash
python3 -B tools/fbthrift-lab/focused_terminal_analysis.py \
  tmp_log/20261023/0906-003 tmp_log/20261023/0921-004 \
  tmp_log/20261023/0925-005 tmp_log/20261023/0949-006 \
  --output /tmp/20261023-focused-summary.json
```

解析器只读日志，输出必须是新路径。`run_tables`、OS/IRQ的context/metric字典均有列定义，`null`保持未知，分布按run而非合并P99；来源行号与窗口可回查。[解析器](../../tools/fbthrift-lab/focused_terminal_analysis.py)
