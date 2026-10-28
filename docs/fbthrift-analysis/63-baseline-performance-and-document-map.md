# 首版基线性能认识与文档入口

2026-10-28术语修订；实测数据保持原值。面向接手工程的开发者和性能分析工程师。首版选择AA制品并保留已知缺陷；
“相比TCP没有显著URMA附加瓶颈”的严格目标未通过。版本已完成，不以本文列出的研究边界追加基线采集。
[最终清单](baselines/fbthrift-urma-rpc-v1-final.json)与[AA原始快照](baselines/fbthrift-urma-rpc-v1-known-defects.json)是性能身份依据。

后续开发任务与未尽事项见[2026-10-28交接66](66-developer-handoff-and-open-work.md)，
其中短连接池、事件循环、原生Redis迁移和稳定性测试均区分当前实现与未来工作。

本文“工作线程方法”对应 `serializeCpu`；“事件线程方法”对应 `serializeEvb`，后者由
`@cpp.ProcessInEbThreadUnsafe`指定在Folly EventBase事件循环线程内执行。
C表示全局在途请求上限，K表示持久连接数；QPS为每秒成功请求数，RTT为单请求往返时延，
CPU/RPC为每成功请求的处理器时间。AA、AB是历史实验轮次，不是协议或ABI版本。

## 1. 如何阅读与复用

| 要完成的工作 | 当前入口 | 参考和源码 |
|---|---|---|
| 理解请求、线程、等待、内存与时延边界 | [流程26](26-current-flow-and-load-model.md)、本章 | [架构4+1](01-architecture-and-scenarios.md)、[Folly边界8](08-folly-boundary-and-wakeup.md) |
| 理解URMA接入、协议与改动位置 | [独立接入64](64-urma-sdk-application-integration.md)、[传输14](14-v2-transport-and-validation.md) | [序列化13](13-serialization-and-registered-memory.md)、[进程池15](15-process-pool-and-short-connections.md) |
| 将经验迁移到其他应用 | [方法28](28-app-on-urma-performance-method.md) | [公共层27](27-reusable-urma-adapter-design.md)、[Redis审阅33](33-generic-sdk-redis-review.md) |
| 构建或消费独立产物 | [接入64](64-urma-sdk-application-integration.md)、[交付32](32-independent-urma-sdk.md) | [SDK合同](../../thrift/transport/urmalab/SDK.md)、[CMake](../../thrift/transport/urmalab/CMakeLists.txt) |
| 手工构建、双机执行和profiler定位 | [开发者手册65](65-developer-performance-manual.md) | [构建工具](../../tools/fbthrift-build/README.md)、[benchmark](../../thrift/benchmark/transport_lab/README.md) |
| 核验当前基线选择 | [19.AB](19-performance-diagnostics-workflow.md#ab-finalized) | [AA结果61](61-20261027-aa-baseline-closeout.md)、[最后候选62](62-20261027-ab-final-baseline.md) |

第1–9章保留最初固定源码审计；各日期章节是当时实验的记录。本文及26/28/64/65提供当前解释，
不能从旧章节中的“下一轮”继续启动任务。可选只读核验：

```bash
python3 -B docs/fbthrift-analysis/validation/20261027-ab-delivery/check.py --check
```

## 2. 制品、负载与资源合同

```text
选定AA server SHA = 353e45756a82359474f6a63867733a6d53562c3da79bb249b3ba46b8b3331b96
选定AA client SHA = 05486757b6d4f3f3cc49d8ee3c20b73cd7448bf33b0f5a2936dffd681360e45f
最后候选 server  = a81ac922…   client = 47bfa860…  （AB新制品，不覆盖AA）
```

两端AA备份位置见最终清单。最终判定未将安装目录回滚到AA，末次观测仍为AB新制品；恢复AA须显式使用备份。
当前源码重新构建产生的是新的制品，
需要自己的manifest/SHA，不能仅凭Git checkout给旧二进制补写构建身份。

| 维度 | AA已测配置 | 所约束的问题 |
|---|---|---|
| 业务 | 64B请求和64B响应，serialize_cpu/serialize_evb，work=0 | 轻业务RPC栈与传输开销，不是数据库/存储业务 |
| 负载 | 闭环异步，全局C64，K4持久连接、round-robin | 不等于每连接固定C16；不含每次建链 |
| 线程 | client1 IO；server1 IO、配置3 CPU | 工作线程方法经工作线程，事件线程方法在IO执行；不是64个阻塞线程 |
| 放置 | client CPU0–3/NUMA0；server CPU48–51/NUMA1 | 是允许CPU集合，不保证每条线程独占固定核 |
| 传输 | 同制品TCP与URMA SEND，Compact/Rocket路径 | 不证明当前制品WRITE/READ的全负载性能 |
| URMA调度 | adaptive/timer，active/min spin8µs，turn1，idle固定10µs，共享timer开启 | 显式测试配置，不是全部源码默认值 |
| 批量 | gather8、batch16、signal_every16；moderation保持provider默认 | 配置上限不等于实际WR/post、SGE/WR或中断数 |
| 容量 | slot8192B、TX/RX/maxParts1040、maxWrites512 | 总Part/staging容量已收敛，不再为每个write预留最大Part矩阵 |
| 页与池 | 每连接私有arena，实际2MiB HugeTLB，映射14MiB/连接 | 每端K4共56MiB arena映射；不代表进程池已做大规模性能验收 |
| 统计 | warmup2s、measure15s、drain上限5s；每条件3重复 | 各列独立中位；不足以承诺长期P99或设备极限 |

合同、原始运行范围及内存读数保存在AA快照。TCP行中的URMA参数占位不表示TCP使用URMA注册池。
控制组只关闭采样/插桩并不等于无运行开销；app和profiler组单独运行，不能合并为更多control重复。

## 3. 首版性能表现

以下全部来自选定AA的12组control，各列为三重复独立中位；P99为直方图桶上界，CPU为client近似业务窗单位成本。

| 执行位置/传输 | QPS | 平均RTT µs | P99 µs | client CPU µs/RPC |
|---|---:|---:|---:|---:|
| 工作线程/TCP | 167400 | 351.658 | 434.175 | 1.997166 |
| 工作线程/URMA | 181309 | 311.124 | 397.311 | 3.146551 |
| 事件线程/TCP | 345018 | 171.727 | 274.431 | 2.251291 |
| 事件线程/URMA | 266320 | 202.223 | 307.199 | 2.687793 |

工作线程方法URMA吞吐+8.31%、平均RTT−11.53%，client CPU/RPC却+57.55%；事件线程方法URMA吞吐−22.81%、
平均RTT+17.76%、client CPU/RPC+19.39%。吞吐提升不能抵消成本问题；工作线程方法优于TCP也不能证明去掉线程交接后URMA仍有优势。
事件线程方法的额外单位CPU主要在用户态：TCP/URMA user约1.608/2.212µs，system约0.643/0.458µs。

AA描述符优化保持业务容量及14MiB/连接注册arena，可比控制组每端进程RSS下降约256MiB。
例如事件线程方法 client峰值采样中位286.18→29.98MiB、server301.43→43.90MiB。
这关闭了元数据乘积预留问题；RSS既不是准确峰值，也不是RSS加HugeTLB即可得到的总物理内存账。

历史全负载结果见[44章L](44-20261026-l-baseline-results.md)及[34章F.2](34-20261023-f2-performance-and-next.md)。
它们说明WRITE/READ大块路径有实测价值，但二进制和策略不同，不能把大包的历史倍数写成AA已验收成绩。

## 4. 流程和时延应如何解释

![当前请求和线程时序](diagrams/26-02-rpc-sequence.svg)

详细IPO、数据面三种模式、注册内存/关闭图见[26章](26-current-flow-and-load-model.md)。
稳态时请求在客户端EventBase上同步编码，异步提交传输；服务端owner处理CQE并同步解析Rocket，
工作线程方法入工作线程，事件线程方法内联执行；响应编码完成后直接交给IO或进入回复队列，随后WriteBatcher统一提交。

```text
server本地同请求：
readEnd ──> processBegin ──> replyReady ──> processEnd
        ──> writeBegin ──> writeSubmitted ──> writeEnd

writeSubmitted = flushWrites进入transport.writeChain之前
writeEnd       = 完成回调观察点（含owner推进、顺序和lease寿命）
```

选定AA没有新增app六段，不能虚构一个可加的AA RTT拆解。
最后AB对照改变server共享timer每次派发owner上限16→1，client仍16；以下是该新制品独立app组，
同server有效样本4369/5195，各自六段是连续、不重叠的同请求区间：

| 阶段均值 µs | 预算16 | 预算1 |
|---|---:|---:|
| readEnd→processBegin | 1.166 | 1.181 |
| processBegin→replyReady | 0.517 | 0.519 |
| replyReady→processEnd | 0.052 | 0.054 |
| processEnd→writeBegin | 0.599 | 0.595 |
| writeBegin→writeSubmitted | 56.544 | 37.947 |
| writeSubmitted→writeEnd | 19.713 | 29.989 |
| 局部合计readEnd→writeEnd | 78.591 | 70.286 |

前四段基本不变，提交前减少18.597µs，提交后增加10.276µs。缩短owner派发让flush更早得到执行机会，
同时改变提交聚集和完成观察节奏；后半段不能命名为“网络慢了10µs”。
AB control吞吐+16.40%、平均RTT−11.14%、client CPU/RPC−1.32%，但P99+22.37%，三次都退化，
超过事先5%门槛，故不采用。app server局部P99改善与client全量P99恶化可同时出现，两个总体没有跨机逐RPC关联。

对时延始终保留以下约束：同请求六段均值可加；各段P99不可加；独立processor/executor采样不能再次叠加；
两台主机单调时钟不可直接相减；control RTT不可减app阶段均值后把残差命名为网络时间。

## 5. OS和组件压力的系统认识

| 子系统/资源 | 路径与已观测事实 | 当前可得结论与限制 |
|---|---|---|
| 用户态CPU | 编解码、IOBuf/lease、Core扫描、provider poll/post、Rocket调度；AA单位CPU高于TCP | 用户态额外工作是缺陷，不能把所有差距归timer；无AA新record的完整符号分账 |
| 系统态CPU | timerfd、epoll/eventfd、SDK控制和普通TCP；AB timer事件减少、system/RPC下降 | 应计实际调用和栈；busy不订阅CQ fd不等于硬件无IRQ |
| 调度/事件循环 | CPU回复队列、同owner同步处理、loop callback flush和客户端补发 | 进程平均不足一核不证明无串行限制；计数与墙钟区间不等于CPU或纯off-CPU等待 |
| 内存/NUMA | 注册arena、RX窗口、元数据池、业务string、provider/驱动资源 | 描述符乘积放大已关闭；应用物化和预留RX成本仍存在，页型/NUMA不能省略 |
| 缺页/回收 | AA/AB client业务窗minor仅少量，major0 | 不支持把该轮稳态差距归为缺页；不推出全RPC零分配或所有负载无内存瓶颈 |
| 数据面/CQ | 批量post、选择CQE、SG8、轮询/完成回调 | batch参数不是实际批量；CQE/post不是IRQ；未证明达到链路带宽、JFC或设备极限 |
| 磁盘/块IO | benchmark业务work0，没有持久化逻辑 | perf.data/日志写盘是仪表成本；不能把该负载当存储业务 |
| 关闭/资源回收 | FIN或STOP/QUIESCED、最后引用、后台退役 | 不在稳态RTT内；短连接要独立解释，不能只看RPC成功数 |

AB进一步看到client每次write的Part约8.423→6.370，WR/post约1.390→1.219，user/RPC+5.68%、system/RPC−32.23%。
server WR/post基本不变；不能笼统说两端所有批量都缩小。client每秒CPU约0.723→0.829核，
单位成本微降与总CPU用量上升并不矛盾。transport计数含warmup/drain，不能除以业务窗RPC得到精确每RPC开销。
server只有生命周期CPU，不能套client业务窗计算server CPU/RPC。

完整AB计数/样本分母见[独立审阅](validation/20261027-ab-mechanism-review.md)。
历史record/perf-stat/BPF可定位问题来源，但不能拿旧热点百分比乘AA或AB CPU，计算一个看似精确的新耗时。

## 6. 已关闭项、已知缺陷和优化取舍

| 项目 | 工程结果 | 本版状态 |
|---|---|---|
| retainedWriteBytes扫描 | 精确增量计数，保持槽寿命 | 已实现；旧热点占比不代表当前 |
| 空轮询/提交扫描与临时scratch | 游标、常驻scratch、成功提交和Part计数 | 已实现；空poll比例仍不是CPU占比 |
| 非event模式CQ watcher与退役推进 | 策略限定订阅、wait/ACK有界处理、进度驱动退役 | 已实现；仍保留设备/错误通知与DMA安全合同 |
| SEND gather、轮询窗口/turn | 已就绪Part合并；AA显式SG8/spin8µs/turn1 | 实测范围限定C64/K4，不改所有负载默认 |
| maxWrites×maxParts描述符预留 | 总TX Part环和总staging链 | AA内存改善已实测，容量保持 |
| 多owner派发推迟flush | 最后候选16→1命中、提交前等待下降 | P99回退，拒绝采用 |
| 事件线程方法吞吐、额外单位CPU | AA差距仍明确；完成观察、聚集与用户态处理未精确分账 | 作为已知缺陷交付，不声明不可优化 |
| C1/大包/短连接/mesh、同吞吐双端成本 | 历史部分数据存在，当前制品矩阵不完整 | 范围限制，不追加为本版前置 |

“没有再运行实验”不等于“已经没有优化点”。当前可用于后续研究的是固定制品/负载/缺陷与可复算证据，
不是无瓶颈证明。新的研究应提出具体假设、保持对照和尾延迟/成本约束，使用[65章](65-developer-performance-manual.md)的手工方法独立建立实验记录。

## 7. 独立模块交付到哪一层

现有独立SDK为C++20的Core/native，版本0.3.0、ABI3，支持安装CMake package及源码导出；
核心不依赖Folly或fbthrift生成代码。Folly AsyncTransport、RPC建链工厂和序列化factory接入仍在fbthrift工程内。
公共ConnectionDriver、LoopPort、BufferBridge是提取设计，不是已发布接口；Redis也没有因此自动改用此SDK。

新C++应用若已有连接和buffer抽象，可以复用Core/native和同一套所有权原则，但仍须实现事件循环推进、
建链/错误/关闭、背压、注册buffer借用与最后引用归还。仅替换send/recv不足以保持DMA寿命和注册输出零staging。
[64章](64-urma-sdk-application-integration.md)给出实际产物、编译消费、真实API与待提取接口的边界；
[28章](28-app-on-urma-performance-method.md)总结Redis和RPC之间可复用的决策方法。
