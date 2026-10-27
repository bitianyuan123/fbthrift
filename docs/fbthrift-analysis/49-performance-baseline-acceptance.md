# 首版性能基线：验收目标、未关闭问题与工程收敛

2026-10-26。依据用户对目标的明确纠正：需要交付性能表现、时延拆解、系统分析和瓶颈分析均完成，
主要性能问题已收敛、相比TCP没有显著URMA引入瓶颈的版本。**当前未达到此目标。**

[48章](48-20261026-baseline-v1-and-bottlenecks.md)中的“RPC v1冻结”仅指L48次历史结果归档，
不能替代性能验收。原始JSON与校验器保留用于复算，不删除或改写原测量；
`baseline_v1.py --check`成功仅表示归档一致，不表示本章任何性能门槛通过。
当前判定保存在[验收状态](performance-baseline-acceptance.json)。最新W见[57章](57-20261027-w-timer-results-and-baseline-gaps.md)：
49对和有限打印完整，multi client CPU/RPC仍比TCP高54.02%，C1仍约一核。
共享timer合并已目标验证，settime减少6.01%，整体CPU变化仅−0.91%、范围重叠。
旧record focus四端参数失败不推翻原record，但没有补到新caller归因；需修工具只读重解。
下一步按[19.W](19-performance-diagnostics-workflow.md#w-capacity-cost)转入固定资源C16/64/256容量与定点成本分析；
不能再把单个热路操作省去或功能通过当作54%差距已解释。

## 1. 什么情况下才能称为首版性能基线

```python
performance_baseline_accepted = all([
    final_artifact_and_runtime_identified,
    functional_and_resource_lifetime_passed,
    same_artifact_tcp_urma_comparison_complete,
    repeatability_and_capacity_boundary_explained,
    request_and_local_stage_latency_accounted,
    cpu_memory_scheduling_network_costs_accounted,
    material_urma_regressions_closed,
    material_optimization_candidates_tested,
    final_candidate_retested,
])
# missing / unknown / candidate_implemented / tests_passed != accepted
```

“显著”需要同时考虑测量波动、成本占比与业务影响，不能用一个没有依据的固定百分比把问题关闭。
原语吞吐相差10.71倍、小包RPC仅达到TCP44.9%等差距无须等业务SLO才能列为必须解决的问题。
已有三重复是开始定位的证据，不自动构成统计显著性或长期尾延迟保证。

| 门槛 | 必须交付的证据 | 不算完成的情形 |
|---|---|---|
| 身份与比较条件 | 最终两端二进制、库/SDK、内核、设备、CPU/NUMA、实际页型；方法/包长/连接/线程/到达方式一致 | 用历史6dec完整表验收当前制品，或只以checkout认定运行时 |
| 功能和寿命 | 功能矩阵、错误/取消/超时、池归还与停止/退役；新增机制真实命中 | 单测通过代替目标设备功能；待回收资源未解释 |
| 性能表现 | 同制品TCP/URMA重复结果、范围、QPS、均值/P99/max、双端CPU和内存代价 | 仅给最快值，或只提升QPS而隐藏CPU/尾部回退 |
| 负载与容量 | 固定线程/连接逐步增加在途，定位吞吐平台与延迟增长；再独立检查连接/线程扩展 | 四个离散负载点被称为饱和曲线；低CPU被称为无瓶颈 |
| 时延 | 同请求客户端阶段、本机服务端阶段、队列与交接；缺项/覆盖/仪表影响有记录；关键剩余区间有因果实验 | CPU从RTT相减，旧版本阶段填新RTT，跨机单调时钟直接相减，P99相加 |
| 系统成本 | 双端线程CPU/等待、内存/注册/复制、post/CQ、唤醒、中断或轮询、设备路径与竞争 | TCP热点代替URMA热点；空poll次数被称为CPU占比 |
| URMA额外开销 | 小包吞吐/时延/CPU差距完成归因和优化；剩余成本有隔离对照或必要语义依据 | 声称“轮询就是耗CPU”即通过；pool miss=0推导无URMA瓶颈 |
| 最终复验 | 主要候选处理后同最终制品回归，实际默认策略和显式推荐策略分别保存 | 为归档而提前冻结运行时；候选实现完成即声称收益 |

如某一协议/设备能力使目标在当前平台无法达到，须拿出具体限制和隔离实验，状态仍保留
`not_accepted`，不能自行把目标缩成“已知限制可接受”。用户要求的首版不是只做实验索引。

## 2. 已有证据与必须继续追查的项目

下表保留L–N问题来源；不能将L的44.9%写成最新SG8成绩，也不能继续把已完成的P至R打印列为待补。
P的SG8收益见[50章](50-20261026-p-results-and-convergence.md)，S已完成65对：multi相对TCP吞吐+7.97%、平均RTT−11.02%，
client CPU/RPC仍+59.46%。T继续以turn1降至+56.26%，但有吞吐代价，见[54章](54-20261026-t-turn-budget-and-write-stages.md)。U继续测得+54.28%，见[55章](55-20261026-u-selected-turn-and-cost-attribution.md)。下表历史机制用于说明调查来源，不覆盖最新逐项状态。

| 项目 | 证据 | 当前判定 / 下一项因果证据 |
|---|---|---|
| 小包K4默认SEND | L同批QPS为TCP44.9%，RTT约2.25倍，client CPU/RPC约2.45倍 | 显著差距未关闭；同制品拆分默认退避、固定10µs、共享timer、busy |
| 小包C1 CPU | L SEND平均RTT19.722µs，但client CPU/RPC20.901µs，对照TCP7.117µs | 低延迟有CPU代价；需分出poll/provider/框架成本及可避免部分 |
| timer和提交工作聚集 | K共享timer吞吐+7.33%、CPU/RPC−10.11%；实际WR/post约16→8.89 | 机制有影响；旧postCalls混合尝试和控制提交，不能凭均值确认Core拆批 |
| M回调合批 | callback_batched_writes全部0 | 该实现未解决真实Rocket写路径问题，不能记为已完成优化 |
| SDK SEND | N实际配置一致，三次吞吐相差10.71倍 | 稳定性未关闭；O原参数3次资源诊断独立进行 |
| 中大包 | L READ/WRITE有明确收益，2MiB SEND约WRITE一半 | 收益不证明极限；SEND分段、对象物化和内存/设备带宽分别分析 |
| 资源慢路径 | 已测窗口adapter copy、pool miss、credit stall等为0 | 支持排除这些已计数事件，不能排除框架分配、缓存、锁或调度 |
| N热点 | TCP client具名copy self31%–39%，系统态CPU约83% | 解释TCP成本；不能据此证明URMA已经没有额外开销 |

数值和窗口来源：[42章K](42-20261026-k-results-and-baseline.md)、
[44章L](44-20261026-l-baseline-results.md)、[46章M](46-20261026-m-results-and-order.md)、
[48章N补打印](48-20261026-baseline-v1-and-bottlenecks.md)。不同轮次不拼成单变量对照。

## 3. 真实写路径：不能再用没有命中的合批开关验收

```cpp
// Rocket client: 同连接已排队请求在FlushManager回调合成chain。
flushManager -> RocketClient::writeScheduledRequestsToSocket()
             -> transport.writeChain(chain);
// Rocket server: WriteBatcher在flush边界合成chain。
writeBatcher -> transport.writeChain(chain);
// URMA: chain转换为注册lease数组；现有Core会在一次write中提交多个Part。
writeChain -> Core::write(parts) -> pump() -> provider.postBatch(wrs);
```

入口：[RocketClient](../../thrift/lib/cpp2/transport/rocket/client/RocketClient.cpp)、
[RocketServerConnection](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp)、
[UrmaAsyncTransport](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)、
[Core](../../thrift/transport/urmalab/Core.cpp)。具体符号按当前源码查阅。

同一连接一条chain中的多Part已有post合批；不同连接属于不同Jetty，不能把它们简单拼成一次post。
因此再加一个轮尾延迟并不能保证有更多可合并工作，还可能增加C1延迟。必须区分：

```text
Rocket给出的chain中有多少Part
    -> Core形成多少WR
    -> 每次被接受的post包含多少WR
    -> 产生多少完成 / 唤醒 / 回调
```

计数要拆开已接受的post、Unposted重试、不确定提交和控制消息，不能以一个混合分母推断原因。
新的源码审计或候选只有在上述边界得到机制证据后才记为优化；单纯添加开关不是成果。

### 3.1 本轮实现的候选：现成Part直接gather为一个SEND

`--urma_send_gather_parts=1`是对照，`=8`是定点候选，最大12个payload SGE加一个头。
一个write中总长不超过chunk的多个Part可直接由设备gather；不需要人为再延迟一次EventBase轮次。
默认1保持每个SEND WR只引用一个Part；超过chunk的Part仍分片成多个WR。WRITE/READ不启用该选项。

```text
原路径：8个已就绪7B Part -> 8个(header,payload) WR -> 按批尾完成
候选：同8个Part          -> 1个(header,8个payload) WR -> 一个Flight分摊8个Part完成
```

该例已用于本地机制验证，不能预测硬件QPS提升倍数。更多SGE可能增加SDK描述符处理和设备取数成本；
RX一帧覆盖多个RPC后也要继续验证引用寿命和尾部行为。功能、命中、WR/CQE减少、CPU和尾部必须分别验收。
源码及失败寿命合同见[14.12](14-v2-transport-and-validation.md#1412-2026-10-26同一已就绪链的send-scatter-gather)。
任意共享业务内存、字段级copy/gather阈值和免反序列化仍是不同问题，本候选没有改北向IDL或线格式。

## 4. 时延与系统测量合同

客户端旧字段仍保留同样本算术分割，但不能解释为真实发送阶段：

```cpp
// RequestCallback::onResponse：两次回调都在响应到达以后执行。
requestSentHelper();
replyReceived(std::move(state));
```

P2的`request_sent_to_reply_received`约45–46ns是兼容层分发；前段已包含几乎整个RPC往返。
当前新增`client_channel_timing`复制Rocket已有`RpcTransportStats`；`RequestContextQueue`
在响应早于写回调时仍会合成写完成，因此不把channel区间称为纯网络或DMA时间。
完整定义见[benchmark测量参考](../../thrift/benchmark/transport_lab/measurement-reference.md)。
服务端CallTimestamps的本机阶段可独立还原；不能把本地sample ID当成客户端request ID，
也不能用回调时的当前RequestContext猜关联。

processor的root_id与executor记录可在本机按真实ID关联，先报告命中率、一对多和缺项。
原始样本有上限；控制轮关闭额外采样时钟，app轮与control分开比较仪表影响。
CPU采集保留各端本地资源窗口，未校准的跨机单调时钟不能直接相减。
post调用耗时、提交到被poll观察的完成时延、设备DMA时间是三个不同指标，不能互相替代。

## 5. 收敛顺序与停止条件

1. 新制品通过功能/寿命门禁，再对小包C1和C64/K4做同制品TCP/URMA控制对照。
   固定CPU/NUMA/线程；默认退避→固定10µs→shared，各相邻比较只改一项；busy另作轮询代价对照。
2. 根据差距选择一个工作点、至多两个策略做app或record；优先解释轮询等待、实际chain/WR/post、
   IO↔CPU交接及用户态CPU。只打印聚合、覆盖和少量异常样本，不继续全量输出历史日志。
3. SDK SEND稳定性调查独立执行。原语和RPC的order/语义不同；SDK波动未解不能充当RPC设备上限，
   也不阻止独立推进RPC问题。
4. 对已确认问题实施候选，同制品开关或配对版本复测；候选不命中、无收益或回退都保留。
   主要差距未关闭时不能转成“首版已完成，仅做前沿研究”。
5. 对收敛后的候选补并发平台、双端资源和持续尾部验证，再运行最终完整对照。
   Core/adapter独立bench或等价隔离实验必须能解释剩余传输成本；已有软件示例不算设备性能证据。

实际命令由[下一步指南](19-performance-diagnostics-workflow.md#p-results-continuation)维护。P目标已完成79对进程，
目前先补打印并定位SG8剩余CPU差距。本轮空推进和仪表修改仅本地验证，须另行目标复验。
