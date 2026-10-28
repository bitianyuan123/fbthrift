# fbthrift架构、URMA适配与首版性能基线

**首版已按“带已知缺陷”定版，选定AA制品；原严格性能目标未通过。**
小包事件线程方法的吞吐/CPU差距、工作线程方法的单位CPU成本缺陷保留；方法定义见63章。最后派发预算16→1候选因P99+22.37%未采用。
[最终清单](baselines/fbthrift-urma-rpc-v1-final.json)保存选择，[AA快照](baselines/fbthrift-urma-rpc-v1-known-defects.json)保存原始性能；
[19.AB](19-performance-diagnostics-workflow.md#ab-finalized)提供可选只读核验，本版没有必须继续采集的任务。
选择AA没有自动替换测试机安装的新候选制品，SHA和备份路径见清单。

## 1 当前阅读与操作入口

**2026-10-28开发交接：** [66 后续开发与未尽事项](66-developer-handoff-and-open-work.md)汇总性能缺陷和优先工作；
[67 短连接与事件循环](67-connection-pooling-and-event-loop.md)、
[68 原生Redis迁移](68-native-redis-sdk-migration.md)、
[69 原生用例与验收选择](69-sdk-functional-stability-test-plan.md)给出具体测试和覆盖缺口。
[70 公共注册内存模型](70-shared-registered-memory-model.md)区分RPC序列化输出与数据库业务对象，定义注册区域、传输引用和接收目标的扩展设计。
[32.7 独立交付要求](32-independent-urma-sdk.md#rpc-database-delivery)据此确定注册/分配/传输/应用绑定边界，以及两类应用共同的验收范围。
本轮按状态/时序图、接口合同和源码修改清单重整；Redis接入按应用绑定、公共实现和零拷贝接口扩展分类。
这些是后续开发设计，不改变首版已知缺陷交付，也不表示已完成新应用或长稳测试。

| 读者任务 | 主文档 | 配套参考 |
|---|---|---|
| 接手首版，理解性能、范围和剩余缺陷 | [63 基线性能总览](63-baseline-performance-and-document-map.md) | [61 AA结果](61-20261027-aa-baseline-closeout.md)、[62 最后候选](62-20261027-ab-final-baseline.md) |
| 追踪请求、线程、CQ、写提交和内存寿命 | [26 当前流程与负载模型](26-current-flow-and-load-model.md) | [1 架构4+1](01-architecture-and-scenarios.md)、[8 Folly](08-folly-boundary-and-wakeup.md) |
| 审阅适配层、协议、内存与改动 | [64 模块与应用接入](64-urma-sdk-application-integration.md) | [13 注册序列化](13-serialization-and-registered-memory.md)、[14 传输](14-v2-transport-and-validation.md)、[15 进程池](15-process-pool-and-short-connections.md) |
| 迁移Redis/RPC调优经验 | [28 性能方法](28-app-on-urma-performance-method.md) | [27 公共层设计](27-reusable-urma-adapter-design.md)、[33 Redis复审](33-generic-sdk-redis-review.md) |
| 构建或消费独立SDK | [64 新应用适配步骤](64-urma-sdk-application-integration.md) | [32 独立交付](32-independent-urma-sdk.md)、[SDK合同](../../thrift/transport/urmalab/SDK.md) |
| 手工构建、双机测试、观察和profiler定位 | [65 开发者与性能分析手册](65-developer-performance-manual.md) | [构建依赖/工具](../../tools/fbthrift-build/README.md)、[benchmark](../../thrift/benchmark/transport_lab/README.md)、[采集工具](../../tools/fbthrift-lab/README.md) |
| 查询采样窗口、统计和故障 | [20 诊断参考](20-performance-diagnostics-reference.md) | [16 双机参考](16-two-host-reference.md)、[故障处理](16-two-host-troubleshooting.md)、[17 内存/大页](17-memory-allocation.md) |
| 核对当前工程、制品和证据 | [CURRENT_STATE](CURRENT_STATE.md) | [工程状态记录](engineering-status.json)、[严格目标与版本完成](performance-baseline-acceptance.json) |

第65章是可拆分执行的开发者参考，每一步说明机器、依赖、输入、产物和停止方式；不是要求重跑基线。
一键历史工作流保留在第16/19章，但不能从历史“下一轮”继续任务，也不能用当前源码重建冒充AA保存制品。
性能比较必须保存同一批二进制、SDK、内核/设备、实际页型、放置和负载身份。

本轮文档校验记录见[验证清单](validation/20261027-baseline-document-audit.json)。
当前SDK只独立交付core/native；Folly/Rocket适配器在工程内，通用ConnectionDriver仍是设计，Redis未迁移至此SDK。

历史材料按用途保留：

- [44 L全负载参考](44-20261026-l-baseline-results.md)及[34 F.2系统画像](34-20261023-f2-performance-and-next.md)：大包、WRITE/READ和系统观测，不能填入AA当前矩阵。
- [40 Cornflakes与SG](40-cornflakes-scatter-gather-probes.md)、[41 RPC演进](41-rpc-evolution-on-fbthrift.md)：研究方向，不是已部署的通用共享对象接口。
- [初始brpc比较](03-fbthrift-vs-brpc.md)、[鲲鹏补丁](05-kunpeng-optimizations.md)：固定源码审计，不代表今天的软件版本或公平性能排名。
- [2026-10-24汇报材料](urma-adaptation-briefing.html)：历史架构/接入交流；其性能数字和公共驱动计划按当时版本阅读，当前结果以63章为准。
- [21全景设计](21-performance-panorama.md)和22–62各日期章节：实验经过、已失败候选、旧热点和当时待办；保留原值，不作为当前执行列表。

离线阅读版由[build_report.py](build_report.py)汇总各章与图，生成`fbthrift-analysis.html`，不随源码提交。
图的可编辑Mermaid与SVG在`diagrams/`。构建阅读版需要Markdown、Playwright/Chromium；
使用本地`--mermaid-js /path/to/mermaid.js`重新渲染图，无需联网。它们不是RPC构建或双机运行依赖。

历史JSON含原工作区路径；本仓库保存终端证据与复算记录，不持有测试机所有原始JSONL、perf.data或BPF文件。
[measurement-plan.json](measurement-plan.json)是实验契约，不是测量结果。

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
