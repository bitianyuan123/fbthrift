# L 轮RPC完整基线、打印恢复与URMA能力边界

2026-10-26 1421补充：N业务/热点及SDK三次配置已返回，L48次已冻结为RPC v1；
当前结论见[48章](48-20261026-baseline-v1-and-bottlenecks.md)，操作见[19.O](19-performance-diagnostics-workflow.md#o-baseline-v1)。
下文保留本轮当时状态，不再执行其中已完成的补打印或负载。

2026-10-26。原件：[1030-002](../../tmp_log/20261026/1030-002)，506行、312193字节。
[复算证据](evidence/20261026-l-results.json)、[复核程序](validation/20261026-l-results/README.md)。
推送前远端新增[1040-003](../../tmp_log/20261026/1040-003)，已合入并核对：它使用204800预算
读出全部48次，原45次与15个summary完全相同，缺失c15已补齐，没有新增负载执行。
[补齐证据](evidence/20261026-l-complete.json)与[补齐复算](validation/20261026-l-complete/README.md)
保留两份日志的对应关系；原1030证据保留其缺口，不重写历史。
本次没有访问测试机；当前只需[19.L两端帮助探针](19-performance-diagnostics-workflow.md#l-print-recovery)。

## 1. 采集已完成，1040补齐终端回传

| 层次 | 真实状态 | 下一步 |
|---|---|---|
| RPC负载 | 16条件×3次，48个runner结果均completed；plan=passed，analysis已写入 | 不重跑 |
| RPC原件 | scope报告48份run.json及48条run分析记录，无缺失run ID | 留在原目录 |
| 1030终端数值 | 15条件45次有完整读数；第16条件只打印了配置 | 缺口已由1040关闭 |
| 第二次打印 | 与第一次相同的96条摘要JSON再次输出，仍然缺3次明细 | 不算新增实验或补齐 |
| 1040完整打印 | 16条件48次全部返回、无省略；新增信息仅c15三次及其summary | 不再打印或重跑RPC |
| 原语能力探针 | 两端程序存在、hash相同；顶层help/version均返回255、命令列表 | 修正帮助查询位置后只读重查 |
| SDK原语负载 | 没有执行记录 | 不记为通过；先核对选项 |

结果目录是`/home/bty/fbthrift_diag/urma-baseline-pEtrrjlW/rpc`。
`capture_status=completed`与`print_returncode=2`可同时成立：后者来自
`stdout_budget_exhausted`，不是RPC失败。旧打印器先输出condition，再逐行检查预算，
因此报告printed_conditions=16但printed_runs=45。最后四条被截掉的是3个run及1个summary。
外层`set -e`因此没有打印`RPC_BASELINE_COMPLETE`，不能仅据该标记缺失判断负载未完成。

1030当时缺项为 **c15：WRITE_IMM / 64B / C64 / K4**，现由1040补回：

```text
0017-328d3f553c   runner completed，run ID/参数已返回
0025-9bd0d4d3c4   runner completed，run ID/参数已返回
0035-64eb801333   runner completed，run ID/参数已返回
QPS / RTT / CPU / transport counters：1030未知；1040原件补打印已返回
```

先前本地48次fixture约84KiB，只证明该fixture可容纳；真实身份、参数和数值更长，
超过100KiB。不能将fixture大小当成现场输出上限保证。本轮打印器改为完整条件块预算，
并支持稳定编号的`--condition 15`与`--start-condition 15`；选中条件完成不声称全体48次都打印。

## 2. 制品、负载和内存合同

server checkout是`26f85d7eeee3a2a40648ed526c7dccf0aebcb617` clean，但运行二进制仍与K完全相同：
server SHA `354ef35236910143432c350b33374f7ee7cd27d195f465d410818d846ef4368d`；
client SHA `a1ad5cdb5cf864e3b3dda55d9cbdd02ce6b04f908bb666efde9055febea3b04e`。
26f只更新工具/文档，没有重新构建运行时；不能把checkout变化叫作性能代码版本变化。
client无独立仓库身份；未哈希的SDK/动态库内容不因程序hash相同而得到证明。

```text
method = serialize_cpu
load = closed_loop, async; C为客户端总在途上限，K为连接数
client: io_threads=1, CPU集合0-3, NUMA0
server: io_threads=1, cpu_threads=3, CPU集合48-51, NUMA1
warmup / measure / drain = 2000 / 15000 / 5000 ms
URMA: adaptive + timer, spin=50µs, min_spin=8µs
      turn最多8次 / 25µs, idle_min=10µs, idle_max=1ms
      batch=16, signal_every=16, CQ moderation=-1/-1
shared_poll_timer: argv未显式设置（打印null）；6dec的缺省为false
```

null表示“没有显式参数”，不是采集器自动补0；已打印URMA运行的due_continuations均为0。
K是fixed10µs/shared0或1；L是保存的默认adaptive合同。两轮不能只按payload/C/K合并，
也不能把L小包SEND下降称作K补丁回退。K已调优点与L默认参考表分别保存。

12个URMA条件的分组均报告实际`hugetlb`、页大小2MiB，未见system回退分组；c15的逐次计数
现已补齐。TCP没有URMA arena；比较是当前完整配置组合，不隔离“大页”
或“传输协议”单项收益。池的映射容量不能按connection_summary_records机械累加为进程RSS。

## 3. 同批RPC结果

每格为三次中位数。完整逐次值与范围在复算证据中；三次不是置信区间。c15来自1040补打印，未借用旧F.2。

| payload / C / K | TCP QPS | SEND QPS | WRITE_IMM QPS | READ QPS |
|---|---:|---:|---:|---:|
| 64B / 1 / 1 | 17591.9 | 47633.3 | 37853.7 | 38320.3 |
| 64B / 64 / 4 | 167687.8 | 75303.5 | 121484.7 | 113000.9 |
| 64KiB / 4 / 1 | 13953.2 | 26936.9 | 52682.3 | 59097.2 |
| 2MiB / 1 / 1 | 185.47 | 681.07 | 1364.47 | 1345.07 |

| payload / C / K | TCP平均RTT µs | SEND | WRITE_IMM | READ |
|---|---:|---:|---:|---:|
| 64B / 1 / 1 | 56.491 | 19.722 | 24.444 | 24.181 |
| 64B / 64 / 4 | 351.780 | 792.812 | 460.319 | 500.523 |
| 64KiB / 4 / 1 | 283.499 | 136.984 | 64.392 | 60.173 |
| 2MiB / 1 / 1 | 5391.713 | 1422.936 | 730.606 | 741.325 |

| payload / C / K | TCP client CPU µs/RPC | SEND | WRITE_IMM | READ |
|---|---:|---:|---:|---:|
| 64B / 1 / 1 | 7.117 | 20.901 | 22.587 | 25.984 |
| 64B / 64 / 4 | 2.092 | 5.130 | 7.132 | 6.844 |
| 64KiB / 4 / 1 | 44.174 | 24.899 | 18.137 | 16.409 |
| 2MiB / 1 / 1 | 1372.128 | 529.627 | 345.205 | 365.281 |

由此形成三类不同结论：

- **小包单在途：延迟收益伴随CPU增加。** SEND吞吐约TCP的2.71倍，平均RTT约为35%，
  但client CPU/RPC约2.94倍。SEND业务窗CPU成本接近一个核；这是client进程聚合，
  不直接证明某个IO线程、SDK或设备饱和。不能把“更低时延”与“更省CPU”混为一谈。
- **小包多连接：默认策略仍有明显差距。** SEND吞吐约TCP的44.9%，RTT约2.25倍，
  CPU/RPC约2.45倍；WRITE/READ分别只达到约72.4%/67.4%的TCP吞吐。WRITE比SEND快，
  client CPU/RPC也升到7.132µs，约TCP3.41倍。K证明短timer/共享实现可改善
  一个明确配置，但L没有同批调优臂；不能拿K与L差额作严格单变量收益。
- **中大包：当前URMA组合收益明确。** 64KiB READ/WRITE吞吐约TCP的4.24/3.78倍；
  2MiB WRITE/READ约7.36/7.25倍，client CPU/RPC降低约75%/73%。2MiB SEND只有
  WRITE吞吐约一半，说明传输模式、分段及完成工作量值得单独分析。

尾延迟需要单列：2MiB WRITE平均RTT略低于READ，但P99桶约1024µs，对应READ约827µs；
不能称WRITE在所有指标都占优。小包K4 SEND有一次最大RTT8.724ms，READ最大值可到5.653ms。
TCP小包C1的CPU/RPC范围4.828–8.606µs较宽，不拿单个中位数作精确成本常量。
补回的c15三次QPS为120919.7–121738.4，RTT459.241–463.898µs，P99桶均704.511µs，
max为2.652–2.755ms；user/system中位5.490/1.636µs每RPC，各列独立取中位。
三次业务错误/超时/取消均0，client minor均2、major0；两端adapter复制、pool miss、credit stall、
错误和due continuation均0。每端registration_calls为8，对应4连接×2的累计计数，不能按RPC归一化。

## 4. 系统与时延分析的边界

**CPU和调度。** 当前能拆client user/system CPU，不能将CPU/RPC直接从墙钟RTT相减。
小包C1 SEND的user/system中位为18.061/2.840µs每RPC，主要成本在用户态；TCP为
2.528/4.589µs。小包K4 SEND变为3.793/1.308µs，说明并发改变工作摊销和等待。
这是四个离散负载点，不是完整饱和曲线。本轮没有server同业务窗CPU、完整线程runqueue、
owner阻塞栈或新PMU，不能重新声明唯一瓶颈或用旧record百分比分配L的CPU时间。

**内存。** TCP64KiB/C4的client业务窗minor fault为766636、819304、823272，
约3.66–4.05次/RPC；system CPU/RPC为35.21–42.25µs。其他已打印条件的client minor仅1–3，
major均0。它提示匿名页分配、首次触页、映射或回收路径值得定向核对；minor不是磁盘I/O，
也不能仅据数量确认malloc、某个IOBuf或内核copy的因果占比。TCP2MiB的system约1162µs/RPC，
但minor并不相同，不能把两个包长用同一个“缺页瓶颈”解释。

[25章](25-20261022-os-record-analysis.md)和[29章](29-20261023-performance-analysis.md)
已记录同类TCP大包触页现象，尚无allocator对照实测验收。源码排查须区分已做和未证明：

```cpp
// 现有路径的伪代码；不是本轮新增优化。
slot.request = prebuilt_request;                 // client.cpp:303
slot.serializedResponse.reserve(response_bytes); // client.cpp:332，随后复用
encoded = IOBuf::create(128 + serializedSize); // RequestChannel.h:330
// TCP使用普通IOBuf；URMA安装registered IOBufFactory。
rxQueue.preallocate(frameBytes, maxAllocation);  // 接收帧尾空间不足时
resizeWithoutInitialization(decodedString, size); // Protocol.h:552；不是先清零再copy
```

[client](../../thrift/benchmark/transport_lab/client.cpp#L303)、
[RequestChannel](../../thrift/lib/cpp2/async/RequestChannel.h#L330)、
[FrameLengthParserStrategy](../../thrift/lib/cpp2/transport/rocket/framing/parser/FrameLengthParserStrategy.h#L191)、
[Protocol](../../thrift/lib/cpp2/protocol/Protocol.h#L552)提供对应入口。这些相关文件与6dec没有差异。
编码IOBuf创建、接收扩容及recv触页是候选，不能仅凭源码把全部fault归给某一行。
已有[tuning_plans.py](../../tools/fbthrift-lab/tuning_plans.py#L174)支持进程局部glibc阈值对照，
本轮没有应用全局参数或重复添加reserve。后续只需TCP64KiB一个条件的2策略×3次；
同时调整两端只能证明组合效果。若需归因client，另保留其minor-fault调用栈、映射syscall
汇总、实际allocator/基本页大小和RSS/PSS。不能用假设页大小把fault数换算成内存流量。

已打印URMA运行的adapter copiedTX/RX、pool miss、credit stall、uncertain post、协议/写错误
均0；这限定了当前排查方向，不证明整个RPC无分配、无编码写入或无缓存/内存带宽成本。
缺少当前PSI、host竞争、UB端口、IRQ及内存带宽读数，不从sysfs静态能力反推设备利用率。

**提交与完成。** L小包C1实际WR/post约1，K4 SEND约15.2；2MiB SEND约15.64，
已经接近配置16。扩大batch参数不必然改善小包C1，因为没有更多就绪工作；也不能用
等满批再发送破坏低在途前进。K shared1约8.89的实际批量是另一配置的已知代价，需
独立对照Rocket聚集、Core即时pump及CQE策略。传输计数覆盖预热/排空，不能除以业务
RPC数当精确WR/RPC或syscall/RPC；WR/post同一计数窗的比值可以比较。

**时延。** 本轮没有新增app阶段、跨线程关联或post→CQE打点；仍沿用
[26章流程](26-current-flow-and-load-model.md)和[42章计量边界](42-20261026-k-results-and-baseline.md)。
可报告RTT、CPU、独立计数及假设，不能输出相加等于RTT的伪分解，也不能将剩余时间命名为网络时延。

## 5. 原语能力与SG计划修正

两端`urma_perftest`大小均133256字节、SHA均
`3bafd1548899a3e9fc2d8d5de85ef131945811bac3f8f072bc2e7558a8f67724`；
路径分别为`/usr/local/bin/urma_perftest`与`/usr/bin/urma_perftest`。顶层返回
`Input command invalid with argv[1]`，说明旧探针只适配了参考源码的顶层选项，
不是工具不存在或URMA通信失败。命令列表不能证明选项不存在；本轮改为明确识别command-list，
并只对白名单`send_lat --help`、`send_lat --version`作固定帮助兼容查询。
这两条在参考源码的参数解析阶段返回，早于建链/context/注册；不会裸跑send_lat。

`/sys/class/ubcore/bonding_dev_0`两端报告相同能力：

| 字段 | 值 | 适用边界 |
|---|---:|---|
| max_jfs_sge | 13 | TX SGE总数；协议头也占SGE |
| max_jfs_rsge | 31 | 远端SGE能力，与本地TX数不同 |
| max_jfr_sge | 4 | RX SGE数；限制现有perftest的共同sge_num |
| max_msg_size | 65536 | 通用设备字段，不覆盖当前CTP SEND约束 |
| max_read_size / max_write_size | 各268435456 | READ/WRITE分别校验，不套SEND限制 |
| max_jfs/jfr/jfc_depth | 8192 / 32768 / 1048576 | 静态能力；创建后的实际值仍需记录 |

因此现有perftest SG候选改成 **1/2/4**，不再建议8；该参数同时改变TX/RX，不能独立归因TX。
生产方案若TX多源、RX连续缓冲分别配置，RX4不自动把TX13变成4；当前Native仍是固定2SGE。
即使按TX13设计，包含一个协议头时最多还剩12个payload描述符，仍需校验消息总长、
注册范围、接收容量、完成和引用寿命，不能将理论上限当已实现能力。

[NativeProvider](../../thrift/transport/urmalab/NativeProvider.cpp#L646)及本地
[UMDK参数检查](../../../umdk/src/urma/tools/urma_perftest/perftest_parameters.c#L1549)
均对CTP SEND限制4096字节。Core默认payload4072+头24，不因sysfs报告65536就可以
改为64KiB SEND。64KiB/2MiB READ/WRITE候选分别处于其能力范围；SDK原语测试仍未执行。

## 6. 当前工程动作与后续选择

本轮修复两项采集工具问题：帮助位置兼容与完整条件块打印/补打；不修改运行时、默认
轮询、pool或驱动，不因此重建K二进制。1040已补齐RPC表；当前只回传两端修复后的探针，
确认原语选项，不再运行或打印48次。

| 候选 | 下一项证据或验证 | 暂不直接修改的原因 |
|---|---|---|
| 小包K4调度/聚集 | 保留K独立结果；后续同批当前默认/固定10µs/shared1，比较CPU和尾部 | L不是同批调优对照；不能继续无依据缩timer |
| TCP64KiB触页 | 同制品该条件的分配/映射/缺页路径及未采样control | minor只能定位现象；全局allocator参数可能影响RSS和其他负载 |
| 大包SEND分段 | 对照WRITE/READ原语与组件层CPU/WR/CQE | CTP4096为已知约束，不能按通用max_msg_size直接增大 |
| 多源SG | 原语1/2/4先看描述符成本；再实现TX/RX解耦的同语义字段原型 | 连续SGE不是Cornflakes分散对象；共享lease与完成模型仍待实现 |
| 无JFCE/去锁 | provider能力、退役合同和同窗栈 | 现有计数不能证明SDK无IRQ或某锁可安全删除 |

当前RPC基线已具备16条件的全部48次对照数据，可固定完整参考表。SDK原语与Core/adapter
基线仍分别记作未完成和未交付，不用RPC结果代替。后续按[43章](43-urma-performance-baseline.md)
有限矩阵推进，仅在具体条件出现新差异时追加app/record/BPF，不再采全景。
