# 1421 补打印证据复算

输入为 `tmp_log/20261026/1421-008`，并直接读取 `1403-007` 核对原执行身份、
`1200-005` 保存 M 的未采样对照。脚本只读本地终端日志，不访问测试机、不运行负载、
不重新解码 perf。

```bash
python3 -B docs/fbthrift-analysis/validation/20261026-o-readout-results/analyze.py --check
python3 -B -m unittest discover -s docs/fbthrift-analysis/validation/20261026-o-readout-results -p 'test_*.py' -v
```

[计算结果](../../evidence/20261026-o-readout-results.json)保存 149 条 JSON 的行号和哈希、
两次业务指标、四端点 self/children 热点、线程事件份额、源表省略统计及三次 SDK 配置。
`--check` 逐字节核对重算结果；不带该选项则重新生成计算结果。

判断规则：

- SDK index、stdout 哈希、退出 PID 与 1403 一致；RPC run ID、原始数据大小和样本数一致。
  本次新增执行、采样、解码均为 0；业务、SDK 配置和两页热点均已打印完成。
- SDK 三次 saved argv 除控制端口外按角色相同；实际 stdout 配置也相同。
  只能排除已打印的参数漂移，不能从四 CPU 的 affinity 请求证明实际落在哪一核。
- QPS 使用 15 秒完成窗口；RTT 使用请求 cohort；client CPU/缺页使用近似业务窗口。
  池计数包含预热、排空，因此不能用 234414 次租借当作 207268 次业务成功。
- perf `Overhead` 为进程内 `cycles:P` 事件权重。按 TID 的值沿用进程分母，未归一化到线程。
  同端点 self 叶子项可求和得到已打印下界；`Children` 含后代，不能累加为独立成本。
  原始样本数不能代替事件权重，事件份额不能乘非同窗 CPU 或 RTT 得出时间。
- 3472 个源表行中打印 197 行；其余 3275 行未打印。22 个端点 TID 未展开符号，
  但 38 条 TID 事件份额均返回。11 条长符号截断；libc 未解析地址保留为地址，
  不擅自标注为 `memcpy`。self/children 行数均含重复函数语义，不是独立函数计数。
- M 的每臂 3 次未采样结果和 N 的每臂 1 次 record 分开保存。相同二进制、boot 和
  内核仍不足以把跨轮差值认定为 profiler 开销或补丁收益。

13 项测试覆盖分母、历史身份、配置漂移、原件损坏、业务/热点不完整、源表截断、
采样身份不一致以及 self/children 的区分。测试不模拟真实硬件、不证明 URMA 性能。
