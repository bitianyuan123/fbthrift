# 34. F.2实测：组合优化、通知退役与下一步定向验证

证据：[1400-013](../../tmp_log/20261023/1400-013)、[1405-014](../../tmp_log/20261023/1405-014)。只读取终端记录，没有连接目标或重新执行负载。
[业务/阶段复现](evidence/20261023-f2-performance.json)保留每个run、窗口、参数、原文行号和源SHA256；[OS/record/退役复现](evidence/20261023-f2-os.json)独立保存系统证据。旧D/wire结论见[31章](31-20261023-poll-wire-retirement-analysis.md)，不能合并成同一组重复。

**F.2的采集完成，资源退役验收仍未通过。** SEND四类负载的吞吐中位提高3.29%–3.56%，其中三类三重复范围不重叠；也有WRITE小包C1退化和READ多连接波动。此次是组合修改、顺序before/after，不能将结果拆分为owner-turn或RX合链各自收益。下一步停止全量采集，先验六个退役条件，再展开已有七个record条件。

后续1500已完成G轮：server六条件资源回收、client缺终态等待，busy对照揭示吞吐/CPU取舍，当前结论见[35章](35-20261023-g-retirement-and-timer.md)。本章保留F.2当时版本的失败与测量。

## 34.1 完成度与制品身份

根目录：`/home/bty/fbthrift_diag/owner-rx-retire-RVaAs3uZ`。

| 子目录 | 实际执行 | 状态/打印 |
|---|---:|---|
| before | 16条件×3 control =48 | completed；全部选择节退出0，结束行4384 |
| functional | 22 v2 +7 v3 +2大块SEND =31 | 全部passed，无missing run，行9521–9524 |
| retirement | SEND/WRITE/READ ×pause0/20ms =6 | RPC执行/身份/池打印通过；资源回收另判，行9579 |
| after | 48 control +16 app +16 record =80 | completed；32个record端点decode valid，结束行17182 |
| 1405旧OS补打印 | D末23 +wire-before12 | 35条原件重打印，不是新实验；退出0，行147 |

本批新执行总计165；record和app是独立运行，不是额外的control重复。1400构建阶段还打印了多行格式的本机TCP smoke JSON，不将其中单独的`{`误判为损坏的JSONL性能记录。复现脚本按完整workflow边界解析并保留原始行号。

| 身份 | before | retirement/after |
|---|---|---|
| server SHA256 | `cfd1f45760ce16d15752dcaf19f758d8a6d5601acbb43a2ca6c2eab48bc53394` | `381a8cc4d73922432dfd131a8376e64302744034f67dfb492a10b190274dd27f` |
| client SHA256 | `98f8e93d28c4d756744592df4adce317712f73dc29184face6b7c2be76a01eb6` | `48411eb6ec2fc5c071d8672f689954bfe63b8b426ffb13824994944b12428c7b` |
| server checkout | `89bd640bf3`，尚未构建 | `89bd640bf3`，已构建部署 |
| 两端内核 | `6.6.0-666.0.7.138.oe2403sp3.aarch64+` | 相同 |

本轮server boot为`7dae4b14-c8cf-43a5-a108-8e9601164ee6`，client为`e6d72766-dfdb-4510-8595-a7ea3845eafb`，before/after内部相同，均不同于旧D/wire。源码checkout、二进制、运行库内容与boot是不同身份；本批没有证明目标SDK共享库与本地UMDK源码完全一致。[before身份](../../tmp_log/20261023/1400-013#L319)、[after身份](../../tmp_log/20261023/1400-013#L10114)

## 34.2 吞吐、时延与CPU代价

负载均为`serialize_cpu`闭环异步请求；C是客户端总在途上限，K是连接数。策略adaptive/timer、poll预算8、batch16/signal16、serialize_copy保持不变。三重复control，每轮预热2秒、测量15秒。表中QPS和P99均为三次run各自统计的中位，P99是桶上界，未合并请求分布。

| payload/C/K | 模式 | QPS before → after | 变化 | 范围重叠 | after RTT均值/P99，µs |
|---|---|---:|---:|---|---:|
| 64B/1/1 | TCP | 16,587 →17,512 | +5.58% | 是 | 56.734 /63.487 |
| 同上 | SEND | 46,081 →47,712 | +3.54% | 否 | 19.712 /22.015 |
| 同上 | WRITE | 38,229 →37,397 | −2.18% | 否 | 24.786 /34.815 |
| 同上 | READ | 37,060 →38,155 | +2.95% | 否 | 24.320 /31.487 |
| 64B/64/4 | TCP | 165,535 →168,594 | +1.85% | 否 | 348.709 /434.175 |
| 同上 | SEND | 73,002 →75,406 | +3.29% | 是 | 792.019 /1081.343 |
| 同上 | WRITE | 115,879 →120,232 | +3.76% | 否 | 467.128 /712.703 |
| 同上 | READ | 110,785 →107,993 | −2.52% | 是 | 528.971 /770.047 |
| 64KiB/4/1 | TCP | 13,402 →13,968 | +4.22% | 是 | 283.279 /372.735 |
| 同上 | SEND | 25,852 →26,772 | +3.56% | 否 | 137.675 /176.127 |
| 同上 | WRITE | 50,842 →52,488 | +3.24% | 否 | 64.250 /77.823 |
| 同上 | READ | 57,742 →58,222 | +0.83% | 是 | 61.384 /76.799 |
| 2MiB/1/1 | TCP | 186.87 →185.80 | −0.57% | 否 | 5380.129 /5636.095 |
| 同上 | SEND | 660.80 →683.00 | +3.36% | 否 | 1418.459 /1785.855 |
| 同上 | WRITE | 1361.33 →1359.07 | −0.17% | 是 | 733.596 /1032.191 |
| 同上 | READ | 1351.67 →1353.87 | +0.16% | 是 | 736.443 /827.391 |

SEND的client近似同窗CPU成本，按四类负载依次为21.580→20.843、5.178→5.062、25.550→25.072、543.201→528.288µs/RPC。吞吐增加并伴随CPU/请求下降，支持组合修改减少了部分工作；K4的范围仍重叠、P99未改善。TCP也发生变化，三重复区间不是置信区间，不能称全部差异都由补丁造成。

WRITE C1的QPS退化必须保留，虽然client CPU/RPC从23.226降到22.518µs，RTT仍变长；这说明“CPU/请求减少”不保证关键路径更短。READ K4范围重叠且有较快单轮，不据中位−2.52%直接回滚所有修改。2MiB WRITE/READ变化接近零，当前组合没有继续改善这两条路径的可确认吞吐。

## 34.3 时延分解：业务CPU、回复边界与传输完成分开

以下来自after独立app轮，单位µs；不能与另一control轮作逐项减法，也不能把executor与processor区间相加。阶段总体包含各自warmup/drain，未按跨机请求ID配对。[计量定义](../../thrift/benchmark/transport_lab/measurement-reference.md#服务端阶段计时)

| 2MiB/C1/K1，均值 | TCP | SEND | WRITE | READ |
|---|---:|---:|---:|---:|
| client完整测量RTT | 5374.681 | 1427.901 | 732.631 | 730.230 |
| processor decode | 458.430 | 151.049 | 127.204 | 128.993 |
| processor handler区间 | 501.215 | 75.229 | 73.597 | 71.480 |
| processor encode | 532.993 | 101.622 | 101.460 | 98.147 |
| executor wait | 6.904 | 4.777 | 4.120 | 4.104 |
| executor run wall | 1523.354 | 425.390 | 311.117 | 306.048 |
| server writeBegin→writeEnd | 516.775 | 133.437 | 135.790 | 382.700 |
| processor样本数 | 31 | 115 | 231 | 231 |

普通string物化、handler输出构造、序列化写入仍占成本。注册输出与movable RX删除的是staging搬运，不会删除这些业务字节。READ的server write完成区间约383µs，WRITE约136µs，而client RTT相当；READ ACK/源寿命边界仍不能当作客户端额外RTT。少量样本、不同抽样总体及桶精度都需要保留，不能从表中求“网络剩余耗时”。

小包C64/K4的processor handler约1µs，executor wait约1.2–1.8µs、run wall约1.9–2.6µs；server `processBegin→processEnd`却约81–136µs。`processEnd`是Thrift回复边界，wall时间包含适用的交接/等待，不是纯handler CPU。SEND app RTT约812µs，不能用不足3µs的worker区间说明RPC只消耗3µs，也不能把所有差额叫网络时延。[observer实现](../../thrift/benchmark/transport_lab/server.cpp#L245)、[Thrift回复边界](../../thrift/lib/cpp2/transport/core/ThriftRequest.cpp)

## 34.4 系统瓶颈：多连接timer与大块对象路径

### 多连接SEND没有表现为整个进程CPU饱和

after control的SEND64B/C64/K4，server/client生命周期平均约0.619/0.308核。最忙client TID CPU约6.17秒，server IO约8.45秒；对应runqueue等待中位只有0.429/0.530毫秒。三个server worker各约1.71–1.72秒CPU。生命周期窗约20秒，不把这些累计量直接除15秒请求数。相比之下，SEND C1客户端约0.926核。

现有计数已直接观察到timer退避和唤醒迟到，不需要再采一轮全景来证明它们存在：

| SEND client，三次control范围 | C1/K1 | C64/K4 |
|---|---:|---:|
| timer_waits | 5,620–5,820 | 491,403–510,767 |
| 累计请求timer时长 | 69.72–72.91ms | 45.33–46.46s |
| 每次请求平均时长 | 约12µs | 88.76–94.54µs |
| timer实际唤醒迟到均值 | 2.27–2.43µs | 13.98–14.23µs |

K4 server平均请求73.83–75.92µs、迟到19.37–21.06µs。四连接的timer可重叠且会取消；累计请求时长不是实际睡眠时间，迟到总量也不能加到RPC RTT。K4 client约12.0M次poll中约11.9M空poll，说明仍有大量检查；低CPU占用与空poll多可以同时成立。软件CQ event/arm及remote-credit-stall为0，不能将瓶颈命名为CQ中断或信用耗尽。

新record只显示Top4线程×Top3符号：SEND server IO self以`el0_svc`/vDSO入口为主，client有`bondp_poll_jfc`；READ有`Core::pumpBulk`。children的EventBase覆盖率说明调用归属，不能等同“阻塞占比”。缺具体系统调用/用户调用栈，尚不能把`el0_svc`直接命名为sleep。源码只按本次CQE进展和active窗口决定退避，未接RPC在途量；新write会取消timer并续调度，没有已证实的丢唤醒缺陷。K4约15 WR/post的突发可能使CQ空隙超过active窗口，属于待证伪解释。[策略](../../thrift/transport/urmalab/PollingPolicy.h#L148)、[本地工作续调度](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp#L657)。下一步固定budget8，仅SEND64B/C64/K4做adaptive/timer与busy各3次control；不把默认poll预算盲目改大。

### 内存、调度与I/O

本轮192个control端点OS段无预算省略。两端MemTotal分别为267,721,555,968/267,721,486,336字节，在before/after内固定；MemAvailable均非0，host HugeTLB均17.578125GiB。与旧异常批次相比已重启，不能将Available恢复归功于owner/RX补丁。

pswpin/pswpout、direct/kswapd scan、TCPTimeouts均0；RetransSegs每端点观察窗最多1。没有证据把全局swap/reclaim或大量TCP重传作为本轮主瓶颈。PSI仍`not_found`，未提供UB端口retry/congestion或JFC到CEQ的归属。已打印control TID中最大runqueue累计等待24.677ms，不再出现旧D已见的秒级IO线程等待；线程节仍为Top16，部分server省略3条线程，不能推论所有未打印线程。仍不代表机器独占、无NUMA或频率干扰。

TCP 2MiB server minor fault中位4,753,037，SEND/WRITE/READ约5,364/5,571/5,115；TCP server system CPU约8.43秒，URMA约0.65–1.25秒。TCP大块普通分配/触页与复制路径仍应单独研究，不能将未解析libc地址直接叫`memcpy`，也不能通过删业务内容获得虚假收益。process read_bytes均0，write_bytes最高32KiB；没有RPC磁盘IO主瓶颈证据。所有数字保留各自观察窗。

## 34.5 退役没有通过：从CQ推进收敛到通知积压

六个条件共12端点全部满足：

```text
retire_completions = 0
retire_attempts = retire_wait_calls = retire_wait_events
               = retire_notify_fd_ready
               = retire_blocked_notification_empty
retire_wait_empty/again/interrupted/errors = 0
retire_notify_fd_empty/errors = 0
```

例如SEND/pause0 client各计数为2444，20个窗口仍在用、16个quarantine；不同快照stage不能相减推导精确在途资源数。[源记录](../../tmp_log/20261023/1400-013#L9561)

89bd使通知ACK后能继续CQ/flush，但目标每次wait成功只返回1，随后FD仍ready，资源没有到达可删除条件。本地UMDK `adcf6e5c...` 的bonding wait每个ready物理JFCE只取一个事件，支持有积压的解释；目标SDK同版尚未证明，持续产生新通知也没有排除。不能把这次失败重新写成“只有外部引用未释放”。

本轮修改[NativeProvider](../../thrift/transport/urmalab/NativeProvider.cpp#L1176)的冷退役路径，保留[Core退役服务](../../thrift/transport/urmalab/Core.cpp)的公平推进：

```cpp
for (size_t batch = 0; batch < 16; ++batch) {
  result = wait_and_ack_up_to_16_events();
  if (unrecoverable_error) return retain_for_retry;
  if (result <= 0 || !jfce_is_readable()) break;
}
poll_cq_bounded();
flush_jetty_bounded();
// 仍需要peer proof、CQ/flush完成及独立最终FD判空。
if (!safe_to_delete()) return retain_for_retry;
delete_in_dependency_order();
```

此前每provider每服务轮只wait一次，服务轮间休眠2ms；新代码允许一次处理最多16个SDK批次，不再强制每条历史通知都跨一次服务休眠。按SDK调用数限额，不能依赖“本次返回少于请求值”就认定为空。循环不arm/post，热`consumeEvents()`仍只调用一次；FD错误、retryable返回或持续ready不被当作DMA安全证明。N个待退役provider每服务轮最多16×N次wait，冷路径CPU可能增加；quota不保证单次SDK调用时长，也不是固定时间片保证。

[本地验证](validation/20261023-retirement-notification-quota.json)：Native优化构建（RelWithDebInfo）与ASAN/UBSAN各2/2；35个单条返回的积压按16+16+3三轮处理且每轮CQ/flush推进；257个积压仍能让另一provider完成。恢复旧quota1及放大至32的变异均被回归拒绝。**新修改尚未目标验收，不能宣称退役已经修好。**

## 34.6 优化选择和停止全量采集的条件

| 问题 | 本轮处理 | 下一项证据/不直接修改的原因 |
|---|---|---|
| 通知每轮只消耗一条，资源不回收 | 已实现有界多批drain | 原6退役条件先验；失败只追退出通知，不再跑完整F.2 |
| SEND逐片完成/lease工作 | 89bd组合在多数SEND点有约3.5%改善 | 2个SEND record展开；未做单项消融，不能各自记功 |
| K4 timer退避和交接 | 已有计数/迟到证据，增加精确条件选择工具 | 先展开4个K4 record；保留8，不将低CPU直接解释为硬件带宽不足 |
| WRITE C1退化、READ K4波动 | 保留全部样本和CPU/时延取舍 | 稳定环境下只复验该条件，不能用全局开关“修”所有模式 |
| TCP大包分配/触页/未知libc | 展开1个已有TCP大包record | 未确认具体allocator调用栈，不更换全局allocator默认 |
| OS缺项 | 1405已补齐35个旧投影；新版核心/网络预算生效 | 不再重复D90/旧meminfo；PSI与UB未采字段保留未知 |
| SDK通用性 | 修正源码集成头路径，增加独立消费者示例 | C++源码可复用不等于Redis即插即用，详见[33章](33-generic-sdk-redis-review.md) |

下一步按[19章G](19-performance-diagnostics-workflow.md)执行：一次目标构建/功能验收，六个退役条件；已有record只选K4四传输、SEND64KiB/2MiB和TCP2MiB，共七个条件。退役验收后，timer假设只做6次control，不追加新record/stat/BPF。构建详细日志留目标，成功只打印概览；每个record输出设128KiB预算。预算不足必须显式失败并只补该run，不静默省略。不再打印全部OS表、不重新采perf-stat/BPF全矩阵。

三个完成层次分别记录：`capture complete`表示任务收尾；`evidence complete`表示本问题所需字段有效；`resource safe`表示真实退役和容量恢复。当前第一项通过，旧OS缺项已修复，第三项仍待新六条件验收。稳定候选的长稳、更多连接和故障恢复验收保留为后续范围，不能用这六个短测代替。

离线复现业务分析：

```bash
python3 -B docs/fbthrift-analysis/validation/20261023-f2-performance/reproduce.py \
  --output /tmp/20261023-f2-performance.json
```
