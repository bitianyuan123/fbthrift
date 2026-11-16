# RPC 测试、采样与结果工具

从 [测试与采样指南](../../docs/urma/testing.md) 开始；负载参数见 [配置参考](../../docs/urma/configuration.md)，现有证据与分析边界见 [综合性能分析](../../docs/urma/performance.md)。本目录不保存现场执行记录。

```text
计划 → run.py → host_agent.py（双端自有进程）
             → collect.py（独立采样轮）
结果 → analyze.py → 按用途读取/打印 → 明确完整性与性能判断
```

| 任务 | 工具及边界 |
|---|---|
| 计划与执行 | `v2_plans.py`、`run.py`；先 validate，再运行到新目录；模板必须改成实际路径 |
| 结果分析 | `analyze.py`；窗口吞吐、cohort、直方图、传输及功能验证，不替代人工性能判断 |
| 连接/池分析 | `connection_pool_lab.py`；进程池、预备资源、多轮连接及退役的显式对照 |
| 单变量实验 | `focused_workflow.py`、`convergence_workflow.py`、`tuning_plans.py`；用新的输入、输出及明确假设，先审查生成计划 |
| control/app/perf-stat 摘要 | `baseline_terminal.py`、`system_terminal.py`；按实际 suite 选择，不把默认诊断过滤器用于所有 baseline |
| 原始结果有限回传 | `overview_report.py`、`profile_terminal.py`、`os_terminal.py`；完整记录分页，检查游标和省略数 |
| 已存 perf.data 解码 | `decode_profile.py`、`profile_focus.py`；匹配 Build ID、预算和线程覆盖，不因解码失败重跑负载 |
| 系统调用定点 | `syscall_focus.py`；默认只检查指定 PID，显式 capture 才启动有限 BPF 采样 |
| 原语工具 | `urma_baseline_probe.py`、`urma_perftest_workflow.py`、`urma_perftest_terminal.py`；工具能力、设备和实际完成需分别验证 |
| 终端文本分析 | `campaign_terminal_analysis.py` 等；只解释实际回传的字段，缺项不可填零 |

各工具的 `--help` 定义参数及输出要求；[计划结构](plan.schema.json) 是机器接口，并非用配置字段代替设计说明。一般采集依赖 Python 标准库；perf/BPF 另需目标端工具和相应权限。

```bash
python3 tools/fbthrift-lab/run.py --help
python3 tools/fbthrift-lab/baseline_terminal.py --help
python3 tools/fbthrift-lab/decode_profile.py --help
python3 -B -m unittest discover -s tools/fbthrift-lab/tests -p 'test_*.py'
```

`host_agent.py` 只清理自身创建且 PID/启动时间仍匹配的进程。不要用按进程名批量结束替代此边界。采集与解码有开销，control、app、perf-stat、record、BPF 分轮执行。

终端输出不完整时，按工具给出的 `next_condition` / `next_offset` 续读原件。采集完成、打印完整和性能验收独立判断。测试使用人工合成输入，不依赖历史测试机日志。
