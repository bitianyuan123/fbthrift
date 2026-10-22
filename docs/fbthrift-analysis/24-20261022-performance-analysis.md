# 2026-10-22：TCP / URMA 性能证据、瓶颈与修复

> 本章保留 1215/1310 分析与当时的软件修改。1356 已补回 OS 和 73 项新 record，当前综合结论、额外优化及剩余缺口见[25 章](25-20261022-os-record-analysis.md)；本章“尚未回传 OS/record”是当时状态。

本报告分析 [1215-002](../../tmp_log/20261022/1215-002) 和 [1310-003](../../tmp_log/20261022/1310-003)。它们是已保存结果的终端打印，重复打印不计为重复实验。历史报告保留；本页不将新旧轮次混合平均。关键原值、源文件 SHA256、行号、身份和条件保存在 [约 72 KiB 证据文件](evidence/20261022-performance-summary.json)。

当前最明确的两个工程问题是：**busy/adaptive+timer 仍收到 CQ fd 通知并进入 SDK 等待/确认路径；旧 runner 将客户端 BPF 根本未启动的轮次保存为 completed。** 前者已有传输计数、syscall、旧首项 CPU 样本和代码路径相互印证；后者由 156 个客户端端点的 `not_started`、缺失原件及 `bpftrace:not_installed` 直接证明。本轮已修改代码，目标机优化收益尚未验收。

## 1. 本次数据能够覆盖什么

| 材料 | 实际返回的内容 | 缺项与限制 |
|---|---|---|
| `1215-002` | CPU、app、transport、threads 各 78 条件；每条件 control/app/perf-stat 三个独立 run，共 234 run | 打印在旧 record 第一项后停住；没有 `next_step_end`，也没有 OS 详细页 |
| perf-stat | 78 × 2 端 × 6 事件 = 936 条数值；全部报告 running=100%，未报告复用 | 计数来自 profiler 窗口，不能除以另一段 15 秒 RPC 成功数 |
| 线程 | 按采样 CPU 排序的逐 TID 明细 | top16 总计省略 540 个线程生命周期；不代表全线程明细都返回 |
| record | 旧首项 `0000-b9d4354ffb` 的部分 self/children；旧 decode 状态仍 incomplete | 新 73 项完成的状态已有前序日志，但本次没有返回其全部函数数值；不能用旧首项代表全部条件 |
| `1310-003` | syscall/offcpu 各 78 run，服务端 156 个非空 parsed 结果；另有 5 次离线解码回显 | 客户端 156 个均 not_started/empty_aggregate；不具备双端等待对照 |
| OS | 已打印 proc CPU、缺页、RSS、线程调度量 | 没有 NUMA、PSS、HugeTLB、PSI、网络、磁盘或 IRQ 详细页；本报告不推断这些子系统已饱和或没有压力 |

条件按打印 schema 的 18 个字段及 `(plan, run_id)` 匹配；相同 run 在多个 section 重复出现时仅保留一份数值和多条来源。解析结果为 78 条件、234 run，未发现字段长度错误或同指标冲突。未打印的编译选项、CPU 频率等维度仍需原计划/环境核对。[解析器](../../tools/fbthrift-lab/terminal_log_analysis.py)

身份回显中，server control/app/stat 的源 HEAD 为 `f6725f75c6...`，record 补采时为 `94c0f0f154...`，但 server 二进制 SHA256 相同：`f21f3a512d1d80a28b681e71e41ff7b89ecd6ef5d063ed9c83afee1f5a163932`。client SHA256 为 `fa7e9a1557db8074d9868079f148ff36001182b2cca744f0a23ef09da650abeb`，未打印其仓库身份。两端内核均报告 AArch64 6.6.0-159；client 的 perf 程序版本为 6.6.0-132。**源 HEAD 不等于编译 commit，工具版本差异也不能直接解释某个性能差距。** [身份原值：1215-002 第 30–32 行](../../tmp_log/20261022/1215-002#L30)

统计口径如下：

```text
QPS              = client 测量窗口成功数 / 15 s
RTT mean / P99    = 已发起且最终完成的请求总体；P99 是桶上界
proc CPU / RSS   = 首末有效 proc 快照之间的进程观察，可能含预热、排空
client CPU / RPC = getrusage 近似业务窗口；保留 begin/end 偏移，不声称严格同步
server CPU / RPC = 本轮没有可用同窗分解，不能拿 proc CPU 除以另一窗口 RPC 数
BPF wall_us      = syscall/等待的整数微秒直方图，不是精确总耗时
```

234 个 server CPU bound 都是 `not_computed`；client 为 232 个 `partial_bounds`、2 个 `bounded`。阶段之间可能包含、重叠，采样总体也不同；不能将阶段 P99 相加，不能把 `Children` 与 `Self` 相加，也不把 offcpu 和 runqueue 相加。

## 2. 控制组性能：大包和多连接是不同问题

### 2.1 2 MiB、serialize_cpu、C1/K1、adaptive/timer

| 传输 | QPS | 平均 RTT µs | P99 桶上界 µs | server/client 平均 CPU 核数 | client 近似 CPU µs/RPC |
|---|---:|---:|---:|---:|---:|
| TCP | 184.20 | 5426.009 | 5701.631 | 0.560 / 0.264 | 1410.164 |
| SEND | 663.33 | 1443.518 | 1507.327 | 1.013 / 0.866 | 1320.080 |
| WRITE_IMM | 1365.47 | 725.635 | 827.391 | 0.757 / 0.511 | 378.166 |
| READ | 1561.27 | 630.060 | 647.167 | 0.845 / 0.583 | 376.838 |

本批 SEND 为 TCP 的 3.60 倍，WRITE/READ 又分别为 SEND 的 2.06/2.35 倍。不能继续套用旧轮“大包 SEND 慢于 TCP”的结论。这里 TCP 有非常突出的页故障和内核 CPU，必须先说明它的基线代价。[TCP](../../tmp_log/20261022/1215-002#L2369)、[SEND](../../tmp_log/20261022/1215-002#L2417)、[WRITE](../../tmp_log/20261022/1215-002#L770)、[READ](../../tmp_log/20261022/1215-002#L722)

| server 观察 | TCP | SEND | WRITE_IMM | READ |
|---|---:|---:|---:|---:|
| proc minor faults | 4,712,271 | 4,861 | 5,614 | 5,102 |
| proc major faults | 0 | 0 | 0 | 0 |
| proc user CPU 秒 | 1.04 | 9.60 | 11.79 | 13.12 |
| proc system CPU 秒 | 8.51 | 7.94 | 1.36 | 1.51 |
| 采样峰值 RSS MiB | 36.85 | 40.23 | 41.70 | 42.91 |

TCP 的 17.041 秒 proc 观察中，`ThriftIO0` system CPU 为 4.52 秒，`ThriftSrv.N2` 为 3.96 秒；另一个独立 perf-stat run 的 server page-faults 为 2,743,296，支持“页处理成本异常高”这一现象。major faults 为零不能证明没有内存成本；它只排除了这些观测里的 major-fault 计数。当前没有 malloc/mmap/madvise 调用栈或页故障地址归因，因此不能断言某个 allocator 函数就是原因。[proc/CPU 原值](../../tmp_log/20261022/1215-002#L2372)

app 层 TCP executor `run_wall` 均值为 1516.489 µs，SEND 405.322 µs、WRITE 310.951 µs、READ 312.154 µs。TCP 样本仅 32 个，尾延迟统计尤其需要重复。它们是独立 app 轮、不同任务总体，不能直接从 control RTT 中扣除。[TCP 阶段](../../tmp_log/20261022/1215-002#L8325)、[SEND 阶段](../../tmp_log/20261022/1215-002#L8415)

### 2.2 64 B、serialize_cpu、adaptive/timer：连接数增加后 URMA 吞吐下降

`C` 是整个客户端的在途上限，`K` 是连接数。C16/K4 不是每连接 16。

| 传输 | C16/K1 QPS | C16/K4 QPS | K1→K4 变化 | C64/K4 QPS | C64/K4 平均 RTT µs |
|---|---:|---:|---:|---:|---:|
| TCP | 119,695 | 119,907 | +0.18% | 166,515 | 353.529 |
| SEND | 99,674 | 63,344 | −36.45% | 69,029 | 905.976 |
| WRITE_IMM | 93,484 | 53,550 | −42.72% | 74,783 | 819.639 |
| READ | 91,390 | 50,425 | −44.82% | 68,315 | 883.194 |

client 近似 CPU µs/RPC 从 K1 到 K4 分别变为：TCP 2.199→2.904、SEND 7.438→12.834、WRITE 9.789→18.170、READ 9.490→19.136。三种 URMA 都有该现象，不能只归因 SEND 分片。[SEND K1](../../tmp_log/20261022/1215-002#L677)、[SEND K4](../../tmp_log/20261022/1215-002#L3194)、[TCP C64/K4](../../tmp_log/20261022/1215-002#L3422)、[SEND C64/K4](../../tmp_log/20261022/1215-002#L3467)

SEND C64/K4 的 server `ThriftIO0` 在本轮采样寿命内使用 16.90 CPU 秒，其中 user 14.08、system 2.82；进程观察时长 17.814 秒。三个 CPU worker 各约 1.7 秒。观察显示工作集中在单个 I/O 线程，增加连接没有增加对应的 I/O 执行能力。[逐 TID 原值](../../tmp_log/20261022/1215-002#L20582)

| 独立 app 层均值 µs | TCP C64/K4 | SEND C64/K4 |
|---|---:|---:|
| executor wait | 0.987 | 1.923 |
| executor run_wall | 1.906 | 2.454 |
| EventBase busy_wall | 90.242 | 441.029 |
| process_begin_to_process_end | 106.635 | 337.856 |
| write_begin_to_write_end | 42.582 | 578.274 |

executor 排队和执行很短，而 I/O 循环忙段及写路径观察明显更长。优先检查每连接推进、通知、待提交操作扫描及回复交接；当前不能把 `process_begin_to_process_end` 全部解释为 handler CPU。阶段样本总体不同，SEND 的整体 server 阶段均值甚至可能超过另一个总体的客户端平均 RTT；不要强行拼成一条逐请求时序。[TCP app](../../tmp_log/20261022/1215-002#L10421)、[SEND app](../../tmp_log/20261022/1215-002#L10514)

### 2.3 64 KiB、C4/K1：WRITE/READ 的应用阶段与线程交接

下面均取独立 **app** 层，`serialize_cpu / adaptive+timer / serialize_copy / batch16 / signal16`。WRITE run 为 `0032-fd62530f7c`，READ run 为 `0061-357ab12769`。它们不是上一节 control 的时延拆分。

| 观察区间，均值 µs | WRITE_IMM | READ | 含义及样本总体 |
|---|---:|---:|---|
| 客户端完整 RPC RTT | 84.539 | 99.697 | 完成请求总体；572,241 / 517,278 个延迟样本 |
| server `read_end_to_process_begin` | 6.588 | 6.473 | 接收结束到开始处理的墙钟区间；含交接/排队，不是纯 CPU |
| CPU executor `wait` | 4.622 | 4.700 | 入 executor 队列到任务开始，异步交接后的等待 |
| CPU executor `run_wall` | 8.781 | 8.526 | 一次 executor 任务运行墙钟时间，不是 RPC 全生命周期 |
| processor `pre_read_to_post_read` | 3.432 | 3.308 | 反序列化回调区间，CPU worker 同步工作 |
| processor `post_read_to_pre_write` | 2.022 | 1.996 | 反序列化结束至序列化开始的处理区间 |
| processor `pre_write_to_post_write` | 1.217 | 1.220 | 序列化回调区间，CPU worker 同步工作 |
| server `process_begin_to_process_end` | 19.131 | 16.451 | 服务端 observer 的处理墙钟区间，不等同 handler CPU |
| server `process_end_to_write_begin` | 0.686 | 0.578 | 回复提交前交接区间 |
| server `write_begin_to_write_end` | 22.447 | 50.400 | 异步传输完成/回压/完成回调区间，不等同设备 DMA 时间 |
| server `read_end_to_write_end` | 48.852 | 73.902 | 服务端接收至回复写完成整体观察 |
| EventBase `busy_wall` | 5.998 | 4.397 | 一次循环忙段；19,815 / 28,257 个循环样本，不是单 RPC 阶段 |

server summary/executor 分别采样 6,482 / 5,860 次，processor 为 6,479 / 5,859 次；它们和客户端完成总体不同。READ 相对 WRITE 的 executor/编解码均值接近，而写完成观察区间更长，支持下一轮针对 READ offer/pull/ACK、CQE 与资源归还增加分段观测；目前不能把差值归给某一次 READ WR、网络或设备。[WRITE RPC](../../tmp_log/20261022/1215-002#L2151)、[WRITE 阶段](../../tmp_log/20261022/1215-002#L7854)、[READ RPC](../../tmp_log/20261022/1215-002#L1785)、[READ 阶段](../../tmp_log/20261022/1215-002#L7122)

```cpp
// serialize_cpu 的线程与等待关系；不是将上表独立均值拼接成一次请求。
server_EventBase: receive_frame();                         // 同步处理 CQ/read 回调
                 enqueue_cpu_task();                      // 异步交接；本线程可处理其他连接
cpu_executor:    /* queue wait：WRITE 4.622 / READ 4.700 us */
                 decode(); handler(); encode_reply();      // worker 内同步工作
                 dispatch_reply_to_EventBase();            // 异步交接
server_EventBase: writeChain(registered_reply);             // 同步准备/提交，不阻塞等待全部 CQE
                 /* 等待 credit/CQE/protocol progress；继续事件循环 */
                 on_write_completion();                    // 完成回调；DMA/lease 安全条件仍需成立
client_EventBase: receive_reply(); decode(); complete_rpc();
```

阶段边界由[server observer](../../thrift/benchmark/transport_lab/server.cpp#L245)、[processor 回调](../../thrift/benchmark/transport_lab/StageProfile.h#L155)和[executor 采样](../../thrift/benchmark/transport_lab/SchedulingProfile.h#L183)定义。`99.697 − 73.902` **不能命名为网络耗时**：两端总体不同，客户端还包括发送/接收和本地编解码，缺少同一请求的双端关联及对齐时间戳。P99 也不能相减或相加。

## 3. 轮询收益必须和 CPU 成本一起读

64 KiB、serialize_cpu、C4/K1：

| 传输与策略 | QPS | 平均 RTT µs | server/client CPU 核数 | client 近似 CPU µs/RPC |
|---|---:|---:|---:|---:|
| SEND adaptive/timer | 14,282.93 | 261.694 | 0.925 / 0.718 | 50.870 |
| SEND busy/timer | 17,130.33 | 204.212 | 1.252 / 0.986 | 58.302 |
| WRITE adaptive/timer | 37,959.80 | 84.540 | 1.337 / 0.984 | 26.268 |
| WRITE event/event | 39,222.40 | 89.808 | 1.142 / 0.623 | 16.086 |
| WRITE busy/timer | 41,774.27 | 69.669 | 1.448 / 0.986 | 23.910 |

SEND busy 的 QPS 增加 19.94%，平均 RTT 降低 21.97%，但 server/client 平均核数增加 35.28%/37.46%，client CPU/RPC 增加 14.61%。WRITE 的 event 条件本次以较少 CPU 得到相近吞吐，不能因此宣布 event 对所有负载最好；这是单次条件比较。[SEND adaptive](../../tmp_log/20261022/1215-002#L2690)、[SEND busy](../../tmp_log/20261022/1215-002#L2735)

64 B/C1/K1 的 SEND 则是另一种取舍：adaptive 31,043.8 QPS、busy 31,180.6 QPS，几乎没有吞吐改善；event 为 22,589.4 QPS，client CPU/RPC 从 adaptive 的 32.119 µs 降至 16.331 µs。不能把一个轮询默认值视为全部负载的最优解。

更关键的是旧实现的策略与实际行为不一致：

| server 生命周期计数，64 KiB/C4/K1 SEND | adaptive/timer | busy/timer |
|---|---:|---:|
| CQ arm 调用 | 0 | 0 |
| CQ event 回调计数 | 303,163 | 363,690 |
| provider poll 调用 | 4,248,729 | 23,200,632 |
| empty poll | 3,703,102 | 22,538,157 |
| SEND WR | 4,122,960 | 4,946,049 |
| SEND CQE | 303,164 | 363,987 |

`cqEventCalls` 是软件通知处理计数，不是硬件 IRQ。**不 arm 不等于没有订阅 fd，也不等于没有通知处理开销。** 旧构造及重新 attach 都无条件注册 CQ fd，ready 时进入 `drive(1) → Core::consumeEvents() → NativeProvider::consumeEvents()`。SDK 的等待接口不是普通用户态 CQ 读。[计数原值](../../tmp_log/20261022/1215-002#L12585)、[busy 计数](../../tmp_log/20261022/1215-002#L12619)、[调用位置](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp#L642)

## 4. syscall、offcpu 与旧 CPU 样本

以下只讨论 server；client BPF 未启动。AArch64 通用 syscall 编号 22/29/98/86 对应 epoll_pwait/ioctl/futex/timerfd_settime；终端保留数字 ID，避免套用 x86 编号。下表是 **10 秒 BPF 轮中已经打印的前若干 TID/聚合的次数**，不是完整进程各 syscall 总数，也不是每 RPC 次数。

| SEND 条件 | 所有 TID calls 总数 | 已展示 ID 22 | 已展示 ID 29 | 已展示 ID 98 |
|---|---:|---:|---:|---:|
| 64 KiB/C4/K1 adaptive | 6,486,346 | 2,728,707 | 2,696,772 | 136,758 |
| 64 KiB/C4/K1 busy | 6,700,200 | 2,920,864 | 2,909,360 | 144,436 |
| 2 MiB/C1/K1 adaptive | 6,093,444 | 2,847,461 | 2,810,154 | 4,840 |
| 64 B/C16/K4 adaptive | 4,818,171 | 899,608 | 641,931 | 567,426 |

64 B/C16/K4 还展示了 474,172 次 ID 86。未进入 top 聚合的 ID 不能填零。ID 22/29 的大量样本在 `[0]`、`[1]` µs 桶，说明次数高且单次通常很短；`[0]` 是整数微秒量化结果，不证明调用没有成本。它们和软件 CQ event 计数、内核 `uburma_jfe_poll` 样本共同支持先削减不必要通知处理。[adaptive BPF](../../tmp_log/20261022/1310-003#L6739)、[busy BPF](../../tmp_log/20261022/1310-003#L3321)、[2 MiB BPF](../../tmp_log/20261022/1310-003#L6650)、[K4 BPF](../../tmp_log/20261022/1310-003#L2539)

offcpu 不能等同于“锁竞争”。例如 SEND64B/C64/K4 首个展示 TID 的 `offcpu_us` state=1 高频桶为 `[32,64)` 44,176 次、`[256,512)` 21,707 次；同 TID runqueue `[0]` 为 87,386 次、`[1]` 为 557 次。它可以是任务等待、I/O 等待或正常空闲，必须与工作角色和调用栈关联。BPF 轮 TID 与 control 轮不同，不能凭编号或次序直接命名为 ThriftIO0。[原桶](../../tmp_log/20261022/1310-003#L14321)

旧首项 record 的条件是 **SEND/64 KiB/C4/K1/event+event**，不能写成 adaptive 或 busy。其 self 表已打印：

| 端点/线程 | 符号 | perf self 事件份额 |
|---|---|---:|
| server ThriftIO0 | `el0_svc` | 5.22% |
| server ThriftIO0 | `__slab_free` | 4.05% |
| server ThriftIO0 | `uburma_jfe_poll` | 3.78% |
| client 主线程 | `ep_done_scan` | 5.57% |
| client 主线程 | `__slab_free` | 5.49% |
| client 主线程 | `uburma_jfe_poll` | 5.38% |

worker 还出现 `Lease::reset()`、`MetadataPool::do_deallocate()` 及未解析地址。以上是 `cycles:P` 报告份额，不能当作 CPU 利用率；旧 decode incomplete，缺符号尚未消除，不用于宣称完整调用链覆盖。[server self](../../tmp_log/20261022/1215-002#L20890)、[client self](../../tmp_log/20261022/1215-002#L20926)

## 5. 内存、复制与当前证据的边界

已展示的 SEND64 KiB、2 MiB 和 K4 control 中，两端 `copied_tx_bytes=copied_rx_bytes=0`、`pool_misses=0`。这是适配器计数范围内没有 staging copy/池失败，不证明整个 RPC 零复制或零分配。序列化写入、普通对象反序列化、IOBuf/lease 元数据和 SDK/kernel 分配仍可能存在。[64 KiB 计数](../../tmp_log/20261022/1215-002#L12582)、[2 MiB 计数](../../tmp_log/20261022/1215-002#L12393)

`registration_calls` 的连接生命周期汇总在 K1 为 1、K4 为 4；它不是逐 SDK register 调用探针，不能由此断言注册出现在热路径，也不能证明使用了进程级共享池。参数里没有返回的开关保留未知，不能以实现具备该能力代替本轮启用证据。RSS 是采样峰值，缺少 OS 详细页时不能据此判断 NUMA 本地性、HugeTLB 实际页型或注册内存利用率。

业务平均时延、CPU 和 syscall 已支持下表的排查顺序；尚不支持“瓶颈只有网络”“futex 是首要原因”“零拷贝已覆盖整个 RPC”或“某硬件链路饱和”的结论。

## 6. 已实施修改、目标验收与下一步

| 优先级 | 观测与问题 | 本轮工程修改 | 必须在目标机核对 |
|---|---|---|---|
| 1 | polling 模式仍有 CQ 通知、百万级短 epoll/ioctl | `PollingConfig::usesCqEvents()` 只允许 event/adaptive+event 注册 CQ watcher；构造和 reattach 同时处理。release/async/timer watcher 保留 | busy/adaptive+timer 的 CQ event 计数应为 0；跨线程 RX release、关闭和异步错误仍正常；syscall、CPU、P99 同时比较 |
| 1 | 单次通知可能循环 wait/ack，进入 SDK/内核 | `consumeEvents()` 一次有界 wait，批量接收，属于同 CQ 的通知合并 ACK；退出前须观察空通知队列 | wait/ACK 次数下降，不能丢通知、漏 ACK 或在仍有通知时销毁 CQ |
| 2 | 多连接场景单 EVB 忙，反复扫描已提交操作/part | `submissionHead_`、`unsubmittedOperations_`、`nextUnsubmittedPart` 跟踪未提交位置；只在 provider 接受后前进，Unposted 回退不丢数据 | SEND/WRITE/READ 的回压、乱序 CQ、环复用及部分提交不确定性保持语义；K4 不能只看总 QPS |
| 2 | 高频 poll/pump 固定大小临时数组初始化 | 复用 owner 线程 WR scratch 和 CQ 存储，只读取返回前缀；SEND 不读取无效 immediate 字段；完成/水位检查提前结束 | 空 poll CPU 与 cache 成本降低；无脏字段、越界或重入破坏 |
| 2 | TCP2MiB 大量 minor faults/system CPU | 新的进程级 allocator 对照计划；保持 RPC 负载，比较继承默认与请求 mmap8MiB/trim16MiB 阈值，记录实际 allocator 身份 | 阈值是否被实际 allocator 接受；faults/system CPU/QPS/RSS 同时变化，不把环境变量请求值当生效证据 |
| 验收门禁 | client BPF 未启动但旧 run completed | `validate_bpf_capture()` 校验请求端点、工具状态及非空聚合；业务成功与诊断失败分开保存 | client 工具依赖补齐后单独收集；旧 156 个客户端缺口继续保留，不能通过重写旧状态补判有效 |

源码：[事件策略](../../thrift/transport/urmalab/PollingPolicy.h#L38)、[CQ watcher](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp#L185)、[批量通知/退出](../../thrift/transport/urmalab/NativeProvider.cpp#L1049)、[提交位置](../../thrift/transport/urmalab/Core.cpp#L542)、[CQ 存储](../../thrift/transport/urmalab/NativeProvider.cpp#L1024)、[诊断验收](../../tools/fbthrift-lab/run.py)、[allocator 对照](../../tools/fbthrift-lab/tuning_plans.py)。

关键控制关系可写成：

```cpp
// 伪代码；具体边界见上述实现。
if (policy.usesCqEvents()) registerCQWatcher();
onCQReadable() { wait_jfc_once_bounded(); ack_actual_notifications(); progress(); }
post_result = post(unsubmitted_prefix);
if (post_result == Accepted) advanceSubmission();
else if (post_result == Unposted) rollbackUnpostedBytes();
else failWithoutResubmittingUncertainPrefix();
// CQ/RX lease/remote credit 的完成与寿命规则仍分别保留。
```

本轮仍未实施的优化及需要补齐的条件如下。它们不是理论上的禁区，也不能用当前负载或实现困难解释为无需优化。

| 未实施项 | 本轮保留的具体原因 | 下一步成立条件 |
|---|---|---|
| SDK `lock_free` | 单 EventBase owner 只覆盖应用 Core；共享 Native context 和 bonding 恢复/健康线程仍可能并发访问队列。SDK UDMA poll 和 bonding 数据路径有锁 | 证明每类队列的并发访问合同，覆盖恢复/销毁，再做有锁/无锁受控对照；不是硬件不支持 |
| 弱化 `Lease::reset()` 的发布/唤醒原子 | CPU worker 可归还 RX lease；owner 消费释放队列后才能发布可复用状态，最后引用释放也不代表 DMA 已结束。简单降级内存序可能丢唤醒或提前复用 | 证明 release/acquire 与 armed 状态的顺序，覆盖跨线程释放、关闭、DMA 未完成和环复用，再用热点与原子代价实测验收 |
| 删除重复 `scheduleProgress()` | `drive()` 防重入，write/read 回调可在推进过程中再次提交；Unposted 仍需后续 retry。仅看到多次调用不能认定冗余 | 显式区分已排队、推进中新增工作及 Unposted 待重试，证明所有出口都保留下一次推进；测试回调重入和回压 |
| 多连接共享 CQ | 当前证据支持单 EVB 忙，但未分离每连接 poll、CQ、credit 和 SDK 锁成本；共享还改变完成路由、credit、恢复及销毁所有权 | 先增加分项计数，再定义跨连接 CQE 路由和故障隔离；对多连接资源/时延和吞吐同时验收 |
| 普通 `string` 字段免反序列化复制 | 注册 IOBuf 直接收发不消除生成代码向普通 string 对象的物化；借用外部内存需要长度/寿命合同和北向类型变化 | 独立设计 IOBuf/view 或兼容接口，明确消息寿命、可变性与生成代码行为；不能把传输零复制宣称为普通对象零复制 |
| 设备计数、逐 WR post→CQE 分段 | 当前只有软件生命周期计数和较粗 app 区间，缺设备/端口统计及同 WR 时间关联 | 补观测设计、采样率和开销基线，关联 post/accepted/CQE/credit/lease；缺观测不代表无法优化 |

对应实现：[Lease 发布与唤醒](../../thrift/transport/urmalab/Core.cpp#L203)、[推进调度与防重入](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp#L631)。SDK 锁审查依据为 UMDK `urma_types.h` 的 JFC/JFS/JFR `lock_free` 定义、`udma_u_jfc.c` 的 poll 锁，以及 `bondp_datapath.c` 的内部发送锁；本轮不绕过这些锁。

I/O 线程 1/2 的受控计划已经落地：K4 下对 `(client_io_threads, server_io_threads)=(1,1),(2,1),(1,2),(2,2)` 做四种传输对照，区分客户端与服务端扩展限制；尚未把该计划的目标机效果当作测量结论。命令与三次重复、allocator 对照见[指南第 4 节](19-performance-diagnostics-workflow.md#4-本轮优化后的线程与分配器对照)。

新增测试覆盖 CQ fd 一直可读时的策略、reattach、CPU 线程归还 RX lease、批量通知 ACK、CQ 字段有效性、提交回压/环复用。测试代码不等于硬件验收；最终构建和软件执行结果单独记入工程状态。本文解析器测试验证 schema、来源、重复打印去重、冲突保留和客户端缺失不补零。

下一轮先使用同制品完成至少三次有随机顺序的 control 对照，再分别采 app/stat/record/BPF；尤其保留 64 B C16/K1→K4、C64/K4、64 KiB C4 的 polling 策略以及 2 MiB TCP/SEND/WRITE/READ。要求两端实际工具、二进制 SHA、业务/诊断状态均完整。未返回的 73 项 record 热点与 OS 页优先读取现存原件，不默认重跑。具体命令由[操作指南](19-performance-diagnostics-workflow.md)维护。

本轮[软件验证清单](validation/20261022-hotpath-validation.json)记录整套构建、11 个 C++ 测试程序、真实 TCP/握手、独立 sanitizer、终端解析和调优执行流程的结果及源码 hash；其中 TCP 短轮只验证工程流程，不是目标性能样本。
