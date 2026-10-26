# fbthrift 架构、传输与双机性能实验

**首版性能基线尚未验收。** 用户目标是完整性能/时延/系统/瓶颈分析，主要性能问题收敛，
在约定负载/资源下不存在相对TCP显著的URMA引入瓶颈；见[验收标准49](49-performance-baseline-acceptance.md)
与[逐项状态](performance-baseline-acceptance.json)。[48章](48-20261026-baseline-v1-and-bottlenecks.md)和
[历史L48归档](baselines/fbthrift-urma-rpc-v1.json)保留测量参考，不能将归档校验当性能完成。
最新[2230结果56](56-20261026-v-current-profile-and-timer-cost.md)完成51对，包含当前turn1的四端record，
共29294样本、报告lost=0。multi URMA QPS177646.4、mean315.743µs，client CPU/RPC3.186947µs，
仍比同版TCP高54.35%；上一轮RX/读钟优化已部署命中，但没有明确整体CPU收益。
同请求URMA写段拆为42.30+14.04µs，回复交接107.83µs，不能用缩短的写段替代端到端收益。
client hash采样已在目标运行，采样均值与全量均值接近，但连接分布尚未打印。
当前record的client timerfd字面组self5.63%，URMA Core/adapter字面组8.92%；匿名地址仍占23.40%。
新实现将共享timer物理arm合并到事件循环末尾，消除同轮临时deadline产生的部分系统调用。
按[指南V](19-performance-diagnostics-workflow.md#v-timer-arm)补印既有record的定点证据并复测新制品49对，
不重采全景、BPF或默认再录record。新修改收益待目标验证。

**汇报与经验交流材料：** [当前 12 页 HTML](urma-adaptation-briefing.html)。保留架构、建链、RPC 与 URMA 核心流程，以及三类已验证收益场景的 QPS、RTT 均值、P99 和变化百分比。第 7–10 页改为通用接入设计：已交付 core/native → 拟提取 ConnectionDriver → 框架连接/LoopPort/BufferBridge → 应用协议；以字节、生产者/消费者、提交 token 说明 RPC、Redis 和文件分块的映射。公共驱动尚未独立交付，文件场景仅为设计审阅；详见[独立组件第 32.6 节](32-independent-urma-sdk.md#generic-application-integration)。[前版接入说明备份](urma-adaptation-briefing-20261024-integration.html) · [10 页完整对照备份](urma-adaptation-briefing-20261024-comparison.html) · [13 页原版备份](urma-adaptation-briefing-20261023.html) · [完整指标证据](evidence/20261024-briefing-performance-comparison.json) · [本版校验记录](validation/20261024-urma-briefing-generic.json)。内部完整对照、运行时代码与实测状态不变。

**2026-10-26 K已验收：** [0939结果42](42-20261026-k-results-and-baseline.md)覆盖31功能+6同制品control，QPS+7.33%、client CPU/RPC−10.11%；同时保留用户态CPU+5.10%、实际WR/post下降和一次9.887ms最大RTT。续跑已经在设备命中；[19.L](19-performance-diagnostics-workflow.md#l-baseline)转向有限基线，不重复K或全景采样。[URMA分层基线43](43-urma-performance-baseline.md)区分原语/Core/RPC口径，提供只读能力探针及原语命令；Core规范性能bench尚未交付。该段保存K/L实测状态；M后续已完成31功能+12control，结论见46章；默认shared仍false。

[39章](39-20261026-j-review-and-timer-continuation.md)保存旧J日志去重及续跑修改设计；[40章](40-cornflakes-scatter-gather-probes.md)提供Cornflakes与离线SG probe分析；[41章](41-rpc-evolution-on-fbthrift.md)保存RPC方向审阅。K是timer新实现验收，不是SG硬件收益证明。

**2026-10-23 J：共享 timer 的 31 功能和 6 control 已完成。** client CPU/RPC −4.83%，实际 timer 调用减少；QPS 中位 +1.82% 但范围重叠，自愿切换 +160.26%。默认仍关闭，不重复全景采集。

1. [内部共享timer分析38](38-20261023-shared-timer-results.md)、[J逐运行证据](evidence/20261023-j-briefing.json)：收益、代价、身份与窗口。
2. [指南19.J](19-performance-diagnostics-workflow.md)：已完成实验的复现命令；当前下一项为19.V；旧J至U命令只供复现。
3. [当前状态](CURRENT_STATE.md)、[汇报与J校验](validation/20261023-urma-briefing.json)、[工程状态](engineering-status.json)：实现、本地及目标验证分别记账。
4. [流程26](26-current-flow-and-load-model.md)、[方法28](28-app-on-urma-performance-method.md)：线程/内存/时延合同及新场景复审。
5. [SDK与Redis复审33](33-generic-sdk-redis-review.md)、[独立交付32](32-independent-urma-sdk.md)：核心与事件循环桥的边界，C++接口消费者需重建。

[I分析37](37-20261023-i-retirement-and-timer-profile.md)保留39次功能/退役/record，退役收尾30.5–46.3ms而真实通知量未下降。[H分析36](36-20261023-h-retirement-and-idle-cap.md)保留短cap吞吐+50.88%、client CPU/RPC+29.96%。J3ec3ca2、I219f6fa、H227250e、G busy a759、F.2 89bd各保留自己的窗口与制品，不跨轮相乘或拼接成同批对照。

- [构建与部署工具](../../tools/fbthrift-build/README.md)：构建依赖与固定版本、TCP/URMA 分步构建、产物、阶段/套件入口、SDK 与制品身份。
- [负载运行与采集工具](../../tools/fbthrift-lab/README.md)：JSON 计划、OS 数据、分母、采样与分析。
- [RPC 驱动](../../thrift/benchmark/transport_lab/README.md)：benchmark 组成、手动双机命令、IDL/方法、负载、线程和统计口径，以及与 ProtocolBench 的区别。
- [双机测试参考](16-two-host-reference.md)：环境来源、矩阵、性能口径、池和 profiler 扩展实验；按需查询。
- [双机故障说明](16-two-host-troubleshooting.md)：现场现象、定位依据、修复与恢复入口。
- [内存分配与大页](17-memory-allocation.md)：大页优先与回退、NUMA 准备、实际分配证据和性能对照。
- [10月21日双机结果](18-two-host-results-20261021.md)：功能复测、首轮 TCP/URMA 性能、大页证据和后续实验。
- [全景性能采集操作](19-performance-diagnostics-workflow.md)：在不同传输、负载、执行和轮询方式下统一采集应用、perf/BPF与系统数据，查看覆盖和有限结果。
- [性能诊断参考](20-performance-diagnostics-reference.md)：阶段与系统指标覆盖、证据边界、待补能力和优化实验。
- [全景性能实验设计](21-performance-panorama.md)：78条件、六层采集、池生命周期、全局分析交付及下一阶段扩展。
- [全景结果与优化台账](22-panorama-results-and-optimization.md)：319 次完成、78 条件比较、性能机制、已实施优化及待验证项。
- [10 月 22 日覆盖与恢复](23-profile-coverage-and-recovery-20261022.md)：本轮完整计数、报告路径/退出码故障、目标机解码成功和剩余缺口。
- [CPU/阶段/BPF 分析](24-20261022-performance-analysis.md)：1215/1310 的数值与当时实现。
- [10月22日 OS/record 系统分析](25-20261022-os-record-analysis.md)：结合三份日志重建瓶颈，列出代码修改、未优化原因与验收。
- [源码版本与引用清单](evidence/20261022-cross-app-source-manifest.json)：本轮跨仓库引用的固定版本、文件哈希及已验证范围。
- [当前验证状态](engineering-status.json)：已完成与待验证事项；计划文件不是性能结果。

[1215-002](../../tmp_log/20261022/1215-002)、[1310-003](../../tmp_log/20261022/1310-003)与 [1356-004](../../tmp_log/20261022/1356-004)是同批旧二进制的互补证据。旧文中的“OS/record 尚未回传”已经被 1356 更新；当时客户端 BPF、IRQ、PSI等缺口按25章保存；10月23日客户端BPF已补齐，当前边界以35章为准。

2026-10-21 的 `diag2.log`、[全景结果与优化台账](22-panorama-results-and-optimization.md)保留旧批次 319 完成、首个 record 失败的证据；48 次三重复基线见[诊断参考第 7 节](20-performance-diagnostics-reference.md#7-64-kib--c4-send-劣化待验证假设与证伪方法)及 [more.log](../../tmp_log/20261021/1600-002/more.log)。新旧成绩不混合，目标二进制身份、稳定收益和系统瓶颈仍需核对。

其余文档按问题查阅，不是额外的前置操作。已有 TCP 本机成果的用户可直接执行操作指南，不必重复 `native-intro` 教学构建。地址、CPU/NUMA、设备/EID 和 SDK 路径已按 Redis 双机记录填入，入口自动核验；TCP/URMA 对照使用同一份 Native 二进制。目标环境是否通过、性能有无收益，须以相应版本的真实双机结果为准。

本目录第 1—9 章保留固定源码审计；第 10—11 章记录当时的构建与本机 TCP 实测；第 12—15 章描述后续轮询、注册序列化、大块传输与进程池。历史章节中的“未构建”“每连接 arena”“固定容量”等描述须结合其版本阅读。当前传输代码和新实验以本次源码提交、构建 manifest、SDK/runtime 与二进制哈希为身份；不混合不同版本的成绩。

## 1 阅读入口

| 文档 | 回答的问题 |
| --- | --- |
| [双机操作指南](16-two-host-workflow.md) | 当前环境：直接执行功能、性能，查看结果和回传错误 |
| [双机测试参考](16-two-host-reference.md) | 环境依据、负载矩阵、统计解释和扩展实验 |
| [双机故障说明](16-two-host-troubleshooting.md) | 已遇问题的现象、定位、修复和恢复 |
| [全景性能采集操作](19-performance-diagnostics-workflow.md) | 新终端运行全景采集、查看覆盖、补采和池实验 |
| [性能诊断参考](20-performance-diagnostics-reference.md) | 阶段/系统指标、源码、分母/窗口、观测缺口和优化验证 |
| [全景结果与优化](22-panorama-results-and-optimization.md) | 当前全局性能、已实施优化、未实施原因及复测判断 |
| [10 月 22 日覆盖与恢复](23-profile-coverage-and-recovery-20261022.md) | 最新采集完成度、报告缺失原因、record 补采状态与新 control 数值 |
| [全景实验设计](21-performance-panorama.md) | 为什么这些负载足以启动系统画像、还缺哪些扩展、怎样形成全局结论 |
| [架构与场景](01-architecture-and-scenarios.md) | 4+1 视图；连接、Rocket unary、Header、stream／sink、超时与过载；时序、IPO、源码入口 |
| [组件内性能](02-internal-performance.md) | 线程交接、排队、同步／异步、内存与复制、锁与原子、回压、测量边界、基准入口及补丁审计 |
| [fbthrift 与 brpc 对比](03-fbthrift-vs-brpc.md) | 北向语言与协议、服务治理、线程模型、扩展性、公平性能对比及本地 UB 改造 |
| [历史知识与 URMA](04-history-and-urma.md) | 历史访问实证、可复用分析方法、AsyncTransport 适配路线与内存生命周期 |
| [鲲鹏优化与流程位置](05-kunpeng-optimizations.md) | 发布补丁、真实开发历史、配套 Folly、优化前后机制、适用负载及迁移边界 |
| [URMA 传输设计](06-urma-transport-design.md) | 可行性判断、少侵入改动清单、建链与完成语义、回压、注册内存、使用与验证方案 |
| [OS 与内核负载模型](07-os-load-and-measurement.md) | CPU、内存、调度、I/O、网络的压力来源；业务负载与 PROF／perf／BPF 的关联 |
| [Folly 边界与唤醒机制](08-folly-boundary-and-wakeup.md) | fbthrift 与 Folly 的职责；CPU／I/O 线程、futex／eventfd 的条件路径；性能与 URMA 的分析范围 |
| [PROF 与 benchmark 能力](09-profiling-and-benchmark-readiness.md) | 现有 observer、USDT、应用计时及微基准；公开构建与当前制品；支撑 TCP／URMA 比较需要补什么 |
| [构建、TCP 实测与 URMA 实现](10-engineering-and-experiments.md) | 已落地的构建、负载发生器、PROF／perf／BPF；URMA 接入代码、内存合同及硬件验证范围 |
| [本机 TCP 负载与性能分析](11-local-tcp-results.md) | 50 轮闭环、6 轮开环、7 轮诊断和 1 轮采样修复补测；并发、时延、线程、内存、perf 和 BPF 实测 |
| [URMA v2 轮询与采集](12-v2-performance-design.md) | busy/adaptive/event、通知合并、历史实测反例、双机消融和采集计划 |
| [注册内存序列化与免反序列化](13-serialization-and-registered-memory.md) | brpc 输出分配借鉴、严格 payload 路径、Frozen2/Lazy/IOBufChain 的实际边界 |
| [URMA v2 大块传输与资源寿命](14-v2-transport-and-validation.md) | SEND/WRITE_IMM/READ、批量与选择性完成、预注册窗口、关闭与分层验证 |
| [进程级注册内存池与短连接](15-process-pool-and-short-connections.md) | 网状拓扑容量、共享注册/导入缓存、窗口和 DMA 生命周期、短连接时延与实测 |
| [内存分配与大页](17-memory-allocation.md) | 分配、回退、实际页类型、容量预算、NUMA 与大页专项验收 |

本地生成的离线阅读版 `fbthrift-analysis.html` 将各章与已渲染的图合并，不随源码提交；图的可编辑 Mermaid 源与 SVG 保存在本目录的 `diagrams` 子目录。重新生成 HTML 使用 [build_report.py](build_report.py)，需要已安装 Markdown、Playwright/Chromium；可用 `--mermaid-js /path/to/mermaid.js` 重新渲染图，未指定时复用源码未变的已提交 SVG。这些依赖不属于双机测试前置条件。

历史 JSON 中保留当时工作区的原始证据路径，本仓库不是完整性能原件归档；链接和状态记录不能替代实际 JSONL、perf.data、BPF 与系统快照。

后续实验的数据记录格式见 [measurement-plan.json](measurement-plan.json)。它是待执行的输入与结果契约，包含制品身份、负载、时间窗、阶段端点、关联 ID、归一化规则和实验分组，不包含虚构测量值。

## 2 分析对象与证据口径

以下是 2026 年 10 月 20 日源码审计阶段固定的提交，时区 Asia／Shanghai。后续工程增加了传输、负载发生器、计时与构建改动。这张历史表不代表本次实验制品；新数据必须保存实际提交、dirty 状态、构建清单和二进制哈希。

| 对象 | 固定提交 | 作用与边界 |
| --- | --- | --- |
| fbthrift | `ed498f3ec3500706322fe761a69513d72a8e9a70` | 初始 `v2026.10.19.00` 分支快照；位于已取回 `origin/main` 祖先链，落后其 39 个提交；不称为最新 main |
| 官方 Folly | `ea41cb2f0b3c13a225a616ffef33cdfa85eb4aad` | 初始审计目录；工程实际构建使用 fbthrift 锁定的 `c517b06a4bfc8ff1fdb0b27557ed0cba560ef3e3`，完整依赖见 `build-manifest.json` |
| brpc | `a7b1631662c941ee1eb41152cabf1ad395fa4ffc` | 本地带 UB 改造的 fork；标准机制与新增 UB 代码分别分析 |
| BoostKik_fbthrift | `030f2d68f0ec6ca83938496ab78d88ce08c0cba1` | 独立优化补丁仓，不能当作当前 fbthrift 已应用的功能 |
| UMDK | `adcf6e5c624a633aeff9df423c3458c822a55e28` | URMA 相关参考源码，不能据此认定当前机器有相应设备 |
| Redis／Valkey | `d06076e7ac12`／`cc0243442348` | 历史 URMA 文档与证据入口，具体性能制品版本仍以各自基线记录为准 |

初始审计的完整路径、提交、remote 和宿主架构见 [source-manifest.json](source-manifest.json)。历史本机实测来自 x86_64 虚拟机，RPC 基准与配套构建产物位于当时工作区的 `.build-fbthrift-lab`。本机 TCP 和软件状态机测试不替代目标 UB／ARM 环境的原生传输验证。

报告的三类判断采用不同措辞：

- **源码事实**：绑定本地文件与行号，描述该配置分支实际执行什么。
- **性能推断**：说明可能增加哪些工作、等待或内存，附带成立条件；不填写虚构耗时。
- **待测结论**：涉及瓶颈排序、开关收益、最佳线程数与 fbthrift／brpc 胜负时，给出相应测量方法。

官方入口为 [fbthrift 项目](https://github.com/facebook/fbthrift)与 [Apache brpc 项目](https://github.com/apache/brpc)。架构以本地固定快照为准，在线文档用来补充定位；公开文档中的内部链接、旧 README 命令和缺失文件不能替代实际代码。

## 3 当前可以确定的主要结论

### 3.1 线程模型需要区分三层

第一层是连接所属 EventBase，承担事件处理、帧解析及响应发送。第二层是执行调度：当前代码同时存在 ResourcePool 和 legacy ThreadManager 路径。ResourcePool 又有异步、deferred、同步三种组织，不能将其等同于“一个线程池”。第三层是 handler 内部自己的异步操作、executor 和锁。

普通生成 Processor 的请求参数解码通常跟随 CPU 执行路径；EVB 方法和同步池可以内联执行。解压、请求元数据解析、业务参数解析是不同阶段。客户端的 sync、Future、SemiFuture 和回调 API 也会改变等待与响应解码位置。[完整线程与场景分析](01-architecture-and-scenarios.md)

因此，EventBase → CPU → EventBase 是普通 CPU 方法的主线示意，不是每个方法都必经的固定三段。

Folly 还承接 AsyncTransport／AsyncSocket、IOBuf、Future／coro 和同步机制，必须纳入性能与 URMA 分析。CPU 任务不逐个对应 futex，I/O 任务也不逐个对应 eventfd；当前默认 CPU 队列的信号量选择、通知合并及同线程回调分支见 [Folly 专题](08-folly-boundary-and-wakeup.md)。

### 3.2 异步减少线程占用，但不消灭请求占用

协程挂起或异步回调等待可以让 OS 线程处理其他工作；请求上下文、已解码参数、IOBuf、stream 状态、超时器和某些并发记账仍可能在途。反之，同步业务函数如果在 CPU worker 上阻塞，下层 socket 的非阻塞设计也不能释放这个 worker。

对每个等待点，应同时回答“哪个请求在等”“哪个线程在等”“保留哪些资源”“由谁恢复”。超时不能自动抢占已经运行的 C++ 业务代码，也不等于全部内存立即释放。[组件内性能分析](02-internal-performance.md)

### 3.3 性能分析首先围绕两个交接和两类队列

普通 unary CPU 路径先关注入站 EventBase 到 CPU 执行的交接，再关注处理结果回到 EventBase 的交接。资源池请求排队与 executor 排队可能同时存在；发送缓冲和 stream credit 等待又是另一类限制。

```mermaid
flowchart TB
    A["客户端<br/>构造与序列化"] --> B["客户端 EventBase<br/>提交与发送"]
    B --> C["服务端 EventBase<br/>读入 帧与元数据"]
    C --> Q["请求准入与排队<br/>RequestPile 或 legacy"]
    Q --> E["CPU executor<br/>开始执行与参数解码"]
    E --> H["handler<br/>计算 或异步依赖"]
    H --> S["结果序列化<br/>可能涉及其他executor"]
    S --> R["回到所属 EventBase<br/>发送排队与flush"]
    R --> K["客户端接收<br/>响应解码与完成"]
    C -. "EVB或同步池<br/>内联解码后调用" .-> H
```

这张图表示责任和先后关系。网络箭头包含两端传输，不是裸链路时间；异步 handler 可多次挂起／恢复，不能用一个连续 CPU 区间代替。详细时序中的条件与线程标注优先于本图。

### 3.4 IOBuf 是重要机制，但不是端到端零拷贝证明

链式缓冲和共享引用可减少中间 payload 复制；仍应逐项检查序列化、压缩、coalesce、分片、内核传输、接收字段构造和业务对象接管。引用计数和跨线程释放也有成本。内存分析需要同时包含连接数、在途请求数、队列、stream 元素、executor 任务及 allocator 滞留。

历史 URMA 证明“源稳定性＋注册池＋直接目标＋正确寿命”可以消减特定业务的复制，但 fbthrift 需要独立的接口合同和证据。[历史知识映射](04-history-and-urma.md)

### 3.5 fbthrift 与 brpc 的差异主要在组织方式和生态

fbthrift 以 Thrift IDL、跨语言代码生成、类型系统以及 Rocket 的流式 RPC 为中心；brpc 的优势领域是 C++ 服务、多种协议接入及框架自带的服务治理和运维能力。具体语言的服务端、客户端、流式功能覆盖并不完全一致，不能仅以“支持某语言”推断功能对等。

cpp2 的 EventBase／executor 与 brpc 的 bthread 用户态调度并非“异步与同步”二选一。bthread 中受支持的等待可挂起逻辑任务，普通阻塞调用仍可能占用 OS worker。两者都有条件性的性能取舍，目前没有同条件实测可据以宣布谁整体更快。[对比矩阵与测试条件](03-fbthrift-vs-brpc.md)

### 3.6 两个容易误用的资料边界

- 本地 brpc 的 URMA／ubsocket 改造需要与官方 brpc TCP 分开评估。brpc 老文档中的 `ubrpc`／UB 协议指百度旧协议，不是这里的 Unified Bus。
- BoostKik 补丁面向旧版 fbthrift；对当前快照的应用检查失败。IOBuf TLS 池位于配套 Folly 分支，已另行固定并审计；它默认关闭、具有尺寸与寿命约束，也不能推出每请求总分配次数必然减少。完整证据见[鲲鹏优化章](05-kunpeng-optimizations.md)，收益和迁移仍需验证。

## 4 从源码分析进入实测的最小闭环

第一组选择普通 CPU unary：固定 IDL、payload、序列化协议、连接数、请求并发、TLS／压缩和 CPU 预算，测量客户端完整 RTT，并在服务端配对以下边界。

| 边界 | 需要回答的问题 |
| --- | --- |
| 完整帧可用 → 请求准入 | I/O 线程是否被解析、元数据、过滤器或解压占满 |
| 入队 → 执行器真正开始 | 排队发生在哪一层；等待来自并发控制还是线程调度 |
| 开始解码 → handler 入口 | 对象构造、分配和解码开销有多大 |
| handler 入口 → 结果可用 | CPU 工作、锁等待、下游等待分别占多少 |
| 结果可用 → 回到连接 EventBase | continuation／回复交接是否造成尾延迟 |
| 回包入队 → 写完成观察 | 批量 flush、发送缓冲、连接回压的影响 |
| 客户端响应可用 → 用户结果可用 | 响应解码和用户 continuation 是否被遗漏 |

上述阶段需要按同一请求配对，并按实际嵌套关系记账；不能直接把各阶段总体 P99 相加成 RTT P99，也不能将跨线程墙钟相加成 CPU。

随后只增加能够回答独立问题的场景：EVB 短任务、CPU 重任务、异步下游、慢消费者 stream、过载和大小混合。开关收益用单变量 A／B；正式性能与插桩采样分开，所有结果同时报告正确性、错误／超时、两端 CPU 和内存。

原有基准入口见[组件内性能章](02-internal-performance.md)；新增负载发生器、采集工具、实际构建与测试状态见[工程章](10-engineering-and-experiments.md)。实验规格和实际测量结果分别保存，不能由规格推断性能成绩。

## 5 鲲鹏优化如何映射到请求流程

补丁需要沿真实执行路径评估，不能把同一仓库中的优化统一当成每个请求都能获得的收益。

| 请求阶段 | 优化方向 | 主要削减的工作 | 适用条件 |
| --- | --- | --- | --- |
| 客户端编码、服务端响应编码 | Binary 批量整数写、Compact／SVE2 | 逐元素调用、字节序／varint 转换与分支 | 对应协议、字段与数据分布；SVE2 还有目标 CPU 和向量长度条件 |
| 服务端参数解码、客户端响应解码 | Binary 批量整数读 | 逐元素 reader 与字节序处理 | 连续可批处理数据及合法长度；必须保留截断／溢出防护 |
| Header 接收 | 动态读缓冲 | 较大帧的多次读取与缓冲准备 | Header 路径及实际帧尺寸分布；不是 Rocket 的通用开关 |
| legacy CPU 调度 | direct-func | Runnable／FunctionRunner 包装与分配 | 确实经过对应 ThreadManager 路径 |
| legacy 空队列转休眠、配置读取 | 精简锁 | 对应边界的锁与同步管理工作 | 不是每次 dequeue 都命中；必须确认并发写入、配置与生命周期约束 |
| IOBuf 分配 | 配套 Folly 的线程本地复用方案 | 数据区分配与块准备；管理对象仍可能逐个分配 | 默认关闭；受尺寸门槛和切片寿命影响；最终释放不总回到 TLS 池 |

“2022 基线”与“优化提交日期”是两件事。开发分支、发布补丁、文档版本以及独立 benchmark 插桩也需要分开；具体提交与代码证据见[鲲鹏优化章](05-kunpeng-optimizations.md)。

## 6 fbthrift 使用 URMA 的判断

**架构上适合开展少侵入接入，性能上应按负载决定是否启用。** 推荐从 Rocket 下方的异步传输边界切入，保留 IDL、编解码、Processor 和主要 RPC 状态机；增加明确的 URMA 建链入口、完成推进、缓冲计量与回压适配。

这不是只替换一个构造参数。当前明文 accept 路径依赖 socket transport，部分 Rocket 出站内存计量与 stream 暂停依赖底层 AsyncSocket；若只注入 AsyncTransport，可能失去原来的保护机制。具体边界、拟议模块和时序见[URMA 设计章](06-urma-transport-design.md)。

| 负载特征 | 适用性判断 | 首先验证 |
| --- | --- | --- |
| 大 binary／blob、较高带宽、稳定缓冲所有权 | 值得优先验证 | 传输复制是否真能削减；普通输入与注册源使用相同语义对照 |
| 高频小 unary、低延迟 | 有条件适用 | TCP 固定成本能否覆盖新增 CQ、信用与交接成本；轮询的双端 CPU 代价 |
| 长流、慢消费者 | 可接入但不能只优化发送速度 | Rocket 元素信用与传输字节／槽信用同时受控，峰值内存可解释 |
| 主要受序列化、CPU handler、锁或慢下游限制 | 单独换传输的收益可能有限 | 对应关键路径和瓶颈资源，优先解决命中的上层成本 |

brpc 的可复用经验是运行入口、兼容层与内存池协同；datasystem 的对象数据通路提供描述、WRITE、完成与退役经验；Redis 提供 owner CQ、预注册、稳定源、直接目标与生命周期证据。三者的接口语义不同，应迁移其中已验证的约束，不应直接复制整套方案。

## 7 OS 视角如何形成负载模型

将一次请求的关键路径与资源消耗分别记账，再通过同一负载和时间窗关联。流程中的等待可能不占 CPU；线程在 CPU 上的工作又可能同时服务多个批次和请求。

| 子系统 | 由什么业务行为施压 | 主要观测 | 不能混用的口径 |
| --- | --- | --- | --- |
| CPU | 编解码、压缩、业务计算、poll、协议处理 | 各角色 CPU、cycles／instructions、调用栈、有效 PMU | 平均 CPU／RPC 不等于 RTT；总利用率不代表 EventBase 有余量 |
| 内存 | 在途请求、对象构造、IOBuf 链、复制、注册池 | 分配／复制账本、RSS／PSS、NUMA、页与 DDRC | payload 字节不等于 DDR 流量；零拷贝不等于低内存 |
| 调度 | 资源池投递、回复队列、线程唤醒、配额 | 请求 span、task span、runqueue、schedstat、cgroup | pile 停留可能已包含 executor 等待；逻辑异步等待不是线程 off-CPU |
| I/O | socket、业务文件访问、日志与持久化 | syscall 分类、文件／块层延迟、队列与 PSI | socket 等待不能用磁盘 iowait 或 io PSI 直接代替 |
| 网络与设备 | 请求／回复字节、连接、批处理、控制消息 | TCP、IRQ／softirq、队列、接口计数，或 WR／CQE／通知 | 进程采样不覆盖全部设备路径；一次 RPC 不等于一次 syscall／WR／CQE |

操作顺序是先定义业务 SLA 和负载向量，确认实际路径，再采集低开销计数；根据证据选择按 TID 的 PROF、perf 或 BPF，最后用单变量对照验证因果。[OS 与内核分析](07-os-load-and-measurement.md)给出分阶段指标、公式、采样条件与误判排除方法。

- [2058成本归因与采样修正55](55-20261026-u-selected-turn-and-cost-attribution.md)：49对、全self、六段和owner成本优化。
