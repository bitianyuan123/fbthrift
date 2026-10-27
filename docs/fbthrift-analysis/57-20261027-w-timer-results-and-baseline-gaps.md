# 57. W轮：timer延后编程实测及性能基线缺口

输入：[0845-001](../../tmp_log/20261027/0845-001)，510行、208344字节。
[逐次证据](evidence/20261027-w-results.json)、[复算与检查](validation/20261027-w-results/README.md)
保存统计人口、源行号、版本、参数和失败；前一轮为[V56](56-20261026-v-current-profile-and-timer-cost.md)。

**49对新执行及control/app/线程/CPU打印完整；旧record的四端focus补充分析全部失败。**
新制品multi URMA client CPU/RPC仍比TCP高54.02%，首版性能基线尚未验收。
与V同配置跨版本相比，client timer settime减少6.01%、system/RPC减少8.06%，
总CPU/RPC只减少0.91%、吞吐增加0.44%，三次范围重叠。现有数据支持继续检查timer和轮询成本，
不能宣称已经消除主要问题，也不能将跨版变化全部归因于单项修改。

## 57.1 版本、完成度与失败范围

| 项目 | 结果 | 终端行 |
|---|---|---|
| 旧V record只读focus | 四端partial；perf返回129，没有读取样本 | 35–38 |
| 标准功能 | 22+7+2=31对，passed | 84–86 |
| 新候选字节验证 | 4对，validated | 89 |
| 新control | 12对，validated，业务和双端CPU打印完整 | 106–263 |
| 新app | 2对，validated，app/threads/CPU补印完整 | 343–498 |

日志末尾再次出现两条app执行完成和四端原件获取完成，只是runner补印，不新增测试。
没有新record、PMU、BPF、IRQ或设备容量实验。focus失败与新负载是分开的命令段，
不能把前者失败扩展为后者运行失败。

新server仓库clean，源码与二进制：

```text
HEAD   762d7e1cc42074da91cfb9a92af8b6264ffe7a90
server 4fae1d0ed46dfa88e74b5f7996732374be7c45bc5d06c0243b79125479a33359
client 16b85fbc11c4eb088776b6abac6d0832230d503ab41e0433a6047c03244c1b8e
root   /home/bty/fbthrift_diag/urma-v-timer-QCM8IHhz
```

新control/app两个可执行文件SHA一致，client checkout未打印。旧focus对应的是
`fa3152d8088c3debef20407d54a37ff15da01266`和
`/home/bty/fbthrift_diag/urma-u-owner-060u568q/record-multi-tcp-turn1`，不能归到W制品。

## 57.2 负载与控制对照

```cpp
// 实测负载与V一致；显式参数不代表全局默认值。
method = serialize_cpu; payload_bytes = 64; work_iterations = 0;
load = closed_loop_async;
small = {inflight:1, connections:1, active_spin:50us};
multi = {inflight:64, connections:4, active_spin:8us};
client = {io_threads:1, cpus:"0-3", numa:0};
server = {io_threads:1, cpu_workers:3, cpus:"48-51", numa:1};
timing = {warmup:2s, measure:15s, drain_limit:5s};
urma = {SEND, gather:8, shared_timer:true, idle_min:10us, idle_max:10us,
        adaptive, timer_fallback, min_spin:8us, polls_per_turn:1,
        turn_budget:25us, batch:16, signal_every:16,
        yield_after_rx:false, callback_batch_writes:false};
```

每点TCP/URMA各三次，按repeat交错运行；三次范围不是置信区间。
QPS分母为15秒业务窗成功数；CPU/RPC为client同业务窗getrusage差值；P99是桶上界。
各列独立取中位，不把user/system中位强行相加重建total中位。

| 点/传输 | QPS中位［范围］ | mean RTT µs | P99 µs | client CPU/RPC µs［范围］ |
|---|---:|---:|---:|---:|
| small TCP | 17785.20［17544.80,17789.67］ | 55.882 | 61.439 | 6.678675［6.664987,7.052004］ |
| small URMA | 53053.53［52601.93,53147.93］ | 17.994 | 19.455 | 18.793278［18.763478,18.940905］ |
| multi TCP | 165150.53［164253.07,166343.80］ | 357.274 | 442.367 | 2.050389［2.039538,2.079944］ |
| multi URMA | 178431.20［175794.40,178565.87］ | 315.312 | 401.407 | 3.158017［3.146861,3.181818］ |

small URMA吞吐约2.98倍TCP、RTT低67.80%，CPU/RPC约2.81倍，业务窗仍约0.997核。
multi URMA吞吐+8.04%、mean−11.75%、P99−9.26%，CPU/RPC **+54.02%**；
user2.196395对1.603070µs，system0.950466对0.447319µs。URMA相对TCP的CPU差额仍明显。
multi各次max中位URMA2.939ms/TCP1.644ms；三次max不能定义极限条件或长期尾部保证。

| V→W，同turn1/绑定/argv，跨版本时段 | QPS | CPU/RPC | user/RPC | system/RPC |
|---|---:|---:|---:|---:|
| small TCP | +1.85% | −6.32% | −10.73% | −3.60% |
| small URMA | +1.14% | −1.08% | −.39% | −.65% |
| multi TCP | −.87% | −.69% | −2.83% | +4.19% |
| multi URMA | +.44% | −.91% | +1.90% | −8.06% |

multi URMA吞吐、total/user/system CPU三次范围均与V重叠，不能把中位的小变化称为稳定显著收益。
TCP也变化；同boot ID不保证背景负载相同。要证明单项收益，需固定制品/配置对照或严格安排版本回切，
同时保存吞吐、CPU、尾部及机制计数，而不是只观察一次总耗时。

## 57.3 同请求六段及公共交接成本

server TCP2855/URMA3030个样本有效，无丢弃或无效时间戳。以下是同请求、本机steady-clock均值，
六段可以相加；P99、独立观察器和跨主机时间不能相加或相减拼成RTT。

| server区间 | TCP µs | URMA µs |
|---|---:|---:|
| readEnd→processBegin | 2.922 | 3.482 |
| processBegin→replyReady | 1.105 | 1.405 |
| replyReady→processEnd | 102.548 | 103.159 |
| processEnd→writeBegin | .660 | .686 |
| writeBegin→writeSubmitted | 36.667 | 43.624 |
| writeSubmitted→writeEnd | 4.623 | 15.020 |
| readEnd→writeEnd | 148.525 | 167.377 |

```cpp
// 流程和测点边界，非额外测得的网络时延。
IO: readEnd -> enqueue_cpu_request();
CPU: processBegin -> handler_and_reply_encoding() -> replyReady;
CPU/IO: reply_publication_and_io_consumption() -> processEnd;
IO: writeBegin -> RocketWriteBatcher -> writeSubmitted;
IO: AsyncTransport::writeChain -> Core::write/progress -> post/CQE;
IO: write_callback -> writeEnd;
```

测点见[CallTimestamps](../../thrift/lib/cpp/server/TServerObserver.h)、
[RocketServerConnection::flushWrites](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp)。
`writeSubmitted`在Rocket批交给AsyncTransport前，最后15.020µs包含软件提交、队列、CQ处理和回调安排，
不是设备或网络独占时间。replyReady之后约103µs包含发布、线程交接和IO消费，不是纯OS调度等待。

URMA写前占写段74.39%，合计58.644µs，对TCP41.290µs仍有差距。
V→W的URMA写前42.304→43.624、写后14.036→15.020µs，均未改善；
reply交接107.826→103.159µs，server总区间170.701→167.377µs。
单次app全量RTT317.093→315.996µs，不支持“timer改动使各阶段普遍下降”。

独立server executor wait TCP/URMA .801/1.277µs、run-wall1.945/2.262µs；
processor解码.134/.134µs、postRead→preWrite .631/.921µs；EventBase busy-wall75.452/14.567µs、
idle-wall49.266/4.027µs，样本124/969。这些观察器不与上述同请求六段因果对齐，
不能把executor wait从reply交接中相减得“剩余队列时间”，也不能由EventBase均值倒推出等待了几轮loop。

client hash样本TCP2483/URMA2629、drop0，样本mean349.132/316.807µs，
全量349.462/315.996µs，偏差−.095%/+.257%。策略`splitmix64_threshold_v1`实际启用；
原始连接分布仍未打印，均值接近不证明所有连接和批次覆盖均匀。
client `requestSent`可在响应路径补写；这些callback/channel区间不解释纯网络延迟。

## 57.4 timer、轮询、批量与OS压力

共享timer的已测改动是把物理arm集中到after-loop，若最早deadline已到且尚无物理arm，使用next-turn续跑；
不改变deadline和轮询预算。源码见[SharedPollTimer](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)。
以下为multi生命周期计数或每次比值的中位，包含初始化/预热/排空，不除以15秒业务成功数。

| URMA机制 | W client | W server | client较V |
|---|---:|---:|---:|
| Core调用Provider::poll次数 | 6104048 | 3539342 | +2.29% |
| empty poll比例 | 91.98% | 88.04% | V为91.97% |
| timer settime | 1253552 | 489041 | −6.01% |
| timer read | 1253552 | 489041 | −6.01% |
| 到期next-turn续跑 | 63718 | 39707 | +145.14% |
| timer dispatch | 3548748 | 1589427 | +1.24% |
| dispatch复用读钟 | 1319029 | 490870 | −1.17% |
| SEND WR | 452004 | 382742 | 非RPC计数 |
| accepted post/CQE | 296925 | 194480 | 非RPC计数 |
| WR/post | 1.531 | 1.969 | +11.39% |
| Part/write | 10.205 | 15.592 | −3.18% |
| Part/gather WR | 6.659 | 7.925 | −13.33% |

server settime仅−.21%。client系统态下降与settime减少方向一致，但poll次数增加、gather聚集程度也改变；
当前证据无法把总CPU变化全部分配给timer。
本表取外层`poll_calls/empty_polls`，由Core在调用`Provider::poll`及其返回空时计数；
嵌套`poll_policy.poll_calls`才是`afterPoll`策略观察，未混入本表。
NativeProvider正常路径每次调用一个`poll_jfc`，但提前失败及退役轮询的统计边界不同，
不能把本表称为SDK所有路径的总调用次数。到期续跑增加不等于设备中断减少，读钟次数也不是系统调用次数。
`batch=16`的实际WR/post仍不到2；低延迟推进和请求可用性决定聚集，不应为追求满批增加等待。
两端打印copiedTX/RX、pool miss、credit stall、uncertain post、protocol/write error均0；
这只覆盖对应计数点，不证明全RPC零分配或零复制。

| control | client业务窗约核数 | client/server生命周期约核数 | client/server RSS峰值中位 MiB |
|---|---:|---:|---:|
| small TCP | .1188 | .1184 / .3763 | 10.49 / 43.57 |
| small URMA | .9970 | .9278 / 1.3211 | 15.56 / 77.07 |
| multi TCP | .3368 | .3364 / 1.2174 | 10.49 / 109.58 |
| multi URMA | .5619 | .4527 / 1.1862 | 34.71 / 135.82 |

multi TCP client/server生命周期16.14/17.07秒，URMA21.54/22.12秒；
server生命周期核数接近不证明同窗CPU/RPC接近。跨主机业务窗仍未对齐，server业务CPU/RPC不计算；
server本机六段仍有效。实际HugeTLB2MiB，multi每连接arena4MiB、四连接每端合计16MiB。
major fault全0；minor fault和RSS含准备过程，不据此推导稳态分配、内存泄漏或注册热路径成本。

app主IO线程TCP/URMA：client CPU5.11/9.02秒、runqueue .119/4.464ms；
server CPU10.97/13.77秒、runqueue .402/.948ms。累计运行队列等待不能解释每请求约103µs回复交接。
URMA client/server自愿切换1127017/469594次，不直接等同timer唤醒或URMA中断数。
线程按Top4打印，省略人口已明确记录，不将未展开线程当作零工作。

## 57.5 旧record focus失败如何处理

四端均保存了原record metadata、build-ID清单及原样本数，但新的解码进程约6ms后返回129：

```text
decode.status = perf_failed
decode.returncode = 129
decode.bytes_read = 0
decode.sample_headers = 0
inventory.observed_samples = 0
inventory.matches = false
events = []
raw_stat_unchanged = true
```

stderr仅保留末尾2048字节，5776字节被省略，现有内容是perf usage。
这与命令行兼容性失败一致；日志未保留最初错误行，不能只根据这份打印断言具体哪个选项不受支持。
必须保留失败、修复工具兼容性与错误头诊断，再只读解同一份raw，不需要重新采RPC。

原四端self文件大小、事件`cycles:P`、原样本数与V逐项一致：TCP server/client10212/3349、
URMA11783/3950，共29294。原raw大小不变且`raw_stat_unchanged=true`。
这次补充失败不推翻V已完成的record/self，也不表示这些热点没有开销。

V的URMA client timerfd self5.63%、`urmalab::`8.92%、SDK DSO3.62%、未解析地址23.40%
仍然只是旧制品证据；本次没有任何新栈、直接调用边或匿名地址归属。
不能把这些百分比乘W的CPU/RPC估算现制品可节省微秒，也不能把children包含权重当self或加总。

## 57.6 当前判断与工程衔接

- timer延后arm已在新制品完成目标功能和负载验证，client settime减少但总CPU只小幅变化。
  应继续检查高频物理timer、空poll和IO交接，不能把这一轮归为问题收敛完成。
- URMA写后15.020µs仍高于TCP4.623µs；共同reply交接约103µs。优化需分别验证软件队列、推进和回调，
  不能删除必要CQ确认、跨线程寿命同步或将这些区间统称设备延迟。
- 旧record仍可复用，先补齐focus归因即可；当前没有理由重复全量矩阵、全景打印或BPF。
- small约一核、multi CPU+54.02%、双端同业务窗成本、SDK波动/容量和最终制品大包READ/WRITE及规模验证仍未关闭。
  缺少证据不是“已经无瓶颈”。

工程新增修改及执行顺序以[指南19](19-performance-diagnostics-workflow.md)最新入口为准；
本章记录的是0845目标实测及其边界，不将后续本地修改计为已有目标收益。

## 57.7 本轮工程修改与保留的优化方向

实现、本地验证和目标收益分开记录：[整合检查](validation/20261027-w-integration.json)、
[传输检查](validation/20261027-w-transport.json)、[测量工具检查](validation/20261027-w-measurement.json)。
本章0845数据来自762d，下面新代码未在该日志中运行。

| 方向 | 本轮处理 | 依据与不能直接应用的原因 |
|---|---|---|
| 空progress的RX通知握手 | 已实现owner私有未归还lease计数，无lease时跳过不必要的arm/disarm原子RMW | 空轮询占比高；无lease意味着不存在新的RX归还发布者。真实lease仍保留完整acquire/release握手和最后复查；没有该指令的目标单项CPU占比，不承诺解决54%差距 |
| perf兼容与失败诊断 | 已实现有界选项探针、外部symbolizer阻断、stderr头尾保存 | 本地openEuler6.6源码没有script的`--addr2line`，与129一致，但目标错误头已丢，不能伪称独立确认了唯一原因；只读重解即可 |
| 固定资源容量曲线 | 新增capacity phase，C16/64/256、K4、TCP/SG8各3次；先6字节验证 | 每点采用同一C256预注册预算，避免资源随C同时变化；实际页型和池耗尽仍检查，不保证三点已经到平台 |
| 共享active回调 | 审阅后未新增一层driver | Folly已有批量loop callback执行及整批RequestContext保存；合并仍须维护每owner上下文和公平，不能把已有外壳成本重复计算为可节省成本 |
| 周期性timer替换绝对deadline | 未替换 | 会引入常驻tick、相位等待和空闲唤醒；不是等价消除settime。必须用独立策略对照检验CPU与尾部，不能用系统调用数下降代替业务收益 |
| 永久busy/减少完成确认 | 不作为当前自动优化 | busy改变资源合同，必要CQ/信用/源内存寿命确认不能删除。已有策略取舍需在相同资源和负载下重审，不直接把低延迟当成本问题消失 |
| 为凑post16延后发送 | 未增加等待 | 当前WR/post不足2并不证明拆批错误；Rocket请求可用性、连接独立Jetty和低延迟进展约束聚集。先按真实caller与队列分析，不能为批大小引入新RTT |
| server同业务窗CPU | 已明确仪表设计，尚未实现 | 可用本机CPU+本机reply-handoff计数快照获得本地单位成本；`sentReply`不是客户端成功。同一全局cohort另需显式阶段屏障/排空，不能跨机减steady-clock |

源码：[Core](../../thrift/transport/urmalab/Core.cpp)、
[perf只读工具](../../tools/fbthrift-lab/profile_focus.py)、
[容量工作流](../../tools/fbthrift-lab/convergence_workflow.py)、
[详细传输审阅](validation/20261027-w-transport-review.md)。

```cpp
// owner线程维护；计数不是共享refcount，不参与DMA发布。
on_deliver_rx() { ++outstanding_rx_leases; }
on_collect_release_after_acquire() { --outstanding_rx_leases; }
begin_progress() {
  if (outstanding_rx_leases != 0 || notification_still_armed()) {
    exchange_release_armed(false, acquire_release);
  }
  drain_existing_notifications_if_needed();
}
end_progress() {
  if (outstanding_rx_leases != 0) exchange_release_armed(true, acquire_release);
  final_drain_and_retry_repost_or_credit(); // 无lease也不能删除
}
```

已发布节点但尚未完成通知的producer仍可能晚到；计数为0只说明不会再出现新的lease归还节点，
并不说明所有eventfd写已完成。代码保留旧armed状态清理、pending通知处理和真实lease握手。
`setReadCallback()`可在progress之外交付缓存数据，新增scope保证这类lease同样在返回前arm并复查；
遗漏该入口的中间版本已由确定性回归用例检出，最终检查须覆盖修正后的源码。
未新增生产热路统计或公开ABI字段；白盒验证只在独立测试副本统计原有exchange执行次数。

## 57.8 收敛顺序与基线尚未具备的原因

当前缺口包含性能问题和证据问题，不能只补齐日志就宣布验收。

1. **恢复定点归因。** 修工具只读重解旧V四端，核对样本人口、build-ID、具名/匿名和直接caller；
   旧路径可能已被新制品替换，身份不符的具名帧不能用于归因。不要重新采同一旧负载。
2. **验证新Core并寻找容量平台。** 按[19.W](19-performance-diagnostics-workflow.md#w-capacity-cost)
   新制品31标准功能+6字节验证+18control。固定C256池资源和K4，观察QPS、RTT、CPU/RPC、最忙线程、
   回压与资源事件。C256仍增长则需要继续加点，不能由C64吞吐反推硬件上限。
3. **只对平台附近一个点拆交接和CPU。** 根据新容量结果取C64或C256的app，必要时同点record；
   确认约103µs回复交接和写段分别受线程交接、Rocket聚集、EventBase推进或CQ处理中的哪条路径控制。
   若server单位成本仍无法判断，补本机CPU/本机reply-handoff计数窗口，保留分母和时钟边界。
4. **闭合原语稳定性和最终范围。** SDK SEND64历史三次10.71倍波动需原语资源/运行路径对照，
   不能用RPC变快代替解释。大包READ/WRITE、连接规模和默认/推荐策略在同一最终制品复验；目前L仍只是历史参考。
5. **按结果验收。** 只有主要差距已归因、可避免开销已消减、必要剩余成本有隔离证据，
   并满足[49章](49-performance-baseline-acceptance.md)全部门槛，才更新`accepted=true`。
   55对通过、空poll原子操作减少、timer调用减少都不单独满足这一条件。
