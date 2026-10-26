# N 实测：URMA 原语18项完成，TCP record完成但终端结果未返回

2026-10-26 1421补充：N业务/热点及SDK三次配置已返回，L48次已冻结为RPC v1；
当前结论见[48章](48-20261026-baseline-v1-and-bottlenecks.md)，操作见[19.O](19-performance-diagnostics-workflow.md#o-baseline-v1)。
下文保留本轮当时状态，不再执行其中已完成的补打印或负载。

2026-10-26，依据[1403-007](../../tmp_log/20261026/1403-007)。本轮新增18对SDK进程与2对TCP RPC进程。
SDK结果表完整；RPC采集、解码完成，但业务摘要和热点没有打印出来。当前先按
[19.N.2](19-performance-diagnostics-workflow.md#n-readout)读取已有文件，不重跑N.0/N.1，也不立即追加BPF。

## 1. 执行、解码、打印分别验收

| 项目 | 结果 | 证据边界 |
|---|---|---|
| SDK 6条件×3次 | 18/18 completed，36端退出0，六组summary valid | valid表示表格及重复数满足合同，不表示性能稳定或独立数据完整性校验 |
| TCP池关/开 | 2/2 completed，错误字段null | 回传的是runner状态；逐次业务QPS/RTT/CPU尚未打印 |
| perf解码 | 4/4 valid，每端0.999–1.053秒 | 不存在本轮旧式300秒解码超时；符号质量仍标not_assessed |
| 业务摘要 | 0条件、0运行，complete=false，两个选择错误 | 打印器只选择diagnostic-control，错误地排除了perf-record计划 |
| 热点 | 匹配2次、打印0次，next_offset=0 | 单个完整run展开后的记录超过64KiB余量；不是没采到样本 |

SDK结果目录为`/home/bty/fbthrift_diag/urma-n-sdk-pPc5Zcdj/run`；
RPC工作流为`/home/bty/fbthrift_diag/urma-n-profile-4eUf7ZnQ/record`。
[SDK复算](evidence/20261026-n-sdk-results.json)与[record状态复算](evidence/20261026-n-profile-status.json)
保存原始日志哈希、逐条行号、数值和校验。日志不能代替目标目录中未打印的文件。

## 2. 原语性能：小包时延稳定，SEND吞吐不稳定

下表取client三次结果；列名和单位沿用工具原文，各列独立取中位与范围。

| 条件 | 主指标中位 | 三次范围 | 其他观察 |
|---|---:|---:|---|
| SEND 64B latency | t_avg 1.80µs | 1.79–1.80µs | 工具P99三次均1.94µs；单次max为7.42–12.87µs |
| READ 64KiB latency | t_avg 3.67µs | 3.56–3.67µs | P99中位3.89µs，范围3.77–3.93µs |
| WRITE 64KiB latency | t_avg 2.87µs | 2.87–2.91µs | P99中位3.05µs；一次max49.84µs |
| SEND 64B bandwidth | 3.244699 Mpps | 0.698149–7.475691 Mpps | 原BW列42.61 / 456.28 / 198.04 MB/sec |
| READ 2MiB bandwidth | 78737.68 MB/sec | 78384.53–78777.48 | MsgRate中位0.039369 Mpps |
| WRITE 2MiB bandwidth | 76112.12 MB/sec | 75839.49–76368.94 | MsgRate中位0.038056 Mpps |

SEND带宽三次速率最大/最小约10.71倍，差异不来自简单的表格解析或两端结果不一致：
每次双方速率接近，首轮仅约349万次完成，高值轮约3738万次，第三轮约1622万次。
不能把最高值7.476 Mpps当固定能力，也不能只用中位3.245 Mpps掩盖波动。
READ/WRITE带宽的最大最小差约为各自中位的0.50%/0.70%，目前适合作为该合同的重复性参考。
三次重复与10000次latency采样不证明长期稳定性；P99.99/P99.999已接近极端样本，不当稳定尾分位。

原语负载与RPC不同。参考计划的latency条件使用一个在途操作、10000次；SEND带宽为
JFS depth64、post list16、RX list16、CQ moderation16；大块READ/WRITE depth16。
CPU48–51/0–3是允许调度的集合，不是四个工作线程。`-D 10`是工具阶段参数，
不能将启动到退出的约9.5秒全当有效带宽窗口。首轮实际工具配置输出支持inline0及队列/批量设置，
完整逐次argv仍在目标plan/run文件。原语没有RPC序列化、Rocket队列或应用回复处理。

参考UMDK的SEND/WRITE latency按半往返报告，READ是本地完成计时；目标工具与参考源码同版尚未证明。
因此保留原`t_avg`，不称统一RPC RTT，也不从RPC RTT减去本表数值。
BW原列虽然写MB/sec，参考实现用二进制换算；本表保留工具标签，不擅自换成链路Gbps或据此判定链路饱和。
源码计量说明见[43章](43-urma-performance-baseline.md)。

两端每次执行前核对perftest SHA均为`3bafd1548899a3e9fc2d8d5de85ef131945811bac3f8f072bc2e7558a8f67724`。
当前合同明确省略`--order_type`，实际默认order未知。18项完成证明本次inline0/原队列组合可通信，
不证明旧显式order3故障已修复，也不把默认order等同RPC Native OL。

## 3. 如何理解SEND波动与下一项穿刺

本轮没有SDK进程CPU/调度、实际运行CPU、设备计数或CQ/post分布的同窗数据。
以下是需要区分的机制，尚未认定其中任何一项为根因：

```text
sender post / completion polling → device / transport → receiver poll / repost
          ↑ CPU调度/频率                 ↑ 路径负载        ↑ CPU调度/可用接收WQE
```

两端共有share_jfr、CTP priority及自动Jetty ID提示，在成功慢轮和快轮均存在，不能据此解释差异。
Jetty分配变化也不是单独的因果证据。不为这个结果修改RPC order、扩大注册池、切换busy策略或升级驱动。
先只读补三次SEND_BW的argv与实际工具配置，保留SDK六条件的原始值；后续若验证小包或SG收益，只针对SEND64/同参数重复，并补同窗
CPU、调度与post/CQ证据。控制实际CPU与保持原CPU集合是不同实验，要分别记录，不静默替换基线。
当前不再运行全部18项，不把不稳定SEND成绩作为Cornflakes SG收益的分母。

## 4. TCP采样状态与剩余归因问题

两次负载均为TCP64KiB/C4/K1、serialize_cpu；池关0槽与池开16×128KiB。
采样为双方10秒、99Hz、DWARF8192，summary/no-inline，解码预算60秒/端。
运行前终端脚本成功通过M制品的SHA门禁，但本轮未打印端点metadata；门禁不等同完整运行时身份。

| 运行 | server样本 / sampled TID | client样本 / sampled TID | 解码耗时server/client |
|---|---:|---:|---:|
| 0000-223bcd91e0，池关 | 905 / 13 | 604 / 6 | 1.053 / 1.050秒 |
| 0001-8824cfd527，池开 | 890 / 13 | 636 / 6 | 1.053 / 0.999秒 |

self/children覆盖所有采到的TID；这不代表所有进程线程都采到了，也不说明业务有13/6个工作线程。
无解码警告不证明栈展开和符号完全准确。样本数不能直接当CPU利用率；children为累计比例，不能逐项求和。
当前没有任何热点行，不能指定TCP copy、页表、malloc、futex或调度为新确认的瓶颈。

M轮[46章](46-20261026-m-results-and-order.md)仍是池收益的业务依据：缺页/RPC下降99.909%，
吞吐近乎不变，CPU/RPC没有稳定改善。N的record用于解释剩余成本，不能取代M三次无采样对照。
先补打印每次QPS/RTT/client CPU及self/children，比较同负载指标，评估采样扰动及环境变化；
热点不足以区分系统调用时才追加BPF。本轮回传未包含app span、同窗server资源和设备时间戳，
仍不提供可相加的端到端时延分解。

## 5. 工程修复与当前操作

本轮修复的是分析输出链路：

- 业务打印器新增显式profile层选择；默认仍只选择无采样control，采样与control不混组。
- 热点提供紧凑列式输出，保留分母、线程、符号截断和省略计数，避免重复键和原文占满整条记录。
- 执行完成与打印完成分别报告。分页未完成不再仅凭`tuning_end.status=completed`判断结果齐全。
- 按实际13/6 TID数量构造长C++符号测试，覆盖两臂workflow选择和有限预算；不是用未回传的原始热点代替测试输入。
- SDK配置打印只读保存的plan/run/stdout，分别保留argv来源并核对stdout哈希；文件缺失或配置不一致显式报告。

当前不改RPC/URMA数据面，不需要重建目标二进制。按[19.N.2](19-performance-diagnostics-workflow.md#n-readout)
更新本地打印脚本，读取已有两次结果。回传后再决定具体优化；无需重复SDK、RPC功能矩阵或全景采集。
