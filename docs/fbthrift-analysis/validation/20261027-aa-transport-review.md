# 1235-005：最后一项共享 timer 派发实验

2026-10-27。只使用已保存的目标输出，本轮不连接目标机或启动 RPC。
输入为[1235-005](../../../tmp_log/20261027/1235-005)，历史写阶段边界见
[Z 传输审阅](20261027-z-transport-review.md)。

## 1. 选择一项有命中证据的候选

最后候选是 **server SharedPollTimer 单次同步派发 owner 上限16→1**。
不继续扫描 Core CQ预算、RX合链阈值、外层turn或spin。

现有 `poll_timer_dispatch_clock_reuses` 在每个非空 shared dispatch 的首个 owner 增加1，
`poll_timer_dispatches` 每派发一个owner增加1。因此二者比值是该端生命周期内的
每批平均owner数；这不表示CPU占比或RPC数。1235的EVB条件已打印：

| repeat | server dispatches | server非空批次 | owner/批 | client owner/批 |
|---|---:|---:|---:|---:|
| 0 | 1560525 | 633894 | 2.461807 | 2.895917 |
| 1 | 1525564 | 647960 | 2.354411 | 2.939772 |
| 2 | 1555484 | 642562 | 2.420753 | 2.899663 |

证据来自日志98–100行。每批超出首个owner的数量分别926631、877604、912922。
说明多owner同步串行是真实命中的路径，仍不证明这些批次都排有回复或能解释全部时延差。
无需为这个候选追加整套观测工具；候选上限1生效后，shared路径必须满足
`dispatches == dispatch_clock_reuses > 0`，作为实际命中校验。

## 2. 调用边界与可验证因果

```cpp
// 现状，省略取消/错误。
SharedPollTimer::dispatchDue(fixed_cutoff) {
  for (owner : at_most_16_due_owners) {
    owner.drive();                   // 同步Core进展、Rocket解析、EVB业务
    // WriteBatcher的普通loop callback此时尚不能插入。
  }
}
// 候选：server仅允许一个owner；remaining due仍使用现有next-turn continuation。
// 当前callback返回 -> 已排普通loop callbacks可运行 -> 下一EventBase轮推进余项。
```

现有 `polls_per_turn=1` 只限制一个owner的Core progress次数；
`yield_after_rx` 只在该policy允许Continue时生效。二者均不让
SharedPollTimer在当前owner返回后立即退出当前多ownercallback。
因此本候选与已失败或未命中的RX yield/turn实验不同。
它也不能中断单个Core进展、parser一次读取中的多RPC；这部分明确保留为缺陷分析边界。

最小实现局限于[UrmaAsyncTransport](../../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)、
[RPC Options](../../../thrift/transport/urma_rpc/TransportFactory.h)、
[benchmark配置](../../../thrift/benchmark/transport_lab/TransportConfig.h)和
[实际transport摘要](../../../thrift/benchmark/transport_lab/UrmaMetrics.h)。
新flag为`--urma_shared_timer_dispatch_limit=1`，默认16；仅server改1，client仍16。
`shared_timer_dispatch_limit`从运行中的适配器快照输出，不能只凭命令行认定已生效。

同一EventBase的共享timer只能有一个统一上限，混合配置明确拒绝。
配置范围1..16；上限固定于共享timer构造，热路径不增加时钟读数、分配、锁、注册或通信。
保留原来的固定cutoff、有界派发、回调取消/销毁、到期余项next-turn和物理timer复用。
迁移配置不匹配时，在挂接watcher或修改eventBase之前拒绝，原连接可重新挂回。

独立交付SDK仅包含Core/native，未修改其导出头、实现、PollingConfig或ABI。
所以SDK仍为0.3.0/ABI3。fbthrift adapter和RPC Options布局/构造函数变化，
完整fbthrift消费者需要同源重编，不能混用旧适配器对象。

## 3. 有限实验与停止规则

同一新二进制，固定当前C64/K4/64B EVB、SG8、post/signal16、资源、线程、
active/idle和外层turn，交替执行server limit16/1；client固定16。
观察QPS、mean/P99、client CPU、两端生命周期CPU、timer计数和WR/post，
再用一次针对写阶段的app对照检查`writeBegin→writeSubmitted`。
完整操作次数、明确判据和失败后保留对象由当前指南固定。

若机制未命中、性能没有超过重复波动的净收益，或CPU/尾部/错误出现回退，
回到limit16并结束这一轮优化。若成功则选limit1并冻结同制品结果。
**不将“仍可继续研究其他算法”作为无限推迟首版的理由。**
本实验后按用户明确授权形成带已知缺陷的首版；保留严格“无显著URMA附加瓶颈”
验收是否满足的独立状态，不用更名掩盖仍存在的EVB吞吐/CPU差距。

## 4. 本地验证边界

新增回归覆盖普通loop callback是否真的在两owner间执行、余项是否无需再arm内核timer、
上限1取消/销毁所有owner、无效/混合预算以及迁移拒绝后恢复。
运行已有全部adapter场景，并分别执行release和ASan/UBSan版本。
结果与命令见本轮集成记录；这只证明软件调度与寿命合同，不证明目标性能收益。

## 5. 有界工作流独立审阅

复核`dispatch-limit`构造、`analyze.validate_urma_features`角色校验、终端条件字段，
并独立运行`test_dispatch_limit`的6项测试，全部通过。

- 旧AA参考先按旧功能门禁和原SHA核验，之后新功能门禁约束所有新运行。
  prepare和execute均保存/复核参考内容哈希；修改旧参考会在启动runner之前失败。
- 四个CPU/EVB条件顺序、payload64、C64/K4和repeat3先经过严格验证；
  新增第五条件复制EVB URMA，仅改变server owner budget16→1。
  expanded workload contract移除这一唯一差异后必须相等；client保持16。
- candidate-specific字节校验为5对，control为15对；app从完成的同制品control
  仅选择EVB limit16/1，开启仪表不改变workload合同，不混用旧TCP或旧SHA。
- 运行时实际值按角色验证，字符串/布尔/浮点不能冒充整数证据；缺失不能继承配置默认。
- 审阅发现的运行时实际预算打印缺口已经修复并复核。transport摘要新增
  `shared_timer_dispatch.observed_limits`，按各连接实际值计数而非求和预算；
  部分缺失/非法值明确标出，不补默认16。`owners_per_nonempty_dispatch`来自
  生命周期dispatch计数；分母未知时保留null。新回归覆盖1个有效值＋1个缺失值。
  未发现阻断性问题。

## 6. 最终一键指南审阅

[19.AA动态验证](20261027-aa-guide/README.md)对正文实际heredoc执行15项本地测试，
全部通过：备份SHA/可执行权限、已完成只打印、失败/中断保存、缺页不继续采集、
构建日志防覆盖、阶段顺序和SSH引用均覆盖。未运行SSH、构建或目标负载。
报告61的每批owner数、额外串行owner数量及旧Z测点边界与源码/日志相符。
未发现阻断问题。
