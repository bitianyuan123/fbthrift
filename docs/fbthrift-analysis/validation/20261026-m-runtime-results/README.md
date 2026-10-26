# M.1 终端性能证据复算

输入：[`tmp_log/20261026/1200-005`](../../../../tmp_log/20261026/1200-005)，79,844字节、224行。
输出：[`20261026-m-runtime-results.json`](../../evidence/20261026-m-runtime-results.json)。
本目录只读取已返回的终端文本，不访问测试机、不运行负载。

```bash
python3 docs/fbthrift-analysis/validation/20261026-m-runtime-results/analyze.py --check
python3 -m unittest discover \
  -s docs/fbthrift-analysis/validation/20261026-m-runtime-results \
  -p test_analysis.py -v
```

`analyze.py`保留全部JSON记录的行号和内容哈希；解析两个独立baseline块，检查runner条件、
二进制指纹、三个repeat、合同、窗口起止、传输贡献数和打印末尾。QPS重新按窗口成功数/15秒计算；
传输比率重新按同一生命周期计数计算；四份打印中位数/范围逐项与逐次记录复算比对。
`../20261026-l-results/analyze.py`仅提供JSON、哈希、列展开和统计辅助函数，不合并旧实验。

功能总览在122—126行报告22+7+2=31项通过；没有打印这31项逐次身份或错误计数，不能补造。
callback的6次完整打印在158—173行，TCP池的6次在206—221行；均无业务错误、超时、取消和打印缺项。
头部SDK记录是已失败的M.0：只出现一个已记录的进程对，不能因重复脚本或本次复算再计一次执行。
首个M.1脚本被SDK门禁阻止，随后移除该门禁的脚本才执行RPC；保留两者事实。

| 同制品对照 | 关闭中位数 | 开启中位数 | 解释 |
|---|---:|---:|---|
| callback QPS | 121436.27 | 120833.40 | −0.50%；范围重叠 |
| callback平均RTT，µs | 462.411 | 466.381 | +0.86%；范围重叠 |
| callback client CPU/RPC，µs | 5.829925 | 5.835780 | +0.10%；范围重叠 |
| callback两端`callback_batched_writes` | 0 | 0 | 贡献数完整；未命中待验证路径 |
| TCP池QPS | 13968.20 | 13970.67 | +0.018%；范围重叠 |
| TCP池平均RTT，µs | 283.119 | 283.348 | +0.081%；范围重叠 |
| TCP池client CPU/RPC，µs | 44.23055 | 46.67295 | +5.52%；范围重叠 |
| TCP池system CPU/RPC，µs | 36.68876 | 38.78932 | +5.73%；范围重叠 |
| TCP池minor faults | 796178 | 728 | −99.91%；范围不重叠 |

TCP开启组实际持有2MiB数据池和8192字节PMR元数据槽；16槽峰值只用5槽，获取全部归还，
miss/oversized/metadata failure/live均为0。首个开启run有1421次非自愿切换，其余TCP轮为5—21，
不能只取这一轮37.939µs/RPC作为CPU改善结论。三次中位数不代表统计显著性。

本次干预明显降低缺页，但没有同步降低RTT或system CPU，因此不足以支持“缺页是当前主要性能瓶颈”。
它也不能在没有缺页/CPU调用栈的情况下定位剩余分配、内核复制或调度开销。callback优化下一步应先定位
实际写入何时进入Core，确认回调内合批为何未命中；继续重复当前参数不会补出机制命中证据。

口径：

- QPS是15秒完成窗口，RTT是窗口内发起请求的cohort；callback某些轮次两种数量相差−12到+22。
- CPU/RPC来自客户端近似资源窗口，起止偏移和读计数时间仍保留；没有服务端CPU或可相加的完整RTT分项。
- 传输计数包含预热/排空，池计数还包含拆链回收；不能除以业务成功数当作同窗每RPC开销。
- `poll_timer_due_continuations`是用户态续跑，不是timerfd读取、IRQ或内核唤醒数。
- M两端kernel与K/L相同，boot ID与L相同；运行二进制SHA与K/L不同。早期perf工具版本不能当作当前kernel。
- SDK/共享库没有内容哈希；所打印合同哈希包含更多配置，但原始argv/env未返回，无法独立重算该哈希。
- 不从本轮control重建未采集的app阶段、PMU热点、线程CPU、BPF等待、RSS/PSS或设备利用率。

10项测试包含缺字段保持unknown、重复workflow拒绝累计、截断拒绝、错误QPS拒绝、身份和窗口口径。
验证命令、输入/输出及脚本哈希见[`manifest.json`](manifest.json)。
