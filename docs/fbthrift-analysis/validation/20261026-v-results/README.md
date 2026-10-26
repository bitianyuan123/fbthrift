# V轮证据复算

[2230-015](../../../../tmp_log/20261026/2230-015)是唯一新终端输入；
[U证据](../../evidence/20261026-u-results.json)只用于同turn1跨版本趋势核对。
输出：[V逐次证据](../../evidence/20261026-v-results.json)。分析正文见[56章](../../56-20261026-v-current-profile-and-timer-cost.md)。

```bash
python3 -B docs/fbthrift-analysis/validation/20261026-v-results/test_analysis.py
PYTHONHASHSEED=73 python3 -B docs/fbthrift-analysis/validation/20261026-v-results/analyze.py --check
```

26项测试和逐行解析器核验：51对执行、三阶段相同制品、参数/argv/绑定、三次交错顺序、
15秒业务QPS分母、CPU分区、传输实际counter/内存、六段分区与覆盖、hash采样策略、
完整当前499Hz record的29294样本、TID/表/DSO分区、未知地址和重叠union。
人为损坏的采样策略/drop、self完整性和DSO权重均被拒绝。

输入/分析helper/交付件SHA256见[manifest](manifest.json)。解析器依赖Python标准库、Git和已提交T/S/R/Q helper；
采样源码证据读固定`fa3152d8088c3debef20407d54a37ff15da01266`的client.cpp和RequestSampling.h Git对象。
不会访问测试机、启动负载或改变原件。`--check`要求输出逐字复现；hashseed变化检查排除集合遍历导致的不稳定序列。

关键结果：multi TCP/URMA QPS166600.40/177646.40，mean352.417/315.743µs，
client CPU/RPC2.064700/3.186947µs，URMA仍高54.354%。相对U吞吐−2.282%、CPU−.0845%，
不是组合补丁收益证明。新record四端全self读取完成，现制品timerfd client self5.63%，SDK DSO self3.62%；
self百分比不乘control业务CPU，不把children当self，不把未解析地址命名函数。

server六段TCP2825/URMA3019样本，无drop；写前38.675/42.304、写后4.724/14.036µs，
回复交接106.185/107.826µs。client实际hash样本2463/2611、drop0，原始连接覆盖未打印。
跨主机业务窗对齐仍未建立，server本机阶段有效、server业务窗CPU/RPC未计算。

没有新PMU/BPF/IRQ或容量证据。51对完成不代表基线验收；窗口、样本和制品边界都写在JSON的`scope/limits`中。
