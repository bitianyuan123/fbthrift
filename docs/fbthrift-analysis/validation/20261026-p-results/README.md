# P轮终端复算：20261026/1621-009

本目录只使用[回传终端](../../../../tmp_log/20261026/1621-009)，未访问目标机原件、未执行新负载。
结果写入[结构化证据](../../evidence/20261026-p-results.json)。原始行号、逐次数据、条件、合同、
两端身份、各组中位/最小/最大值均保留；不使用旧L数据补缺或作同制品对照。

## 复算

从仓库根目录执行：

```bash
python3 -B docs/fbthrift-analysis/validation/20261026-p-results/analyze.py --check
python3 -B docs/fbthrift-analysis/validation/20261026-p-results/test_analysis.py
```

`analyze.py`不带`--check`时重新生成证据；带`--check`逐字节比较已保存结果。
只依赖Python标准库，不导入后续可能修改的生产分析工具。12项回归测试检查缺失指标保留、
SG机制与业务收益同时存在、回调边界语义、QPS/CPU分母、身份、直方图、阶段覆盖与重复记录。
源日志、脚本、测试、说明和结果的SHA256见`manifest.json`。

## 完成与缺失

| 阶段 | 执行完成证据 | 已回传详细指标 | 还缺什么 |
|---|---:|---:|---|
| 新制品功能 | 31，三套overview均passed | 无逐次业务指标要求 | 不是本地重跑功能 |
| P0 control | 30，scope及30条完成短记录 | 27，9条件×3 | condition9：multi/timer的3次指标 |
| P1 gather功能 | 4，完成短记录及phase成功 | 4次功能完成状态 | 不当作性能重复 |
| P1 gather control | 12，4条件×3 | 12 | 无指标分页缺口 |
| P2 app | 2 | 2 | 只含TCP与shared/gather1，没有gather8 |

本轮报告新执行79对进程。P0 `capture_status=completed`而`reporting_status=incomplete`是打印上限，
不是负载失败。只读续页`next_condition=9`即可补回缺失指标，不能以缺指标为由重跑30次。
所有phase仍为`performance_acceptance=pending…`，本次分析不将它改为通过。

所有41条详细记录的业务错误、超时、取消均0，QPS分母15秒；窗口偏移和资源读取结束时刻逐次保留。
P0/P1各条件重复0/1/2，P2各一次。校验实际参数、双端显式flag、合同、HugeTLB页型、
连接计数覆盖、Part/post直方图及SG计数。各阶段可执行文件SHA一致：

```text
server 644a5255a47f1de2ae51ab6efd2ead64f16c68fadf4726a1938843baa662a1e9
client 64bf24ed5128dec232a0d3198e34524d2cce423c620019799de3d371de7c3af9
server repository HEAD 33bb72fd60e4f21e503e1d05ff75081d7a6c3db8 (clean)
```

HEAD不证明构建来源，二进制SHA不覆盖SDK/动态库内容。client1 IO、server1 IO+3 CPU；
client固定CPU0–3/NUMA0、server CPU48–51/NUMA1。small=C1/K1，multi=C64/K4，均为64B、
`serialize_cpu`、闭环异步、2秒预热/15秒测量。URMA实际2MiB HugeTLB，copy/miss/credit-stall/uncertain/error
等已打印传输计数全部为0，含义只限其计数范围。

## 性能读数

下表除P2外各3次，列为各指标独立中位；QPS另列最小/最大。P99是直方图桶上界，
max是“每次最大值”的中位，不是合并样本的最大值或分位数。完整逐次和所有范围见JSON。

| phase/point/arm | QPS中位 [min,max] | 平均RTT µs | P99上界 µs | 每次max中位 ms | client CPU/RPC µs |
|---|---:|---:|---:|---:|---:|
| control/small/busy | 48046.6 [48036.5,48127.8] | 19.560 | 21.503 | 0.817 | 20.811 |
| control/small/fixed | 47762.8 [47696.1,47918.6] | 19.673 | 21.759 | 0.834 | 20.851 |
| control/small/shared | 47869.7 [47775.3,47936.3] | 19.647 | 21.759 | 0.523 | 20.807 |
| control/small/tcp | 17667.7 [17642.1,17780.4] | 56.236 | 62.463 | 0.598 | 6.705 |
| control/small/timer | 47620.7 [47541.3,47961.1] | 19.748 | 21.503 | 1.312 | 20.905 |
| control/multi/busy | 118838.0 [118579.2,119114.6] | 446.445 | 532.479 | 1.859 | 8.411 |
| control/multi/fixed | 112104.1 [111295.5,113323.7] | 513.702 | 712.703 | 9.203 | 6.682 |
| control/multi/shared | 121764.9 [120925.8,122089.3] | 459.515 | 655.359 | 5.139 | 5.849 |
| control/multi/tcp | 166244.7 [162450.2,167038.6] | 352.929 | 438.271 | 2.574 | 2.097 |
| gather/small/gather1 | 47422.1 [47419.5,47828.7] | 19.797 | 21.759 | 0.978 | 21.000 |
| gather/small/gather8 | 47710.4 [47589.3,47764.3] | 19.717 | 21.759 | 0.894 | 20.881 |
| gather/multi/gather1 | 122180.9 [121731.5,123332.9] | 457.334 | 655.359 | 2.672 | 5.850 |
| gather/multi/gather8 | 182263.6 [180653.7,184863.1] | 309.927 | 434.175 | 2.460 | 4.071 |
| app/multi/shared | 121633.1 | 461.287 | 655.359 | 3.021 | 5.797 |
| app/multi/tcp | 167601.8 | 350.035 | 438.271 | 3.335 | 2.067 |

P0 multi fixed→shared：QPS+8.62%、平均RTT−10.55%、client CPU/RPC−12.47%；三列范围不重叠。
系统态CPU/RPC−33.57%，用户态范围重叠。shared→busy的QPS−2.40%、client CPU/RPC+43.80%，
P99−18.75%、本批最大值较小。busy不能作为免费消除等待的方案。

P0 small各URMA策略client近1核，timer为0.99694核；TCP约0.11837核。
timer相对TCP QPS+169.54%、平均RTT−64.88%，但client CPU/RPC+211.81%。
这是当前仍未关闭的CPU代价，不能因为低时延已领先TCP就忽略。

## SG命中及仍需解释的成本

P1 multi gather1→8：QPS+49.18%、平均RTT−32.23%、P99上界−33.75%、client CPU/RPC−30.41%，
三次范围均不重叠。client用户态−21.79%、系统态−52.42%；client近似业务窗平均核数反而
0.71504→0.74103，因为处理更多RPC。不能把CPU/RPC下降等同总CPU下降。

gather8每次client有51.0–52.6万SG WR，server有43.7–46.1万；gather1为0。
成功WR/post的client中位8.748→1.415、server13.390→1.661，是多Part合一WR之后的读数。
它不能单独解释为批量效果变差。JSON同时保留Part/write、WR/Part、posts/Part、SG Parts/WR和直方图。
连接生命周期client成功WR中位−73.53%，post/CQE却+63.64%，server post/CQE+77.96%；
这些统计含预热/排空，只能作为提交与完成处理的后续线索，不能除以业务窗成功RPC。

small/gather8每次client仅1个2Part聚集，server0，主要业务没有SG命中。
small的QPS范围重叠；无证据把这一组轻微差别归因业务SG优化。

P1 gather8相对P0 TCP，multi QPS+9.64%、平均RTT−12.18%，但client CPU/RPC仍+94.14%。
两阶段使用相同制品与放置；P1没有交错TCP，可能存在时间漂移，不能把它写成严格同阶段验收。
P0 shared与P1 gather1单独列作漂移参考，不合并为6次。

## 时延分解：有效部分与已确认的仪表边界

client保留TCP2514、URMA1825个成功有序样本；三段之和与同样本total精确相等，零缺失/非法。
但`RequestCallback::onResponse()`在响应投递中依次调用`requestSentHelper()`、`replyReceived()`：

```cpp
// thrift/lib/cpp2/async/RequestCallback.h, RequestCallback::onResponse
requestSentHelper();
// protocol/decompress/exception handling as configured
replyReceived(std::move(state));
```

所以TCP/URMA `request_sent_to_reply_received`均值45.4/46.2ns是响应回调投递间隔。
`start_to_request_sent`为362.536/472.101µs，已包含几乎全部RPC往返。
这些历史字段保留原貌，不能命名为“发送排队”“网络等待”或据此说明本地编码占全部RTT。
修复客户端测量需要新的真实channel写入/响应到达边界；旧数值不会通过重命名变成新的测量。

server本机CallTimestamps保留TCP2850、URMA2045条，容量4096，零丢弃、零非法，四段有同样本可加性：

| server本机区间 | TCP均值 µs | URMA shared/gather1均值 µs |
|---|---:|---:|
| readEnd→processBegin | 3.206 | 3.957 |
| processBegin→processEnd | 103.925 | 123.084 |
| processEnd→writeBegin | 0.759 | 0.801 |
| writeBegin→writeEnd | 42.539 | 77.812 |
| readEnd→writeEnd | 150.429 | 205.653 |

该区间包含队列/线程交接/框架/编码和写入等待，不能等同handler CPU。
两组本机total差55.223µs，其中write区间差35.272µs、processing区间差19.159µs，适合优先定位。
它们属于各自server生命周期样本，不与client样本一一对应，不能从client RTT减去server均值推导网络。
这也不是gather8的剩余时延；新候选尚缺相同app诊断。

P2相对P0：shared QPS−0.11%、平均RTT+0.39%，在P0范围内；TCP QPS+0.82%、平均RTT−0.82%。
单次app与独立控制批次的差别只能说明本次观测扰动量级，不能证明采样“零开销”。
无新perf/PMU/BPF、线程CPU、设备或IRQ明细，不能据此完成所有系统瓶颈归因或首版验收。
