# 29. 2026-10-23 双机全景：性能、时延区间与系统瓶颈

本轮原件为 [0837 执行日志](../../tmp_log/20261023/0837-001) 与 [0840 终端打印](../../tmp_log/20261023/0840-002)。前者执行、后者读取同一目录 `panorama-MKmv3gTz/run`，不是两轮重复实验。[机器证据](evidence/20261023-performance-summary.json)保存条件、行号、窗口字典、双端制品、对照和热点；本文所有数值均由这两份终端文本解析，不依赖目标机文件传出。

**全景已完成，证据足够进入定向优化。** 31 项功能、54 项连接池场景与 78 条件 × 6 诊断层，共 553 项均通过；record 78 项双端解码有效，BPF 两层各 78 项双端均启动并返回有效工具退出。无需重新采一遍全景。剩余缺口集中在：54 项池场景的数值尚未打印、IRQ 仍不完整、PSI 不存在、部分 libc 地址未解析、设备端口与严格同窗指标缺失。它们分别限制冷路径、IRQ、系统压力、符号归因和设备带宽结论，不抹去已有有效数据。

64 KiB/C4/K1 的 URMA WRITE/READ 为 50.24k/58.26k QPS，TCP 为 13.44k；64 B/C64/K4 的 URMA 仍落后 TCP，且 SEND 的进程 CPU 不高，不能再笼统归因为单 I/O 线程满核。2 MiB/C1 的吞吐基本未随小包改善，TCP 继续主要消耗在内核复制/触页路径，URMA 的大块普通对象处理和协议推进仍需拆分。

## 29.1 版本、采集和打印是否完整

### 制品与环境

| 项目 | server1 | agent1 |
|---|---|---|
| benchmark SHA256 | `d5646f1b5b97571d6a3e3aef70d26545745acd762b19ac500d4d349c68725713` | `445aefe29559c3d3bd56f02fc4ff2f4a9bd056c54971772c6d4fb9af42d7ff13` |
| 工作树元数据 | `3626c9fe2c4c403dd33f66deed01b937d075c4dc`，clean | 未记录 repo HEAD |
| 运行内核 | `6.6.0-666.0.7.138.oe2403sp3.aarch64+` | 同左 |
| perf 工具 | `6.6.0-159.4.2.153.20260624.9e7b708a0357.oe2403sp4.aarch64` | `6.6.0-132.0.0.111.oe2403sp3.aarch64` |
| bpftrace | 0.19.1 | 0.19.1 |
| boot ID | `72547bba-d0d4-4aad-acef-a8e5ab542a51` | `ed89d32c-26ea-477c-bb03-0c06572939fa` |

身份清单覆盖 control/app/stat/record 共 624 个端点元数据，两个角色各 312 条；BPF 的有效执行另由 capture/table 认证，**不在这份制品一致性清单中**。[身份原文](../../tmp_log/20261023/0840-002#L14)

10 月 22 日旧二进制为 server `f21f3a512d1d80a28b681e71e41ff7b89ecd6ef5d063ed9c83afee1f5a163932`、client `fa7e9a1557db8074d9868079f148ff36001182b2cca744f0a23ef09da650abeb`，两端运行旧 `6.6.0-159...sp4` 内核；server 旧 boot ID 为 `519ba1a4-0626-4d38-830b-fbf14beb0091`。本轮发生了二进制、运行内核及启动实例变化。下文“比上轮增加”是相同打印业务条件下的观察，不是对某个源码补丁的单变量收益认证。repo HEAD 也不能替代可复现构建记录。

### 覆盖与解析边界

| 范围 | 本轮证据 | 可以断言 / 仍不能断言 |
|---|---|---|
| 执行 | 13 计划、553 唯一 run、全部 passed | 0837 第 4893 行是 smoke 的多行 JSON 开始，不是坏掉的 run；完整解析没有损坏记录 |
| 性能/阶段/线程 | 78 条件，control/app/stat 各一轮，共 234 个唯一 run | CPU/app/transport/threads 四次展示已去重，不算四次重复 |
| record | 78 run × 2 端点；156 解码 `valid`，0.896–1.158 秒 | 旧 300 秒 children 超时已不再复现；不是完整内联/源码行归因 |
| record 表 | self/children 共解析 148,385 行，来源未截断、非法行 0；self 37,396 行中 7,022 行地址未解析 | 行数不是样本权重；Top 默认只展示选定 4 TID、每 TID 前 3 项，未出现不等于零开销 |
| record 样本 | 解码线程覆盖 valid，表头打印 lost 值为 0 | `symbol_quality=not_assessed`；raw callchains 仍留原件，summary 不等于已导出完整调用链 |
| BPF | syscalls/offcpu 各 78 run × 2；312 表 parsed，无输入截断/不识别行 | 修复了旧客户端缺采；工具退出 0 和空 stderr 不证明绝对无丢事件；Top 按次数选取，不是耗时排序 |
| OS | control 78 × 2 段；原件读取完整、无 read_errors | 计数自带 process/host/smaps 窗口，彼此不同；客户端进程退出后缺项不能补零 |
| IRQ/PSI | 156 段 IRQ 均 `partial`、观察到的 IRQ 身份为 0；CPU/memory/io PSI 均 `not_found` | 本地 IRQ 新格式修复尚未被这批目标输出验收；不证明 IRQ/PSI 压力为零 |
| 池场景 | active/churn/churn-pause 各 14，prepared 12，共 54 通过 | 只有状态，尚未打印建链、注册/import、命中、峰值连接和容量数值，不能宣称进程池/短链收益 |
| 打印结束 | `next_step_end` 九个 section 返回 0 | 中途 budget 调整后继续完整输出，无需补打同一批已完成页 |

[执行总览](../../tmp_log/20261023/0837-001#L8444)、[OS 起始](../../tmp_log/20261023/0840-002#L20853)、[首个 record 解码](../../tmp_log/20261023/0840-002#L21173)、[最终打印状态](../../tmp_log/20261023/0840-002#L54823)。

## 29.2 业务工作量与吞吐/时延

本节统一 `serialize_cpu`，URMA 为 `adaptive/timer`、batch=16、signal=16、`serialize_copy`。C 是客户端总 outstanding RPC 上限，K 是连接数，**C 不再乘 K**；连接分配和一个 owner 的工作量必须分别看。每条件 control 预热 2 秒、测量 15 秒、单次；QPS 来自测量窗口成功数，RTT 包含客户端编码、响应解码/校验/释放，后者的完成总体及 drain 边界见[计量定义](../../thrift/benchmark/transport_lab/measurement-reference.md)。

| 条件 | 传输 | QPS | 平均 RTT µs | P99 桶上界 µs | 相比 10/22 QPS |
|---|---|---:|---:|---:|---:|
| 64 B/C64/K4 | TCP | 166,859 | 351.77 | 434.18 | +0.2% |
| 同上 | SEND | 72,779 | 821.68 | 1,081.34 | +5.4% |
| 同上 | WRITE | 114,477 | 491.49 | 753.66 | +53.1% |
| 同上 | READ | 110,101 | 516.48 | 770.05 | +61.2% |
| 64 KiB/C4/K1 | TCP | 13,441 | 293.41 | 385.02 | −3.2% |
| 同上 | SEND | 25,118 | 146.07 | 182.27 | +75.9% |
| 同上 | WRITE | 50,237 | 67.09 | 79.87 | +32.3% |
| 同上 | READ | 58,264 | 61.42 | 78.85 | +67.7% |
| 2 MiB/C1/K1 | TCP | 186 | 5,388.43 | 5,636.10 | +0.7% |
| 同上 | SEND | 656 | 1,474.01 | 1,802.24 | −1.1% |
| 同上 | WRITE | 1,359 | 733.58 | 1,032.19 | −0.5% |
| 同上 | READ | 1,355 | 735.85 | 761.86 | −13.2% |

原始 control 行：[小包](../../tmp_log/20261023/0840-002#L3405)、[64 KiB READ](../../tmp_log/20261023/0840-002#L1758)、[WRITE](../../tmp_log/20261023/0840-002#L2124)、[SEND](../../tmp_log/20261023/0840-002#L2673)、[TCP](../../tmp_log/20261023/0840-002#L2949)、[2 MiB READ](../../tmp_log/20261023/0840-002#L705)。其余条件/旧轮对应 run ID 在机器证据 `runs/comparison` 中。

64 KiB 的 WRITE/READ 比 TCP 分别为 3.74/4.33 倍 QPS；这不等于整个负载空间都优于 TCP。64 B/C16 时 K1 的 SEND/WRITE/READ 分别 128.50k/145.19k/137.60k，改为 K4 后分别 78.50k/82.04k/78.96k，TCP 为 123.43k→117.80k。相同总 C 下增加连接没有增加 offered concurrency，却增加每连接 CQ/资源/推进工作；需要优化 owner 内公平推进与通知成本，不能默认多建连接即可扩展。

2 MiB READ 的下降需要同内核重复验收，不据单次就回退 READ。大包只有 C1，响应内容物化和 round-trip 协议依赖可能限制并行度；低平均核数本身不证明内存带宽或设备容量饱和。

```cpp
// closed-loop，仅作负载模型：C=总上限，K=分流连接。
while (measurement_open || outstanding != 0) {
  if (measurement_open && outstanding < C) submit(next_connection(K));
  on_rpc_complete([&] { --outstanding; record_rtt(); });
}
// Little 定律需稳定状态、同总体/同时间窗及 L=实际平均系统内请求数：
// L = completion_rate * mean_response_time;
// 配置上限 C != 实测平均 L，C/K 不是额外乘数，不能用 C/RTT 替代计数 QPS。
```

## 29.3 时延区间：请求处理、线程交接与传输完成

64 KiB/C4/K1 的 **app 独立轮**，单位 µs。RTT 为该轮客户端完整 RPC 均值；其余列保留各自样本总体，不和 control 相减。

| 区间 | TCP | SEND | WRITE | READ |
|---|---:|---:|---:|---:|
| 客户端 RTT | 296.83 | 145.58 | 67.43 | 62.19 |
| server readEnd→processBegin | 6.62 | 5.13 | 6.26 | 5.83 |
| executor queue wait | 3.74 | 2.01 | 4.37 | 3.93 |
| executor run wall | 10.28 | 13.66 | 8.89 | 8.81 |
| processor decode | 2.00 | 4.42 | 3.51 | 3.38 |
| processor handler 区间 | 1.72 | 2.06 | 2.06 | 2.02 |
| processor encode | 4.26 | 1.44 | 1.21 | 1.29 |
| server processBegin→processEnd | 18.65 | 20.51 | 11.81 | 11.21 |
| server processEnd→writeBegin | 1.07 | 0.69 | 0.67 | 0.70 |
| server writeBegin→writeEnd | 12.83 | 12.67 | 11.57 | 29.68 |
| server readEnd→writeEnd | 39.16 | 39.00 | 30.31 | 47.41 |

WRITE/READ server summary 分别 8,539/9,737 个样本，processor 为 8,537/9,735；客户端 request sample 为 7,531/8,592。server summary 覆盖 server lifetime，含 warmup/drain；客户端完成窗口与样本总体不同。READ `writeBegin→writeEnd` 长于 WRITE，并不与较短客户端 RTT 冲突：READ 的源缓冲保留与 ACK/完成语义不同；该 callback 区间不是客户端到达时间，更不是设备 READ DMA 单项时间。不能将 RTT 减 server 观察区间称为网络延迟。

```cpp
// 区间边界来自 benchmark observer；执行模式是异步交接。
server_evb.receive_frame();
server_evb.enqueue_cpu_task();           // 当前 EventBase 继续其他连接/CQ
cpu_executor.wait_until_runnable();      // wait 是队列墙钟，不是 futex syscall 总时长
cpu_worker.decode();
cpu_worker.handle();
cpu_worker.encode_registered_output();  // 同步编码；不意味着普通 string 免物化
cpu_worker.dispatch_reply_to_evb();      // 异步回复；处理 observer 可能覆盖返回交接
server_evb.writeChain();                 // 同步准备/投递，不同步等待所有 CQE
server_evb.progress();                   // credit/CQE/ACK/release 在后续轮次推进
server_evb.write_completion_callback();  // 遵守本传输的 buffer ownership 合同
client_evb.decode_validate_release();
client_evb.complete_rpc();
```

定义和代码：[server observer](../../thrift/benchmark/transport_lab/server.cpp#L245)、[StageProfile](../../thrift/benchmark/transport_lab/StageProfile.h)、[SchedulingProfile](../../thrift/benchmark/transport_lab/SchedulingProfile.h)、[ThriftRequest](../../thrift/lib/cpp2/transport/core/ThriftRequest.cpp)。详细阶段行号在机器证据 `app_stages`；**不相加/相减 P99，不把 EventBase 一轮 busy/idle 或 executor 一次任务当一个 RPC 的必经独立阶段**。

小包 C64/K4 的 app 轮给出新的约束：

| 区间，µs | TCP | SEND | WRITE | READ |
|---|---:|---:|---:|---:|
| RTT | 356.02 | 817.64 | 490.48 | 519.29 |
| executor wait / run wall | 1.44 / 2.04 | 1.30 / 2.59 | 1.62 / 2.63 | 1.28 / 2.53 |
| processBegin→processEnd | 106.82 | 142.02 | 104.23 | 84.72 |
| writeBegin→writeEnd | 44.15 | 65.26 | 117.46 | 249.95 |
| EVB 每轮 busy / idle | 91.46 / 52.36 | 12.31 / 13.57 | 8.82 / 0.87 | 10.62 / 1.10 |

worker 任务只有约 2–3 µs，而较大的处理 observer 区间包含异步返回和队列交接，不能命名为 handler CPU。SEND 两端 CPU 并未持续满核，因而当前优先假设是推进时机、回复批处理/调度和空轮询成本的组合；缺少逐请求时间线时不把 800 µs 强行分完，也不简单增加 CPU worker。

2 MiB READ 的 app decode/handler/encode 为 127.46/72.44/100.65 µs，executor run 308.22 µs，server write 区间 382.94 µs，RTT 733.25 µs；SEND 对应 processor 为 152.28/77.00/103.79 µs，executor run 443.79 µs，RTT 1476.50 µs。普通对象的大块内存工作已经不可忽略。不能因为适配器 copy=0 就省略这部分 CPU/内存分析。

## 29.4 CPU 预算、轮询和真实通知行为

### 64 KiB 策略对照

| 传输/策略 | QPS | 平均 RTT µs | server/client 平均核数 | client CPU µs/RPC，近似同窗 |
|---|---:|---:|---:|---:|
| SEND adaptive/timer | 25,118 | 146.07 | 1.009 / 0.613 | 26.35 |
| SEND busy/timer | 35,199 | 99.91 | 1.426 / 0.930 | 28.38 |
| SEND event/event | 32,620 | 108.77 | 1.413 / 0.930 | 30.62 |
| WRITE adaptive/timer | 50,237 | 67.09 | 1.375 / 0.874 | 18.70 |
| WRITE busy/timer | 58,143 | 59.07 | 1.544 / 0.929 | 17.18 |
| READ adaptive/timer | 58,264 | 61.42 | 1.515 / 0.902 | 16.67 |
| READ busy/timer | 59,379 | 60.41 | 1.576 / 0.931 | 16.82 |

平均核数来自 process 首末采样，约 18 秒，含暖场/退出，不是 15 秒内严格平均；CPU/RPC 来自客户端 `getrusage` 前后邻近测量窗采样，保留 offset/read duration。control 客户端严格包围区间分别为 SEND **[22.77,26.51]**、WRITE **[17.42,18.87]**、READ **[15.57,16.83] µs/RPC**。TCP 的上界缺失，不能补成 0；server 跨主机时钟未验证，不计算客户端测量窗的 server 严格 CPU/RPC。

SEND busy 相对 adaptive/timer 吞吐 +40.1%，但 CPU/RPC +7.7%；WRITE busy 吞吐 +15.7%，CPU/RPC 反而下降约 8.1%；READ busy 只有 +1.9% 吞吐。应按连接数、消息大小和 pending 状态调节推进，不能统一宣布 busy 或 event 最优。

非事件模式的旧错误路径已有直接行为证据：以上 adaptive/timer 条件两端 `cq_event_calls=0`，与旧非零不同。Event 模式仍有百万级事件回调，这属于请求的策略；`cq_event_calls` 不是设备 IRQ 数。[新计数](../../tmp_log/20261023/0840-002#L12568)、[旧问题](24-20261022-performance-analysis.md#3-轮询收益必须和-cpu-成本一起读)

| control 生命周期，64 KiB server | SEND | WRITE | READ |
|---|---:|---:|---:|
| post calls | 631,993 | 1,061,880 | 1,724,108 |
| send WR（含适用控制/单边 WR） | 7,249,413 | 1,487,472 | 2,541,332 |
| send CQE | 631,993 | 1,061,880 | 1,724,108 |
| poll calls | 25,221,233 | 53,545,817 | 49,281,054 |
| empty polls | 24,254,022 | 51,512,759 | 46,541,152 |

实际 WR/post 分别约 11.47/1.40/1.47，不能把配置 batch16 写成所有模式均16；WRITE/READ低并发和控制依赖限制聚合。poll 空比例约 96.2%/96.2%/94.4%，但这不是等比例 CPU 可直接回收：适量空轮询换及时发现 CQ，需结合完成时延和每轮预算。READ/WRITE 的协议控制也不能仅为减少计数就删除 ownership/可见性握手。

64 B/C64/K4 SEND 的 server process 约 **0.635 核**，ThriftIO0 8.59 CPU 秒，进程观察约 22.20 秒；client约0.310核。WRITE/READ ThriftIO0 分别15.88/15.54 CPU秒，进程观察22.29/22.25秒。它们证明 owner 集中了传输工作，但**不证明 owner 在测量窗内一直满核**，更不证明整机 CPU 耗尽。线程允许 CPU 集合和独占绑核也不是一回事。

## 29.5 record 与 BPF：留下了哪些瓶颈

### 热点迁移

以下为独立 record 的 self 事件份额，分母为 perf 原报告的进程/事件，不能当线程 CPU 利用率。保留未知 libc 地址，不猜成 memcpy/malloc。

| 条件/端点 | 已打印主要 self 热点 |
|---|---|
| 64 KiB SEND server/client | `Core::progress` 4.39%/7.59%；`bondp_poll_jfc` 3.48%/4.44%；client 未解析 libc 地址 8.83% |
| 64 KiB WRITE server/client | `Core::progress` 6.95%/9.39%；client 未解析 libc 地址 18.97%、`bondp_poll_jfc`4.99% |
| 64 KiB READ server/client | `Core::progress` 6.44%/7.39%；client 未解析 libc 地址19.47%、`bondp_poll_jfc`4.74% |
| 64 B/C64/K4 WRITE client | `Core::progress`9.05%、`el0_svc`6.18%、`bondp_poll_jfc`5.49% |
| 64 B/C64/K4 SEND server | `el0_svc`3.16%、`MetadataPool::do_allocate`1.90%；worker `keepAliveAcquire`1.97% |
| TCP64 KiB server/client | `__arch_copy_to_user`16.88%/34.12% |
| TCP2 MiB server/client | `__arch_copy_to_user`11.66%/47.54%；server worker `el0_da`10.24% |
| URMA2 MiB | 多个未解析 libc 地址占主要份额，涉及 worker/client；SEND 的 `Lease::reset`也进入 Top |

[WRITE](../../tmp_log/20261023/0840-002#L24346)、[READ](../../tmp_log/20261023/0840-002#L27186)、[SEND](../../tmp_log/20261023/0840-002#L26790)、[小包 SEND](../../tmp_log/20261023/0840-002#L25788)、[TCP2 MiB](../../tmp_log/20261023/0840-002#L22871)。

旧 `retainedWriteBytes`/`pumpBulk` 的显著 Top 热点本轮未再出现在打印的前几项，符合消除扫描/重复推进的设计；**未进入 Top 不证明耗时为零**，更不能从这些百分比倒算整个补丁的吞吐贡献。`Core::progress` 是可继续审查的聚合入口，需把 CQE、RX、TX、release、回调与准备工作分清。`MetadataPool`仅约1.9%已展示份额，不能凭“malloc”关键词宣布它是当前唯一主因。

### BPF 系统调用与等待

AArch64 编号按 asm-generic ABI：441=`epoll_pwait2`、63=`read`、64=`write`、86=`timerfd_settime`、98=`futex`、172=`getpid`、178=`gettid`、206=`sendto`。这些是目标 AArch64 的编号，不套 x86 表。

64 KiB adaptive/timer 在已打印最高 calls TID 中，server `epoll_pwait2` 为 SEND149万/WRITE274万/READ242万，client149万/261万/233万；server `read`58万/74万/83万。CQ event 已为0，所以不能把所有 epoll/read 都继续归为 URMA CQ 中断。EventBase 的其他 fd、timer/release/async error、线程通知必须保留；仅靠 syscall ID 不区分 fd 用途。

64 B/C64/K4 还有另一组线索：server最高 calls TID 的 `sendto/getpid/gettid` 三项计数在 SEND 各400,931次，WRITE各约719,030次，READ各648,279次；客户端也出现同类调用。**不能由 sendto 推断 URMA payload 仍走 TCP，也不能在没有 fd/stack 的情况下命名为 EventBase 通知或 SDK 日志。** 下一轮只对这个 TID/调用链定位，核对 UMDK 日志级别和目的 fd，优先于重新采全78项。[SEND 原聚合](../../tmp_log/20261023/0840-002#L36230)

BPF 记录仅保留本轮 TID，不能把另一个 control/record 进程的线程名称直接赋给它。offcpu 的 `raw_prev_state=1` 是阻塞/休眠状态证据，可能是任务等待、定时器或正常空闲，不等同互斥锁竞争。SEND64B/C64/K4 的首个选中 client TID `71305`，runqueue `[0]`/`[1]` µs 共66,813/67,194个样本；offcpu state1 的 `[64,128)`/`[128,256)`/`[256,512)` 为11,234/11,147/8,861个。它支持“多数唤醒后排队短，仍有不少休眠等待”，不支持调度器排队是全部RTT主因。[offcpu](../../tmp_log/20261023/0840-002#L49319)

PMU 六类事件（task-clock/cycles/instructions/context-switches/migrations/page-faults）共936行均为数值、无 multiplex。64 KiB stat 的 server/client IPC：TCP1.14/1.32、SEND1.82/2.33、WRITE2.00/2.29、READ1.90/2.20。它支持工作路径差异，**不能单凭IPC断言缓存或带宽瓶颈**；没有 LLC、TLB、内存控制器、stall 事件。PMU 观察约10秒，不能除以独立15秒 control成功数得到cycles/RPC。

## 29.6 内存、调度、存储、网络的联合判断

**TCP 页处理仍是明确方向。** 2 MiB control server 在17.104秒进程观察内有4,746,863次minor fault、8.59秒system CPU；64KiB server/client分别545,845/908,920次minor fault、10.99/9.22秒system CPU。URMA64KiB对应server约1.4万–2.6万、client约2.1千次；URMA2MiB server约5.0千–5.3千次。这和record内核复制/页异常一致，但未证明全部由malloc mmap阈值造成，仍需分配器/接收缓冲消融，保留相同业务字节和校验。

全156 OS段 swap-in/out、direct/kswapd scan/steal、allocstall均为0；MemAvailable最小约server216.54GiB/client220.02GiB；主机major fault只有各一段非零、最大2。当前不支持全机内存容量压力或回收阻塞主因。PSI不存在，不能用缺失的stall分布继续扩大这一结论。

| 2 MiB/C1/K1，采样最大值 MiB | server VmRSS | client VmRSS | server PSS | client PSS | 每端 HugetlbPages |
|---|---:|---:|---:|---:|---:|
| TCP | 39.48 | 23.09 | 34.98 | 18.97 | 0 |
| SEND | 44.57 | 27.35 | 40.48 | 22.83 | 70 |
| WRITE | 45.68 | 25.86 | 41.08 | 21.61 | 130 |
| READ | 45.68 | 25.84 | 40.54 | 21.61 | 130 |

不同指标最大值不一定同时发生，不能相加为峰值；HugeTLB不在普通RSS/PSS里，注册池预留仍有真实容量代价。大页在server node1/client node0，普通4KiB页另有server node3/client node2；不由页分布证明设备最近NUMA或所有访问本地。[OS READ](../../tmp_log/20261023/0840-002#L20861)、[SEND](../../tmp_log/20261023/0840-002#L21077)

所列URMA control条件 `copied_tx_bytes=copied_rx_bytes=0`、`pool_misses=0`、`remote_credit_stalls=0`，只证明适配器计数范围内没有staging/这些失配；普通对象解码、编码写入与元数据成本仍在。`registration_calls`是Core生命周期标记，不代替SDK调用探针。54池实验必须独立打印`process_pool_snapshot`注册/import计数，不能从这个标记推断注册在热路径，也不能由支持共享池推断本轮使用了它。

**存储不是已证实的RPC数据瓶颈。** server全部control进程`read_bytes/write_bytes`为0；client read为0，write最多32,768bytes。主机磁盘有写入，包含采集器及其他进程；dm、分区、底层盘不可相加，不把主机diskstats自动归给RPC。客户端9段存在一次或多次smaps读取error，同时都有有效smaps样本；保留这种采样生命周期缺口，而非删掉整段或补零。

**网络需要区分主机IP接口与UB。** TCP2MiB的server enp43s0在17.105秒主机窗RX/TX约6.947/6.934GB，约3.25/3.24Gbit/s每方向；没有链路速率上限和设备端口证据，不称链路饱和。全矩阵server/client各只有一个窗口`RetransSegs=1`，TCPTimeouts全0，不支持持续重传解释大幅差距。URMA主机IP接口主要看到控制/SSH等流量，不可据`/proc/net/dev`推算UB带宽或断言没有数据传输。IRQ当前不可用，也不据CQ软件计数更改IRQ affinity。

## 29.7 本轮工程优化和必须保留的约束

| 证据/候选 | 工程决策 | 验收要求或未直接修改的原因 |
|---|---|---|
| Core::progress仍占主要Top，poll/回调次数高 | 本轮把每次推进的16项Completion局部数组改为常驻scratch；嵌套重入使用独立scratch，保留工作预算 | 本地软件/微基准与目标RPC收益分别记录；乱序、部分接受、重入、失败和不确定DMA不能破坏外层完成批次 |
| IOBuf元数据分配/lease归还 | 本轮MetadataPool把Holder/Block合为预分配槽，减少一次分配/回收链 | 保留CPUworker归还、注册lease寿命、严格模式失败和自由链发布；份额较小，不能承诺端到端巨大增益 |
| 64B K4退化且SEND平均CPU低 | 优化同owner的推进/通知合并；针对adaptive预算和I/O线程分配做对照 | 不以全局busy掩盖错误休眠，不以扩大超时/池容量隐藏漏唤醒；以RTT、CPU/RPC、延迟尾部及公平性共同验收 |
| sendto/getpid/gettid高频 | 增加定向fd/stack/日志级别证据 | 目前不能证明来源；贸然删除通知、关闭所有错误日志或改SDK默认会引入可观测性/正确性风险 |
| 2MiB普通对象工作与未知libc热点 | 先补符号，并执行现有allocator阈值对照 | 不把未解析地址命名为memcpy；普通string物化涉及北向类型合同，不能改handler少生成字节来获得“优化” |
| TCP复制/缺页 | 同业务量对照allocator、接收IOBuf与输出缓冲复用 | 比较faults、system CPU、RSS/PSS及RTT；没有证据直接归到一个malloc构造点 |
| 批post/选择性CQE | 已有真实批量与CQE减少，按协议排序域继续验证 | 不为增大批次延迟孤立请求；批尾signal、本地完成/远端ACK和SDK长期计量合同不能跳过 |
| SDK CQ锁、MetadataPool原子 | 保留并发保护 | SDK恢复线程可删除Jetty并清理CQ；CPUworker可归还IOBuf元数据。单EVB owner不等于全系统无并发 |
| IRQ scalar解析及BPF身份覆盖 | 本轮兼容ARM64 `/proc/interrupts` 的 `Err` 单值行，输出partial原因；identity扩展至BPF两层 | Linux v6.6 ARM64源码输出 `Err`，旧仅识别ERR/MIS是已确认兼容缺陷；本批未打印partial原因，尚不能认定它就是目标失败根因 |
| 全局共享CQ、零序列化普通对象 | 不从当前热点直接改为默认 | 共享CQ需错误隔离/完成路由合同；免反序列化需北向类型、可变性与lease寿命设计，当前证据不足以替换现有RPC语义 |
| 池/短连接/网状拓扑 | 只读补打印54项数值后量化，不先重跑 | 两台主机不证明N×N整体容量；连接ready时间也不等于首RPC或SDK各阶段耗时 |

ARM64标量行的参考实现为Linux v6.6 [`arch_show_interrupts`](https://github.com/torvalds/linux/blob/v6.6/arch/arm64/kernel/smp.c)，当前端点的自定义内核仍需对照真实读取原因；系统调用编号也须使用该端点的AArch64 ABI，不能因perf工具版本不同就换成其他架构映射。

本轮新源码修改与本地测试由[当前状态](CURRENT_STATE.md)、[结构化状态](engineering-status.json)记录；当前29章的目标数据始终对应上面的制品。**本轮为此新写的C++优化不能借这批旧制品数据宣称已获收益。** 进程池、选择性CQE、SDK并发与零拷贝边界详见[第26章](26-current-flow-and-load-model.md)、[第27章](27-reusable-urma-adapter-design.md)、[第28章](28-app-on-urma-performance-method.md)。

## 29.8 下一轮缩小范围，补的都是影响决策的证据

1. **不重跑553项。** 先用新增的 `saved_supplement.py` 只读打印已有54项池结果和首个control双端IRQ状态/原因；它复用 `connection_pool_lab.py` 的真实分析，包含setup/close分布、contexts/registration/import/cache/prepared、进程内存和第一轮/最后三轮，省略范围显式报告。SDK阶段时间未采的项目仍标未知。
2. **新二进制定向验收。** 按[第19章当前入口](19-performance-diagnostics-workflow.md)，使用 `focused_workflow.py` 从已保存计划精确选取业务条件：默认hotpath为TCP/SEND/WRITE/READ ×（64B/C1/K1、64B/C64/K4、64KiB/C4/K1），共12点；每点control3重复、app/record各1，共60轮，暖场+测量业务时间下界17分钟，建链/退出/解码/采集另计。C1用于防止批量/预算优化牺牲孤立请求。large为2MiB的4传输点，iobuf为64KiB echo_cpu/echo_evb的8点，均显式选择；不默认给每个case加BPF/stat。
3. **一次实验只验证一个主要假设。** 新工具可显式选择 `--polls-per-turn 8,32,64`，只生成URMA预算变体，TCP每点保留一次并将预算纳入条件身份；默认不改策略。adaptive/busy、I/O线程1/2、allocator阈值分开；已有IO144/allocator48矩阵作为第二级，不和传输新代码/内核变更混在同一归因里。记录顺序和两端制品、内核/boot、allowed CPU/NUMA、allocator及SDK实际库身份。
4. **先保存对照再开采样。** 本轮layer相对control的QPS变化：app中位−0.34%，stat−0.65%，record−0.67%，BPF-syscalls−6.59%（24/78下降超10%，最差−24.28%），offcpu−0.81%。这些包含运行波动，不能全当profiler纯开销；足以说明BPF吞吐不能替代无采样性能。
5. **需要才补细分。** 对小包sendto和定时器调用，打印同一BPF进程的comm/fd/stack与SDK日志配置；对2MiB未知libc保留原DSO/build-ID、解析准确符号；对IRQ读取失败只打印source状态/原因和有界原始头尾；UB设备端口必须用实际版本工具。不得反复重采业务来尝试修复离线符号。
6. **验收同时看正确性、RTT、CPU和资源。** 保留error/timeout/取消、回压/部分提交、close/quarantine、适配器copy、注册/import、PSS/HugeTLB；无法取得严格同窗时保留CPU上下界/未知。跨主机monotonic不相减，不能通过两端时钟相近来假定已同步。

离线可复现解析，不连接测试机，也不覆盖输入：

```bash
python3 -B tools/fbthrift-lab/campaign_terminal_analysis.py \
  tmp_log/20261023/0837-001 tmp_log/20261023/0840-002 \
  --previous tmp_log/20261022/1215-002 \
  --output /tmp/20261023-performance-summary.json
```

`columns`定义是表解释的依据，`null`保持未提供/不可计算。来源SHA256、唯一run数、采样/打印界限和旧轮关联均保留在输出；输出路径已存在时拒绝覆盖。[解析器](../../tools/fbthrift-lab/campaign_terminal_analysis.py)
