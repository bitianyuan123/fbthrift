# 1325-007：最后一次共享 timer 派发对照独立审阅

2026-10-27。只读核对[终端原文](../../../tmp_log/20261027/1325-007)及当前测点源码；未修改运行时、未执行目标负载。
结论与原固定规则一致：`freeze_AA_known_defects`，本版结束候选验证。严格的“无显著 URMA 附加瓶颈”目标仍未通过。

本次同制品 control 为 SEND64B、总 C64、K4、闭环异步、15 秒业务窗、每条件三重复。
EVB 对照只改变 server `shared_timer_dispatch_limit=16→1`，client 保持16。
新制品 server SHA `a81ac922…`、client `47bfa860…`；AA 回退制品仍为 `353e4575…` / `05486757…`。
不能把新制品16的观测改记为旧 AA 制品的实测，也不能把“选回 AA”写成已自动回滚部署。

## 1. 净效果与采用规则

原文369行的判定可由15个 control 逐次数据复算；以下各列分别取三次中位。

| EVB 指标 | server16 | server1 | 变化 |
|---|---:|---:|---:|
| QPS | 269,982.33 | 314,264.80 | +16.40% |
| mean RTT，µs | 199.340 | 177.134 | −11.14% |
| client CPU，µs/RPC | 2.669155 | 2.633855 | −1.32% |
| P99 桶上界，µs | 311.295 | 380.927 | +22.37% |
| max，ms | 0.399491 | 0.498431 | +24.77% |

三组配对 QPS 均改善，mean RTT 均下降，但 P99 分别上升22.37%、25.33%、22.37%；超过预先固定的最多退化5%门槛。
这不是单个 max 异常决定结果。吞吐与平均时延改善已确认，尾延迟退化也已确认，不能事后放宽门槛。
client CPU 小幅下降不应描述成显著节省 CPU：没有统计置信区间，且绝对每秒 CPU 用量上升。

本批 TCP EVB 第一次 QPS 227,042.8，后两次341,688.1/343,315.3，存在明显波动，不能删除低值。
按保留全部结果的中位，URMA16/1 相对 TCP 的 QPS 仍低20.99%/8.03%，client CPU/RPC 高16.76%/15.21%。
这支持保留已知缺陷，不能据此宣称 TCP 或 URMA 已到设备极限。

## 2. 派发机制命中与时延位置

原文49–57行：server16每非空共享派发批次推进2.349–2.433个owner；server1三次都满足
`dispatches == dispatch_clock_reuses > 0`，各连接实际预算都是1。client实际预算仍为16。
[dispatchDue](../../../thrift/transport/urmalab/UrmaAsyncTransport.cpp:212)每次首次owner增加
`dispatchClockReuses`，所以此比值是owner/批，不是RPC数、CPU比例或设备中断数。

```cpp
// 省略错误和寿命保护；现有实现的调度边界。
dispatchDue(cutoff) {
  for (owner : dueOwnersUpTo(limit))
    owner.drive();  // Core/CQ、RX、Rocket解析和EVB业务同步执行
}
// 回调返回后，EventBase才有机会执行已经排入队列的WriteBatcher。
flushWrites(batch) {
  for (callback : batch.callbacks) callback.sendSubmitted();
  socket.writeChain(batch); // writeSubmitted发生在进入传输之前
}
```

app 每条件一次，server同请求有效样本4369/5195；六段来自369行，局部合计也等于283/321行的
`read_end_to_write_end` 均值。单位µs：

| 同请求区间 | server16 | server1 | 差值 |
|---|---:|---:|---:|
| readEnd→processBegin | 1.166141 | 1.181314 | +0.015173 |
| processBegin→replyReady | 0.516748 | 0.519043 | +0.002295 |
| replyReady→processEnd | 0.051597 | 0.054161 | +0.002564 |
| processEnd→writeBegin | 0.598798 | 0.594810 | −0.003988 |
| writeBegin→writeSubmitted | 56.544149 | 37.947481 | −18.596668 |
| writeSubmitted→writeEnd | 19.713194 | 29.989427 | +10.276233 |
| 同请求局部合计 | 78.590626 | 70.286236 | −8.304390 |

提交前区间下降32.89%，与限制共享派发、让已排队flush获得执行机会的机制一致；原先主要等待确实在写阶段。
但这不是已经隔离测得“多owner本身耗时18.6µs”：区间还包括当前parser/Core栈、其他callback和提交准备。
单个owner仍可同步处理多CQE、多帧，预算1不使业务回调可抢占。

提交后区间增长52.13%，抵消部分提交前收益。其起点在
[flushWrites](../../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp:205)进入`writeChain`之前；
终点还要经过CQ观察、operation按序完成、lease回收和
[Core完成回调](../../../thrift/transport/urmalab/Core.cpp:1720)。因此它不是DMA或线缆传输时间。
此局部合计可以相加，因为是同请求、同总体的连续六段；不能再与client独立采样RTT相减来命名“网络残差”。

尾部归因仍有限：app中server局部`readEnd→writeEnd`的P99反而169.983→145.407µs，
client全量P99却315.391→393.215µs。client/server样本没有跨机逐RPC关联，不能由上述均值或各自P99认定尾部来自哪一端。
app candidate max6.634ms而control三个max约0.493–0.500ms，单次仪表运行的极值也不能取代control判据。
当前证据足以拒绝候选，但不足以将尾部唯一归因于调度公平性、CQ、物理网络或中断。

## 3. 两端系统压力与聚集代价

以下transport计数均为三次生命周期累计的中位，包含预热/排空；不除以15秒业务窗RPC。

| 指标 | server16→1：server | server16→1：client |
|---|---:|---:|
| timer settime/read events | 597,755→298,838（−50.01%） | 711,526→389,057（−45.32%） |
| due continuations | 50,454→409,993 | 105,313→173,051 |
| poll calls | 4,074,249→3,114,478 | 7,003,092→8,624,492 |
| 空poll占比 | 82.95%→72.66% | 87.62%→85.86% |
| post calls / send CQEs | 347,742→443,097 | 545,314→837,526 |
| SEND WR数 | 633,538→811,510 | 757,734→1,021,792 |
| 实际WR/post | 1.8259→1.8278 | 1.3900→1.2186 |
| Part/accepted write | 13.2518→12.0285 | 8.4234→6.3703 |

server更多使用已到期任务的用户态续跑，物理timer事件减少；client也减少timer事件，但poll、post和完成处理增加。
client每次write的Part减少24.37%，WR/post减少12.33%，证实聚集变碎；`batch_size=16`不代表实际每次post16WR。
server WR/post近乎不变，不能笼统声称两端所有batch都变小。CQE/post数不是IRQ数，空poll比例不是CPU空闲比例。

同业务窗client单位CPU进一步说明取舍：user2.201919→2.326968µs/RPC（+5.68%），
system0.467236→0.316630（−32.23%），总计仅−1.32%；各列独立中位不可重新求和。
自愿切换588,606→294,678约减半，与timer减少一致，但自愿切换并非timer专属。
client业务窗平均CPU约0.723→0.829核；server生命周期平均CPU0.714→0.822核。
吞吐提升伴随更密集的用户态工作，不能描述成两端绝对CPU用量都降低。

client业务窗各次minor fault2、major0；两端生命周期major fault均0。
control server/client采样RSS中位约43.97/27.38MiB→43.90/27.33MiB，没有显示新的保留内存膨胀；
RSS不是注册/锁页内存全账，不能用它代替hugetlb和连接arena容量。
两端已打印的pool miss、credit stall、adapter复制、uncertain post、protocol/write error均0，registration计数仍各4。
因此没有这些已观测资源慢路径成为本轮退化主因的证据，也不能由零计数推导整个RPC零分配/零复制。

本轮没有新的server同业务窗CPU/RPC、线程运行队列、PMU、IRQ、UB端口或带宽证据。
单IO EventBase、闭环依赖和取样时间边界使生命周期平均核数不能证明单线程未饱和，也不能证明整机CPU或内存带宽饱和。
EVB executor仅3个task、1个样本，不能把约16–19µs的observer等待加给每个RPC。
server EventBase sampled busy-wall均值8.993→13.975µs、idle-wall2.647→1.420µs，仅是独立采样循环墙钟，不能当作RPC CPU。

本版据此保留AA及其缺陷：小包EVB吞吐/用户态单位成本差距、提交及完成节奏的尾部取舍，原因仅定位到已确认边界。
未证明的CPU/设备极限和尾部唯一根因如实保留；它们不再触发本版新增候选或采集前置条件。

## 4. 最终交付文件复核

独立审阅[报告62](../62-20261027-ab-final-baseline.md)、
[最终清单](../baselines/fbthrift-urma-rpc-v1-final.json)和
[只读检查脚本](20261027-ab-delivery/check.py)，未发现阻断问题。
实际执行`python3 -B docs/fbthrift-analysis/validation/20261027-ab-delivery/check.py --check`返回0、`status=valid`；
15条control与单独分页metrics逐项相同，配对中位/方向及P99否决可独立复算，2条app六段和机制摘要完整。

报告62中的CPU方法变化复算为QPS+8.87835%、RTT−12.05935%、client CPU/RPC+51.91929%，与报告取整一致。
清单明确`release_status=complete`、`strict_performance_accepted=false`、候选/必需采集均0；
选定旧AA与现场最后观测的新安装制品分别记录，`rollback_performed=false`，没有把本地选择写成远端回滚。
AA快照工作区字节与本次审阅时`git show HEAD:<snapshot>`完全相同；备份核验引用历史终端，未冒充新远端核验。

本次审阅对象SHA256：

| 文件 | SHA256 |
|---|---|
| 报告62 | `2eb08d9002742679c34d81f9bd52aa6c99c4deb249a08a938f532ca17d448b27` |
| 最终清单 | `e506ba15218dea45c9a16328f6df945c4c17af7beffe8ebeb5f85cdd24a9392e` |
| delivery/check.py | `30a571af0b815697bc10360b6879ba6badb2a1975577412ed6a0048e609faf50` |
| 未改AA快照 | `b67935f6abe377f6c97321d4dc2608936efd8148f6a2f3eace76dce578d0dc29` |
