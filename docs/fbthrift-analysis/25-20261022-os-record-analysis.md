# 2026-10-22：补齐 OS 与 record 后的性能分析

本报告把 [1356-004](../../tmp_log/20261022/1356-004) 与 [24 章](24-20261022-performance-analysis.md) 的 control/app/perf-stat/BPF 对齐。新日志是**已有采集结果的打印**：第 22 行的 `d86692588e...` 是独立报告工具版本，不是这批 benchmark 的构建版本，也没有产生优化后的吞吐样本。目标环境目前不可用，新增代码只能记为本地实现/验证，不能记为双机性能收益。

新证据将两个问题定位得更具体：64 B/C64/K4 的服务端 `Core::retainedWriteBytes()` 占进程采样事件的 **30.68%–35.89%**；TCP 2 MiB 同时出现用户态页故障处理、页管理和 socket 到用户缓冲区复制热点。OS 数据不支持把后一问题解释为整机内存不足、交换或直接回收。

原始数字和行号保存在 [139,701 字节的结构化证据](evidence/20261022-os-record-summary.json)。解析入口为 [os_record_analysis.py](../../tools/fbthrift-lab/os_record_analysis.py)：OS 通过完整 control `run_id` 关联；record 通过所有已打印条件字段匹配，不用矩阵序号、线程号或报告工具 HEAD 代替身份。

## 1. 证据覆盖与当前仍然缺失的内容

| 层 | 已返回的内容 | 可用边界 |
|---|---|---|
| control/app/perf-stat | 78 条件 × 3 个独立 run，共 234；stat 为 936 个事件值 | 每条件每层一次；层间不能混合平均，不能给出稳定收益置信区间 |
| OS | 78 个 control × 双端 = 156 个进程身份段；0 proc.jsonl 读取截断、0 读取错误 | server 进程窗 17.031–18.888 秒，client 16.534–18.608 秒；不是严格 15 秒业务窗；内含的旧 IRQ 子记录仍截断 |
| 新 record | 原索引 5–77 共 73 个 run，146 端点 decode valid、TID coverage valid | 99 Hz、`cycles:P`、10 秒独立 profiler 窗口，单端 94–1608 样本；短热点只能作为候选定位 |
| record 文本 | 292 张 self/children 表全部 parsed、0 源读取截断、0 无效行、报告 lost=0 | 每端选 4 TID、每 TID 3 符号；未打印调用链。完整源表被读到不等于全部符号已回传 |
| 符号质量 | self 表 33,117 行，其中 5,790 行为未解析地址；children 101,688 行，其中 20,316 行未解析 | 这是**行数**，不是未知 CPU 时间比例；146 端点仍 `symbol_quality:not_assessed`，不能称符号完整 |
| 原 record 索引 0–4 | 前序日志有 5 次旧原件再解码回显；旧首项有局部 self/children | 新日志只补 5–77，不包含旧 5 项全部扩展热点；例如 READ 2 MiB 在旧索引 2，不能假造它的 record 热点 |
| BPF | syscall/offcpu 各 78 个服务端聚合已打印 | 客户端 156 端点未采集的问题没有因本次打印而消失 |
| OS 缺项 | 全部段 PSI `not_found`，IRQ `partial` 且无明细记录 | 未采集不等于压力为零或没有中断；没有 UB 端口计数、内存带宽、cache miss/stall 或设备 NUMA 距离 |

OS 两次 stdout 预算自适应扩大只是输出分页，最终 `os` 与 `record-supplement` 都有 section/end，退出码均为 0；不需要因初始 `budget_limited` 再跑负载。1356 日志 SHA256 为 `43653bc71aa1826a897b9af69ae14ef965d12b822f258bb6b30bcad9beeb7bea`。此前 server/client 二进制 SHA256 与层间相同的证据见 [24 章第 1 节](24-20261022-performance-analysis.md#1-本次数据能够覆盖什么)。

`perf_tid_share` 从 rounded self 百分比累加，某 client 得到 100.01% 是舍入，不是超过一个 CPU。`Children` 代表累计调用路径份额，不能与 Self 相加。未解析 libc 的 `0x99cf0/0x99cf8` 目前保留原地址，不能凭偏移猜成 memcpy/memset 再统计占比。

## 2. 负载模型与性能表现

本批是闭环请求：客户端在全局 `inflight=C` 上限内持续补请求，连接数为 `K`，不是每连接 C。默认客户端 1 个 I/O 线程、服务端 1 个 I/O 线程与 3 个 CPU worker；`*_evb` 在 I/O 线程完成 handler，`*_cpu` 经 CPU executor 异步交接。`echo_*` 使用 IOBuf 字段，`serialize_*` 使用普通 string 字段；不能将两者差异解释为仅有“是否序列化”。[handler 实现](../../thrift/benchmark/transport_lab/server.cpp)、[负载与连接实现](../../thrift/benchmark/transport_lab/client.cpp)、[benchmark 合同](../../thrift/benchmark/transport_lab/measurement-reference.md)

### 2.1 控制组的三个主要区间

以下是旧二进制、无 profiler 的 control，`serialize_cpu / adaptive+timer / batch16 / signal16`。平均 RTT 单位为 µs；一次测量不能代替重复验证。

| 条件 | TCP QPS / RTT | SEND QPS / RTT | WRITE_IMM QPS / RTT | READ QPS / RTT |
|---|---:|---:|---:|---:|
| 64 B / C64 / K4 | 166,515 / 353.529 | 69,029 / 905.976 | 74,783 / 819.639 | 68,315 / 883.194 |
| 64 KiB / C4 / K1 | 13,885 / 284.375 | 14,283 / 261.694 | 37,960 / 84.540 | 34,736 / 97.635 |
| 2 MiB / C1 / K1 | 184 / 5426.009 | 663 / 1443.518 | 1365 / 725.635 | 1561 / 630.060 |

小包 K4 当前首先受软件推进与计量扫描影响，不能用大包优势概括全部 RPC。大包 WRITE/READ 的收益明确，但 TCP 的页处理和拷贝成本影响比值；不能把整个比值称为硬件网络加速。C1 大包也未测出系统的最大吞吐或链路带宽上限。

64 B/C16 的 K1→K4，TCP QPS 基本持平，SEND/WRITE/READ 分别下降 36.45%/42.72%/44.82%；C64/K4 仍有同一服务端 I/O 线程主要工作集。线程扩展对照应保留这个问题，同时先消除无用扫描，避免仅通过增加核数掩盖每 RPC 的多余工作。

### 2.2 同为 64 KiB/C4/K1，字段类型与执行位置的代价不同

| handler / 字段 | TCP QPS / RTT µs | SEND | WRITE_IMM | READ |
|---|---:|---:|---:|---:|
| `echo_evb` / IOBuf | 5,394 / 726.66 | 23,037 / 159.08 | 58,755 / 59.06 | 43,891 / 80.16 |
| `echo_cpu` / IOBuf | 3,712 / 1071.31 | 15,079 / 249.50 | 44,458 / 76.28 | 39,789 / 90.66 |
| `serialize_evb` / string | 12,905 / 305.82 | 17,589 / 208.03 | 39,510 / 87.03 | 32,948 / 104.95 |
| `serialize_cpu` / string | 13,885 / 284.38 | 14,283 / 261.69 | 37,960 / 84.54 | 34,736 / 97.63 |

这里 `iobuf_mode=serialize_copy`，源字段与生成代码、chain 结构、接收碎片、普通对象物化都不同。TCP 的 `echo_*` 显著慢于 string 变体，record 同时定位 allocator/chain 候选：`echo_evb` server/client `malloc` self 为 17.25%/14.42%；`echo_cpu` client `malloc` 15.48%、`IOBuf::computeChainDataLength` 8.67%，三个 server worker `malloc` 分别为 7.74%、5.70%、5.68%。它支持检查碎片/IOBuf 元数据、接收容量与分配复用，但没有完整调用链，尚不能把所有 malloc 归入某个构造点。[echo_evb record](../../tmp_log/20261022/1356-004#L2741)、[echo_cpu record](../../tmp_log/20261022/1356-004#L4203)

## 3. 时延拆解：同步计算、异步交接与传输完成

应用阶段由 `StageProfile`、`SchedulingProfile`、`TServerObserver` 分别采样，属于不同总体。下面保留独立 app run 的含义，不把均值或 P99 强行拼成一次请求。源码边界与完整数值见 [24 章第 2.3 节](24-20261022-performance-analysis.md#23-64-kibc4k1writeread-的应用阶段与线程交接)。

```cpp
// 服务端 receive → reply；每个线程内部同步推进，箭头处为异步交接。
EventBase:  consume_CQE_or_socket_data(); parse_Rocket();
            enqueue_CPU_request();              // 返回事件循环
CPU worker: wait_in_executor();                  // 非 EventBase 阻塞
            decode_string_or_IOBuf();
            handler(); encode_into_reply();
            dispatch_reply_to_EventBase();       // 回复排队，不等待网络完成
EventBase:  check_backpressure_and_pending_bytes();
            post_send_or_write_or_read_control();
            // 等待 credit / CQE / 协议推进期间继续处理其他事件。
            on_write_complete();
client EVB: receive_reply(); decode(); finish_request();
```

| app 平均墙钟区间 µs | WRITE 64 KiB/C4/K1 | READ 64 KiB/C4/K1 | SEND 64 B/C64/K4 |
|---|---:|---:|---:|
| CPU executor wait | 4.622 | 4.700 | 1.923 |
| CPU executor run_wall | 8.781 | 8.526 | 2.454 |
| 编解码：pre_read→post_read / pre_write→post_write | 3.432 / 1.217 | 3.308 / 1.220 | 参见原 app 页 |
| server process_begin→process_end | 19.131 | 16.451 | 337.856 |
| server write_begin→write_end | 22.447 | 50.400 | 578.274 |
| server read_end→write_end | 48.852 | 73.902 | 不与其他总体拼接 |
| EventBase 每次 busy_wall | 5.998 | 4.397 | 441.029 |

READ 与 WRITE 的编解码/executor 区间接近，写完成区间差异较大；它包含 offer/pull/ACK、回压和完成回调，不能等同 `urma_read` 的 DMA 延迟。高并发小包的 executor 短、EVB 忙段长，新 record 又显示 EVB 内扫描占比高，因此当前证据支持优先减少 I/O 线程工作，而非默认加 CPU worker。

需要逐次 WR post→CQE、CQE→write callback、worker→EVB queue 的同 ID 时间戳才能进一步量化。当前粗区间仍不足以区分远端等待与本端排队；`client_RTT - server_read_to_write` 不是网络耗时，因为样本总体、两端时钟和客户端本地处理均不同。

## 4. record 将软件热点定位到具体函数

### 4.1 小包多连接：背压字节查询本身成为热点

| `serialize_cpu` 64 B/C64/K4 | server ThriftIO0 self 事件份额 | `Core::retainedWriteBytes()` self | record run |
|---|---:|---:|---|
| SEND | 76.32% | 32.22% | `0047-f0754b10ff` |
| WRITE_IMM | 78.42% | 35.89% | `0030-4d61107eac` |
| READ | 77.02% | 30.68% | `0064-9967dd29bf` |

这些是进程 `cycles:P` 的报告分母。它们与 control 中 ThriftIO0 接近一个核、worker 各约 0.1 核的观察一致；不同 run 的比例不能相乘或相减。旧实现每次查询遍历全部 `operations_` 和每项预分配的 `parts`，**包括未活跃的容量**；该 C64 条件 `max_writes=128, max_parts=272`，一次查询每连接检查 34,816 个 part。Rocket 背压查询处于事件循环，连接数/容量放大查询工作。更新使用 owner 线程维护的精确 retained slot 计数，将查询改为 O(1)，释放路径保持 lease/DMA 完成条件，不以逻辑已发送字节替代仍持有的注册内存。[SEND 原值](../../tmp_log/20261022/1356-004#L4509)、[WRITE 原值](../../tmp_log/20261022/1356-004#L2853)、[READ 原值](../../tmp_log/20261022/1356-004#L6213)、[Core 实现](../../thrift/transport/urmalab/Core.cpp)

```cpp
// 语义示意；actual lease changes 驱动计数，不能在 CQE 前按已提交减掉。
onPartRetained() { retained_slots += 1; }
onPartReleasedAfterSafetyChecks() { retained_slots -= 1; }
size_t retainedWriteBytes() const {
  return (retained_slots + size_t(bool(fin_lease))) * slot_stride;
}
// fail/cancel/close、回调重入、Unposted 回滚都必须维护同一不变量。
```

### 4.2 WRITE/READ：推进函数与 CQ 存储

标准 `serialize_cpu / 64 KiB / C4 / K1 / adaptive+timer` 的 WRITE server/client `Core::pumpBulk()` self 为 11.06%/14.59%，READ 为 12.70%/19.25%；`Core::progress()` 同样进入热点。READ 2 MiB 的 record 不在新 73 条内，不从其他负载外推具体份额。[WRITE](../../tmp_log/20261022/1356-004#L3055)、[READ](../../tmp_log/20261022/1356-004#L5914)

提交游标、预分配 WR scratch、复用 CQ storage 已在前轮实现，新日志仍采样旧二进制，因此不能用这些热点说修复无效，也不能说修复已经消除热点。`pumpBulk()` 内不同分支的边际成本需要新编译版本 record；目前可以审查明确的全槽/全操作重复扫描，不能凭函数份额删除正确性检查。

### 4.3 SEND：通知处理与内核 CPU

SEND 64 KiB 和 2 MiB 的 top self 继续出现 `el0_svc`、`__slab_free`、`ep_start_scan/ep_done_scan`、`uburma_jfe_poll`、`uburma_read_jfe_event`。与 1310 的百万级 epoll/ioctl 以及 `cq_arm_calls=0` 但 `cq_event_calls>0` 相互印证。这里已明确的修复是非 event 策略不注册 CQ fd，以及 event 策略批量 wait/ACK；没有证据支持去掉 async error/release watcher。[SEND 2 MiB record](../../tmp_log/20261022/1356-004#L5407)、[通知路径与 BPF](24-20261022-performance-analysis.md#4-syscalloffcpu-与旧-cpu-样本)

## 5. CPU、内存、调度、I/O 与网络的联合解释

### 5.1 TCP 2 MiB：页处理和复制，不是整机缺内存

| 独立 record 的位置 | 符号 | self 事件份额 |
|---|---|---:|
| server ThriftIO0 | `__arch_copy_to_user` | 11.99% |
| server ThriftIO0 | `__check_object_size.part.0` | 5.59% |
| server ThriftIO0 | `__skb_datagram_iter` | 4.57% |
| server ThriftSrv.N1 | `el0_da` | 6.00% |
| server ThriftSrv.N1 | `folio_batch_move_lru` | 3.95% |
| client 主 I/O 线程 | `__arch_copy_to_user` | 21.07% |
| client 主 I/O 线程 | `skb_attempt_defer_free` | 10.64% |

同条件 control 服务端 17.041 秒观察有 4,712,271 次 minor fault、8.51 秒 system CPU、major fault=0；独立 stat 又有 2,743,296 次 page-faults。OS 补充显示所有 156 段的 swap-in/out、direct/kswapd scan、steal 和 allocstall 都为 0；server/client MemAvailable 最低约 203.84/210.33 GiB，整机各约 249.33 GiB。观察支持页首次触及/映射回收与数据复制是重要成本，**没有证明 mmap/munmap 是唯一原因**，也没有证据支持全机内存容量瓶颈。[record](../../tmp_log/20261022/1356-004#L1557)、[TCP OS](../../tmp_log/20261022/1356-004#L111)

普通 string 反序列化和响应 `string::assign`、TCP 接收 IOBuf 与输出 IOBuf 都可能贡献分配/触页。应同时比较 allocator 复用阈值、接收缓冲容量、IOBuf 分配与拷贝；保留完全相同的字段值/响应校验。不能用不同 handler 或去掉数据生成来“优化”这一基线。现有 glibc mmap8MiB/trim16MiB 对照是候选，必须看实际 allocator 身份及 faults、system CPU、RSS/PSS 一起变化。

### 5.2 注册内存：必须把 HugeTLB 与普通 RSS 分开

以下是同一 control 条件不同采样指标的最大值，**最大值不保证同一时刻，不能直接求和当峰值**。Linux `stat` RSS、`status.VmRSS` 与 `smaps_rollup.Rss` 是不同来源，24 章中的 proc RSS 不应由本表回填覆盖。

| 2 MiB/C1/K1 | server VmRSS max MiB | client VmRSS max MiB | server PSS max MiB | 每端 Private_Hugetlb max MiB |
|---|---:|---:|---:|---:|
| TCP | 39.54 | 23.11 | 35.09 | 0 |
| SEND | 44.62 | 26.93 | 40.06 | 70 |
| WRITE_IMM | 46.00 | 25.86 | 41.44 | 130 |
| READ | 45.98 | 25.86 | 41.44 | 130 |

因此“URMA 进程只有约 40 MiB”并不成立：预注册 HugeTLB 映射不在普通 RSS/PSS 口径里。在 63 个 URMA 条件中都观察到实际 Private_Hugetlb；15 个 TCP 条件为 0。2 MiB SEND 的映射为 35 个 2 MiB 页，WRITE/READ 为 65 个。池化以空闲容量换取热路径不注册，这是可见的资源代价，下一轮的进程级 pool/连接复用要比较 **总注册字节、活跃/空闲块、连接数、import 数和 PSS/HugeTLB**，而不只比较 RSS。[READ OS](../../tmp_log/20261022/1356-004#L51)、[SEND OS](../../tmp_log/20261022/1356-004#L267)、[WRITE OS](../../tmp_log/20261022/1356-004#L283)

NUMA 页型保持分开：2 MiB 大页全部打印在 server node1/client node0；普通 4 KiB 页还有 server node3/client node2。它支持大页落在计划节点，但不知道页的实际访问者、远端访问比例或 UB 设备所在节点，不能称全部内存本地或拓扑最优。不能对“每种页型的最大页数”跨时刻相加再当真实驻留峰值。

### 5.3 调度与同步

现有线程 CPU 和 app 区间显示 I/O owner 较忙，CPU worker 的单任务等待/执行短；BPF 的 futex/offcpu 不自动意味着锁竞争。`ThrottledLifoSem::try_wait_until` 的 top self 既可来自 executor 等待，也可能包括同步工作；需要配合进入等待的调用链与 offcpu state。绑核是允许 CPU 集合，stat 中仍存在 migration，不能把它写成每线程固定独占核心。

当前没有 cache-miss、内存控制器带宽、互连流量或 stall 事件；只有 cycles/instructions 不能判定“内存带宽饱和”或“缓存抖动是主因”。跨线程 lease 归还和 EventBase 交接是真实成本，但其发布顺序是正确性条件：不能为减少原子操作而允许 DMA 未完成、漏唤醒或提前复用。

### 5.4 存储与网络

server 全部 control 的进程 `read_bytes/write_bytes` 差值为 0；client `read_bytes` 为 0、`write_bytes` 最大 24,576。主机磁盘仍有写入和某段 `dm-0 io_ms=5120`，分区/dm/底层盘不可叠加，也不能归到 RPC 数据路径。采集器在保存大量 proc 文本，OS 原件本批累计被读取约 3.25 GB，主机计数包含诊断及其他进程；只根据磁盘 busy 归因网络 RPC 阻塞不成立。

TCP 2 MiB 的 server `enp43s0` 在约 17.041 秒主机窗内 RX/TX 为 6,912,283,494 / 6,883,734,079 bytes，约每方向 3.24/3.23 Gbit/s；是主机接口速率，含协议及其他流量，未提供网卡速率上限，不能宣布链路饱和。该条件两端 retrans/timeout 为 0。整个 78 条件仅 server TCP64KiB/C16/K4 有一次 `RetransSegs`，client 全零；因此不支持用持续重传解释主要性能差距。

URMA 大包窗口中 `enp43s0` 只有约 20 MB 的一向流量，且 `ipourma*` 无计数增长。它不表示 URMA 没有传数据，也不能据此计算 UB 带宽。数据可经用户态/设备路径绕开 `/proc/net/dev`，SSH/采集流量又会进入主机接口；需要 UB 实际端口统计区分。

## 6. 优化决策与不能跳过的条件

| 瓶颈 / 优化 | 当前工程动作 | 目标验收与未直接扩大修改的原因 |
|---|---|---|
| retained 字节查询全量扫描 | 改为精确增量计数，查询 O(1) | 多连接、部分接受、失败、重入、FIN、DMA/远端 ACK 的寿命必须一致；目标应使该函数 self 明显下降，同时不能提前回收注册块 |
| `finish()` 重扫已完成 part 前缀 | 本轮增加 `nextIncompletePart` 完成游标 | 只有连续 successful/completed 前缀推进；乱序/失败不能跳过前项，也不能按“已见最后 CQE”释放全部数据 |
| READ offer 重叠检查全量扫 | 本轮利用已排序、互不重叠区间，二分定位后只检查前驱/后继 | 新 offer 边界、相邻不重叠、乱序和重复范围都须验收；vector 插入移动仍存在，不宣称所有 READ 操作为 O(1) |
| 推进期间重复 `scheduleProgress()` | 本轮用 `progressRequested_` 合并已经消费的工作，保留最后一次 progress 之后的重入请求 | 最后 buffer callback 可写入 Unposted 操作，不能丢下一轮 retry；CQ/RX release/错误 watcher 仍保留 |
| `writeChain()` 重复遍历 IOBuf 链 | 本轮把长度、非空段数和 registered ownership 检查合为一次元数据遍历 | 后续移交 lease/实际复制仍按需要遍历；不改变严格零复制、ReleaseIOBuf callback 和借用输入语义 |
| 不必要 CQ 通知与频繁 ACK | 前轮已按策略订阅、合并 wait/ACK | 新日志是改前制品；下一次检查 busy/adaptive+timer CQ event=0、事件策略不丢通知和全部故障路径 |
| pumpBulk/pump 重复遍历/临时存储 | 前轮提交游标、WR/CQ 存储复用；继续审查有据可改的全槽扫描 | 保留 provider 不确定接受后禁止重发、选择性 CQE 的本地完成边界和 READ/WRITE 协议寿命 |
| TCP 大包与 IOBuf allocator 热点 | 已有显式 glibc 阈值对照；接收缓冲/IOBuf 元数据复用尚未修改 | malloc 调用链未展开，不能将全部分配归到一个构造点；缺目标验证，且更大保留内存需 PSS/HugeTLB 预算。不能改负载对象语义来降低数据处理量 |
| K4 单 owner 工作集中 | 保留 client/server I/O 线程 1/2 独立对照 | 先减少冗余工作再评估增加线程；CPU worker 等待短，不默认翻倍 worker |
| 调整 SDK 锁 / lease 原子 | 不绕过 SDK 并发和发布规则 | shared context、bonding 恢复线程和 CPU worker release 均可能并发；只证明单 EVB owner 不足以无锁化整个 SDK |
| 零复制普通 string、免序列化 | 本轮不宣称支持 | 普通 string 物化与 IOBuf view 合同不同；直接借用 RX 内存涉及北向类型、可变性、校验和 lease 生命周期。不能仅替换 allocator 达成 |
| 共享 CQ、增加内存池默认容量 | 不凭热点总份额强行改默认 | 需定义跨连接 CQE 路由/错误隔离；更大 pool 的具体驻留代价已可见。池实验的命中/建链分项尚未展开，不以扩容量掩盖扫描或释放错误 |
| 设备带宽与 IRQ 优化 | 保留采集缺口 | 当前 IRQ 无明细、UB 端口未采，不能无证据改 IRQ affinity 或驱动参数；环境恢复后按设备实际工具回传 |

本轮 Core 三项与 adapter 两项分别见 [Core.cpp](../../thrift/transport/urmalab/Core.cpp)、[UrmaAsyncTransport.cpp](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)。其中 getter 有直接 record 份额证据，其余局部消除重复工作由代码路径支持，不能冒充已分别测得收益。

IRQ 缺口同时落地修复：[collect.py](../../tools/fbthrift-lab/collect.py) 不再保存 1 MiB 原文前缀，
改为有界逐行完整读取、稀疏保存每 IRQ 的逐 CPU 计数。零项可省略，但 CPU 列和零值语义保留，
因此一个 CPU 的计数下降不能被另一个 CPU 的增长掩盖。读取超限或错误仍为不完整，
[os_terminal.py](../../tools/fbthrift-lab/os_terminal.py) 拒绝生成该段 IRQ 差分，兼容旧格式。
这减少重复零字段的存储，不消除 procfs 读取及解析成本；旧截断数据不能恢复。
具体上限和终端 4096 身份/前 16 输出限制见[工具说明](../../tools/fbthrift-lab/README.md)。

本地[可复现 getter 微基准](validation/20261022-core-getter/README.md)固定一个 held slot，
GCC 14/O2、每组 100,000 次×5，容量 64×32 时中位数从 1650.7 ns 降至 1.86546 ns；
另覆盖 8×8、256×64。它证明查询成本不再随空闲容量线性增长，不代表目标 ARM/UB RPC 的加速比例，
也不是上表实际 128×272 条件的实测。构建、回归及 sanitizer 记录见[本轮验证](validation/20261022-os-record-optimization.json)。

SDK 无锁化的具体限制来自本地 UMDK 源码：`src/urma/lib/urma/bond/bondp_failback.c` 的恢复路径异步 `urma_delete_jetty(old_jetty)`，`udma_u_jetty.c` 进而调用 `udma_u_clean_jfc()`；后者和 `udma_u_poll_jfc()` 使用同一 CQ 锁。仅证明应用 EVB 单 owner 不能排除这个并发者。目标安装库与本地 UMDK 的精确版本还需核对，不能直接修改 SDK `lock_free` 默认。`MetadataPool` 的 IOBuf 最后引用可由 CPU worker 释放，元数据回收不是纯 EVB 线程私有；不移除它的原子发布与寿命保护。

“环境不可用”限制的是硬件验证，不限制本地的正确性修复。工程实现、测试列表与源码身份由 [CURRENT_STATE](CURRENT_STATE.md) 和 [engineering-status.json](engineering-status.json) 记录；本文不把本地测试时间作为 RPC 加速证据。

## 7. 后续工作采用现有证据，不重复补齐已经打印的页

1356 已经完成 OS 和新 73 record 的读取，1215/1310/1356 组合足以建立上述诊断。环境不可用期间继续源码审查、实现、离线分析和本地故障/回压/寿命测试。环境恢复后执行 [下一步指南](19-performance-diagnostics-workflow.md)：

1. 先核对两端制品 hash、bpftrace 与 allocator 身份，确认使用包含本轮计数/扫描优化的新构建。
2. 使用相同 workload，重点 control 至少三次重复；记录执行顺序，不声称当前入口自动随机化。重点为 64 B/C16 的 K1/K4、64 B/C64/K4、64 KiB/C4 的传输/轮询、2 MiB/C1；首轮 78 条件单次用于功能与覆盖，之后按指南独立重复对照。
3. 独立采 app/stat/record/BPF，不把 profiler 开销混进 control；新 record 针对 retainedWriteBytes、pumpBulk、TCP allocator/page-fault 路径扩大符号/线程和调用链输出。
4. 双端 BPF 都应实际启动，旧客户端缺口不能通过改状态补判；分别查看 epoll/ioctl/futex、mmap/munmap/brk/madvise 和 offcpu/runqueue。
5. 打印业务有效性、分布/CPU、transport、OS、profile 和退出状态；任何优化同时比较吞吐、P99、CPU/RPC、故障/回压、注册内存与驻留，不能只报 QPS。

离线重新生成本报告对应证据只需读本仓库日志，不连接测试机：

```bash
python3 -B tools/fbthrift-lab/os_record_analysis.py \
  tmp_log/20261022/1356-004 \
  --previous tmp_log/20261022/1215-002 tmp_log/20261022/1310-003 \
  --output /tmp/fbthrift-os-record-new-summary.json
```

输出必须是新文件；解析器拒绝覆盖。窗口字典保留两端本地 monotonic ns，`null` 表示未打印而非零；每个 top self 值保留原 DSO、符号、样本数、TID 与来源行。
