# 1325-007：最后候选未通过P99门槛，首版按已知缺陷定版

2026-10-27。来源：[1325-007](../../tmp_log/20261027/1325-007)、
[逐运行证据](evidence/20261027-ab-closeout-results.json)、[复算说明](validation/20261027-ab-results/README.md)。

**采集、恢复和所需打印均已完成。唯一最后候选不采用，首版选择原AA制品，带已知缺陷交付。**
[最终交付清单](baselines/fbthrift-urma-rpc-v1-final.json)记录版本完成；
[AA不可变快照](baselines/fbthrift-urma-rpc-v1-known-defects.json)继续保留原值与SHA。
原严格目标“相比TCP不存在显著URMA附加瓶颈”仍未通过。剩余候选和本版新增采集均为0。

## 1. 本轮是否完整

| 阶段 | 本轮证据 | 处理 |
|---|---|---|
| 嵌套预算校验修复 | 保存的5组运行全部completed；3组旧离线分析误判，修后5组全部有效 | 原始运行不改，31标准功能和5字节不重跑 |
| control | 5条件×3重复，共15组validated；两端同一新SHA | 计入本轮性能对照 |
| app | 服务端预算16/1各1组，共2组validated | 仅解释机制，不代替control |
| metrics打印 | 第一页打印12/15，第二页补足3/15；总体原件错误0 | 第一页stdout预算错误已被续页解决，无需补印 |
| CPU与app摘要 | 所需各页结束完整，app/app-cpu无省略或证据错误 | 无新增record/BPF要求 |
| 最终决定 | 日志369行`status=complete`、`freeze_AA_known_defects` | 本版停止优化与采集 |

新测试server SHA为`a81ac92245cba813f8d9c5de58ed6555cd422c02af15b92989620a39b90e05a0`，
client为`47bfa860461046f23119d8932474c94c9ff54d91fdf6220e795ead782c091e9d`。
这是最后候选对照的制品，不是选定AA二进制。采集时checkout为`f58072cb65`，它不能反推构建源身份。

## 2. 性能表现与固定门槛

负载保持64B请求/响应、work0、全局C64、K4轮转、闭环异步；client1IO、server1IO＋3CPU配置。
URMA为SEND/gather8、shared timer10µs、spin8µs、owner turn1；候选只改server共享timer派发预算16→1，client保持16。
每个control预热2秒、测量15秒、排空上限5秒。以下是三次运行各指标独立中位，P99为直方图桶上界：

| 方法/传输 | QPS | 平均RTT µs | P99 µs | client CPU µs/RPC |
|---|---:|---:|---:|---:|
| CPU/TCP | 166909 | 352.271 | 438.271 | 2.063371 |
| CPU/URMA16 | 181728 | 309.790 | 397.311 | 3.134659 |
| EVB/TCP | 341688 | 173.728 | 274.431 | 2.286116 |
| EVB/URMA16 | 269982 | 199.340 | 311.295 | 2.669155 |
| EVB/URMA1 | 314265 | 177.134 | 380.927 | 2.633855 |

TCP EVB第0次仅227043 QPS，后两次341688/343315；完整保留，不按“异常”删除，不把本轮TCP中位包装为稳定性证明。
候选采用判定比较同批URMA16/1，未以这一TCP低值作为收益分母。

| URMA16→1指标 | 实测变化 | 预定规则 | 结论 |
|---|---:|---:|---|
| QPS中位 | +16.40% | 至少+5% | 通过 |
| 平均RTT中位 | −11.14% | 至少下降5% | 通过 |
| client CPU/RPC中位 | −1.32% | 回退不超过3% | 通过 |
| P99中位 | **+22.37%** | **回退不超过5%** | **失败** |
| 三次配对QPS/RTT方向 | 均改善 | 三次均改善 | 通过 |
| 两次及以上max翻倍 | 0次 | 不得发生 | 通过 |

三次P99分别回退22.37%、25.33%、22.37%，不是只有一个极端max导致的否决。
max中位0.399491→0.498431ms（+24.77%）；未触发翻倍条件不等于尾延迟没有代价。
不在结果出来后放宽P99门槛，不用吞吐收益或app均值抵消这一失败。

## 3. 流程与同请求时延拆解

[SharedPollTimer::dispatchDue](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp#L212)控制一次回调内的owner数，
[flushWrites](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp#L205)提交Rocket回复，
[writeSuccess](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp#L786)记录写完成。

```cpp
// 同一server EventBase线程，伪代码；CPU方法另经CPU线程池。
SharedPollTimer::dispatchDue(cutoff) {
  for (n = 0; n < dispatch_limit && owner_due(cutoff); ++n) {
    connection.drive();
    // Core::progress -> RX deliver -> Rocket parse -> EVB handler
    // -> WriteBatcher::enqueueWrite
  }
} // 返回EventBase，其他已排队loop callback才可运行
WriteBatcher::flushWrites();
// transport.writeChain -> Core post -> CQ进展/lease完成 -> writeSuccess
```

control实际server每非空回调推进owner数从2.349–2.433变为1；候选所有连接实际预算为1、client仍16，
且server三次均有非零`dispatches == dispatch_clock_reuses`。本候选确实改变了已发生的调度边界。

app为同制品各1组独立采样：预算16有4369条、预算1有5195条有序同请求server样本。
六段可以在各自样本集内相加，不能与control RTT相减，也不能把跨主机单调时钟拼接为单向延迟。

| server本地阶段均值 µs | 预算16 | 预算1 | 变化 |
|---|---:|---:|---:|
| readEnd→processBegin | 1.166 | 1.181 | +0.015 |
| processBegin→replyReady | 0.517 | 0.519 | +0.002 |
| replyReady→processEnd | 0.052 | 0.054 | +0.003 |
| processEnd→writeBegin | 0.599 | 0.595 | −0.004 |
| writeBegin→writeSubmitted | 56.544 | 37.947 | **−18.597** |
| writeSubmitted→writeEnd | 19.713 | 29.989 | **+10.276** |
| readEnd→writeEnd合计 | 78.591 | 70.286 | −8.304 |

其余四段基本不变；提交前区间下降32.89%，支持“更早返回EventBase，让回复更早提交”的机制判断。
提交后区间增加52.13%，抵消一部分收益。它包含设备完成、CQ观察、owner推进和回调/lease寿命边界，
不能直接命名为网络耗时或URMA设备慢了10.276µs。

app候选QPS305429对256880、均值183.005对209.573µs，属于带采样负载，不替代上节无插桩对照。
app max为6.633960ms对0.402050ms，也保留；仅各1组，不能据此量化长期尾部概率。

## 4. CPU、调度、内存和提交成本

control client单位CPU由2.669155降至2.633855µs/RPC，但组成发生变化：
user中位2.201919→2.326968（+5.68%），system0.467236→0.316630（−32.23%）。
总量和分量分别取中位，不相加重建总量。吞吐提高后每秒使用的CPU更多，不能把单位CPU小幅改善写成CPU需求下降。

| 已观测变化 | 对性能认识的约束 |
|---|---|
| server timer settime/read生命周期计数中位597755→298838；client711526→389057 | timer系统调用/唤醒路径减少，但不能据次数计算CPU占比 |
| client post/CQE约+53.59%，WR约+34.85%；WR/post约1.390→1.219，Part/write约8.423→6.370 | 更早提交使每次提交聚集量下降，更多提交/完成处理与user单位成本增加相符；不直接证明P99的唯一原因 |
| client业务窗自愿切换中位588606→294678；非自愿10→16 | 不能把切换次数等同等待时长或据此确认调度饱和 |
| server生命周期CPU约0.714→0.822核 | 不是server同业务窗CPU/RPC；不能用client时钟归一化或直接证明单IO线程饱和 |
| client RSS峰值中位27.383→27.328MiB，server43.973→43.902MiB | 未恢复旧描述符乘积放大；RSS不是HugeTLB加总物理内存 |
| client业务窗minor fault中位2，major0；双端生命周期major0 | 当前没有缺页驱动的热路径瓶颈证据，不代表所有分配/缓存代价已消失 |

本轮没有新增perf-stat、record、BPF、IRQ或线程runqueue采样。已计数拷贝、池不足、信用停顿和传输错误的状态以证据逐项保留；
这些计数正常不等于整个RPC零分配或没有瓶颈。
固定资源下调度边界影响提交聚集、CQ完成观察和尾部，追求单个计数更小不能代替端到端取舍。
[独立机制审阅](validation/20261027-ab-mechanism-review.md)保留各计数的分母与范围。

## 5. 剩余缺陷与本版结论

当前新制品的CPU方法相比同批TCP：QPS+8.88%、平均RTT−12.06%，但client CPU/RPC仍+51.92%。
EVB默认16相比TCP：QPS−20.99%、平均RTT+14.74%、CPU/RPC+16.76%。预算1虽缩小吞吐差距，
相比TCP仍有P99+38.81%、CPU/RPC+15.21%，且已违反自己对照的尾部门槛。
不能称“性能差距已关闭”或“URMA不存在附加瓶颈”。

| 问题 | 当前处理及不继续修改的原因 |
|---|---|
| descriptor内存乘积放大 | AA已关闭并实测；本轮容量相同、RSS未反弹 |
| 多owner推迟回复提交 | 最后候选已命中并减少该区间；P99持续回退，不能作为本版推荐策略 |
| 额外用户态CPU、提交后观察与P99代价 | 尚未完成精确分账；记录为缺陷，不能声明已证明不可优化 |
| TCP EVB一次低吞吐、长期尾部/容量极限 | 保留测量波动和范围限制，不删除低值或以再次采集拖延本版交付 |
| C1、大包、短连接/mesh、同吞吐双端成本 | 历史证据按版本保留；不宣称当前选定制品已完成相应性能矩阵 |

按用户已经批准的停止规则，本版不再测试其他派发预算、不新增全量采集、不为解释所有未知项推迟交付。
这是明确承认缺陷的版本完成，不是原严格性能目标通过；后续研究须单独立项，不倒置本版结论。

## 6. 交付内容与使用边界

选定制品为AA：server `353e4575…`、client `05486757…`，精确SHA及保存路径见
[最终交付清单](baselines/fbthrift-urma-rpc-v1-final.json)。它的性能值仍为1235原记录，
不拿本轮新制品的269982 QPS等数值覆盖旧AA快照。
两端旧制品备份在`urma-aa-final-A45TJUZ4/fallback/server`和`fallback/client`各自机器上；
本次末尾判定只选择版本，没有替换安装目录，当前最近观测到的安装制品仍是新SHA。

本轮仅新增结果、交付清单和文档状态，不改变runtime默认值，不重建应用。
`--urma_shared_timer_dispatch_limit=1`保留为显式实验选项，本版不推荐；默认16和独立SDK ABI3不变。
下一步仅需按[19.AB定版说明](19-performance-diagnostics-workflow.md#ab-finalized)查看交付物；没有必须继续执行的负载。
