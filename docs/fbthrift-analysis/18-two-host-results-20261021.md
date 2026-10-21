# 2026-10-21 双机功能与首轮性能结果

本轮功能验证通过，可以继续重复性能测量。之前阻塞的 2 MiB SEND 已在两次功能验证中通过；首轮性能显示不同负载适合不同传输方式，尚不能据一次短测量确定最终参数或瓶颈。

操作仍使用[双机操作指南](16-two-host-workflow.md)。本页保存结果和分析，不增加执行前置步骤。原始回显为 `tmp_log/20261021/1600-002/log`；可回查行号及数值见[结构化证据](validation/20261021-functional-baseline-1600.json)。

## 1. 执行了什么，哪些已经通过

| 执行目录（均位于 `/home/bty/fbthrift_diag/`） | 内容 | 结果 |
| --- | --- | --- |
| `functional-IptyPitg/run` | 主功能 22 项、进程池与重连 7 项、大包 SEND 2 项 | 31/31 完成 |
| `baseline-SaNKG009/run` | 性能开始前再次运行上述功能计划 | 31/31 完成 |
| `baseline-SaNKG009/run/results/v2-comparison` | 64 B / 64 KiB、1 连接、1 / 4 在途请求，TCP 与 URMA 三方式 | 16/16 完成，传输验证 16/16 valid |

合计 **78 次 case 执行全部完成**，其中两套相同功能矩阵各执行一次，不能称为 78 个不同用例。两次功能各包含 23 个 URMA、8 个 TCP case；性能包含 12 个 URMA、4 个 TCP case。没有把预检、仅生成计划或条件跳过计入通过。

主功能覆盖 `serialize_cpu` 和 `echo_cpu`，请求/响应各 64 B、64 KiB、2 MiB；2 MiB SEND 由独立的 `serialize_cpu` 条件计划覆盖。进程池验证是 64 B、1 连接、同进程 3 轮，包含 SEND / WRITE_IMM / READ 的池开启与关闭。它证明这些配置下的基本功能。当前回显未包含 pool snapshot，通用特性验证也不校验池命中数，因此实际注册/导入复用与资源回收计数仍需池原件复核；尚未证明多连接容量、长期稳定性、短连接收益或池的最佳规模。

`completed` 的工程条件包含端点正常退出、清理及原始 JSONL 的传输/特性验证。URMA 路径需要两端实际传输、完整记录覆盖和有效收发证据；握手使用 TCP 控制连接不等于业务数据回退 TCP。本轮没有发现业务流量回退 TCP 的证据，已有验收支持这些 case 使用原生 URMA 完成 RPC。严格零拷贝检查的范围仍是适配层 staging copy，不包括应用和编解码的全部内存操作。

这是操作者回传的目标机运行证据。日志未展开本轮 commit、构建 manifest 和二进制哈希；这些原件仍在运行目录，本次没有独立取回。不能用开发机当前 HEAD 反推测试二进制身份，也无需为继续重复测量上传完整目录。

## 2. 接收槽修复和大页状态

此前 2 MiB SEND 在第二笔预热 RPC 卡住，服务端 1024 个 RX 槽全部被持有；根因是请求正文调试缓存保留了已完成请求的 IOBuf 引用。修复统一关闭 TCP/URMA 的正文调试留存、保留请求元数据，详见[故障记录](16-two-host-troubleshooting.md#2-mib-send请求调试缓存持有全部接收槽)。

本轮大包 URMA case `0001-7dd8361fd3` 和 `0001-b628293caf` 均完成，支持该失败场景的修复通过目标机复测。回显未展开修复后的 held-slot 明细，因此不声称从本轮日志直接看到每次 RPC 后 held=0；该行为已由上一轮本地专项回归验证。

16 项性能结果中，**12 项 URMA 的两端实际内存记录均为 `hugetlb`、页大小 2097152 字节**，没有混入基础页分配 profile。功能 case 参数中的 `prefer_hugetlb` 只是请求策略，不能仅据参数认定每个功能 case 都用了大页。该比较同时包含原生 URMA 与大页配置的效果；要单独量化大页收益，须另做相同 URMA 配置的 `system` / `hugetlb` 对照。

## 3. 首轮性能数值

下表为 `serialize_cpu`、1 条长连接；每个请求和响应分别为表中大小。C 表示在途请求上限。预热 1 秒，测量 3 秒，每个点只执行 1 次。URMA 使用 adaptive 轮询和 timer 空闲等待；基线不启用逐字节负载校验或应用采样。

QPS 是测量窗口内成功完成数除以窗口长度；avg 是成功请求的 start→complete 时延，P99 是直方图桶上界。它们不是单向网络时延，也不包括建立和关闭连接的性能。

| 请求 / 响应 | C | 传输方式 | QPS | avg（µs） | P99 上界（µs） |
| --- | ---: | --- | ---: | ---: | ---: |
| 64 B | 1 | TCP | 16,506.7 | 60.228 | 68.607 |
| 64 B | 1 | SEND | 30,424.3 | 29.319 | 35.327 |
| 64 B | 1 | WRITE_IMM | 18,346.0 | 44.604 | 53.759 |
| 64 B | 1 | READ | 15,532.0 | 52.098 | 68.607 |
| 64 B | 4 | TCP | 54,332.3 | 72.123 | 82.943 |
| 64 B | 4 | SEND | 70,526.0 | 44.568 | 57.855 |
| 64 B | 4 | WRITE_IMM | 48,952.0 | 65.903 | 92.159 |
| 64 B | 4 | READ | 43,753.3 | 73.318 | 95.231 |
| 64 KiB | 1 | TCP | 3,010.0 | 331.618 | 573.439 |
| 64 KiB | 1 | SEND | 7,333.0 | 130.766 | 157.695 |
| 64 KiB | 1 | WRITE_IMM | 19,612.3 | 45.842 | 58.367 |
| 64 KiB | 1 | READ | 16,949.0 | 51.297 | 62.463 |
| 64 KiB | 4 | TCP | 13,724.7 | 288.033 | 368.639 |
| 64 KiB | 4 | SEND | 10,544.7 | 348.299 | 389.119 |
| 64 KiB | 4 | WRITE_IMM | 37,893.3 | 85.097 | 112.639 |
| 64 KiB | 4 | READ | 34,118.7 | 102.612 | 121.855 |

本轮值得保留的观察：

- **64 B：SEND 最好。** C=1 时 QPS 为 TCP 的 1.84 倍，avg 从 60.228 µs 降至 29.319 µs；C=4 时 QPS 为 1.30 倍。
- **64 KiB：WRITE_IMM / READ 更有优势。** C=4 时两者 QPS 分别为 TCP 的 2.76 / 2.49 倍；WRITE_IMM 的 avg / P99 为 85.097 / 112.639 µs，TCP 为 288.033 / 368.639 µs。
- **64 KiB SEND 随 C 增加出现相对劣化。** C=1 时 QPS 为 TCP 的 2.44 倍；C=4 时只有 0.768 倍，下降 23.2%，avg 增加 20.9%，P99 增加 5.6%。因此不能从小包成绩推出 SEND 对所有负载都优于 TCP。

小包 WRITE_IMM / READ 在 C=4 时 QPS 也低于 TCP。以上只是同批短测量的点值，不能解释为每一种方式的稳定收益或平台上限；暂无重复测量离散度、CPU/RPC 和采样栈来确认瓶颈。

## 4. 源码能解释哪些成本，哪些仍待确认

SEND 在 [Core](../../thrift/transport/urmalab/Core.cpp) 中按 `sendChunkBytes` 分片。本计划为 4072 字节，因此单方向 64 KiB 正文至少需要 17 个 SEND WR，实际还取决于 Rocket 元数据和 IOBuf 分段。4 个在途请求合计至少 68 片，而本配置 TX flight 容量为 32，需要持续处理完成并再次提交。接收侧还要处理逐片 CQE、IOBuf 引用归还和 RX 重投。

WRITE_IMM / READ 按注册 part 传输大块数据，避免同样的 4 KiB SEND 分片成本，但引入远端窗口、控制消息和完成/回收交互。大包可能受益，小包未必。不能把 WRITE_IMM / READ 解释为没有控制 WR，也不能将 `batch_size=16` 当作实际每批恰好 16 条：实际批量须由 `WR / batch_posts` 验证。

这些是源码与配置支持的机制差异，**还不是本轮 SEND 劣化的最终根因**。CPU 线程交接、EventBase 重调度、空轮询、设备完成和释放扫描都可能贡献成本。应先重复相同负载，再看每 RPC 的 WR/CQE、post、CPU、扫描次数、空 poll 和调度采样；没有这些证据，不直接改超时、队列容量或默认轮询参数。

avg 较低但 QPS 未同比增加也不矛盾：[客户端](../../thrift/benchmark/transport_lab/client.cpp) 在 `issue()` 才开始计时，完成后将槽放回 pending，并通过 `runInLoop()` 在后续 EventBase 轮次发起下一笔。两笔 RPC 之间的等待占用测量窗口，但不进入上一笔或下一笔的 start→complete 时延；QPS 与时延的人群边界也不同。因此不能简单用 `C / avg` 反算实测 QPS，差额亦不能直接判为网络延迟。

## 5. 下一步怎么做

先按[全景采集指南](19-performance-diagnostics-workflow.md)建立不同大小、负载、连接数、处理路径和轮询方式的整体画像；矩阵与阶段边界见[全景设计](21-performance-panorama.md)。已完成的重复基线和本页第 6 节的单点诊断保留为历史对照，不作为缩小采集范围的理由。

全局分析后，再安排 batch/signal、内存/NUMA、线程及池规模等机制实验。比较性能、尾时延、CPU/内存和生命周期，既覆盖已知劣化点，也覆盖低负载和其他传输。现有 `pool` 功能通过不等于池容量或性能已验收。

## 6. 单点应用与 perf-stat 诊断回传

来源：`tmp_log/20261021/1600-002/diag.log`，目录 `/home/bty/fbthrift_diag/profile-oFQZkl22/run`；逐项证据与行号见[诊断审计记录](validation/20261021-diagnostic-1600.json)。本批使用上一版 `--suites app,perf-stat --diagnostic-points 65536:4 --repeats 1`，没有运行新全景矩阵。

| 实际执行 | 完成数 | 说明 |
|---|---:|---|
| 主功能、池/重连功能、大包 SEND | 22＋7＋2＝31 | 全部 completed；不是池压力或池性能套件 |
| 无应用抽样/外部 profiler 的对照 | 4 | TCP、SEND、WRITE_IMM、READ |
| 应用 PROF | 4 | 相同负载；两端应用记录均存在 |
| perf stat | 4 | 相同负载；工作流报告整套 capture=recorded |
| **总计** | **43/43** | 六套均 passed，最终 completed；无业务失败 |

诊断负载为 `serialize_cpu`、请求/响应各 64 KiB、全客户端最多 4 笔在途、1 条连接，预热 2 秒、测量 15 秒。控制台出现其他计划的 `--validate-only` 只表示参数校验，不能计为 perf-record/BPF/轮询扫描等实测。

两次 `profile_report.py` 输出重复同一批记录，不是重复测量。两次均显示 `diagnostic_runs=8, printed_runs=6, omitted_runs=2, read_errors=0`：默认 24 KiB stdout 预算先于数量上限耗尽，裁掉 WRITE_IMM、READ 的 perf-stat 明细。`--limit 8` 只限制数量，不能解除字节上限；缺失两项已有 completed 与整套 capture=recorded 回显。可将报告目录指向 `results/v2-perf-stat` 分套查看，或显式增加 `--max-bytes`；无需重跑或上传完整采集文件。

应用层真实记录数如下，八份 JSONL 均无解析错误：

| 传输 | 服务端 processor 样本 | 客户端 request 样本 |
|---|---:|---:|
| TCP | 227 | 203 |
| SEND | 176 | 157 |
| WRITE_IMM | 643 | 569 |
| READ | 575 | 509 |

`tool=not_requested` 是应用内 PROF 没有启动外部 profiler 的正常状态。样本数不是成功 RPC 总数，不能据此反推 QPS、完整时延或零丢样；各观察器还使用不同总体和生命周期边界。阶段耗时及 scheduler 覆盖随后由操作者打印补充，纳入下文分析；原件为 `analysis/v2-app.json`。

操作者随后打印了同批 12 条性能汇总、4 条应用阶段汇总及 TCP/SEND/WRITE_IMM 的双端 perf-stat。补充来源在审计记录的 `supplement` 中，不能将这些字段标成原 `diag.log` 已有内容。补充输出再次达到 24 KiB 上限，因此 READ 的双端 perf 具体计数仍未展示；当前不需要为此重跑。

### 6.1 无采样对照与采样变化

以下四项来自同批 `v2-diagnostic-control`。均为 15 秒测量、每条件 1 次；P99 为直方图桶上界。

| 传输 | 对照 QPS | avg（µs） | P99 上界（µs） | 相对 TCP QPS | app QPS变化 | perf-stat QPS变化 |
|---|---:|---:|---:|---:|---:|---:|
| TCP | 13335.67 | 295.652 | 393.215 | 1.000× | +1.08% | +2.99% |
| SEND | 10386.40 | 353.927 | 393.215 | 0.779× | +0.37% | −0.22% |
| WRITE_IMM | 37889.40 | 85.398 | 111.615 | 2.841× | +0.16% | −2.83% |
| READ | 34354.67 | 100.078 | 119.807 | 2.576× | −1.31% | −0.81% |

SEND 相对 TCP 吞吐低 22.12%、avg 高 19.71%，但本次 P99 桶上界相同。WRITE_IMM/READ 的吞吐和平均/尾时延均明显更好。本批进一步复现先前基线的传输排序；不能将这一个大小、一个并发点推广到所有应用负载。

app/perf 相对各自对照的 QPS 变化落在 −2.83% 到 +2.99%。当前未观察到数十个百分点的采样扰动，但每组只有一次、分批执行，正负变化包含时段漂移，不能证明 profiler 无开销或给出稳定开销上界。上一版 app 抽样率为 1/1000，不能把这里的扰动直接用于新 overview 的 1/100 抽样配置。

**九个 URMA 条件（对照/app/perf 各三个）的双端实际页类型均为 hugetlb，页大小 2 MiB。** SEND 的每端 arena 映射 10 MiB，WRITE_IMM/READ 各 18 MiB；这些只是 arena，不是进程 RSS 或全部锁定/驱动内存。本批 bulk 模式的吞吐收益伴随更大的 arena 配置，需在全景资源效率分析中保留这一代价。TCP 对照不是“TCP 同样注册大页”的实验，本批也未单独隔离大页收益。

### 6.2 应用阶段说明了什么

服务端采样均值如下，单位 µs。各列是不同观察区间，**不能相加或从 RTT 中减去以得到网络耗时**。

| 传输 | preRead→postRead | postRead→preWrite | preWrite→postWrite | executor wait | executor run wall |
|---|---:|---:|---:|---:|---:|
| TCP | 1.962 | 1.636 | 3.684 | 3.715 | 9.992 |
| SEND | 3.499 | 3.346 | 1.020 | 3.099 | 12.364 |
| WRITE_IMM | 3.469 | 2.110 | 1.227 | 4.403 | 8.859 |
| READ | 3.313 | 2.069 | 1.206 | 5.696 | 8.726 |

SEND 的 executor 平均等待并没有高于 TCP 或 bulk 模式，因此现有证据不支持把约 354 µs 的 RTT 直接归因于 CPU worker 队列。SEND 与 bulk 的 preRead→postRead 接近，但三者 RTT 差距大；已采的服务端区间尚不足以解释主要差距。应联合观察客户端发起/完成、EventBase 推进、分片/批量、CQE/信用及缓冲释放等路径，而不是只调整 CPU worker 数。

这些字段有具体边界：preRead→postRead 是处理器读取/反序列化 hook 区间；preWrite→postWrite 是写/序列化 hook 区间，不包括完整网络写出，也不包括该 hook 之前的 size pass/首次缓冲分配；postRead→preWrite 包含 handler、响应准备、size pass 和首次输出缓冲申请等经过时间，也不等于纯 handler CPU。executor run wall 是任务墙钟区间，包含被调度出去的时间且不包含之后的异步 continuation。具体 hook 边界见 [GeneratedAsyncProcessorBase.h](../../thrift/lib/cpp2/async/processor/GeneratedAsyncProcessorBase.h#L239)，统计解释见 [application_profiles](../../tools/fbthrift-lab/analyze.py#L274) 和[分析参考](20-performance-diagnostics-reference.md)。

四组均检测到并安装了 5 个 executor observer，实际有任务的 executor 为 1；`DefaultSync` 没有独立 executor，`missing_resource_pool_entries=0`。这不表示只用了一个工作线程或 observer 安装失败。processor 样本只有 176–643，尤其不能将其 P99.9（不足一个尾部观察量）作为稳定尾时延结论。

### 6.3 CPU、调度和内存的共同分析

已展示的六份 perf-stat（TCP/SEND/WRITE_IMM 双端）中，六个事件均为数值、运行比例 100%，无未支持/未计数或 PMU 复用标记。

| 传输/端点 | task-clock（CPU秒） | IPC | 上下文切换 | page-faults |
|---|---:|---:|---:|---:|
| TCP server | 9.22071 | 1.129 | 313157 | 130921 |
| TCP client | 6.46518 | 1.508 | 233444 | 562072 |
| SEND server | 8.42304 | 1.713 | 178984 | 3743 |
| SEND client | 6.79175 | 1.838 | 83734 | 2 |
| WRITE_IMM server | 13.98586 | 1.789 | 358203 | 9612 |
| WRITE_IMM client | 9.94648 | 2.039 | 14600 | 3 |

TCP 在该工具窗口内的缺页和上下文切换多于 SEND，但业务吞吐仍更高，说明减少这两类次数并不保证整条 RPC 路径更快。SEND IPC 较高的同时总指令数更多，也不能仅凭 IPC 判定更省 CPU。WRITE_IMM 获得更高吞吐，同时使用更多采集窗口 CPU 时间；后续应在严格同窗下比较每成功 RPC/每业务字节成本。

page-faults 未区分 minor/major，不能直接归因磁盘 IO；缺页少也不证明没有堆分配。URMA 与 TCP 的内存分配和复用路径不同，不能把全部缺页差异都归因于大页。perf-record 调用栈、分配/注册计时和目标 PMU 的 cache/TLB 事件能进一步区分这些成本。

外部工具请求采集 10 秒，应用测量 15 秒，尚未精确同窗。因此不计算 perf 总计数除以业务成功数的每请求成本，也不以请求的 10 秒替代实际采集墙钟求准确 CPU 核数。进程多线程累计 CPU 时间可超过墙钟时间，WRITE_IMM server 的 13.99 CPU 秒本身不是异常。

### 6.4 工程判断与下一步

这轮没有新的业务失败，也没有证据要求直接修改协议、队列容量或默认轮询参数。可以继续[全景采集](19-performance-diagnostics-workflow.md)，将这里的数据作为单点对照。下一步优先形成：不同负载的吞吐/尾时延曲线、双端 CPU/内存代价、应用阶段与等待组成、以及采样扰动和缺口表。

全景中共同检查三类机制：SEND 的分片和完成推进成本、TCP/URMA 的分配/缺页与缓冲复用差异、EventBase 和 worker 的交接/等待。热点、计数及阶段证据一致后再进行改动，并回归小消息、低并发、bulk 和连接生命周期，避免仅优化已知慢点。READ 的 perf 计数仍未回传，不能记零或据此阻塞全部实验；后续全景会再次覆盖它。

日志及补充回显均未展开构建 commit 和二进制哈希，不能用开发机当前 HEAD 或日志上传提交反推运行身份。
