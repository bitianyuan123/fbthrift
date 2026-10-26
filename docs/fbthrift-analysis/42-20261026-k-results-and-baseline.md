# K 轮结果、剩余成本与基线选择

后续状态：L已由1030-002完成48次RPC采集，1040-003补齐全部终端数值；见[44章](44-20261026-l-baseline-results.md)与[19.L帮助探针](19-performance-diagnostics-workflow.md#l-print-recovery)。本章K数据和当时的L计划按历史保留。

2026-10-26。原件：[0939-001](../../tmp_log/20261026/0939-001)，436行、103809字节；
[逐次值和源行号](evidence/20261026-k-results.json)、[复算程序与验证](validation/20261026-k-results/README.md)。
本次只分析已回传终端，没有访问测试机。下一步执行见[19.L](19-performance-diagnostics-workflow.md#l-baseline)，
基线的语义和原语测试见[43章](43-urma-performance-baseline.md)。

## 1. 结论与覆盖

K 已完成 **31项功能和6次同制品control**，两端身份共12份，业务错误、超时、取消均0，
传输及特征校验有效。续跑计数确实命中，已不再是“仅本地验证”。当前共享timer实现
在 SEND64B/C64/K4 条件下有重复的吞吐和CPU收益；可以冻结实现，开始URMA分层基线。
不需要先重新采集全量record/BPF，也不需要继续扫描timer参数。

| 问题 | 本次能回答 | 不能由本次得出 |
|---|---|---|
| 性能表现 | 一个工作点的三次QPS、RTT分布和client CPU/RPC；shared0/1同制品 | 所有消息大小、连接规模、长期SLO或当前TCP差距 |
| 时延拆解 | RPC总RTT，timer请求与迟到的独立统计；已知线程交接位置 | 各阶段可加的纳秒预算，网络单向时延，post→CQE时延 |
| 系统分析 | user/system CPU、线程切换/runqueue、采样RSS、fault、传输计数 | IPC/cache/内存带宽、UB端口/IRQ归因、当前主机竞争和PSI |
| 瓶颈分析 | timer成本下降；client实际批量下降与用户态CPU上升；无已记录pool miss/credit stall | 唯一瓶颈、空poll的CPU占比、某把锁的等待成本 |
| 新实现验收 | continuation真实命中，31功能完成，新实现整体对照有效 | 单独续跑补丁的净收益；J/K是不同制品和时刻 |

四个打印节成功，线程两页已完整遍历，但server累计省略18条线程明细；client线程无省略。
没有新增app、perf-stat、record、BPF或OS专项输出。`prefer_hugetlb`是请求策略，终端
没有展开实际arena页型；本轮不能把它直接记为已使用HugeTLB。

身份：server checkout `6dec0c5aa90b402e1c0e4b87cbb129ac4058f4a5` clean；
server二进制SHA `354ef35236910143432c350b33374f7ee7cd27d195f465d410818d846ef4368d`；
client SHA `a1ad5cdb5cf864e3b3dda55d9cbdd02ce6b04f908bb666efde9055febea3b04e`。
client无独立仓库身份。两端内核均为 `6.6.0-666.0.7.138.oe2403sp3.aarch64+`；
工具版本记录不等于采样已执行，源码HEAD也不代替二进制hash。

## 2. 性能与负载模型

`serialize_cpu`，闭环异步，总在途上限C=64，连接K=4；SEND payload64B，
adaptive/timer，min=max10µs，batch/signal16，`serialize_copy`；shared0/1各三次。
每次预热2秒、业务窗15秒。业务payload不等于Rocket帧、Core SEND帧或设备线上字节数。

| 指标 | shared0中位 | shared1中位 | 中位变化 |
|---|---:|---:|---:|
| 成功QPS | 113416.5 | 121732.8 | +7.33% |
| 平均RTT，µs | 511.303 | 459.360 | −10.16% |
| P99桶上界，µs | 688.127 | 655.359 | −4.76% |
| client CPU，µs/RPC | 6.635804 | 5.964916 | −10.11% |
| client user，µs/RPC | 4.050016 | 4.256484 | +5.10% |
| client system，µs/RPC | 2.585788 | 1.720393 | −33.47% |
| client业务窗自愿切换 | 569752 | 996749 | +74.94% |

QPS范围为112803.2–113468.1与121056.5–123696.4；RTT均值范围为507.324–515.302µs
与453.954–462.000µs。QPS、RTT、P99、CPU/RPC的三次范围不重叠，证据强于J。
三次不是置信区间。shared1的单次最大RTT为9.887ms，超过shared0所有最大值
（4.327–4.935ms）；不能用max中位下降43.67%掩盖这个离群。

client资源读数相对业务窗偏移53.2–58.0µs，CPU/RPC为近似业务窗计量。
每列独立取中位，user/system中位之和不一定等于total中位。server没有已校准到client
业务窗的CPU/RPC；生命周期平均CPU为1.136→1.166核，同时服务更多请求，不能据此判断效率退化。

```text
closed_loop:
  在途 < C 时发起异步RPC；完成后补充请求
  C 是上限，不是已证明恒定的平均在途数
  QPS = 业务窗口内成功数 / 业务窗口时长
  RTT = 测量cohort中每个请求的完成时间 - 起始时间
  CPU/RPC = client资源窗口CPU增量 / 对应业务窗成功数
```

cohort和window在边界处不一定包含同一批请求。不能直接用`C/QPS`替代实测RTT，
也不能把进程CPU/RPC从RTT中相减后称为“网络等待”；CPU跨多个并发RPC摊销，墙钟
区间与线程工作可能重叠。现有数据是一个负载点，不是完整的饱和曲线。

## 3. 流程与时延边界

完整图见[26章](26-current-flow-and-load-model.md)。本次K涉及的路径如下；箭头表示
处理依赖，`Q`表示可能排队，既不保证每次阻塞，也不代表已经测出该段时间。

```text
client callback/IO owner
  生成请求 → 编码到注册TX → Rocket写合并 → UrmaAsyncTransport::writeChain
  → Core::write/pump → postBatch → [设备传输]
server IO owner
  → poll CQE → Core排序/接收lease → IOBuf → Rocket解帧 → Q(CPU executor)
server CPU worker
  → 参数解码/handler/响应编码 → Q(IO owner)
server IO owner
  → Rocket写合并 → Core::pump → postBatch → [设备传输]
client IO owner
  → poll CQE → 解帧/响应解码 → callback完成 → 补充下一请求

每个owner的进展：
  active poll（次数/时间预算）
    → 无进展时请求10µs timer
    → shared owner合并timerfd；已到期工作可在下一EventBase轮次续跑
    → 有界dispatch → drive/poll；并保留其他IO和callback运行机会
```

[SharedPollTimer](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp#L149)每批最多16节点，
使用固定cutoff；已到期且没有尚未消费的物理timer时才续跑。没有把EventBase改成独占忙循环。
`due_continuations`是实际执行、pending非空的用户态批次；允许本批到期节点数为0，
不等于CQE数或省掉的内核唤醒数。

计量需分开：应用端到端span、同线程阶段span、跨线程排队span、设备完成/远端可见span。
若将来做可加拆解，要同一request ID、同一总体、同一时钟域，父子区间去重；跨机先
校准时钟或只报告各机局部时间。当前timer迟到client5.581→6.411µs、server9.142→9.805µs，
不能两端相加，也不能乘请求次数分摊成每RPC等待。F.2的大包app span是旧制品，
不能填入K的459µs总RTT。

## 4. 系统成本和剩余优化

| 连接寿命计数，中位 | client shared0→1 | server shared0→1 |
|---|---:|---:|
| timer settime | 2783671→1189037（−57.29%） | 1915543→554047（−71.08%） |
| timer read | 2633574→1189037（−54.85%） | 1675781→554047（−66.94%） |
| 到期续跑批次 | 0→37533 | 0→30238 |
| 空poll | 19572962→23697279（+21.07%） | 17458210→18582357（+6.44%） |
| 实际WR/post | 15.997→8.887 | 13.784→13.873 |
| TX post/CQE次数 | 120576→231727 | 139173→148438 |
| SEND WR | 1928970→2059306 | 1928970→2059306 |

物理timer调用明显减少，与系统态CPU下降一致，但shared模式改变了工作聚集和工作量。
client post/CQE次数增加92.18%，WR只增加6.76%；实际批量近乎减半，与用户态CPU/RPC
上升5.10%同时发生。这里只能说是明确的成本变化，不能凭相关性分配CPU因果比例。
这些计数含预热/排空，不能除以15秒或业务成功数当精确速率；同寿命内WR/post比值可直接比较。

[Core::pump](../../thrift/transport/urmalab/Core.cpp#L592)已批量提交，但`Core::write()`
会触发pump，且每个实际批次尾部都signaled；因此配置16不保证每次凑满16。
Rocket写合并、回调到达顺序、已有待提交工作和可用flight共同影响实际批量。
client的write完成次数也约翻倍，不能仅把问题归给provider。下一项可比较“处理同一轮
已经就绪的写，再提交”的有界合并与当前立即pump；**不能等满16再发，也不能增加一个
timer或往返来攒批**。需要保证C1前进、回压、部分/不确定post、取消与最后未满批次完成。
跨批次选择性CQE若没有有界尾部完成和DMA寿命合同，直接移除批尾signal会造成停滞或提前回收。
本轮未据此改运行时；先用原语/适配层基线分清post、CQE与事件循环代价，再单独实现和验收。

client最高CPU线程的runqueue等待中位2.531→2.843ms，server `ThriftIO0` 为1.784→2.097ms，
都是整个线程观察窗；非自愿切换不多。client自愿切换变化主要集中在最高CPU线程，
没有证据认为持续CPU抢占或某把锁是主瓶颈。若要继续解释自愿切换，只需同K制品、
同工作点的owner epoll/调度切出栈与未采样control；不要为了让计数变小而引入忙等。
空poll比例约98%是调用次数比例，无法证明98%CPU被浪费。

内存：两端copiedTX/RX、pool miss、remote credit stall、协议错误、uncertain post均0；
client业务窗minor fault1–2、major0，两端process观察窗major0。采样RSS中位约client36.40MB、
server138.7MB，没有明显增长。注册计数每端4是应用统计，不是SDK调用跟踪。
这些结果不支持把热路径重新注册、缺槽或staging当当前首要问题，也不证明没有编解码写入、
对象分配、内存带宽或注册资源上限问题。

| 方向 | 当前证据与动作 | 本次不继续修改的具体原因 |
|---|---|---|
| 共享timer | K已验收；保留显式shared1/fixed10µs小包K4实验配置 | 未覆盖所有负载，默认仍false；无下一项可直接删除的重大冗余 |
| 实际批量/选择性CQE | 优先级高；基线记录WR/post、WR/CQE，并比较不额外等待的合并 | 需要分离Rocket、Core和provider；尾批寿命不能省略 |
| 主动轮询 | 固定当前策略，先计原语busy下的CPU代价 | 空poll次数无CPU权重；更多spin或更短timer不是已证明收益 |
| owner/worker交接 | 可用现有CPU/EVB方法做同语义短handler对照 | 本次无同窗queue span/阻塞栈；不能删除未知锁或将CPU工作全移到IO |
| SG/共享注册字段 | [40章](40-cornflakes-scatter-gather-probes.md)的独立高价值原型 | 当前2SGE、单Part完成和独占lease尚未改为共享多源；原语连续SGE不等于真实字段SG |
| 大包对象物化/view | F.2显示值得研究，按[41章](41-rpc-evolution-on-fbthrift.md)单列 | K没有大包数据；view改变北向与寿命，不能作为等价序列化快路径混测 |
| 无JFCE/中断控制 | 保留能力探针和退役合同前提 | 应用cq_arm/event=0不能证明SDK/设备无IRQ；目标provider能力未验证 |

## 5. 现在建立基线，而非等待所有优化结束

已经有稳定且通过验收的实现，也有可重复的一个RPC工作点。此时建立基线合适；
基线不是“最优参数证书”，也不要求把每一个剩余成本先降到零。

1. **URMA原语**：使用目标实际`urma_perftest`，固定设备/EID、CPU/NUMA、注册方式、
   post/信号/队列深度和poll策略。先读版本/help，再做少量SEND/WRITE/READ latency/bw。
   原语latency可能是RTT/2，带宽可能是单向/双向；均不能与RPC RTT直接相减。
2. **Core/适配层**：现有功能consumer不冒充性能bench。后续固定字节/lease/credit/完成语义，
   加纯Core与EventBase的同负载对照；为batch/SG原型提供独立归因。
3. **完整RPC**：当前同一制品重建16条件×3次control的参考表；保留K的shared1小包K4为
   单独的已调优工作点，不把它冒充所有消息的通用默认。只输出紧凑摘要与缺项，原件留机。

L的RPC参考表使用历史保存的默认adaptive/timer合同，读取当前二进制；F.2旧成绩不算
本次测量。基线先固定合同，再选择SG形状、batch/CPU交接等单变量；每次保留等价输出
校验、字节数、CPU与尾延迟，收益超过重复波动才推进。只有新结果出现无法解释的变化，
才对对应一两个条件追加app或短record/BPF。基线完成并不依赖重新输出历史全景日志。

本次工程交付为证据复算、只读原语能力探针、紧凑基线打印和操作文档；不修改运行时，
不改变默认参数，不部署目标。K属于已完成验收，L属于尚未执行的新测量，两者分别记账。
