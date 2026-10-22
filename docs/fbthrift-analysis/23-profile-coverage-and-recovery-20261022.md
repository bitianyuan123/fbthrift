# 2026-10-22：采集覆盖、报告缺口与 record 恢复

证据为 [1123-001](../../tmp_log/20261022/1123-001)，日志最后一个阶段完成时间是
`2026-10-22 11:22:40.219 +08:00`。这是操作者回传的执行快照，不能据此判断现在的进程是否仍在运行。
日志共 282 行、181 条可解析 JSON；第一份 overview 完整打印了 78 条件，`omitted_records=0`。
逐条件数值、原行号、文件哈希和解码结果保存在[结构化证据](validation/20261022-1123-profile-progress.json)。

## 1. 采了哪些，报告展示了哪些

原结果目录是 `/home/bty/fbthrift_diag/panorama-uh0KtPd9/run`；新分析目录是
`/home/bty/fbthrift_diag/review-fTNhvKCJ/report`。

| 原计划 | 计划组数 | 补采前已收到的证据 | 还不能据此确认的内容 |
|---|---:|---|---|
| 功能 | 31 | 全部完成 | 不能代替性能验收 |
| 连接池 | 54 | 全部完成 | 本日志未展开注册、import、命中率、建链和内存数值 |
| 无采样 control | 78 | 全部完成，78 条件 QPS、avg、P99 桶上界已打印 | 单次结果的稳定性 |
| app | 78 | 全部完成，双端 capture=recorded | 阶段时间、覆盖率、丢样和线程数据尚未打印 |
| perf-stat | 78 | 全部完成，双端 capture=recorded | PMU 事件数值、支持状态、runtime/running percent 尚未打印 |
| perf-record | 78 | 5 组业务和传输有效，但原解码失败；73 组未执行 | 原 10 个端点中 9 个解码 incomplete、1 个 recorded；还没有热点函数表 |
| bpf-syscalls | 78 | 未执行 | syscall 次数、耗时 |
| bpf-offcpu | 78 | 未执行 | 阻塞与调度等待 |

原计划合计 `553 = 319 completed + 5 failed diagnostic + 229 not_started`。
这份日志的 app/stat 列只有对应采样轮的 QPS 和相对 control 的变化，不能把它当作应用 PROF 或 PMU 数值。
没有打印 `/proc` 数值，既不能判为缺测，也不能证明每项原件完整。

## 2. 系统数值为什么没有打印

这是指南中的操作错误，不能归因为目标应用没有提供数据。

```bash
set -e
overview_report.py "$LAB_REVIEW"  # BPF 尚未执行，报告缺口后 exit 2
system_report.py ...             # 因此未执行
profile_report.py ...            # 因此未执行
```

日志第 127–129 行给出两个 BPF analysis 缺项，随后立即回到提示符。
[`overview_report.print_report`](../../tools/fbthrift-lab/overview_report.py) 遇到缺项返回 2；
原指南把它放在 `set -e` 下，阻断了后面的数值报告。

第二次操作将 `system_report` 指向原结果目录。分析已写到 review 目录，所以出现
`conditions=0`、三个 `analysis_FileNotFoundError` 和 `no_diagnostic_conditions`。
原目录里的 `prepared_not_executed` / `running` 是旧索引状态，不是现在的进程状态。

读取关系应固定为：

```text
system_report.py REVIEW --artifact-root ORIGINAL
  REVIEW/analysis/v2-{diagnostic-control,app,perf-stat}.json
  ORIGINAL/results/v2-perf-stat/<run_id>/<role>/<role>.perf-stat.txt
```

第 19 章已改为允许覆盖报告明确返回 2 后继续读取数值，同时保留退出码。
`system_report --output NEWFILE` 一次导出全部条件；输出文件必须不存在。
终端只打印导出计数和路径，文件保留每条件/端/采集层的数值及缺项。
线程明细保留 `tid:start_ticks`、线程名、CPU/调度计数，按可用 CPU 时间排序，默认最多 16 条，省略量明确输出。
`export_complete` 只说明报告遍历完成，不代表测量、符号或硬件验收通过。

报告仍不提供整机网络、IRQ、I/O 的差分归因，也不提供 UB 设备端口计数。
主机共享计数需要结合原件、采样窗和其他进程活动分析；不能把整机增量全部算给 RPC。
这些范围与尚未实现的冷路径分项、同窗计数、post→CQE 时间另列在[诊断参考](20-performance-diagnostics-reference.md)。

## 3. 补采是否按计划执行

恢复清单是 `redecode_existing=5 / not_started=73 / review_required=0`，
随后 `run.py --indices-file` 校验选中原计划 78 项中的 73 项。
日志没有显示重跑已完成的功能、control、app 或 stat。

| 原 index | 负载 | server 解码秒数 | client 解码秒数 |
|---:|---|---:|---:|
| 5 | WRITE_IMM，serialize_cpu，64 B，C16/K1，adaptive/timer | 1.105 | 1.050 |
| 6 | READ，serialize_cpu，64 KiB，C4/K1，event/event | 1.002 | 0.949 |
| 7 | WRITE_IMM，noop_cpu，0 B，C1/K1，adaptive/timer | 1.052 | 0.950 |
| 8 | SEND，noop_cpu，0 B，C1/K1，adaptive/timer | 1.053 | 0.999 |

四项均 `completed`、`error=null`，8 个端点的 decode 和 TID coverage 均 valid，
40 个解码步骤退出 0、stderr 为空。相邻轮原件回收起点相隔
`21.003 / 20.721 / 20.848 s`；符合预热 2 秒、测量 15 秒再回收和解码的执行流程。
采样配置仍是 `99 Hz / DWARF 8192 / 10 s`，没有用缩短 RPC 负载来掩盖解码问题。

另外，旧 `0000-b9d4354ffb/server` 的 8,481,140 B 原件重解码成功：
`0.953 s / 935 samples / 16 TIDs`，输入文件未改动。这里只证实旧一个端点恢复；
原五组失败状态保留，所以恢复清单仍列出五组需要重解码是正常的。
`symbol_quality=not_assessed`，也不能把 summary 成功解释成符号、回溯、inline 全部正确。

截至快照，73 项补采仅确认完成 4 项，另外 69 项没有后续完成记录。
当前没有异常证据，不应因为旧目录仍为 failed/running 就停止重跑。
同一个 73 项清单不能再从头执行：当前工具没有跨补采批次自动 resume/合并，会重复已完成项。
指南补上了新 capture 目录的保存、控制台日志和只读进度检查。

## 4. 这批数据已经能提出哪些问题

以下只取当前无采样 control，`serialize_cpu / adaptive+timer / serialize_copy`。
URMA 这些条件双端实际内存均为 `hugetlb / 2 MiB`；C 为客户端总在途请求，K 为连接数。

| 请求/响应大小，C/K | 传输 | QPS | avg µs | P99 桶上界 µs |
|---|---|---:|---:|---:|
| 64 KiB，4/1 | TCP | 13,885.3 | 284.375 | 380.927 |
| 64 KiB，4/1 | SEND | 14,282.9 | 261.694 | 282.623 |
| 64 KiB，4/1 | WRITE_IMM | 37,959.8 | 84.540 | 110.591 |
| 64 KiB，4/1 | READ | 34,736.0 | 97.635 | 117.759 |
| 64 B，64/4 | TCP | 166,515 | 353.529 | 442.367 |
| 64 B，64/4 | SEND | 69,029.1 | 905.976 | 1,130.49 |
| 64 B，64/4 | WRITE_IMM | 74,783.0 | 819.639 | 1,130.49 |
| 64 B，64/4 | READ | 68,315.4 | 883.194 | 1,409.02 |

64 KiB/C4 SEND 当前 QPS 比本轮 TCP 高约 2.86%；旧三重复中 SEND 更慢的结论仍属于旧批次，
不能覆盖本批数据。也不能反过来把这一次结果直接认定为某项代码的稳定收益：
目标 C++ commit/二进制 SHA256 尚未回传，且本轮每条件仅一次。

64 B/C64/K4 时三种 URMA 的 QPS 仍远低于 TCP，这给出了明确的下一步分析条件。
先读对应两端每线程 CPU、executor wait、EVB busy/idle、WR/CQE、空 poll 和定时唤醒；
再把 CPU 消耗映射到 self/children 符号，等待映射到 BPF。
目前没有这些数值，不能宣布某个锁、futex、内存拷贝、CQ 或 NUMA 已经是瓶颈。

## 5. 接下来按什么顺序做

1. 保持正常的 record 补采；只读检查新 capture 目录的进度，完成后保存最终结果。
2. 按[指南 0.1](19-performance-diagnostics-workflow.md#01-先读取已采完的-stat应用与系统数据)读取已经生成的 review，导出全部条件的 app/stat/proc/transport 数值。无需重跑负载或重新分析。
3. 完成原五组两端原件的离线解码并核对热点符号；与补采分别记账，保留原失败。
4. record 完成后单独补 BPF 两层，避免诊断负载互相干扰；根据上面的两组条件先读 CPU 与等待，再决定参数或代码实验。
5. 对拟接受的优化建立相同条件的至少三重复测量，核对目标制品、QPS、CPU、内存和尾时延。10 秒 perf 不能直接除以 15 秒 RPC 完成数，各阶段 P99 也不能相加。
