# 1235-005：已关闭的内存缺陷、剩余性能问题与最后一次对照

2026-10-27历史记录。**最后候选现已完成：P99回退22.37%，按规则保留本章AA制品，首版带已知缺陷定版。**
最终状态见[1325分析62](62-20261027-ab-final-baseline.md)与[交付清单](baselines/fbthrift-urma-rpc-v1-final.json)。
以下保留当时的结果、预定门槛和恢复过程；其中待执行项均已结束，不再启动采集。
离线分析误拒绝的历史修复见[第7节](#aa-analysis-repair)。输入[1235-005](../../tmp_log/20261027/1235-005)，
[证据](evidence/20261027-aa-results.json)、[复算](validation/20261027-aa-results/README.md)。

**本轮采集和打印已完整；严格的“相比TCP无显著URMA附加瓶颈”仍未达到。**
缺口已经不是制品身份、日志分页或描述符内存。剩余是小包多连接的吞吐/CPU成本，以及还没有精确归因的写提交等待。
按用户本轮允许“承认缺陷完成基线”的指示，已把AA制品固定为
[第一版带已知缺陷的回退基线](baselines/fbthrift-urma-rpc-v1-known-defects.json)。
这份快照不随下一候选结果改变；若候选胜出，另建新版本。原严格性能状态继续保留未通过，不把问题改写为已解决。

## 1. 1235已经关闭哪些问题

| 项目 | 本轮证据 | 结论 |
|---|---|---|
| 新制品身份 | 31功能原件核验；server `353e4575…`、client `05486757…` | 不再等待打印SHA |
| 候选正确性 | 新4组字节验证全部validated | 与新SHA绑定，旧31未重复运行 |
| 性能与打印 | CPU/EVB × TCP/URMA × 3重复，共12control；metrics和CPU页均闭合 | 不再重跑Z或补印这些页 |
| 描述符乘积预分配 | 可比control中URMA四个端点总体RSS各降约256MiB | 内存放大缺陷关闭；不等于整个框架零分配 |
| 业务/传输错误 | 本轮校验和采集有效；已计数copy、pool miss、credit stall等无异常 | 限于计数范围，不推导无所有瓶颈 |

采样峰值RSS中位：

| 方法/端 | 修改前URMA MiB | AA URMA MiB | AA TCP MiB |
|---|---:|---:|---:|
| CPU/client | 285.95 | 27.45 | 10.49 |
| CPU/server | 385.59 | 128.85 | 110.61 |
| EVB/client | 286.18 | 29.98 | 10.48 |
| EVB/server | 301.43 | 43.90 | 28.68 |

TX/RX/maxParts1040、maxWrites512和实际HugeTLB arena14MiB/连接保持；不是减少业务容量换来的结果。
RSS采样值不是精确物理内存总账，不能直接与HugeTLB相加。CPU方法server的额外框架内存TCP也存在。
新client业务窗minor fault2–3、major0，不支持把当前热路径问题归给缺页或注册池临时申请。

## 2. 哪个场景仍未达到原目标

同新制品、64B请求/响应、work0、全局C64、K4轮转、闭环异步；client1IO、server1IO＋3CPU配置。
URMA使用SEND/gather8/shared timer10µs、spin8µs、turn1，三重复各列独立中位：

| 方法 | 传输 | QPS | 平均RTT µs | P99桶上界 µs | client CPU µs/RPC |
|---|---|---:|---:|---:|---:|
| CPU工作线程 | TCP | 167400 | 351.66 | 434.18 | 1.997 |
| CPU工作线程 | URMA | 181309 | 311.12 | 397.31 | 3.147 |
| EVB短handler | TCP | 345018 | 171.73 | 274.43 | 2.251 |
| EVB短handler | URMA | 266320 | 202.22 | 307.20 | 2.688 |

- **CPU方法：** URMA吞吐+8.31%、RTT−11.53%，但client CPU/RPC+57.55%；一次运行max的中位也更高。
  QPS提高不能关闭单位CPU成本问题。
- **EVB方法：** URMA吞吐−22.81%、RTT+17.76%、P99+11.94%、client CPU/RPC+19.39%。
  三次QPS范围不重叠，不能用一般测量噪声解释。与CPU方法相比，共同框架的CPU线程交接减少后，传输/IO推进差距更直接暴露。
- EVB user CPU/RPC为TCP1.608、URMA2.212µs（+37.55%），system为0.643/0.458µs（−28.88%）。
  所以不是继续减少timer系统调用就一定能解决全部差距。

这些是各自满速闭环的client业务窗成本，不是同吞吐下的双端总成本。server只有生命周期CPU，不能跨机器套client时钟归一化。
当前没有证据声称设备带宽、CPU利用率或CQ容量已到硬件极限；C64的排队也不等于已经测得极限。

## 3. 具体流程、已知与未知

```cpp
// CPU方法多一次工作线程执行和回IO线程；EVB方法在read回调内直接执行。
shared_timer::dispatchDue(cutoff)
  for each due_connection (up to 16):
    connection.drive()
      Core::progress(64)
        -> RX completion / deliver
        -> UrmaAsyncTransport::readDone
        -> Rocket parser
        -> serialize_evb handler
        -> WriteBatcher::enqueueWrite()
  return_to_EventBase()
  -> queued WriteBatcher::flushWrites()
  -> transport.writeChain / SEND post
  -> CQ completion / lease release / writeDone
```

旧Z同请求server阶段，TCP/URMA回复交接约0.048/0.053µs，writeBegin→Submitted39.94/61.71µs，
Submitted→End4.32/15.51µs。它定位了写路径，但属于旧二进制，**不能填进AA的202.22µs RTT当作本轮拆解**。
TCP内核接受与URMA CQ/lease回收的完成边界不同；不把后一段差额直接命名为设备或网络延迟。

新的可验证机制来自AA已有计数：`poll_timer_dispatch_clock_reuses`只在共享timer每个非空批首加1，
所以`dispatches / dispatch_clock_reuses`是实际每批owner数。
EVB server三次为2.462/2.354/2.421，每次有约88–93万次在首owner之后继续串行推进的owner。
源码在同一callback内执行它们，普通WriteBatcher loop callback不能在其中间运行。
因此“缩小共享timer的派发批次”已证明有实际修改点；收益仍需A/B，不能从owner数直接换算微秒或CPU比例。

已知限制：

| 问题 | 当前能说什么 | 本版如何处理 |
|---|---|---|
| 共享timer连续推进多个连接 | 已有实际计数，源码返回边界明确 | 唯一最后候选，server16→1 |
| 单次Core处理64CQE、每16CQE交付 | 未打印实际预算命中；一次交付可含多个RPC | 不再继续扫CQ预算作为本版前置 |
| 额外用户态CPU精确分账 | record中具名URMA/SDK/框架成本可见，匿名符号及嵌套调用仍限制完整归因 | 如最后候选未解决，明确保留缺陷，不称已证明不可优化 |
| C1轮询成本、大包/连接扩展 | 历史结果存在，当前制品没有对应完整性能矩阵 | 标为版本未覆盖范围；不拿旧成绩冒充当前实测 |
| SDK SEND历史波动 | 原语与RPC负载/语义不同，尚不能拿它作RPC极限 | 作为独立问题登记，不继续阻塞本次带缺陷交付 |

## 4. 分析是否已经陷入困难

整体表现、内存、线程交接和写路径已经有可复算的证据；描述符问题确实完成了修改和实测闭环。
困难在于继续把剩余CPU和等待逐项归因，以及证明每一处剩余成本都不可避免。
仅继续全量perf或微调spin/turn，不能保证回答这个问题。此前把完整容量曲线、同吞吐双端成本、SDK波动和全负载复验
同时列为版本前置，确实使收尾范围不断扩大；本轮按用户授权停止这种交付方式。

现在有且只有一个已证明会命中的候选，所以执行一次有限对照；不再宣称“再采一轮就一定无瓶颈”。
无收益、失败或短期环境不可用，直接保留AA，连同缺陷和未覆盖范围交付。后续研究可以继续，但不再重新打开本版是否交付。

## 5. 本轮工程与确定停止规则

实现`--urma_shared_timer_dispatch_limit=1..16`，默认16。
只改变同EventBase共享timer每次callback最多推进的连接数；同一EventBase配置冲突会拒绝，迁移前先校验。
不改Core/CQ预算、数据拷贝、批量post、SG、wire或独立SDK接口，SDK仍0.3.0/ABI3。

```cpp
// 对照：最多16个due owner以后才返回。
for (n = 0; n < sharedTimerDispatchLimit && due(cutoff); ++n)
  pop_due_owner()->drive();
// limit1：每个owner后返回；剩余到期owner沿既有next-turn路径继续。
// 不能中断一个owner内的Core/解析，也不承诺消除全部写等待。
```

与已测`yield_after_rx`不同：后者只结束一个owner的drive，共享timer仍可接着推进其他owner；
本次限制的是外层共享timer callback。[代码与验证](validation/20261027-aa-transport-review.md)包含生命周期和实际公平性测试。

[19.AA](19-performance-diagnostics-workflow.md#aa-final-dispatch)固定53对：31标准功能＋5字节＋15control＋2app。
control保留当前两方法TCP/URMA对照，只新增EVB服务端limit1。app只比较同制品URMA16/1，不采record/BPF。
打印实际server/client预算、计数命中、业务/CPU/内存和同请求阶段，末尾只作一次决定。

采用候选需全部满足：

1. 功能、身份、合同有效；server实际1且非零`dispatches == dispatch_clock_reuses`，client实际16。
2. 相对同制品16，EVB三重复中位QPS至少+5%、RTT至少−5%；client CPU/RPC不回退超过3%，P99不回退超过5%。
3. 三次配对QPS均增且RTT均降；不能有两次及以上maxRTT达到对照2倍。两组app有效，只用于解释机制，不能救活control回退。

这是一轮工程选优门槛，事先固定，不是原严格性能目标的豁免，不是统计显著性证明。
通过仅推荐已测EVB/C64/K4/64B范围；未通过即保留AA并停止本版优化，**不再增加第二候选或新一轮全景采集**。
新制品的CPU方法对照用于记录，不把EVB预算1的收益外推到CPU方法或其他负载。

## 6. 什么标准算完成基线

两项判定分别记录：

```python
version_baseline_ready = (
    artifact_and_workload_are_fixed
    and correctness_and_saved_metrics_are_valid
    and known_defects_and_unmeasured_scope_are_explicit
    and final_single_candidate_has_one_decision   # pass -> new snapshot; otherwise AA
)
strict_performance_accepted = False  # AA有上述实测差距；不能用版本发布覆盖它
```

AA已具备前三项，并已保存为可交付回退。最后候选作一次选择后即完成本版，不再增加“必须研究到零缺陷”的条件。
若要声称原严格目标通过，仍需在明确负载、吞吐/SLO和资源范围内证明显著URMA额外限速/成本关闭；
目前数值直接否定这一表述，不能靠修改状态字段达成。

[本轮集成验证](validation/20261027-aa-integration.json)记录本地构建、TCP、adapter和工具检查。
目标机尚未运行新的派发预算性能对照；字节验证运行记录见第7节，本地通过不能写成目标性能收益。


<a id="aa-analysis-repair"></a>
## 7. 最后候选执行：嵌套参数未展开，修复后续接原实验

用户回传[终端原文](validation/20261027-aa-recovery/terminal.txt)及[提取记录](validation/20261027-aa-recovery/evidence.json)，
根目录为`/home/bty/fbthrift_diag/urma-aa-final-A45TJUZ4`。
旧AA的两端制品均已备份并通过SHA验证；新构建、部署和31标准功能已完成，新server为`a81ac922…`、client为`47bfa860…`。
5组字节测试运行后，`verify_saved_entry()`拒绝`0001-6a2a5fb291`。15组control的原件数和分析数均0，app尚未启动。
尾部明确EVB预算16和1两组运行均`completed`；不能将这次中止解释为预算1性能或功能失败。

源代码的确定缺陷是两个校验路径的模板展开方式不同：

```python
# 采集结束：run.py递归处理dict/list，得到实际值。
expand({"shared_timer_dispatch_limit_by_role": {
    "server": "{server_shared_timer_dispatch_limit}",
    "client": "{client_shared_timer_dispatch_limit}"}}, variables)
# => {"shared_timer_dispatch_limit_by_role": {"server": "1", "client": "16"}}

# 修复前analyze_run只处理第一层str；里面的两个占位符未展开。
requirements = {k: v.format_map(variables) if isinstance(v, str) else v
                for k, v in requirements.items()}
# validate_urma_features据此报 invalid requested shared_timer_dispatch_limit。
```

第0000组TCP不经过URMA特征校验，第0001组URMA先触发错误，与现场停止位置一致。
此处修正为共用`run.expand()`递归规则；不改运行时、请求负载、预算、特征门槛或选优阈值。
先前测试直接传入已展开值或人工有效分析对象，没有覆盖“真实原件→离线分析”的嵌套参数路径，这一测试缺口同时补齐。

[19.AA.R](19-performance-diagnostics-workflow.md#aa-analysis-recovery)只修复这次误拒绝：保留原始失败索引和分析，
从已保存JSONL重算；验证五组原始运行、身份和合同全部有效，并确认15control确实没有启动后，
才继续原实验尚未执行的15control＋2app。31功能和5字节不重跑，不重新构建或部署。
任何原件缺失、实际错误、身份变化或control已有部分执行都停止，不以“分析器修复”覆盖真实失败。
这不是新增候选或放宽性能标准；最终仍执行第5节的唯一决策，失败则保留AA及已知缺陷。

新制品已经部署，AA只是保存了可核验副本；工具不会自动将安装目录回滚。没有新control数据之前，不更新AA性能数值，
不声称本次运行表现变差，也不将修复分析器视为URMA性能优化。
