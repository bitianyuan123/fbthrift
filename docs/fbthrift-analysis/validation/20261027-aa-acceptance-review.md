# AA：已知缺陷版本、严格性能验收与有限结束条件

2026-10-27。只读审阅 AGENTS、CURRENT_STATE、engineering-status.json、
[49章](../49-performance-baseline-acceptance.md)、[严格验收状态](../performance-baseline-acceptance.json)、
[60章](../60-20261027-z-evb-and-print-completeness.md)和[1235-005](../../../tmp_log/20261027/1235-005)。
本轮用户允许在保留已知缺陷的前提下先形成版本基线；这项新授权优先于 AGENTS 中早期
“不能自行缩成已知限制可接受”的规则。允许交付不等于允许改写已测差距或宣称原严格目标已经达成。

## 1. 两种状态必须分开保存

```python
delivery = {
    "name": "fbthrift on URMA 性能基线 v1（已知缺陷）",
    "status": "frozen_with_known_defects",  # 证据/身份归档完成后
    "strict_performance_acceptance": "not_met",
    "new_target_runs_required_for_AA_fallback": 0,
    "optional_final_candidate": "server shared timer owner budget 16 -> 1",
}
```

“版本基线”是指定制品、配置、性能数据和缺陷表的可复现交付件，供后续优化比较。
“严格性能验收”仍要求约定范围内不存在显著的 URMA 附加瓶颈。
两个字段可以同时成立：版本已交付、严格目标未达到。
不得把旧L48归档、新AA性能和未来候选拼成一个没有明确制品的版本。

AA 回退版本已经有同一新SHA的31标准功能、4字节校验、12control；后16对的
capture_status/reporting_status 均 completed/complete。原件核验通过后，
只需整理固定制品清单、配置、结果与缺陷表，不再为这个回退版本增加测试门槛。
未关闭性能问题如实列在交付说明，用户的新授权使其不再阻止该版本交付。

## 2. 当前必须明示的性能缺陷与范围

本次实际新制品：

```text
server sha256 = 353e45756a82359474f6a63867733a6d53562c3da79bb249b3ba46b8b3331b96
client sha256 = 05486757b6d4f3f3cc49d8ee3c20b73cd7448bf33b0f5a2936dffd681360e45f
scope = SEND, 64B, total inflight64, connections4, CPU/EVB methods,
        fixed placement/resources, SG8, spin8us, idle10us, shared timer,
        one Core progress per turn; actual HugeTLB recorded.
```

1235 中位数复核：

| 同制品比较 | TCP | URMA | URMA 相对 TCP |
|---|---:|---:|---:|
| CPU方法 QPS | 167400.4 | 181309.0 | +8.31% |
| CPU方法 mean RTT µs | 351.658 | 311.124 | −11.53% |
| CPU方法 client CPU µs/RPC | 1.99717 | 3.14655 | +57.55% |
| EVB方法 QPS | 345017.7 | 266319.7 | −22.81% |
| EVB方法 mean RTT µs | 171.727 | 202.223 | +17.76% |
| EVB方法 client CPU µs/RPC | 2.25129 | 2.68779 | +19.39% |

因此不能将该版本描述为“URMA成本已与TCP持平”“主要差距已经全部消除”或“严格性能基线通过”。
CPU方法吞吐较好不能抵消同场景单位CPU的明显额外成本，EVB方法也不能从验收表消失。

需要分别记录的未闭合项：

* C64 CPU方法额外单位CPU；C64 EVB吞吐、RTT和单位CPU差距。
* 写前flush等待与写后完成回调的剩余原因。Z阶段证据是旧a8cb，不能给新AA补一张“当前阶段分解”。
* 原始TCP和URMA写完成语义不同；端到端表现可比，局部区间需保留解释。
* 新池目标RSS下降应作为已验证资源收益记录，同时单列4连接注册映射，不能将RSS称为全部内存。
* 当前新制品的性能认证范围只有上面的SEND64B/K4/C64两种方法。
  WRITE/READ、其他包长/C点有当前功能证据和历史性能证据，尚无同新制品完整性能矩阵；两者不能混写。

这些是已知缺陷/覆盖限制，不是要求本次继续无限扩展实验的理由。

## 3. 最后一项候选必须是有限实验

根任务已决定保留AA为回退版本，只检验 server SharedPollTimer 的 due-owner budget 16→1。
已有生命周期 `dispatches / dispatch_clock_reuses` 显示 server EVB 每批约2.35–2.46个owner，
其中 clock_reuses只记批首；这比“CQ预算上限64可能偏大”具有直接命中依据。
但它仍不能在实验前证明缩短批量会改善吞吐/CPU。

实验不修改client策略、CQ预算、SG、注册池、线程或业务方法，不夹带其他运行时优化。
新候选若需要重编，16和1两个arm必须使用同一新制品；不能仅拿旧AA与新arm1作单变量因果比较。
AA旧制品保留可用，不能覆盖唯一回退二进制/构建身份。

本轮已固定运行数量：新二进制31标准功能；五条件各一次字节校验；五条件各3次control；
最后仅两条URMA EVB arm各一次app，共 **31+5+15+2=53对**。
五条件顺序为TCP CPU、URMA CPU16、TCP EVB、URMA EVB16、URMA EVB1(server only)。
新运行时默认16不变；预算1仅可能推荐给本次EVB/C64/K4范围，不能声称CPU方法也已测预算1。

采用候选的固定control门槛是：候选相对同制品EVB16的中位QPS至少+5%、平均RTT至少−5%、
client CPU/RPC不增加超过3%、P99不增加超过5%；三个按repeat配对的QPS均改善、平均RTT均下降；
不能在至少两对中出现max RTT达到基线2倍。max只是本次短窗口护栏，不作为长期尾部保证。
不更换分母、不在看到结果后改门槛，不用app吞吐代替control。

判定规则：

```python
candidate_selected = all([
    functional_and_lifetime_valid,
    same_binary_two_arms_verified,
    server_budget1_mechanism_hit,
    client_and_other_parameters_unchanged,
    predefined_control_qps_gain_passed,
    predefined_cpu_rtt_tail_non_regression_passed,
])

if not candidate_selected:
    deliver(frozen_AA_known_defect_baseline)
    retain(candidate_result, reason="no gain / regression / inconclusive / invalid")
# 不新增第二个候选，不以更多record/新场景延后本轮交付。
```

命中应检查服务端 `dispatches == dispatch_clock_reuses`（非零），因为budget1每批只有首个owner；
只看配置值1不够。控制对照决定是否采用，app只解释等待段及其变化，不能用一条漂亮app结果推翻control回退。
缺同窗server CPU/RPC时明确该指标未知，不以生命周期CPU除client业务窗RPC伪造成本。
测量失败保留为失败；只修采集正确性所必需的问题，不以重跑到出现好结果为停止条件。

无收益、指标冲突、未命中、采集失败或证据不足都选择AA回退，而不是再扩大矩阵。
这个实验预算限制的是本轮工作长度，不是把未修缺陷标记为已修。

## 4. 哪些问题会阻断交付，哪些不再阻断

| 分类 | 本次处理 |
|---|---|
| 制品SHA不明、旧新数据混用、关键原件缺失/失败 | 阻断对应制品的声明；优先只读恢复。现AA已绑定SHA，不为此重跑成功负载。 |
| 数据损坏、DMA寿命错误、关闭泄漏或不确定提交被错误释放等确定性正确性缺陷 | 阻断受影响功能的可用声明；修复或从支持范围显式移除，不能仅以性能已知缺陷豁免。 |
| C64吞吐/CPU回退、未完全解释的写等待 | 阻断原严格性能验收；按用户授权列入已知缺陷，不阻断版本基线交付。 |
| C1策略成本、SDK SEND波动、短连接/多连接规模、未复测的大包 | 如实记录当前覆盖和历史缺陷；不继续自动追加为本轮交付前置。 |
| CQ每次实际分布、源码行级malloc归因、硬件极限、设备IRQ细分 | 研究/诊断待办。只有在后续明确选定问题时按需做，不要求一次解释全部样本。 |
| Cornflakes字段SG、免反序列化、跨应用通用库、共享CQ、更多设备/协议 | 独立后续目标，不是当前版本隐藏验收条件。 |

## 5. 现有标准中应停止扩张的部分

[49章](../49-performance-baseline-acceptance.md)的若干要求是工程提出的建议，不能被误写成用户已批准的硬门槛：

1. 每条件两时段、每时段5次、全负载再加连接/线程/容量/短连接没有固定总量，容易一直增加测试。
   带缺陷版本用已完成3重复和明示误差范围交付；不据此承诺长期尾部SLO。
2. “所有主要优化候选均已测试”必须针对冻结清单，不能每出现新想法就自动延长当前版本。
   本次仅保留第3节一个最终候选，其他项目仍可重要，但归下轮。
3. “解释硬件极限”“所有未知符号消失”“时延没有残差”不是合理结束条件。
   不完整证据必须说明限制，不能把未知写成零；也不要求穷尽不可观测的设备内部过程。
4. QPS/CPU/平均RTT5%、P99 10%是待固定工程评估建议，不是行业标准或用户已接受的阈值。
   不能看完某个结果再移动界限，也不能借这组数值把当前19%–58%的成本差隐藏掉。
5. 相同SLO/吞吐下的效率、最大吞吐、最低时延、所有协议同时支配TCP不是同一比较。
   必须注明负载及成本合同，避免要求每个模式在所有维度同时最优；严格验收未满足处保留未满足。
6. 49开头仍引用X的“矩阵待整改/下一步19.X”，末尾仍引用P补打印。
   应移为历史说明，当前唯一入口必须指向本轮有限任务，避免用户按旧行动句再次扩大测试。

本轮结束条件是：AA回退归档完成；最终单候选按预定规则通过、失败或证据不足均有确定结论；
选择一个制品、更新已知缺陷与范围、完成交付。严格性能目标可以继续保持not_met，
但不得因此将已获授权的版本交付无限延期。

## 6. 固定规则的只读判定工具

[closeout_decision.py](../../../tools/fbthrift-lab/closeout_decision.py)读取已保存的dispatch-limit及其两条app：

```bash
python3 -B tools/fbthrift-lab/closeout_decision.py CONTROL_ROOT --app-reference APP_ROOT
```

`CONTROL_ROOT`、`APP_ROOT`由主指南给出具体新目录。本工具不采集、不重建、不改原件，也不自动替换或回滚部署文件。
它复用原件/合同/二进制验证，检查31门禁、5字节和15control总体、角色生效参数、
budget1实际命中、实际arena一致性及app同请求阶段覆盖；按第3节固定规则输出：

* `promote_for_EVB_scope`：全部门槛满足，仅推荐已测EVB范围；默认16及严格验收状态不变。
* `freeze_AA_known_defects`：回退AA。完整但无收益返回0；证据不完整返回2并给具体错误，绝不自动重采。

所有判定都保持 `strict_performance_acceptance=not_met`。stdout最多32KiB；超预算也不宣布采用。
stderr给中文结论和上述边界；证据不完整时仅给`report_guidance.py --inspect`的只读诊断命令，不建议再次采集。
[25项测试](../../../tools/fbthrift-lab/tests/test_closeout_decision.py)本地通过，覆盖固定边界、
重复方向/max护栏、无命中/角色参数、原件缺失/SHA改变、app合同与阶段、实际内存差异、非有限数值，
以及真实保存workflow fixture的完整验证和前后原件hash一致。阶段fixture以
[Observer::write](../../../thrift/benchmark/transport_lab/server.cpp)和
[ServerStageProfile::writeCoverage](../../../thrift/benchmark/transport_lab/ServerStageProfile.h)的原始键构造时间戳记录，
经过真实`analyze.application_profiles`生成。判定重验覆盖数、`sum_ns/count/mean_ns`、子段与父段、六段与总段的一致性；
仅保留`status=valid`但篡改数值的反例被拒绝。测试还覆盖零时长子段、安全路径引用和stdout/stderr分离。
这些是软件判定与原件读取验证，不是尚未执行候选的设备收益证据。
