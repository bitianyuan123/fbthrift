# 11. 本机 TCP 实测：并发、线程、时延与 OS 计数

测试日期：2026-10-20。首批 63 轮真实 fbthrift Rocket/TCP 运行，包括 50 轮闭环、6 轮开环、7 轮独立诊断。所有轮次都通过客户端 transport、服务端实际连接 transport 和退出状态检查；测量 cohort 共完成 25,033,372 个成功 RPC，error、timeout、cancelled 均为 0。开环另有客户端丢弃到达，见后表，不能省略。之后修复 executor 采样器并独立补测 1 轮，见 11.9；共 64 轮，版本与统计分开保存。

数据支持以下判断：

- `noop_evb` 与 `noop_cpu` 在 C=1 时分别为 38.24k 和 21.35k RPC/s，P99 分别为 41.47µs 和 71.68µs。CPU 分派及返回 IO 线程的路径值得分析，但两种路径的全部差值不能直接命名为一次 futex 开销。
- `echo_cpu/64B` 的闭环吞吐从 C=1 的 20.43k 增至 C=256 的 197.53k RPC/s，同时 P99 从 77.82µs 增至 1.43ms。增加在途请求提高了吞吐，也增加了请求等待。
- `echo_cpu/64KiB` 从 C=64 到 C=256，吞吐从 46.01k 降至 35.95k RPC/s，P99 从 2.02ms 增至 9.18ms。IO 线程接近持续占用一个 CPU，且出现大量 minor faults，下一步需要单独分析这个大包场景。
- 64B 开环在计划 257k arrivals/s 时实际完成 232.85k / 246.38k RPC/s，高于闭环 C=256 的结果。因此 197.53k 不是已证实的服务端容量上限。
- 组件内采样已经覆盖请求时间戳、处理器编码/解码、EventBase、逐线程 CPU、perf 和 BPF。首批 ResourcePools 诊断的 executor 直方图为空；修复独立抽样序号和实际池覆盖记录后，补测得到 14,034 个任务样本，不能将旧空直方图当成没有排队。

这些结果来自同一台 4 vCPU 虚拟机的 loopback。它们用于验证测量工程和提出可检验的性能假设，不代表鲲鹏、物理网卡或 URMA 的性能。

## 11.1 软件与测量边界

| 项目 | 实际配置 |
|---|---|
| fbthrift 基础版本 | `ed498f3ec3500706322fe761a69513d72a8e9a70`，含本次工作区修改 |
| 实际链接 Folly | `c517b06a4bfc8ff1fdb0b27557ed0cba560ef3e3`，路径 `.build-fbthrift-lab/deps/folly` |
| 编译 | Clang 19.1.7，记录的请求参数 `-O2 -g1 -DNDEBUG -fno-omit-frame-pointer`，逐翻译单元以 `compile_commands.json` 为准 |
| OS | Debian，Linux `6.12.95+deb13-amd64`，glibc 2.41；软件包快照记录精确修订 |
| CPU / NUMA | x86_64 KVM，4 vCPU，guest 1 NUMA node；本轮未绑核 |
| 地址 / 连接 | `127.0.0.1:19390`，1 条长连接 |
| 工作线程 | server 1 IO + 配置 1 CPU worker；client 1 IO |
| 实际执行器 | ResourcePools 开启，日志为 6 pools；实际活动线程包括 `ThriftIO0`、`ThriftSrv.N0`；pool 数不是线程数 |
| 闭环 | 5 个业务 case × C={1,4,16,64,256} × 2 repeat；每轮 warmup 500ms、measure 2s |
| 开环 | `echo_cpu/64B`，C 上限 256，138k/198k/257k arrivals/s 各 2 repeat；warmup 1s、measure 4s |
| 诊断 | `echo_cpu/64B`，C=16 的 app/stat/record/syscalls/offcpu，C=256 的 stat/record；每轮 measure 10s |
| 采样 | 闭环 TServerObserver 和客户端 request 抽样均为 1/1000；`/proc` 500ms；诊断 observer/processor 为 1/100 |
| payload 验证 | 性能轮逐字节校验关闭，功能测试另行验证 |
| 预加载库 | `/etc/ld.so.preload` 为 `/lib/x86_64-linux-gnu/libonion.so`，已随每轮元数据保存 |

[原 63 轮构建清单](/root/redis_dev/.build-fbthrift-lab/measured-version/build-manifest.json)、
[原构建完成记录及二进制 hash](/root/redis_dev/.build-fbthrift-lab/measured-version/completed-build.json)、
[原源码状态](/root/redis_dev/.build-fbthrift-lab/measured-version/source-state.json)、
[保存的二进制/补丁校验记录](/root/redis_dev/.build-fbthrift-lab/measured-version/preserved.json)、
[环境快照](/root/redis_dev/.build-fbthrift-lab/results/host-environment.json)
与逐轮 `server-host.json` / `client-host.json` 一并保留。分析不能把工作区另一份 `/root/redis_dev/folly` 的版本误认为实际依赖版本。

`measured-version` 同时保留原 server/client 二进制、工作区补丁、`server.cpp`、
`SchedulingProfile.h` 和功能测试源码。后续仅修改诊断采样器的构建与补测单独记录，
不重写这 63 轮的制品身份，也不混入闭环图表。

闭环 C=256 是后补的独立矩阵，未与最初 40 轮交错随机；每个矩阵内部均保留随机顺序和重复序号。每点只有两次 2s 测量，以下不构造置信区间，也不据单个点反常排序作硬件结论。

```python
# 吞吐：完成发生在测量窗口内，不把 drain 的成功数计入分子。
qps = window.success / ((window.end_ns - window.begin_ns) / 1e9)

# 延迟：闭环按实际发起时间、开环按计划到达时间选择 cohort；
# 在 drain 结束后结算该 cohort 的成功/错误/超时。
latency_ns = completion_ns - actual_start_ns

# 同配置重复：合并原始直方图的计数，不能平均 P99。
merged_bucket[upper_bound] = sum(run_bucket.get(upper_bound, 0) for run in repeats)
merged_qps = sum(run.success) / sum(run.measure_seconds)
```

直方图为 `log2_64_subbuckets_ns`，只输出非零桶。分析器按完整已知桶定义验证上界并合并稀疏桶；表中的分位数是 nearest-rank 对应桶的上界，非精确单请求时间。原先要求各轮非零桶列表完全相同的归并已修复，并重新分析全部数据；原件没有修改。见 [Histogram.h](../../thrift/benchmark/transport_lab/Histogram.h) 和 [analyze.py](../../tools/fbthrift-lab/analyze.py)。

## 11.2 闭环：吞吐提高与时延代价

![真实闭环并发–吞吐和并发–P99](figures/local-tcp/tcp-concurrency.png)

图中圆点为两轮合并值，叉号为每轮实测值；不绘制统计置信区间。可下载 [SVG](figures/local-tcp/tcp-concurrency.svg)、[PDF](figures/local-tcp/tcp-concurrency.pdf) 和 [50 轮 CSV](figures/local-tcp/closed-loop-runs.csv)。

| case | C=1 QPS | C=4 QPS | C=16 QPS | C=64 QPS | C=256 QPS |
|---|---:|---:|---:|---:|---:|
| noop EVB | 38,239.8 | 105,668.0 | 177,407.5 | 235,168.0 | 249,471.0 |
| noop CPU | 21,354.8 | 71,731.8 | 134,377.5 | 189,888.0 | 208,320.0 |
| echo CPU 64B | 20,432.0 | 68,443.0 | 127,201.0 | 181,536.0 | 197,528.0 |
| echo CPU 1KiB | 20,161.5 | 64,699.0 | 120,187.2 | 145,691.8 | 217,760.2 |
| echo CPU 64KiB | 11,945.8 | 29,139.0 | 41,123.5 | 46,011.5 | 35,946.0 |

| case | C=1 P99 µs | C=4 P99 µs | C=16 P99 µs | C=64 P99 µs | C=256 P99 µs |
|---|---:|---:|---:|---:|---:|
| noop EVB | 41.471 | 54.783 | 118.783 | 294.911 | 991.231 |
| noop CPU | 71.679 | 86.015 | 196.607 | 434.175 | 1327.103 |
| echo CPU 64B | 77.823 | 93.183 | 208.895 | 450.559 | 1425.407 |
| echo CPU 1KiB | 78.847 | 96.255 | 198.655 | 548.863 | 1654.783 |
| echo CPU 64KiB | 118.783 | 198.655 | 589.823 | 2015.231 | 9175.039 |

`noop_evb` 的业务在 IO EventBase 执行，`noop_cpu` 经过 CPU 执行器。在 C=1 时路径差异很明显。C 增大后，批量处理、工作交接和唤醒频率都可能改变。不能把这两条完整 RPC 路径相减后直接当成锁、futex 或 eventfd 的单项成本。

64B 从 C=64 到 C=256，吞吐增加约 8.8%，P99 增加约 3.16 倍。该区间适合继续验证批处理和排队代价。1KiB 的 C=256 吞吐高于同并发 64B，且服务端 CPU 消耗也更高；两轮短测试不足以得出“大请求天然更快”的结论。需要在固定核、相同执行频率环境、交错顺序和更长稳态下复核。

64KiB 在 C=64 两轮分别为 49,896.5 / 42,126.5 QPS，C=256 两轮为 37,153.0 / 34,739.0 QPS，重复间差异不能隐藏在平均值中。C=256 的 IO 线程约消耗 2.49/2.50 CPU 秒，而其 `/proc` 观察窗口约 2.5 秒；CPU worker 为 0.61/0.60 秒。这是 IO 线程压力的证据，不是物理网卡带宽耗尽的证据。

## 11.3 开环：计划到达、实际发起与丢弃

发生器保持绝对到达时间表，每次 timerfd 回调最多处理 64 个已到期到达；无可用请求槽时在客户端计 `dropped_inflight`，不会向服务端发请求。代码见 [client.cpp:482](../../thrift/benchmark/transport_lab/client.cpp#L482)。

```cpp
scheduled(k) = warmup_begin + floor(k * 1'000'000'000 / rate_rps);
if (free_request_slots.empty()) {
  ++dropped_inflight;            // Client admission; server did not receive it.
} else {
  actual_start = now();
  submit_rpc();
}
assert(scheduled == attempt + dropped_inflight + dropped_generator_late);
generator_lag = actual_start - scheduled;
scheduled_latency = completion - scheduled;
```

| 计划 arrivals/s | repeat | 成功完成/s | dropped_inflight / 计划数 | generator_late | 实际发起→完成 P99 µs | 计划到达→完成 P99 µs | 发生器 lag P99 µs |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 138,000 | 1 | 137,761.5 | 955 / 552,000 | 0 | 344.063 | 368.639 | 29.951 |
| 138,000 | 2 | 137,522.8 | 1,914 / 552,000 | 1 | 892.927 | 950.271 | 35.839 |
| 198,000 | 1 | 193,635.5 | 17,463 / 792,000 | 0 | 1654.783 | 1818.623 | 219.135 |
| 198,000 | 2 | 194,704.0 | 13,179 / 792,000 | 1 | 1474.559 | 1589.247 | 172.031 |
| 257,000 | 1 | 246,377.0 | 42,355 / 1,028,000 | 0 | 1228.799 | 1327.103 | 186.367 |
| 257,000 | 2 | 232,847.3 | 96,618 / 1,028,000 | 5 | 1425.407 | 1589.247 | 206.847 |

repeat 表示同速率按实际运行顺序排列，两轮不相邻。以上三个分位数来自不同变量，不能用两个 P99 相减求第三个。`generator_lag` 只覆盖已接受的 attempt，丢弃的到达没有成功延迟，须与分位数一起展示。

即使 138k arrivals/s 也有 0.17% / 0.35% 的 `dropped_inflight`。这是客户端 256 在途槽和实际调度/完成时序共同作用的现象，不能写成服务端拒绝率。257k 时客户端 CPU 为约 0.998 / 0.996 个核；138k 时也约占一个核。定时发生器成本已经需要独立归账，后续双机应增加发生器线程/客户端分片、保留每分片计划时间，并测试更大在途容量。

257k 的实际吞吐高于闭环观察峰值，且 P99 并不随计划速率严格单调。到达模式、完成驱动的补发、批处理和发生器自身 CPU 路径均发生变化。当前测量不能把 `load_fraction=1.0` 解释为硬件容量的 100%；它只是选取速率时使用的闭环参考点。

## 11.4 组件内时序与已有采样

`tcp-app/0000-5148abd29c` 为 echo CPU 64B、C=16、10s 测量，完成吞吐 126,091.5 RPC/s，客户端 P99 为 167.935µs。下面是实际源码事件名，不把一个 wall 区间直接称为 CPU 执行时间。

```mermaid
sequenceDiagram
    participant C as Client EventBase
    participant I as Server ThriftIO0
    participant P as Server ThriftSrv.N0
    C->>C: actual_start；编码、Rocket 排队
    C->>I: TCP 写入/读取；Rocket 完整请求 readEnd
    I->>P: ResourcePool 入队；异步交接
    P->>P: processBegin；preRead → postRead
    P->>P: handler；size pass；初始 IOBuf 分配
    P->>P: preWrite → postWrite；序列化
    P->>I: 响应交回 EventBase
    I->>I: processEnd；writeBegin；批次/传输发送
    I-->>C: writeEnd 对应本地发送完成回调；客户端读取响应
    C->>C: 解码；completion_ns；闭环补发下一请求
```

示意中的 `writeEnd` 不是对端应用已收到响应，也不表示 NIC DMA 完成。CPU 方法的 `processBegin` 在实际任务执行时重设，参见 [RequestTask.h:57](../../thrift/lib/cpp2/async/processor/RequestTask.h#L57)；具体 ResourcePools 入口还参见 [AsyncProcessorHelper.cpp](../../thrift/lib/cpp2/async/AsyncProcessorHelper.cpp)。时间戳汇总见 [server.cpp:178](../../thrift/benchmark/transport_lab/server.cpp#L178)。

| 事件区间 | 样本数 | mean µs | P50 µs | P99 µs | 解释 |
|---|---:|---:|---:|---:|---|
| readEnd→processBegin | 13,911 | 9.143 | 7.999 | 23.039 | 已可能包含排队、调度交接，非纯队列锁时间 |
| processBegin→processEnd | 13,911 | 24.927 | 22.783 | 48.127 | 处理到响应返回 IO 线程的 wall 区间 |
| processEnd→writeBegin | 13,911 | 1.068 | 0.935 | 2.623 | 准备写入区间 |
| writeBegin→writeEnd | 13,911 | 15.775 | 15.359 | 28.927 | 本地发送回调区间，含批处理/等待 |
| readEnd→writeEnd | 13,911 | 50.913 | 47.615 | 94.207 | 服务端已有时间戳覆盖的总区间 |
| preRead→postRead | 13,910 | 0.171 | 0.161 | 0.451 | 被 processor hook 包围的解码区间 |
| postRead→preWrite | 13,910 | 0.577 | 0.567 | 2.207 | handler、响应构造、size pass、初始分配等 |
| preWrite→postWrite | 13,910 | 0.131 | 0.129 | 0.303 | 编码写入，不含初始分配或网络发送 |

processor 采样 context pool misses=0、records_dropped=0、invalid_timestamps=0；server timestamp 无非法值。EventBase 有 2,248 个循环样本，busy P50/P99 为 28.159/67.583µs，idle 为 1.007/62.463µs，原始输入精度为 1µs。busy wall time 不等于线程 CPU 时间。

这轮 13,910 条 processor 原始样本的 `read_tid=write_tid=2046130`，与 `/proc` 中 `ThriftSrv.N0` 一致；编码、解码的线程归属有实际 TID 证据。请求返回 EventBase 后设置 `processEnd` 的实现见 [ThriftRequest.cpp:345](../../thrift/lib/cpp2/transport/core/ThriftRequest.cpp#L345)。

这三组采样分别来自 TServerObserver、processor hook 和 EventBaseObserver，不是同一批请求，也不等于客户端测量窗口。不能把各行 P99 相加，不能将 `client_P99-server_P99` 称为网络延迟。即使少数四个连续阶段的均值在同一采样集合上能作算术核对，也不能据此把独立 processor/executor 样本再叠加。

原轮次 `executor_summary.cpu_observer_installed=true`，但 `wait_ns.count=run_wall_ns.count=0`。它只说明成功给一个 executor 安装了 observer，未证明采样器输出覆盖实际执行的任务。该缺口已在 11.9 的独立修复版本中补齐，原轮次空数据保留。完整 RequestPile 排队和同一 RPC 的线程交接仍须在出入队处记录请求关联 ID；不能用补测的 task 分布替代旧轮次缺失数据。

`preWrite()` 发生在 `serializedResponseBodySizeZC()`、首块 IOBuf 分配之后，见 [GeneratedAsyncProcessorBase.h:270](../../thrift/lib/cpp2/async/processor/GeneratedAsyncProcessorBase.h#L270)。因此 0.131µs 不是“完整响应序列化总成本”。这也说明 URMA 预注册工厂的收益不能只从该编码直方图判断。

## 11.5 CPU、调度与同步：perf/BPF 的实际证据

诊断轮分开执行；它们启用了更密集的应用采样，不能直接混入上面的闭环基线。perf/BPF 持续约 8s，RPC 测量为 10s，`/proc` 又覆盖各自 first/last snapshot。三种分母不相同。

| 诊断 | C | 成功 RPC/s | 原始目录 |
|---|---:|---:|---|
| 应用事件 | 16 | 126,091.5 | `tcp-app/0000-5148abd29c` |
| perf stat | 16 | 75,979.6 | `tcp-perf-stat/0000-6e29de62fc` |
| perf record | 16 | 113,221.5 | `tcp-perf-record/0000-eca10cc69e` |
| BPF syscalls | 16 | 124,392.9 | `tcp-bpf-syscalls/0000-ca55d97262` |
| BPF offcpu | 16 | 126,221.5 | `tcp-bpf-offcpu/0000-1ea531d01e` |
| perf stat | 256 | 189,510.6 | `tcp-high-perf-stat/0000-00aad1c60e` |
| perf record | 256 | 187,013.2 | `tcp-high-perf-record/0000-60b8b403c8` |

所有目录前缀为 [/root/redis_dev/.build-fbthrift-lab/results](/root/redis_dev/.build-fbthrift-lab/results)。没有逐轮配对的无 profiler 对照，不将上述 QPS 差值包装成采样扰动百分比。

perf stat 两轮的 7 个事件均正常计数，time_running=100%。服务端结果：

| 指标 | C=16 | C=256 |
|---|---:|---:|
| task-clock | 8,338.60ms | 8,357.27ms |
| context-switches | 95,069 | 14,369 |
| instructions/cycle | 1.29 | 1.68 |
| cycles/task-clock，归一化 cycle 速率 | 1.345×10⁹/s | 2.787×10⁹/s |

最后一行在 VM 上的 PMU 口径尚未验证，不能写成已测得真实主频变化。未绑核、运行轮次不同、perf 与 RPC 窗口不对齐，也不能据此计算精确 cycles/RPC 或将吞吐变化全部归因于并发。实际观察是 context switch 显著减少，任务在用户态连续执行的比例增加。

perf record 两轮分别为 1,989 / 1,958 个样本，`Total Lost Samples=0`，保存了按 TID 拆分的报告和原始 perf.data：

| self cycles 权重 | C=16 | C=256 |
|---|---:|---:|
| `ThriftIO0` | 68.26% | 60.60% |
| `ThriftSrv.N0` | 31.48% | 39.19% |
| kernel self | 19.27% | 3.84% |
| clock_gettime 相关 self | 6.55% | 9.71% |
| malloc + cfree self | 3.94% | 4.47% |
| RequestContext 成员函数 self | 3.75% | 5.15% |

这里都是 self 权重；不能将 children 栈百分比重复求和，也不能把 `ThrottledLifoSem::try_wait_until` 的 CPU 采样占比解释成阻塞 wall time。C=16 的 IO/CPU 线程在约 11s `/proc` 窗口内分别消耗 7.72/3.83 CPU 秒，C=256 为 7.13/4.68 秒；不能仅凭 IO self 权重高就声称其已用满一核。对应轮的平均 RPC wall latency 从 130.94µs 增至 1148.17µs，吞吐提高同时伴随等待增长。

BPF offcpu 按实际 `sched_switch/format` 确认 `preempt_mask=256`：`prev_state=0` 的 R 和 `prev_state=256` 的 R+ 都作为仍可运行的切出。格式文件、hash、解析结果已随轮次保存，无法识别格式时工具会禁用该项归因而不假定掩码。

- IO TID 2047089 的 state=1 睡眠区间 62,963 次，其中 61,641 次落在 32–64µs。
- CPU TID 2047090 的 state=1 睡眠区间 64,575 次，其中 62,358 次落在 64–128µs。
- runqueue 小于 2µs 的比例，IO 为 62,679/63,311=99.00%，CPU 为 63,996/64,872=98.65%。

这轮主要显示睡眠和通知等待，没有显示普遍的长 runqueue 等待。`offcpu = 睡眠 + 唤醒后待调度` 的区间与 runqueue 重叠，不能把两张直方图相加。采集结束时残留 `@out/@enter` 是未配对事件，保留边界截断信息。

BPF syscalls 的 IO TID 2046872 有 epoll_wait 154,339 次、sendmsg 93,001 次、recvfrom 61,472 次、futex 75,157 次；CPU TID 2046873 有 futex 73,752 次、write 61,336 次。CPU futex 60,614 次落在 64–128µs 桶。这与 IO 等事件、CPU 等工作且存在跨线程通知的实现相符。当前没有 FD、errno 或用户栈，不能将所有 write/read 都归到 eventfd，也不能将 31,665 次负 read 返回判成 RPC 失败；该轮 RPC error/timeout 均为 0。

## 11.6 内存、IO 与网络

客户端 `getrusage(RUSAGE_SELF)` 保存了测量边界读数前后的单调时间；按成功完成数归一化时显式保留边界误差。闭环 64B 的客户端 CPU/RPC 从 C=1 的 14.62/15.09µs 降到 C=256 的 2.03/1.99µs。这包含发送、接收、编码/解码、完成回调和驱动自身记账，不等于纯 TCP 成本。

服务端 `/proc` 为 500ms 采样，分析器使用测量窗口内外相邻读数给 CPU 下/上界，不把包含 warmup/drain 的总 CPU 除以测量窗口成功数。例如 64B C=16 的两轮服务端 CPU/RPC 界为 5.48–9.18µs、5.69–9.41µs。边界较宽，不能拿某个插值结果冒充精确值；正式测试可增加独立 CPU 对齐采样或延长稳态窗口。

| 场景 | 服务端 sampled RSS | 服务端 minor faults | 解释 |
|---|---:|---:|---|
| noop EVB C=1 | 23.16/23.19MiB | 78/78 | 请求在 IO 线程完成 |
| noop CPU C=1 | 39.10/39.07MiB | 5,066/5,055 | 新增执行器/任务及响应路径 |
| echo 64B C=256 | 102.44/102.70MiB | 33,756/33,753 | 固定 2s 轮次，不能据 RSS 单点判泄漏 |
| echo 64KiB C=64 | 63.3/56.4MiB | 78,367/358,309 | 两轮故障页计数差异大 |
| echo 64KiB C=256 | 53.97/53.24MiB | 166,483/241,707 | RSS 较小不等于分配/映射成本更低 |

这些轮次没有 major faults。minor fault 可能来自匿名页首次触碰、重新映射等，不能自动等同于 swap 或内存泄漏。大包需要增加 malloc/mmap/munmap、page-fault 栈及接收缓冲扩展的独立诊断；64B 的热点不能代替 64KiB 证据。

在 app 诊断约 11s 的 host 采样内，memory PSI total 无增长，IO PSI some 增长 6,724µs，CPU PSI some 增长 95,428µs。服务端 `/proc/<pid>/io` 的 read_bytes、write_bytes 增量均为 0；rchar/wchar/syscall 计数有变化。它们不表示 RPC 网络字节。日志在停止后的写入也不属于此采样窗口。当前没有证据把存储 IO 作为该 case 的主要限制。

同期 loopback RX/TX 各增加 306,077,476 字节，Tcp RetransSegs 无增长；这些是全 host/netns 计数，不能全部归给本 RPC。loopback RX 与 TX 不应相加后当作单向有效带宽。服务端 `transport_coverage.complete=true`、1 条观测连接、1 条完整快照、无截断/错误，保留了连接寿命的传输字节；该寿命包含 warmup/drain，不直接除以 10s 测量窗口。

## 11.7 对 URMA 优化与下一轮实测的约束

当前证据将待验证的工作分为具体路径：

```text
ThriftIO0:
  Rocket framing / RequestContext / read-write batching
  TCP syscall + kernel path
  URMA 替换后：CQ polling / CQE 处理 / RX slot 返回 / TX completion

ThriftSrv.N0:
  ResourcePool 取任务 / 解码 / handler / size pass / IOBuf
  响应回交 EventBase；URMA 不自动消除这次线程交接

Client:
  Rocket 编解码 / completion refill / timerfd arrival generator
  必须和 server 一起算 CPU，并包括 provider poller 与额外进程
```

1. TCP/URMA 双机对照保持相同 IDL、方法、payload、C、连接数、CPU/NUMA 和校验/采样设置。记录实际连接 transport；不能接受只改标签的结果。先运行 strict/noop，再运行兼容拷贝小包矩阵。
2. 每次正式性能轮同时报告成功数、错误、timeout、客户端 drop、P50/P99/P99.9、客户端/服务端/所有 poller 的 CPU，不能只报告服务端 QPS。
3. URMA CQE、post 数、注册次数、pool 耗尽、transport copy bytes 用原始计数核验；窗口外建链注册与窗口内热路径分别统计。`copiedTxBytes=0` 只覆盖传输层自身的拷贝，不能证明 codec、metadata、应用或内核无拷贝。
4. 当前服务端普通 unary 成功路径已接预注册 IOBuf factory，metadata 存在小范围 memmove；使用 factory 时响应 write batching 分支与 TCP 默认分支有差异。比较时须记录该差异，不能声称只更换了底层协议而所有实现路径完全相同。详见 [响应工厂设计与测试](../../tools/fbthrift-lab/server-response-factory.md)。
5. 11.9 已补实际 ResourcePool 的 task observer 覆盖；接下来做“RequestPile 等待 / executor 等待 / CPU 执行 / 返回 IO 线程 / CQE 等待”同请求关联。现有独立采样不允许组成一条虚构的完整 RPC 瀑布图。
6. 64KiB 的接收、分配和 minor-fault 路径需要独立 perf/BPF 实测。当前 URMA CTP 固定槽为 4072 字节，加 24 字节传输头为 4096；双机默认小包计划没有运行 64KiB。不能把 TCP 大包结果与不存在的 URMA 大包结果对照。

本机没有 URMA 硬件，因此本报告没有 TCP/URMA 性能差值。双机包中的 120 轮 TCP/URMA 小包对照及独立 strict/noop 测试应在复用的 Redis 两机环境执行，再回传原始目录按同一分析器处理。

## 11.8 数据与复算

- [50 轮闭环合并结果](/root/redis_dev/.build-fbthrift-lab/results/tcp-combined-analysis.json)，每轮保留 `source_directory`。
- [原 40 轮](/root/redis_dev/.build-fbthrift-lab/results/tcp-matrix/analysis.json)、[后补 C=256 10 轮](/root/redis_dev/.build-fbthrift-lab/results/tcp-high-concurrency/analysis.json)、[6 轮开环](/root/redis_dev/.build-fbthrift-lab/results/tcp-open-loop/analysis.json)。
- [工具测试记录](../../tools/fbthrift-lab/tests/validation.json)：17 项测试通过，保留 perf/BPF 真实能力探测与响应工厂 runtime 测试记录。合成 Python 工具校验数据没有混入 fbthrift 图表。
- [图表来源及 hash](figures/local-tcp/plot-metadata.json)、[绘图依赖版本](figures/local-tcp/plot-requirements.txt)。

```bash
python3 tools/fbthrift-lab/analyze.py \
  .build-fbthrift-lab/results/tcp-matrix \
  .build-fbthrift-lab/results/tcp-high-concurrency \
  --output .build-fbthrift-lab/results/tcp-combined-analysis.json

.build-fbthrift-lab/plot-venv/bin/python tools/fbthrift-lab/plot_results.py \
  .build-fbthrift-lab/results/tcp-combined-analysis.json \
  --output docs/fbthrift-analysis/figures/local-tcp
```

绘图依赖安装在独立 `.build-fbthrift-lab/plot-venv`，安装与绘图发生在首批 63 轮采集结束后，并在下述补测开始前完成。测量 runner、collector、analyzer 仍只使用 Python 标准库。

## 11.9 独立补测：实际 ResourcePool executor 样本

首批诊断暴露的采样缺口在 benchmark harness 中修复，RPC 框架库未为此修改：

```cpp
// 旧抽样：taskId 来自进程共享 ID 源，并不保证每 N 个任务恰好命中一次。
if (info.taskId % sample_every != 0) return;

// 新抽样：每个真实 executor 独立计数，记录第一项和之后每 N 项。
auto ordinal = executor.processed.fetch_add(1, std::memory_order_relaxed);
if (ordinal % sample_every != 0) return;
record(info);

// 初始化时遍历 ResourcePools，按 executor 指针去重；
// 报告 pool→executor、实际类型、安装状态、processed/sample/drop 数。
server.resourcePoolSet().forEachResourcePool(install_once_per_executor);
```

默认 `getHandlerExecutorKeepAlive()` 本来就返回 DefaultAsync，因此旧 count=0 不能直接定性为“装错池”。新版本同时消除按共享 ID 取模漏采的风险，并让实际 executor 覆盖可查。`sample_every=0` 时不安装该 observer。

[修复后构建身份](/root/redis_dev/.build-fbthrift-lab/pre-v2-version/completed-build.json)、
[修复后源码状态](/root/redis_dev/.build-fbthrift-lab/pre-v2-version/source-state.json) 与
[该轮保存的元数据](/root/redis_dev/.build-fbthrift-lab/results/tcp-app-executor-fixed/0000-403241f98c/server-host.json)
对应新 server。新增覆盖断言的 [11 项功能回归](/root/redis_dev/.build-fbthrift-lab/results/tcp-functional-executor-fixed/test-result.json) 通过。
新轮次为 [tcp-app-executor-fixed/0000-403241f98c](/root/redis_dev/.build-fbthrift-lab/results/tcp-app-executor-fixed/0000-403241f98c)，
[独立分析结果](/root/redis_dev/.build-fbthrift-lab/results/tcp-app-executor-fixed/analysis.json) 不进入原 50 轮图表和 7 轮诊断对比。

本轮 echo CPU 64B、C=16、单连接、10s measure，成功完成 128,349.4 RPC/s，客户端 P99=196.607µs。cohort 1,283,484 全成功，error/timeout/cancelled=0；服务端实际 TCP 1 条连接，transport 快照完整。

| executor / pool | 配置线程数 | processed tasks | sampled tasks | records dropped |
|---|---:|---:|---:|---:|
| CPUThreadPoolExecutor / DefaultAsync | 1 | 1,403,362 | 14,034 | 0 |
| CPUThreadPoolExecutor / HI | 2 | 0 | 0 | 0 |
| CPUThreadPoolExecutor / H | 2 | 0 | 0 | 0 |
| CPUThreadPoolExecutor / I | 2 | 0 | 0 | 0 |
| CPUThreadPoolExecutor / BE | 2 | 0 | 0 | 0 |
| DefaultSync | 无 executor | — | — | — |

5 个 executor 均成功安装 observer，只有 DefaultAsync 观测到任务。配置线程数不等于这轮实际创建/活跃线程数；全部 14,034 条 task 样本 TID=2074736，与 `/proc` 的 `ThriftSrv.N0` 一致。

| task 区间 | 样本数 | mean µs | P50 µs | P99 µs |
|---|---:|---:|---:|---:|
| executor enqueue→runTask | 14,034 | 6.029 | 5.503 | 21.759 |
| runTask wall interval | 14,034 | 1.734 | 1.391 | 6.783 |

统计来自 Folly [ThreadPoolExecutor.cpp:126](/root/redis_dev/.build-fbthrift-lab/deps/folly/folly/executors/ThreadPoolExecutor.cpp:126) 的 `waitTime` 与 `runTime`；runTime 包含该任务运行期间的抢占及同步工作，非线程 CPU 时间。DefaultAsync 的 ConcurrencyController 任务会在开始执行后才从 RequestPile 取出请求，见 [ParallelConcurrencyController.cpp:145](../../thrift/lib/cpp2/server/ParallelConcurrencyController.cpp#L145)。因此：

```text
task != RPC
executor.waitTime 不包括 request 在 executor task 提交前的 RequestPile 等待
executor.runTime 不包括任务结束后的异步 continuation / 返回 IO / 网络完成
TaskInfo.requestId 是 executor task 携带的 RequestContext，不保证等于被 dequeue 的 RPC
```

本轮 `readEnd→processBegin` 的 mean/P99 为 8.596/25.599µs。它已可能包含 executor 等待，不能再加上 6.029/21.759µs，也不能用两组独立分布相减得到 RequestPile 时间。该补测证明观测覆盖修复有效，没有用于估算修复开销或宣称任何 TCP 性能提升。
