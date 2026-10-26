# Q轮：旧P补打印与两对新record

输入为[1700-010](../../../../tmp_log/20261026/1700-010)及[1621-009](../../../../tmp_log/20261026/1621-009)。
输出为[紧凑证据](../../evidence/20261026-q-results.json)，保留逐次数据、源行号、合同/身份、
各观察窗口与范围，不重复保存巨大直方图。没有访问目标机或执行新负载。

## 重现和完整性

```bash
python3 -B docs/fbthrift-analysis/validation/20261026-q-results/analyze.py --check
python3 -B docs/fbthrift-analysis/validation/20261026-q-results/test_analysis.py
```

仅依赖Python标准库。脚本直接解析两份终端，独立校验重叠运行的身份、指标和样本数，不调用生产分析工具。
13项回归检查执行/补打印计数、CPU分母、server时钟域限制、页/arena容量、身份、decode覆盖、
self/children列和省略量。`manifest.json`固定输入、脚本、测试、本文和结果的SHA256。

- 五节旧结果补打印全部完成，没有新增旧工作点的负载。
- P0最后condition9补回3次，结合P日志已有27次，现在30次指标完整。
- 两端process CPU覆盖旧control30对+gather12对；旧app和线程各2对。
- 新增仅两对record：TCP `0000-6b7873e803`、gather8 `0001-eb42ecdace`。
- 新record四端采集/解码成功，1.000–1.157秒完成解码；不再有旧300秒children解码故障。
- checkout已更新为`417ed00899993310a4df53b16a95b6d73054c995`，两端可执行SHA仍为P制品
  `644a5255…`/`64bf24ed…`。这是保留旧制品采热点，不是新的Core/仪表修改已测。

## 补全P0默认timer

64B/C64/K4、adaptive/timer、10µs–1ms、shared0、gather1，各3次：

| 指标 | 中位 | 最小–最大 |
|---|---:|---:|
| QPS | 74,984.53 | 74,240.33–75,075.13 |
| 平均RTT µs | 796.714 | 795.839–806.259 |
| P99桶上界 µs | 1064.959 | 1064.959–1081.343 |
| 每次max ms | 1.724653 | 1.707782–1.736463 |
| client CPU/RPC µs | 5.121344 | 5.097988–5.134437 |

同批timer→fixed10µs：QPS+49.50%、平均RTT−35.52%、CPU/RPC+30.48%。
timer→shared/fixed10µs：QPS+62.39%、平均RTT−42.32%、CPU/RPC+14.21%。
只缩短退避能提高吞吐，但有CPU代价；不能把低CPU的默认timer当作吞吐容量。

第一轮window成功1,124,768、cohort成功1,124,811，二者因边界在途请求而不同。
QPS分母是window成功/15秒；RTT是cohort，不强行要求两种count相等。

## 新record业务与采样扰动

每种一次，均64B/C64/K4；这张表不能替代三重复control：

| transport | QPS | 平均RTT µs | P99桶上界 µs | max ms | client CPU/RPC µs |
|---|---:|---:|---:|---:|---:|
| TCP | 168,206.53 | 349.062 | 438.271 | 1.542633 | 2.111434 |
| URMA shared/gather8 | 180,535.67 | 311.817 | 434.175 | 3.873806 | 4.091568 |

SG8相对TCP：QPS+7.33%、平均RTT−10.67%、client CPU/RPC+93.78%。P99接近但本次max更高。
相对各自旧control中位，TCP QPS+1.18%/CPU+0.68%，SG8 QPS−0.95%/CPU+0.50%。
这支持继续用本次热点定位，但不是独立、配对的采样开销实验或尾部验收。
记录窗口只有配置的10秒，业务窗15秒；实际完整时间对齐未回传，不能用热点百分比乘业务CPU得到函数CPU/RPC。

## 双端CPU和内存窗口

以下均为每次process首/末采样之间的平均核数，再取3次中位；不是业务窗平均。
URMA client采样生命周期约21.5秒、server约22.2秒，TCP约16.2/17.1秒，包含范围不同。

| 旧工作点 | client核数 | server核数 | client采样RSS峰值中位 MiB | server采样RSS峰值中位 MiB |
|---|---:|---:|---:|---:|
| C1 TCP | 0.119 | 0.369 | 10.54 | 43.48 |
| C1 timer | 0.929 | 1.278 | 15.61 | 73.75 |
| multi TCP | 0.347 | 1.207 | 10.54 | 108.11 |
| multi timer | 0.310 | 0.705 | 35.14 | 117.08 |
| multi fixed | 0.610 | 1.129 | 34.64 | 134.12 |
| multi shared | 0.576 | 1.176 | 34.64 | 133.87 |
| multi busy | 0.821 | 1.298 | 34.64 | 134.79 |
| multi gather1 | 0.575 | 1.174 | 34.73 | 130.59 |
| multi gather8 | 0.595 | 1.311 | 36.27 | 135.01 |

所有42个server CPU边界记录明确为`not_computed`，原因是两机monotonic时钟域未经验证。
不能把server生命周期CPU除以client15秒成功数。client另有同本机近似业务窗getrusage和采样CPU上下界；
TCP后边界缺失时只有lower bound，不把缺失upper填成0。所有process窗口major fault为0；minor fault包含启动等阶段，
不能当成每RPC热路径缺页。

**修正第50章旧容量读法：2MiB是页大小，不是所有工作点的arena容量。**
P所有small URMA条件每连接映射2MiB，K1每端2MiB；所有multi及P1 gather条件每连接映射4MiB，K4每端16MiB。
逻辑容量small1,064,960字节、multi3,394,560字节，HugeTLB页大小均2,097,152字节。
这些是连接arena映射，未包含metadata、队列、代码及其他资源；RSS也不能替代完整注册资源账本。
原始日志及P证据未改，Q证据按每种条件/端点复算并记录纠正。

## 旧app局部阶段和线程

这是P2的TCP与shared/gather1，不是gather8。补打印得到独立processor/executor样本：

| server阶段 | TCP均值 µs | URMA gather1均值 µs |
|---|---:|---:|
| processor preRead→postRead | 0.131 | 0.172 |
| processor postRead→preWrite | 0.614 | 1.001 |
| processor preWrite→postWrite | 0.086 | 0.076 |
| executor wait | 1.123 | 1.808 |
| executor run_wall | 1.963 | 2.569 |

processor样本2849/2042，executor2850/2045；均无丢弃，scheduler检测5个executor且5个观察器均已安装，
只有1个executor承接任务。EventBase样本TCP119、URMA1144，采样分辨率1µs，busy/idle是墙钟而非CPU。
不能将这些阶段与CallTimestamps的process区间103.925/123.084µs逐项相减，或拼成逐请求因果链。
编码区间不包含所有尺寸计算、分配和框架开销，低数字不表示序列化路径全部已消除。

线程打印31条，仍省略21条。URMA client最忙线程11.32秒CPU，占已打印线程CPU98.69%；
runqueue等待3.512ms，自愿切换970,276次、非自愿14次。TCP对应5.22秒、0.217ms、39,558/8次。
这些是各自线程采样生命周期，不能除以业务数或直接证明同一锁造成切换。
server ThriftIO0在两组分别10.87/13.87秒；URMA另有未具名`fbthrift_transp`线程3.30秒CPU、
其中system2.45秒。它的功能角色和冷热阶段未识别，不预先归因给RPC热路径。

旧client requestSent依然是响应投递补调。request_samples的P99是原始样本nearest-rank，
server_summaries/processor/executor的P99是桶上界；因此与P先前原始同请求样本的P99略有差别是正常定义差异。

## record热点及覆盖

| endpoint | 有效samples | sampled/reported TID | 已打印符号的TID | 未展开TID |
|---|---:|---:|---:|---:|
| TCP server | 1165 | 13/13 | 4 | 9 |
| TCP client | 369 | 6/6 | 4 | 2 |
| SG8 server | 1593 | 16/16 | 4 | 12 |
| SG8 client | 803 | 10/10 | 4 | 6 |

总3930样本，4端source表完整读取，report记录lost samples均0；symbol_quality仍为`not_assessed`。
self表共有234条未解析地址行、children表859条，不等于这些行的事件成本占比。
终端打印219条self/children符号行，选中线程内省略3841条，未展开线程另有765条；没有打印调用栈。

SG8 client主线程self Top8中的vDSO三个地址合计16.72%，`bondp_poll_jfc`5.38%、
`pthread_spin_lock`3.40%、`Lease::reset`2.80%、`el0_svc`4.01%。这些都是全endpoint的`cycles:P`事件成本百分比，
不是CPU利用率或该线程内百分比。未解析vDSO与时间读取实现有关的线索需要符号/调用路径确认，
不能直接把16.72%归给某一次benchmark clock；单凭flat表也不能把spin_lock全部归给某个SDK锁。

server IO线程self事件份额TCP53.54%、SG857.02%；3个CPU worker分别合计约46.46%/43.01%。
SG8 server IO Top8含队列addWithPriority1.94%、bondp_poll_jfc1.84%、pthread_spin_lock1.15%；
某CPU worker Top8还出现MetadataPool::wrap0.75%、Core::acquireTx0.52%。
这些支持继续分析轮询、提交/退役、池借还和线程交接，不能证明它们已解释全部CPU差距。
Children主要显示EventBase祖先；累计百分比相互重叠，不与self相加，也不据flat表构造调用关系。

后续应针对SG8当前候选做函数与机制验证，并复测已实现的空progress优化；无需重跑旧全量日志。
新channel时延仪表仍需新二进制，Q没有提供它的数据。双端精确业务窗CPU、调用栈/锁归属、
当前gather8应用阶段及容量曲线仍未闭合，首版性能基线未验收。
