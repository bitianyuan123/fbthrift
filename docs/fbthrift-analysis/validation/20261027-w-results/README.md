# W轮证据复算

新输入：[0845-001](../../../../tmp_log/20261027/0845-001)。
[V证据](../../evidence/20261026-v-results.json)用于同参数跨版本趋势与旧record身份核对；
输出：[W逐次证据](../../evidence/20261027-w-results.json)，正文：[57章](../../57-20261027-w-timer-results-and-baseline-gaps.md)。

```bash
python3 -B docs/fbthrift-analysis/validation/20261027-w-results/test_analysis.py
PYTHONHASHSEED=73 python3 -B docs/fbthrift-analysis/validation/20261027-w-results/analyze.py --check
```

27项测试及解析器核验49对新执行、两阶段稳定制品、实际argv/绑定、三重复交错顺序、
15秒QPS分母、CPU分区、传输计数和实际内存、同请求六段分区、hash采样策略及旧record四端focus失败。
末尾两条app完成记录是runner补印；不增加执行总数。

focus的return129、0样本、usage尾部和原文件未改变都保留；异常被记作缺失归因，不改写为成功或零开销。
原V self/event/样本数/文件大小逐项核对，旧29294样本有效性与本次补充分析失败分开记账。
改变raw大小、虚构focus样本、错误采样策略和丢弃样本的测试均被拒绝。

依赖Python标准库、Git和T/S/R/Q helper。采样源码读取固定实测server提交
`762d7e1cc42074da91cfb9a92af8b6264ffe7a90`的Git对象，client checkout未打印。
[manifest](manifest.json)记录输入、helper和交付件SHA。脚本只读取本地终端及Git对象，不访问测试机或运行负载。

multi TCP/URMA：QPS165150.53/178431.20，mean357.274/315.312µs，CPU/RPC2.050389/3.158017µs，
差距+54.0204%。较V总CPU−.9078%、吞吐+.4418%，范围重叠；client settime−6.005%、system/RPC−8.063%，
支持进一步检查timer，不证明单补丁因果收益。server2855/3030样本六段有效，写后4.623/15.020µs，
公共reply交接102.548/103.159µs。server业务窗CPU/RPC未计算，没有新record/PMU/BPF或容量证据。
