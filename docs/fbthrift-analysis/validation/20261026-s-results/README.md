# S 轮：四臂 CPU 对照、同请求 replyReady 与旧 R 补打印

输入：[1915-012](../../../../tmp_log/20261026/1915-012)，856 行。输出：[20261026-s-results.json](../../evidence/20261026-s-results.json)。
本地只解析用户终端，没有访问测试机或执行负载。JSON 保留逐次数字、源行号、制品、合同、窗口、机制计数和省略量；
旧 R 的身份/合同引用 [R 证据](../../evidence/20261026-r-results.json)，没有复制旧原件。

```bash
python3 -B docs/fbthrift-analysis/validation/20261026-s-results/test_analysis.py
PYTHONHASHSEED=73 python3 -B docs/fbthrift-analysis/validation/20261026-s-results/analyze.py --check
```

依赖 Python 标准库和仓库内 R/Q 分析脚本的列解码、分母检查、统计函数。
20 项测试覆盖精确重现、错误 QPS/CPU 分母、旧 app 冒充新数据、错误身份、缺失 replyReady、错误同样本求和、
配置与实际 flag 不符、关闭 yield 却出现计数、线程省略量、跨机 CPU 归一、交错顺序和单并发回退。
`manifest.json`记录源、依赖、脚本、测试、本文和结果的 SHA256。

## 执行、身份和边界

- 第 20–160 行补打印旧 R app：TCP `0000-5ddb4ee8ba`、SG8 `0001-5e64d77a8d`；app、线程、CPU 三节均完成。这两对不计入新测试。
- 新标准功能 22+7+2=31 对通过；四臂另有 8 对字节验证，第 213 行汇总 validated。
- control 24 对：small/multi × TCP/SG8/SG12/SG8-spin8us × 3 次。按 repeat、负载点和上述四臂顺序交错。
  第 247 行执行完成；第 248–303 行分两页各打印 12 次，第一页面额耗尽不是负载失败。
  第 305–556 行双端 CPU 分 5+3 个条件续完，共 48 个 endpoint 记录。
- 新 app 2 对：TCP `0000-6f5b39e248`、SG8 `0001-55339fe4af`。第 699–713 行执行/打印完成，715–854 行补打印 app/线程/CPU 三节。
- 新执行总数 **65 对 = 31+8+24+2**。runner.log 再打印的 24 个完成事件和 48 个原件获取事件不是新运行。
  无新增 record、PMU、BPF，也没有本轮函数热点证据。
- 目标 server HEAD **0a13aad013f9c9b7197cc279ca1433004e345071**，clean；不能替换成分析时工作区 HEAD。
  server SHA `d9b9ec4e1949a3211636402523d381d1f1c480955e5cd1dcf86ef3d674deae19`；
  client SHA `6083f32aee07eb9c72abcc6e2acdd30318a09bcad0de2c8f79e4202b8081d180`。
  新 control/app 的双端 SHA 相同。client 源仓库身份未打印。

功能只有汇总和目标工作流核验标记，没有逐次原件。终端解析能核对已打印信息，不能独立读取未回传的目标文件。

## 业务和候选对照

64B `serialize_cpu`，闭环异步；small C1/K1，multi C64/K4。client 1 IO；server 1 IO+3 CPU。
client CPU0–3/NUMA0，server CPU48–51/NUMA1；预热 2s、业务窗 15s、允许排空 5s。
URMA 使用 SEND、shared timer 固定 10µs，RX-yield 和 callback batch 关闭。
SG8/SG12 均 active-spin 50µs、minimum 8µs；short-spin 只将 active-spin 改为 8µs。polls-per-turn=8、turn budget=25µs 不变。

以下是三次中位，QPS 同时列范围；其他指标的逐次/min/max 见 JSON。P99 是直方图桶上界，max 中位不是极端分位数。

| 负载/臂 | QPS 中位 [最小, 最大] | 平均 RTT µs | P99 上界 µs | max 中位 ms | client CPU/RPC µs |
|---|---:|---:|---:|---:|---:|
| small TCP | 16,687.20 [16,659.60, 16,698.60] | 59.566 | 66.559 | 0.953 | 8.607750 |
| small SG8 | 48,951.80 [48,859.93, 49,173.07] | 19.269 | 20.991 | 0.847 | 20.368767 |
| small SG12 | 48,864.80 [48,749.67, 49,116.73] | 19.318 | 20.991 | 0.617 | 20.407187 |
| small SG8-spin8us | 29,667.20 [29,612.13, 29,753.80] | 32.632 | 38.911 | 0.395 | 17.512938 |
| multi TCP | 166,529.60 [164,965.60, 168,965.13] | 353.214 | 442.367 | 2.377 | 2.074843 |
| multi SG8 | 179,177.87 [177,516.27, 180,795.40] | 315.679 | 425.983 | 2.550 | 3.893024 |
| multi SG12 | 178,539.93 [177,731.73, 181,523.47] | 316.958 | 421.887 | 2.430 | 3.865754 |
| multi SG8-spin8us | 179,805.60 [179,477.73, 180,593.93] | 314.292 | 434.175 | 2.498 | 3.308616 |

multi SG8 相对 TCP：QPS +7.595%、RTT −10.627%、client CPU/RPC **+87.630%**。
short-spin 相对 TCP：QPS +7.972%、RTT −11.019%、CPU/RPC 仍 **+59.463%**。因此没有达到主要 URMA 额外成本收敛的目标。

SG8→short-spin 的 multi CPU/RPC 中位降低 15.0117%，逐次 −14.819/−15.012/−15.108%，三个范围分离；
QPS +0.350%、RTT −0.439%，范围交叠；P99 中位 +1.923%。user CPU/RPC −22.988%、system CPU/RPC +18.016%。
short-spin 的最大值 3.909ms，三次实验不能证明尾部稳定，也不能用 QPS 中位小幅增加宣称吞吐改善。
small 中 short-spin QPS **−39.395%**、RTT **+69.349%**、P99 **+85.370%**，CPU/RPC −14.021%；不宜全局默认。

SG8→SG12 的 multi QPS −0.356%、RTT +0.405%，范围交叠；CPU/RPC −0.7005%，逐次 −1.530/−0.636/−0.651%。
较小 CPU 下降和聚集机制命中是事实，但没有明显业务收益。small client 生命周期只有 1 个 2-Part gather WR，
server 无 gather WR，不能把 small 的结果解释为业务 SG12 收益。

## post、轮询和系统成本

下表是连接生命周期计数的三次中位。计数含预热、排空和连接控制活动；不能除以 15 秒业务窗 RPC 数。

| multi 臂/端 | SEND WR | post / SEND CQE | poll | 空 poll 比例 | timer_settime | Parts/gather WR |
|---|---:|---:|---:|---:|---:|---:|
| SG8 client | 506,771 | 347,999 | 40,810,521 | 98.609% | 1,045,249 | 6.232 |
| SG12 client | 402,904 | 336,491 | 39,882,456 | 98.626% | 1,060,113 | 7.660 |
| short-spin client | 497,810 | 342,409 | 13,062,908 | 95.769% | 1,315,425 | 6.247 |
| SG8 server | 417,034 | 235,487 | 27,793,242 | 98.216% | 281,651 | 7.372 |
| SG12 server | 397,039 | 222,586 | 28,057,805 | 98.324% | 296,107 | 7.708 |
| short-spin server | 406,450 | 221,418 | 7,146,835 | 93.441% | 532,531 | 7.559 |

SG12 减少 WR 多于减少 post，不能将少发 WR 等同于同等比例减少门铃。
short-spin 减少空轮询、增加 timer 活动，与 user CPU 降低及 system CPU 增加相符；现有证据不等于内核逐函数归因。
所有已打印 URMA copy、pool miss、credit stall、uncertain、protocol/write error 均 0，RX-yield 关闭且计数为 0。
参数、有效 argv 和 feature-validation 已打印，但没有独立展开实际 summary 的 spin 字段，也没有 TX bitmap-RMW 专项计数。

| control 臂 | client 近似业务窗核数 | client / server 生命周期核数 | client / server 采样 RSS 峰值中位 MiB |
|---|---:|---:|---:|
| small TCP | 0.1434 | 0.1437 / 0.3491 | 10.49 / 43.44 |
| small SG8 | 0.9972 | 0.9295 / 1.2768 | 15.57 / 71.52 |
| small SG12 | 0.9970 | 0.9286 / 1.2810 | 15.55 / 73.75 |
| small short-spin | 0.5197 | 0.4853 / 0.9251 | 18.41 / 57.43 |
| multi TCP | 0.3455 | 0.3445 / 1.2318 | 10.49 / 110.23 |
| multi SG8 | 0.6972 | 0.5597 / 1.2897 | 36.17 / 133.81 |
| multi SG12 | 0.6902 | 0.5535 / 1.2653 | 35.23 / 136.34 |
| multi short-spin | 0.5969 | 0.4814 / 1.2291 | 36.11 / 133.92 |

client getrusage 业务窗读数有已打印边界偏移；process 为首末采样窗。TCP 生命周期约 16.1/17.1s，
multi URMA 约 21.5/22.2s；不得混用。28 组新旧 CPU 中 client 为 20 bounded、8 partial_bounds，server 全部 `not_computed`。
server 和 client 单调时钟未经校验，不能推算 server 业务 CPU/RPC。所有 process major fault 为 0，minor fault 不能据生命周期归给稳态分配。
hugetlb 页为 2MiB；small arena 每连接 2MiB、K1；multi 每连接 4MiB、K4，每端合计 16MiB。RSS 不等于 arena。

## 新 app：同请求局部分解和独立观测

新 app TCP/SG8 QPS 165,218.07/179,705.13，完整业务均值 RTT 356.377/315.075µs，CPU/RPC 2.068846/3.855551µs。
相对对应 control，中位 QPS −0.788/+0.294%、RTT +0.896/−0.191%，均位于 control 范围。
只有一次 app，不能据此精确测定仪表开销。app RSS 为 TCP 31.40/162.25MiB、SG8 52.46/187.38MiB，包含仪表内存，不能取代 control RSS。

client 保留 TCP 2,478、SG8 2,695 个成功样本；channel missing/invalid/zero-first-frame 均为 0。
保留样本 RTT 368.275/321.947µs，比完整 cohort 高 3.338/2.181%；采样人口差异已经可见。
Rocket request_write 为 51.275/48.500µs、response-round-trip 为 316.118/272.515µs，
first-response-frame 为 316.041/272.436µs。first-frame 包含在 response interval 内，不能相加；
channel 可能因响应先到而补记写完成，不能等同硬件 SEND CQE 或纯网络 RTT。
legacy requestSent 三段仍由响应回调补调，只有算术分割意义，不能称真实发送边界。

server 同请求样本 TCP 2,809、SG8 3,056，容量 4,096；replyReady 完整覆盖所有 retained ordered 样本，无 missing/invalid/dropped。

| 同请求 server 区间 | TCP 均值 µs | SG8 均值 µs |
|---|---:|---:|
| readEnd→processBegin | 3.275 | 3.570 |
| processBegin→replyReady | 1.126 | 1.390 |
| replyReady→processEnd | 106.562 | 95.649 |
| processEnd→writeBegin | 0.662 | 0.754 |
| writeBegin→writeEnd | 43.424 | 70.784 |
| readEnd→writeEnd | 155.050 | 172.148 |

本路径 `executeRequest` 在 CPU 执行入口重写 processBegin；incoming CPU 排队属于 readEnd→processBegin。
processBegin→replyReady 含 CPU 执行和回复 payload 准备；replyReady→processEnd 含发布、排队及 IO 消费，**不是纯排队时间**。
后者占同样本 process 总和 TCP **98.954%**、SG8 **98.567%**。这个大段在 TCP 同样存在，不能归为 URMA 独有。
五段同请求精确求和为 total；P99 不可相加，也不能用 server total 从 client RTT 相减推算网络。
SG8 write 阶段仍比 TCP 长，但它包括 WriteBatcher 等待到完成回调，不能直接归给 provider/hardware。
新 app 只测正常 50µs SG8；不能把这些时延数字直接赋予 SG12 或 short-spin。

独立样本另见：processor preRead→postRead TCP/SG8 0.113/0.117µs；postRead→preWrite 0.647/0.874µs；
preWrite→postWrite 0.087/0.077µs。executor wait 1.131/1.354µs、run-wall 1.963/2.317µs，
支持处理函数和请求入队本身较短的判断；这些独立观察不能从同请求 process 减去。
processor 样本 2,807/3,054；executor 2,809/3,056；5 个检测到的 executor 全安装 observer，其中 1 个有任务，
1 个 resource pool 本来没有 executor，没有缺失 pool 条目。所有 coverage dropped/pool-miss/invalid 为 0。
EventBase 样本 121/1,230，busy-wall 80.810/13.180µs、idle-wall 50.678/1.944µs；
循环样本频率与请求人口不同，不能用其均值重建请求排队。

线程仅输出 CPU 前 4 个：TCP client/server 省略 3/12，SG8 省略 6/15 个生命周期。
server `ThriftIO0` CPU TCP 11.04s、SG8 15.53s；runqueue wait 0.733/1.420ms；
client 主工作线程 5.14/11.16s，runqueue wait 0.050/2.376ms。它们是线程生命周期计数，不能除以业务窗 RPC 数。
额外 CPU 集中在 IO 相关线程；上述调度等待量并不能证明约 100µs 回复交接来自 OS runnable 队列。

## 可定位的问题和仍缺的证据

1. short-spin 在 multi 的 CPU 收益已具三次一致方向，但 small 明显回退，说明策略应按实际活跃连接/就绪批次验证，不能只调一个全局默认。
2. SG12 机制命中而 CPU 只降约 0.7%，继续增大 gather 上限不是当前主要方向。需要分清 WR 构造、post、poll/timer 和 EventBase 占用。
3. 同请求回复准备完成后的交接很长，但 TCP 也存在；优先定位执行器→IO 发布、IO 每轮工作预算和 WriteBatcher 实际提交边界。
4. URMA 客户端 CPU/RPC 即使短 spin 仍高 TCP 59.5%，写段也有额外时长。没有本轮 record/PMU、精确 post 提交边界和候选 app，不能称瓶颈已经消失。
5. R→S 同名 SG8 的 multi QPS +0.854%、CPU/RPC +0.705%；跨版本、跨时段且包含多个修改，不能用它宣称任一补丁收益或退化。
6. 两个 64B 闭环负载点不能代表饱和上限、其他 payload、连接规模、开环排队、异常和极端尾部。首版性能基线仍未验收。
