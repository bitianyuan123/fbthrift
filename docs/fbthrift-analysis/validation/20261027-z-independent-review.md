# 1156-004：报告、接续指南和调用栈打印的独立审阅

2026-10-27。审阅基点 `13095f4bd7d2d69f8dfad2d247de605312c73bb0`，包含本轮未提交修改。
本审阅没有执行测试环境命令、重新采集 RPC 或修改生产工具。审阅后的版本未发现阻断问题。

## 1. 报告数值与归因边界

核对[报告60](../60-20261027-z-evb-and-print-completeness.md)、
[Z证据](../evidence/20261027-z-results.json)、原始终端日志及源码审阅：

- 新日志中的两对 app、两对 record 均为旧 a8cb 制品。后续 31 功能通过不能将此前结果变成新描述符池的收益。
  新制品的 4 对字节验证及 12 次 control 没有执行或结果证据；这不推断测试环境当前是否另有在跑任务。
- C64 EVB app 的 TCP/URMA QPS 为 323432.533/246176.000，平均 RTT 为 183.324/218.448µs；
  client CPU 为 2.259628/2.785266µs/RPC。总差 +0.525638µs，拆为 user +0.575557、system −0.049919µs。
  三者均使用同一 app 业务窗口；没有将 record 权重乘另一窗口的 CPU/RPC。
- 六段同请求合计 46.313789/79.475945µs，差 33.162156µs；提交前差 21.775664µs、提交后差
  11.184542µs，前四段合计差 0.201950µs。报告没有将这些 server 样本均值与 client RTT 相减制造网络残差。
- executor wait 15.160/13.970µs 各只有一个样本，不能代表 EVB 业务的 worker 排队。
- 四端新 record 共 17961 个样本，self 数值与原表一致。URMA server drive 的 children 72.90%
  和 progressWithCompletions 的 children 72.21% 包含同步 Rocket/handler，不能相加或称为传输自身 CPU。
- 旧 C256 的 4191 个样本头全部解码，476 个空栈仍是质量缺口。它不是分页未打印，也不是 C64 EVB 的成本分摊依据。

审阅发现并修正了一处负载描述：`C64/K4` 表示全局 64 在途上限、四连接轮转发出；均匀时约 16/连接，
并非每连接硬上限。客户端在每次 issue 时轮转选择连接，不同完成速度可以改变逐连接瞬时在途数量。
报告及 transport review 已更正；不能用固定 16 排除 CQ budget 64 命中的可能性。

## 2. 接续指南不会重跑已有成功采集

检查[19.Z](../19-performance-diagnostics-workflow.md#z-retest-and-printing)及其调用的门禁/参考验证逻辑：

1. 固定根目录与 1156 日志一致；先检查活动任务再更新 Python 工具，没有构建或部署 benchmark。
2. `functional_gate` 从原件核验 31 功能与双端 SHA，`assert_gate_unchanged` 校验快照。
   与旧参考任一端 SHA 相同即停止，不能冒充新候选。
3. `reply-retest` 目录已存在且 completed 时，验证原参考、门禁和制品身份后只调用 `print_results`。
   未完成、损坏或身份不符时只输出诊断并退出，不覆盖或自动重跑。
4. 仅输出目录不存在时进入 `prepare/execute`；创建目录仍为 `exist_ok=False`，竞态创建不会覆盖已有原件。
5. 四字节验证加 12 control 的名义负载时间为 `4×0.7 + 12×17 = 206.8` 秒。
   7200 秒是 runner/分析预算，不是预期执行时间；打印预算分别为业务 4×64KiB、CPU 4×32KiB。
6. 历史 Y.2 在 shell 重定向前检查功能目录及外层日志是否存在，避免先截断旧日志再遇 EEXIST。

独立执行了 Z 的 Bash 语法检查和两个 Python heredoc 的 AST 解析，均通过。没有执行其中目标环境操作。

## 3. 打印预算与证据质量分开报告

检查 `profile_focus.completeness`、`print_focus_result` 及 `report_guidance`：

- Top 明细省略保留为 `detail_omissions`，与 decode 不完整、空栈、原件变化、样本库存不匹配分开。
- 空栈计数和 invalid_samples 可以重叠。新增说明保留这一边界，不相加为独立缺失样本数。
- decode 成功但空栈存在时，完整打印选择的摘要仍可为 `summary_complete=true`，同时质量错误非零、结果为 partial。
  这没有声称调用栈或性能验收完整。
- 输出超预算时给出的命令只读重解已有 perf.data，保留 cache、过滤词、run/role 等参数。
  参数经过 shell 引用，不能把过滤词中的引号、空格或 `$()` 当成代码执行。
- 恢复命令没有 `--execute`；空栈没有自动重录动作。新分类和打印代码没有修改原始采集文件的操作。

审阅发现一个真实边界问题：初版超预算 fallback 再次携带全部逐 event 错误表，合法 16 event、8KiB 预算下
摘要仍输出 13047 字节。已修为保留错误计数、显式省略详细错误表，并再次检查 fallback 长度。
若完整恢复命令较长，JSON 只保留简要状态，命令完整打印至 stderr，不截断 JSON 或命令。

修后独立构造检查：

| 情形 | stdout 字节 | stderr 字节 | 完整恢复命令字节 | 结果 |
|---|---:|---:|---:|---|
| 16 event、多种质量错误、8KiB 预算 | 1809 | 955 | 231 | 有效 JSON，预算内 |
| 同上，加 8 个合法长 Unicode/引号过滤词 | 270 | 4883 | 4159 | 有效 JSON，命令仅在 stderr，参数完整 |

以上用 mock 结果检验打印，未运行 perf 或负载。两种恢复命令均通过 `shlex.split` 回读，过滤词逐项不变。
`--max-bytes` 限制 JSON stdout；前台中文说明和完整恢复命令另在 stderr。指南明确要求同时保留两者。

## 4. 验证记录与限制

- `test_profile_focus.py`：30 tests 通过，含新增 16 event/8KiB 回归。
- Z 证据 `test_analysis.py`：32 tests 通过；`analyze.py --check` 精确复现 JSON。
- 19.Z：1 个 Bash 块通过 `bash -n`，`PY_Z_IDLE`、`PY_Z_CONTINUE` 均通过 AST 解析。
- 本审阅不声称目标环境已执行新 16 对，也不证明描述符池的目标性能收益。
  新制品性能、目标 RSS 和最终基线仍需要指南中的实测验收。

审阅快照 SHA256：

| 文件 | SHA256 |
|---|---|
| 报告60 | `92eb3326ce8169ba7ea9db5ebc1666025ca541fc91cd1ff3cd151734107d2ad0` |
| 指南19 | `9e94af57538420c7d3f8ce1539f8c3a11dc6e929c3b65ea864ac01b31346150c` |
| profile_focus.py | `a0e1cd72314d1901c6664fb05852772d44c933917fbd1089b5e58798f7cfc3ab` |
| test_profile_focus.py | `0c0ca411ce9c898eec05c397ad6ebb363869942201a218a9747e4cbc6dcc1a30` |
| report_guidance.py | `8d40efc931854c12cf16b55531b3529c9dfbea59d5e92f20c16e258d15386e10` |
