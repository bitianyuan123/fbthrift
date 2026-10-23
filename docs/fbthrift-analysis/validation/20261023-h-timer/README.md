# H：10 µs adaptive timer 上限的六轮证据

输入是 [1548-016](../../../../tmp_log/20261023/1548-016) 的行93–480。
只分析H的六个新control；同一轮在CPU、transport、threads中重复打印的RPC行只算一次。
退役六项另有验收，本文件不把数据通路成功替代资源退役结果。

从仓库根目录复现：

```bash
python3 -B docs/fbthrift-analysis/validation/20261023-h-timer/analyze.py
python3 -B -m unittest discover \
  -s docs/fbthrift-analysis/validation/20261023-h-timer -p 'test_analysis.py'
```

输出 [20261023-h-timer.json](../../evidence/20261023-h-timer.json)。可用`--output /tmp/h-timer.json`
另存核对；工具不连接目标、不启动负载、不修改原日志。输入SHA256、全部逐轮原行号、
12端点身份记录、156条已打印线程记录及18条线程省略数一并保留。
九项回归检查重复打印一致性、向量截断、缺计数贡献者、null不可变0、候选timer实际请求、
执行/身份缺项，以及输出复现。缺数据或合同变化会报错，不生成补零后的成功结果。

## 1. 实验合同与身份

`serialize_cpu`，业务payload64B，客户端总在途上限64，连接4，闭环异步；
2秒预热、15秒测量。两端adaptive/timer，min=10000ns；baseline max=1000000ns、
candidate max=10000ns，唯一覆盖字段见原日志行93。顺序为baseline/candidate/baseline/
candidate/candidate/baseline。turn、spin、资源尺寸和业务合同由工具在覆盖前核对；
条件表没有打印的字段保持null，不伪造运行时数值。

行131–133：server仓库HEAD为`227250e17655dd9ab24a060dd18e937024c9d7f5`、clean，
binary SHA256为`59d1ad069685052d9d2513d3013ca9613f75ca57f7ef17ec95737b4a847d2fda`；
client为`cdb000085bdb8d3e1bad4b44a94514e9a38d0b0c5e10dc1f3fb0a9953012ea36`。
每端六份身份一致；client没有仓库记录，不能由server HEAD推定client编译提交。

G的busy制品是a759时期的`d99e132e…/c01cc4ff…`，本轮存在MetadataPool修改和新客户端。
[G证据](../../evidence/20261023-g-timer.json)可作为历史参考，不能将其busy与H候选当同一制品的参数对照，
也不能用G的旧record解释本轮cap10µs下的具体CPU权重。

## 2. 三轮结果

以下是逐轮统计的中位，不是合并后分位数或置信区间。

| 指标 | max1ms | max10µs | 变化 |
|---|---:|---:|---:|
| QPS | 75,631.8 | 114,114.93 | +50.88% |
| 平均RTT，µs | 790.359 | 504.798 | −36.13% |
| p99桶上界，µs | 1081.343 | 679.935 | −37.12% |
| 每轮max的中位，µs | 1726.993 | 5274.158 | +205.40%，未一致改善 |
| client近似业务窗CPU，µs/RPC | 5.068 | 6.586 | +29.96% |
| client用户态CPU，µs/RPC | 3.789 | 3.933 | +3.83% |
| client系统态CPU，µs/RPC | 1.278 | 2.653 | +107.54% |
| client生命周期平均核数 | 0.309 | 0.608 | 不等于15秒CPU窗 |
| server生命周期平均核数 | 0.632 | 1.013 | 不可直接除client成功数 |

baseline三轮QPS范围75,369–76,030，candidate114,006–114,266，没有重叠。
六轮业务错误/超时/取消均0。candidate每轮max为5.274/8.624/5.006ms，baseline为
1.727/1.724/6.938ms；不能把p99改善扩写为全部尾时延改善。
RPC主证据：candidate行142/152/162，baseline行173/183/193。

client resource边界在业务边界之后20.020–58.220µs，单次读取2.250–5.940µs；
它是近似业务窗。另保存粗粒度proc边界给出的CPU上下界，边界gap约0.525–0.617秒，
不能把粗proc上下界误写成微秒精度。server没有跨主机同一RPC窗CPU，保留`not_computed`。

## 3. 参数生效与代价

双端candidate六份计数均满足：

```text
requested_timer_ns == timer_waits * 10000
```

这证明已记录的请求间隔固定为10µs；并不证明线程每10µs准时运行。

| 连接寿命计数，三轮中位 | max1ms | max10µs |
|---|---:|---:|
| client timer请求均值，µs | 89.132 | 10.000 |
| server timer请求均值，µs | 73.453 | 10.000 |
| client timer醒来迟到均值，µs | 14.117 | 5.644 |
| server timer醒来迟到均值，µs | 19.571 | 9.287 |
| client实际timer wake次数 | 462,183 | 2,629,540 |
| server实际timer wake次数 | 432,558 | 1,658,369 |
| client provider poll次数 | 12,218,908 | 19,933,131 |
| server provider poll次数 | 11,272,311 | 17,759,028 |
| client WR/post | 15.216 | 15.996 |
| server WR/post | 13.798 | 13.858 |

请求、wake和poll是四条连接完整寿命计数，包括warmup/drain；表内只作同总体比值。
timer可重叠或被取消，不将累计请求时长当进程sleep，也不将请求均值和迟到均值加到RTT。
candidate的实际timer迟到范围client5.187–5.816µs、server8.412–9.406µs，仍需保留。

client近似业务窗自愿切换111,814→568,457；系统CPU1.445→4.541秒。
每RPC系统态成本增加比用户态更大，支持进一步查唤醒路径，但没有新调用栈，
不能把全部系统态CPU归给timerfd。已打印client最忙线程CPU约6.17→12.12秒，
自愿切换110,911→602,375；server `ThriftIO0`约8.46→14.29秒、自愿切换152,878→450,489。
各线程的采样边界独立，不能把这些值直接除15秒或与进程窗相加。

每端四份连接计数的adapter TX/RX copy、pool_miss、protocol_error、uncertain_post、write_error均0，
registration_calls=4。它们不是SDK调用次数或整个RPC零分配证明。major fault为0；
server生命周期minor fault中位36,567→51,853、采样RSS约114.9→130.7MiB，
并发窗口相同但完成业务量不同，不能据此判泄漏。H未打印OS/PSI/IRQ/UB端口数据。

## 4. 结论与最小后续实验

限制adaptive指数退避的上限已改善这个固定负载，代价是更多wake和系统态CPU。
10µs可作为这个条件的显式配置；尚未证明它适合其他包长、连接数、间歇/混合业务，
也未证明是最优参数。无需重做H六control、G busy或全矩阵。

如果下一步要优化事件循环，最小定向采样是当前同一制品的max1ms与max10µs各一次
`perf-record`，共两次，保留同一负载/窗口。来源使用有保存perf-record方案的F.2 after，
通过`focused_workflow.py --group multi --variant send --idle-poll-max-ns 10000
--layers perf-record`生成。工具先校验原始合同，采样身份必须属于当前二进制。
只打印identity与两端record；其吞吐不作为新的control成绩。

需要区分timer设置/read/epoll的CPU、provider poll/SDK锁及IO↔worker交接的调用方。
若timer路径确为主要新增成本，再评估同EventBase定时器合并；必须保持每连接deadline、
Unposted续推进、关闭取消和owner寿命。当前数据不支持立即减少锁、合并CQ或修改默认spin。
若决策必须比较10µs与busy的CPU/吞吐取舍，应另做同一制品受控对照，不能跨G/H直接下结论。
