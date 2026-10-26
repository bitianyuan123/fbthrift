# L 完整打印补充证据

[1040-003](../../../../tmp_log/20261026/1040-003)是对同一结果目录使用204800字节预算的重新打印，没有启动新负载。105059字节、103行，SHA256为`4864dbcd860f11b169dad36a3c1306cbe69564ca49d18a2409652a86a050ea9d`。

逐字段核对确认：scope、2个endpoint identity、16个contract、16个condition、已知45个run、15个summary与[1030-002](../../../../tmp_log/20261026/1030-002)完全一致。新增内容只有c15的3个run及1个summary；102行`baseline_end`为48/48已打印、零省略、complete=true。此前打印缺口已补齐，仍是同一批48次实验。

[补充evidence](../../evidence/20261026-l-complete.json)仅保存差异、完整性、缺失条件和新增3次读数；[旧evidence](../../evidence/20261026-l-results.json)保持原样，不回写其历史缺项。目标保存的server checkout仍26f85d7，制品hash仍与K相同；接收日志的仓库提交号不代表目标运行时代码变化。

在仓库根目录复算；不访问目标机：

```bash
python3 -B docs/fbthrift-analysis/validation/20261026-l-complete/analyze.py --check
python3 -B -m unittest discover -s docs/fbthrift-analysis/validation/20261026-l-complete -p test_analysis.py
```

新增3次为`WRITE_IMM/64B/C64/K4`：98行`0017-328d3f553c`（repeat1）、99行`0025-9bd0d4d3c4`（repeat2）、100行`0035-64eb801333`（repeat0）。101行summary与逐次重算一致。

| 指标 | 三次中位 | min—max |
|---|---:|---:|
| QPS | 121484.666667 | 120919.666667—121738.400000 |
| 平均RTT µs | 460.318870 | 459.240659—463.897631 |
| P99桶上界 µs | 704.511 | 704.511—704.511 |
| 每次最大RTT ms | 2.738564 | 2.652323—2.755473 |
| client CPU µs/RPC | 7.131646 | 7.126013—7.133467 |
| client user µs/RPC | 5.489719 | 5.457271—5.657105 |
| client system µs/RPC | 1.636294 | 1.474541—1.676195 |

各列独立取中位。与同批TCP64B/C64/K4相比，WRITE QPS低27.55%，RTT高30.85%，CPU/RPC高240.98%；不能因补齐表格而省略无收益条件。client近似业务窗平均0.866607核，自愿切换中位163886、非自愿16；不据此命名某个线程瓶颈。

这3次 client minor=2、major=0；两端adapter copy/pool miss/credit stall/uncertain/protocol/write errors与due continuations均0。完整48次业务errors/timeouts/cancelled=0，36次URMA各端17个计数贡献齐全。WRITE小包K4的registration_calls每端8，对应4连接，不能误写为总计1。WR/post中位client5.226739、server4.334413；生命周期settime/read中位client793522/602715，server470366/432968。这些计数含预热/排空，不除以15秒业务成功数拼接精确RPC成本。

本条件实际arena profile两端均hugetlb、2MiB页，logical4529152、mapped6291456字节、贡献连接数4；不是进程RSS。合同仍idle10µs–1ms、shared参数未显式设置(null)。没有新增原语能力探针、原语性能、app阶段、record/BPF或server同窗CPU；补齐终端输出不补齐这些测量维度。
