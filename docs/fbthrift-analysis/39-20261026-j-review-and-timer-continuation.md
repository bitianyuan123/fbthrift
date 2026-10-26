# 1800-019 复核与到期 timer 续跑（2026-10-26）

`1800-019` 没有新增实验：它完整重复 `1719-018` 的 J 轮输出，只多一行 30 字节的 shell 提示符。
393 个 JSON 记录逐项相同，仍是 **31 功能 + 6 control**，不能算第二批重复。
本章从原有线程明细补充分析，并记录新实现；新实现的双机收益尚未测量。

原件：[1800-019](../../tmp_log/20261023/1800-019)、[1719-018](../../tmp_log/20261023/1719-018)；
[逐运行与线程证据](evidence/20261026-j-log-review.json)、[可复算程序与边界](validation/20261026-j-log-review/README.md)。
完整 J 指标、二进制身份、窗口与失败计数见[38章](38-20261023-shared-timer-results.md)。

## 1. 性能表现与适用范围

同一 `3ec3ca2b0f` 制品，`serialize_cpu / SEND / 64 B / C64 / K4`，闭环异步，
adaptive/timer 固定 10 µs；shared=0/1 各三次，每次 2 秒预热、15 秒业务窗。
C64 是所有连接合计的在途上限；没有新增 TCP、大包或 SG 对照。

| 指标，独立取三次中位数 | 每连接 timer | 同 EventBase 共享 timer | 解释 |
|---|---:|---:|---|
| QPS | 113,256.7 | 115,319.5 | +1.82%，范围重叠 |
| RTT 均值，µs | 505.893 | 494.472 | −2.26%，范围重叠 |
| P99 桶上界，µs | 712.703 | 704.511 | −1.15%，桶有量化误差 |
| 各次最大 RTT 的中位，ms | 5.112 | 3.794 | 不是长期尾延迟保证 |
| client CPU，µs/成功 RPC | 6.662888 | 6.341395 | −4.83%，近似业务窗 |
| client 系统态，µs/成功 RPC | 2.591064 | 2.236959 | −13.67% |
| client 用户态，µs/成功 RPC | 3.974613 | 4.104436 | +3.27% |
| client 自愿切换，次/近似业务窗 | 568,481 | 1,479,501 | +160.26%，需看发生位置与时长 |

各列分别取中位数，不能把 user/system 中位数相加重建 total。
传输计数含预热/排空，不以业务窗 QPS 归一化。server 没有同业务窗 CPU/RPC。
没有新 app 分段记录，因此不能把减少的 RTT 分配给编码、排队或链路。

## 2. 请求流程与时延拆解

下面的箭头是因果顺序；不同 RPC 的阶段可以并行。带 `queue` 的边是异步交接，
其余编码、对象构造与 poll 是当前线程上的同步 CPU 工作。图中没有填入未测区间。

```text
client EventBase
  issue(start) -> Compact 编码到注册 TX -> Rocket frame -> writeChain
  -> Core::pump [credit / TX slot / descriptor 限制]
  -> Native post(header SGE + payload SGE) -> 设备异步取数
                                                      |
server EventBase                                      v
  poll CQ -> 处理 CQE / 流重组 -> RX lease / IOBuf -> Rocket 完整请求
  -> RequestPile / executor queue ------------------------------+
                                                               v
server CPU worker
  decode(binary -> string) -> sync_serializeCpu -> 构造 response string
  -> encode(string -> 注册输出) -> reply queue ------------------+
                                                               v
server EventBase
  writeChain -> Core/Native post -> 设备异步传输
                                                      |
client EventBase                                      v
  poll CQ -> Rocket response -> decode -> callback(end) -> 补下一个请求
```

源码：[server Handler](../../thrift/benchmark/transport_lab/server.cpp)、
[StageProfile](../../thrift/benchmark/transport_lab/StageProfile.h)、
[ResourcePool](../../thrift/lib/cpp2/server/ResourcePool.cpp)、
[回复交接](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp)、
[Core](../../thrift/transport/urmalab/Core.cpp)。完整时序图见[26章](26-current-flow-and-load-model.md)。

```text
RTT = client 的 callback(end) - issue(start)
queue = 同一 server 请求的 processBegin - readEnd
codec = 同一抽样请求的 postRead-preRead、postWrite-preWrite
runnable_wait = 对应 TID 被唤醒后到实际上 CPU 的间隔
```

`queue`、codec 与 observer 区间可能包含父子关系，必须核对源码端点后才能相减；
不同总体的 P99、两机未校准的时间戳不能相加。J 只有 RTT、CPU、线程和传输累计值，
不足以重新计算 codec/queue。F.2 的 2 MiB 解码 127–151 µs、handler 71–75 µs、
编码 98–102 µs 是**另一版本与负载**的参照，不能拼进 J 的约 494 µs RTT。

## 3. 调度与系统分析：新定位到哪里

这部分是对同一日志的深入读取，不是新采集。

| 原有线程生命周期数据，三次中位 | shared=0 | shared=1 | 判断 |
|---|---:|---:|---|
| client 最高 CPU 的 `fbthrift_transp` 线程自愿切换 | 602,043 | 1,587,081 | +163.62%，占已打印线程自愿切换约 98.45%→99.40% |
| client 其余 9 线程自愿切换合计 | 9,518 | 9,511 | 基本不变 |
| server `ThriftIO0` 自愿切换 | 456,355 | 850,919 | +86.46% |
| server 其余已打印线程合计 | 521,464 | 513,886 | 略降；另有省略线程 |

client 最高 CPU 线程的 runqueue 等待总量只有约 1.93–3.28 ms→3.93–4.21 ms，
非自愿切换仅 9–33→10–21。结合默认一个 client IO 线程的源码配置，切换增加主要
落在 IO 执行路径；原始线程名本身没有唯一角色标识，不能仅凭名字确认所有等待点。
线程窗口与业务资源窗口不同，不用生命周期增量去精确分摊业务窗 +160.26%。

**自愿切换多不等于浪费 CPU 多。** 一个待验证解释是：多个独立 timerfd 使 epoll
一次看到多个 ready FD，共享后 IO 线程更常真正进入等待；同时 settime/read 减少，
系统态 CPU 仍可下降。需要同窗的 epoll 返回次数、ready 数和阻塞时长才能确认。
不能为了降低切换次数而直接增加忙等。

| 子系统 | 此批能支持的结论 | 尚不能确定 |
|---|---|---|
| CPU | client 每成功请求 CPU 降低，用户态略升；server 生命周期约 1.130→1.103 核 | server 同业务窗效率、逐函数成本 |
| 调度 | 变化集中在 IO 路径；非自愿切换及 runnable 等待很小 | epoll、futex、其他阻塞各占多少 |
| timer / CQ | settime/read 确实减少；逻辑 timer/dispatch 增加 | 通知设备 IRQ 数和驱动模式的独立收益 |
| 内存 | 64 B 场景不足以判断带宽、cache 或复制瓶颈 | 没有同窗内存带宽/LLC 数据；不能把大包结论外推 |
| 网络 / IO | 业务和传输校验全通过；无新 TCP 或端口画像 | UB 链路拥塞、包级 RTT、端口 IRQ 归属 |
| 采集 | identity/CPU/transport 完整，线程续页完成 | 18 条线程明细被有界省略；无新 app/record/BPF/OS |

client 空 poll 调用比例约 98.78%，server 98.53%→98.60%；它是**调用次数比例**，
不能称 98% CPU 在空轮询。server 实际 WR/post 中位 13.9435→15.5660，client 约 16；
batch 上限已经接近命中，盲目增大批量不保证再获益。

双端 adapter TX/RX 复制、pool miss、远端信用停顿、协议错误和不确定 post 计数均为 0。
client 近似业务窗 major fault 为 0、minor fault 为 1–2，双端进程观察窗 major fault
也为 0。这批没有显示池耗尽、信用等待或缺页IO是限制因素；不等于对象构造没有分配、
编码没有复制或DDR带宽没有压力。采样RSS与注册池容量是不同指标，逐次值见证据JSON。

J 中每次物理 read 对应的逻辑派发中位 client 1→1.550、server 1→1.956，说明实际合并。
新实现还有用户态续跑，K 中 `dispatches/read_events` 不能继续全部解释为 read 合并数。

## 4. 本次应用的优化：已到期任务在下一轮 EventBase 续跑

源码确认旧路径在一次有界派发后，仍可能为**已经到期**的最早 deadline 调用
`timerfd_settime(TFD_TIMER_ABSTIME)`，再通过 read 回来。无需用 +160% 的切换增量
来证明这条代码路径存在；但该路径贡献多少 CPU，仍要 K 验证。

```cpp
// 旧逻辑，示意。
on_timerfd_read() {
  dispatch_until(fixed_cutoff, 16);
  timerfd_settime(next_deadline); // next_deadline 可能已经过去
}

// 本次逻辑，见 SharedPollTimer::continueOrArm / runLoopCallback。
on_timerfd_read() {
  dispatch_until(fixed_cutoff, 16);
  if (!armed_timer && earliest_deadline <= now())
    after_loop_then_next_iteration();
  else
    arm_future_deadline();
}
on_next_iteration() {
  dispatch_until(new_fixed_cutoff, 16);
  continue_next_iteration_or_arm();
}
```

Folly 的 FD 回调中直接 `runInLoop(false)` 仍可能在**当前 iteration 后半段**执行。
因此新实现先 `runAfterLoop`，再安排下一 iteration；每次共享 owner 回调最多派发
16 个到期节点，不递归、不提前派发、不为了凑批等待。关闭、取消和迁移会移出相应
pending 节点；pending 清空、失败或 owner 析构会撤销续跑。回调期间持有 owner，避免最后连接析构后悬空。
所有 callback/node 在冷路径已经分配，没有新增热路径堆分配或注册。

改动位置：[UrmaAsyncTransport](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)、
[寿命/公平性测试](../../thrift/transport/urmalab/tests/AsyncTransportTest.cpp)、
[计数导出](../../thrift/benchmark/transport_lab/UrmaMetrics.h)。没有改变共享 timer 默认值、
线格式、CQ、NativeProvider 或退役算法。共享开关仍默认 `false`。

新增 `poll_timer_due_continuations`：实际进入 Dispatch 续跑且 pending 非空的批次数，
不计 after-loop 预约或已取消的空回调。若其间最早 deadline 被替换为未来时间，一次
续跑可以派发 0 个节点后重新 arm；所以它也不是 CQE 数或逻辑派发数。
新二进制 shared=0 应为真 0；旧日志缺字段为 `null`，不伪装为 0。
`poll_timer_dispatches` 同时包含 FD read 与用户态续跑的逻辑派发。

本地验证：[Release/ASAN/UBSAN](validation/20261026-shared-timer-continuation.json)、
[工具与六轮计划](validation/20261026-k-tooling.json)、[集成清单](validation/20261026-integration.json)。
目标尚未执行本次代码；J 测的是旧实现。不能以本地正确性测试宣称目标性能提高。

## 5. 优化取舍与下一步

| 事项 | 本次处理 | 原因 / 下一项可证伪条件 |
|---|---|---|
| 到期后 settime/read 往返 | 已实现有界 next-turn 续跑 | K 验实际续跑命中、系统调用与 CPU、尾延迟；保留 shared=0 同制品对照 |
| 全局启用 shared、延长忙等 | 不改默认 | J 吞吐范围重叠；高切换不能直接视为性能退化，空闲/其他负载未验 |
| 加大 post / CQ 预算 | 不再盲扫 | 当前 batch 已接近 16，既往 D 有小包退化；先定位新瓶颈 |
| 删除锁或修改 provider 通知 | 不做推测性修改 | 未确认锁等待；无 JFCE 仍缺能力、无 FD 退役与目标版本依据 |
| 多字段 SG / 共享注册对象 | 给出代码接口、离线穿刺及分阶段开发 | 当前 2SGE、单 Part Flight、独占 TX lease 必须一起扩展，见[40章](40-cornflakes-scatter-gather-probes.md) |
| 短 handler 减少交接 / codec view | 使用现有 EVB/CPU 和 Buffer/string 入口做后续局部对照 | 需要等价业务与同制品；不能由两个不同方法的差值直接归因 |

下一次只执行[19.K](19-performance-diagnostics-workflow.md#k-待执行到期续跑功能与六轮对照)：
新代码 31 功能 + 6 control，打印 identity/CPU/transport/threads，先不加 record/BPF。
这不是重跑旧 J，而是新调度实现的验收；K 内 shared=0/1 是同制品对照，历史 J 不是
同制品第三臂。若仍需确定 epoll/锁来源，仅对该条件补成对的 owner 事件/阻塞采样，
并留无采样 control 检查扰动。

RPC 后续演进的可行性、现有入口和收益判定见[41章](41-rpc-evolution-on-fbthrift.md)。
