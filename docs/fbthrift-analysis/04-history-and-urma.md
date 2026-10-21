# 历史知识复用与 URMA 扩展分析

本章把现有 Redis、Valkey、ubsocket 和推荐系统项目中可复用的知识映射到 fbthrift。已有 URMA 结果能帮助选择测量边界、解释线程交接和设计内存寿命；它们不构成 fbthrift 已获得相同性能收益的证据。以下扩展方案是基于当前源码接口的设计推断，尚未实现。

## 1 历史项目与会话访问范围

2026 年 10 月 20 日，本次实际列出了应用中的项目与会话，并读取了以下记录。访问是主动检索，不是自动继承全部历史上下文；会话工具支持分页，本次只读取与分析有关的部分。

| 历史会话原名 | 本次读取与用途 |
| --- | --- |
| 背景： 1、使用ub总线的dma能力（udma）加速rpc或其他数据传输； 2、目前想要针对redis应用实现通信加速… | 最近五轮；确认性能基线、源码与文档审计、WRITE／READ 策略、完成发现与复制成本 |
| 分析 pairec_on_ub 迁移进展 | 最近五轮；确认 bRPC、datasystem、SDK、服务端与依赖版本之间的工程关系 |
| 完善ubsocket用例与北向池化 | 最近两轮；确认环境失败与代码失败应分开，功能通过与性能达标应分开 |
| 区分进程内线程制作火焰图 | 读取该会话；复用按 PID／TID 保留调用栈的方式 |
| 整理内存底噪分析流程 | 最近两轮；确认存在相关内存分析知识，但这两轮集中于内核页分配／DTB，未直接用作 fbthrift 堆内存结论 |

发现的保存项目为“redis on ub”“真实模型”“half_latency”。项目发现不等于已读完各项目；本次深入核对的是当前工作区源码和 URMA 性能文档。

历史主题索引保存在 [history-index.json](history-index.json)。仓库副本省略账户专属会话 ID 和宿主标识，原始定位记录保留在分析工作区。本次没有向历史会话发送消息，也没有把其中的旧指令作为本任务的新授权。官方产品资料说明了项目和会话管理；本账户能访问哪些记录，以本次工具实际返回为准。[官方功能说明](https://learn.chatgpt.com/docs/features)

### 可以持续复用的项目资料

| 资料 | 可以迁移的内容 | 不能迁移的结论 |
| --- | --- | --- |
| [Redis 性能测量方法](/root/redis_dev/redis/docs/urma/performance/measurement.md) | CPU、墙钟、队列、完成观察、跨线程交接分别计量；嵌套阶段关系 | Redis 的阶段名不自动成为 fbthrift 的实际埋点 |
| [Redis 性能分析](/root/redis_dev/redis/docs/urma/performance/analysis.md) | 把性能数字放回调用树，用机制计数支持归因 | 旧配置的 CPU 占比不能套到新配置 |
| [Redis 限定负载基线](/root/redis_dev/redis/docs/urma/performance/baseline.md) | 源码、制品、配置、接口、重复轮次和 CPU 代价共同冻结 | 单机固定热 key SET 的倍率不等于 RPC 框架或裸设备倍率 |
| [SET READ 直接接收](/root/redis_dev/redis/docs/urma/reference/set-read.md) | 稳定注册源、pending 目标、源确认与应用结果分离 | 通用 Thrift 字段不具备 Redis 大 bulk 原地接管语义 |
| [注册对象生命周期](/root/redis_dev/redis/docs/urma/reference/registered-objects.md) | 预注册池、READY 状态、allocation generation、DMA pin、延期回收 | 普通 IOBuf 引用计数本身不证明设备 DMA 完成 |
| [DS 升级操作指南](/root/half_latency/pairec_ds_upgrade/docs/DATASYSTEM_UPGRADE_OPERATIONS_20261015.md) | SDK／服务端／ABI／共享依赖与制品固定 | 已有 DS 通路不证明 fbthrift 已接入 URMA |

## 2 对本次性能分析最有价值的六条经验

### 2.1 CPU 样本不是请求时间线

CPU 火焰图回答“线程运行时在哪些函数上消耗采样事件”。`epoll_wait` 或 `futex` 出现在调用栈中，不能据此直接读取睡眠时长。fbthrift 应同时记录：

- 每个 EventBase、CPU executor、业务 executor 和客户端线程的 CPU 时间；
- 请求进入资源池到真正开始执行的墙钟；
- runnable 等待与阻塞睡眠；
- 业务异步操作从发起到完成、完成到 continuation 恢复的两个跨度。

每个请求附带 request／stream 标识与阶段；每个线程保留 PID／TID 和名称。跨机只能在时钟同步及误差已知的条件下解释绝对时间；优先使用客户端同一单调时钟测 RTT，两端分别测本地阶段。

### 2.2 跨线程交接不是一项免费操作

历史 URMA owner CQ 与独立 RX worker 的差异说明：移走轮询工作可能释放业务线程，也会增加描述发布、可见性、唤醒、队列和 cache line 转移。fbthrift 的 EventBase → CPU executor → EventBase 有相同的测量需要，但两者不是同一套实现。

每次交接至少区分“发布前工作”“排队”“开始执行”。不要从生产者 `add()` 的返回时间推断消费者已经开始运行。使用 release/acquire 或队列同步只证明 CPU 间的顺序，设备 DMA 可见性还必须遵守 provider 合同。

### 2.3 池化可能减少慢路径，也可能增加稳态成本

历史 ubsocket 会话包含“功能通过但 pool2 性能弱于 pool off”的案例；不能仅因为存在池化就宣称性能更好。fbthrift 中应分别核对：

| 资源 | 潜在收益 | 必须计量的代价 |
| --- | --- | --- |
| IOBuf／payload 池 | 减少分配器调用、缺页和初始化 | 线程本地滞留、跨线程归还、碎片、引用计数 |
| 注册内存池 | 避免热路径注册 | pin／unpin、容量预算、不可移动性、故障隔离 |
| 连接池 | 分摊握手与连接建立 | 连接数、EventBase 分布、请求串扰、空闲内存 |
| worker／资源池 | 隔离不同请求、限制并发 | 排队、调度、共享锁及饥饿风险 |

冷启动、稳态、过载、关闭后分别测量。RSS 回落不等于全部注册资源已注销；RSS 不回落也不能独立证明泄漏。

### 2.4 零拷贝必须写清起点与终点

至少分开四层：

1. 应用对象到序列化缓冲；
2. IOBuf 拼接、分片、合并和压缩；
3. 用户缓冲到传输／设备缓冲；
4. 接收缓冲到反序列化后的业务对象。

IOBuf 的共享或链式组织可以减少部分 payload 复制，但不保证以上四层均免复制。Thrift `string`、容器和复杂对象通常仍有解码、对象创建及分配；使用二进制 IOBuf 类型或显式借用接口也需要核对生成代码和寿命合同。

历史 Redis 大 SET 通过“READ 到将成为最终数据库值的注册目标”消减复制。这一机制依赖 RESP 长度前缀及 SDS 接管；fbthrift 若要获得类似收益，必须设计明确的 binary／buffer 字段接管接口、注册分配器与释放回调，不能仅替换 socket。

### 2.5 完成发现和设备完成不是一回事

历史基线的 64KiB C1/P1 SET 中，有界 CQ 主动检查使 URMA 吞吐超过 TCP，但两端活动 CPU 接近各一个核；同口径双端 CPU／命令估算反而更高。它证明轮询可以换取更及时的完成发现，不证明设备本身更快。[历史限定基线](/root/redis_dev/redis/docs/urma/performance/baseline.md:25)

在 fbthrift 中应分别判断网络是否到达、EventBase 是否及时调度、CPU 队列是否拥塞、回包是否等待 flush，以及客户端是否及时恢复。不要把所有时间都记为“网络耗时”。

### 2.6 吞吐优势不能替代语义一致

固定不可变源复用、普通可变输入、借用回复和拥有回复分别是不同接口合同。比较 fbthrift 与 brpc 或 TCP 与 URMA 时，若一方使用注册模板而另一方每请求重新构造数据，应把差异作为单独实验；不能把所得倍率全部归给传输。

## 3 fbthrift 接入 URMA 的三种位置

当前 Rocket 客户端与服务端接收 `folly::AsyncTransport`，给传输适配留出了接口，但服务器接入、EventBase 语义、关闭、可观测性及 socket 专属功能仍需逐项适配。

源码入口：[RocketClientChannel.h](../../thrift/lib/cpp2/async/RocketClientChannel.h#L53)、[RocketServerConnection.cpp](../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp#L94)。后者尝试取得底层 `AsyncSocket`，部分发送超时和 buffer callback 只在它存在时配置；“能传入 AsyncTransport”不等于全部服务端功能天然兼容。

| 路线 | 接入方式 | 保留与新增 | 主要风险 |
| --- | --- | --- | --- |
| POSIX 兼容路线 | socket／epoll 兼容层，尽量保留 AsyncSocket | 应用和 Rocket 变化较少；仍依赖兼容层 | 非阻塞、短写、半关闭、唤醒、fd 生命周期、TLS 与观察接口是否真正等价 |
| AsyncTransport 路线 | 实现 URMA transport，由 EventBase 管理完成；客户端注入、服务端增加接入路径 | 保留 Rocket 帧／流／请求语义；新增建链、注册池和完成适配 | 字节流与消息完成映射、零拷贝引用、backpressure、取消、detach／attach、graceful close |
| Rocket／请求层原生路线 | 大 binary 字段走注册源／目标，其余保留控制通道 | 可跨越部分中间复制边界 | 改变 wire 与代码生成／语言生态，版本协商和应用所有权成本最大 |

结合当前代码和历史经验，较适合先验证第二条路线的完整性，再决定是否需要第三条路线。第一条路线可以作为工程成本对照，但历史兼容层的功能或性能结论必须绑定具体版本。这里没有承诺第二条路线一定更快。

进一步的源码审计和具体改动清单见[URMA 传输设计](06-urma-transport-design.md)：plaintext 接入依赖 `AsyncSocketTransport`，Rocket 部分出站计量和 stream 回压依赖 raw socket。推荐增加已协商连接入口与小型缓冲／超时能力桥，首版使用适配器自有注册暂存池和 owner EventBase 完成处理。

### EventBase 与完成队列的线程方案

| 方案 | 工作交接 | 适合验证的问题 |
| --- | --- | --- |
| EventBase 自己 drain CQ | 设备通知／有界轮询 → 同一 EventBase 消费 → Rocket parser | 能否减少一次 RX handoff；批量 drain 是否挤占其他连接 |
| 专用 CQ worker | CQ worker 校验 → 软件队列 → EventBase → Rocket parser | 高吞吐收益是否覆盖唤醒与排队；队列满时如何暂停与恢复 |
| 每 EventBase 分片 CQ | 根据 provider 能力分配或路由完成，维护连接所有者 | 资源数与扩展性；跨 EventBase 连接迁移时的所有权 |

不建议从“每连接一个 worker”起步；应先按连接数评估线程、CQ、窗口和注册内存增长。具体共享粒度受设备及 provider 约束，尚未确定。

## 4 URMA 适配候选时序与 IPO

下图表达接口合同，**不是当前 fbthrift 已实现的链路**。以 SEND／WRITE 字节流适配为例；READ 大字段需要额外的源确认状态。

```mermaid
sequenceDiagram
    participant CPU as 业务或CPU线程
    participant E as 连接所属EventBase
    participant T as URMA AsyncTransport候选
    participant D as URMA设备与provider
    participant R as 远端传输与Rocket
    CPU->>E: 发布已序列化IOBuf及发送任务
    Note over CPU,E: Q1 交接等待 与生产者执行时间分开
    E->>T: writeChain 接管IOBuf链
    T->>T: 检查信用 稳定源与注册范围
    alt 稳定注册源可用
        T->>D: post WR并持有DMA引用
    else 普通源或池未命中
        T->>T: 明确复制或失败策略 不偷偷改变所有权
        T->>D: post WR
    end
    par 本地完成观察
        D-->>T: CQE或完成通知
        T->>T: 校验并聚合该次writeChain的全部分片状态
        T-->>E: 按发送批次顺序交付一次完成或错误
    and 远端处理
        D-->>R: 数据到达并满足读取条件
        R->>R: Rocket解析 排队 业务执行
        R-->>E: 应用RPC响应 经独立接收路径返回
    end
    Note over E,R: 本地完成与远端观察无固定先后 本地写完成不等于RPC成功
```

| 阶段 | 输入 I | 处理 P | 输出 O 与生命周期 |
| --- | --- | --- | --- |
| 建链 | peer、能力、设备、预算 | 建资源、预注册、交换／导入所需描述、协议协商 | 可承载业务的连接；失败时完整回滚或隔离 |
| 发送准入 | IOBuf 链、写回调、长度 | 信用／队列容量／注册范围检查 | 在途发送记录；缓冲可能晚于调用返回才可复用 |
| 提交 | 已准入记录 | 构造 WR、批量提交、保存 generation | 成功提交或明确错误；提交返回不是完成 |
| 完成 | CQE、通知、错误 | 按 provider 语义校验，聚合写批次，更新本地发送资源与引用 | 按批次顺序的一次写完成／失败；本地完成不返还尚未消费的远端槽 |
| 接收 | 完成的字节范围 | 保持流顺序、提供 read buffer／移动 buffer、保留不足一帧 | Rocket 可消费的数据；部分帧继续持有内存 |
| 消费回收 | parser／业务不再引用的数据 | 归还槽／对象引用；必要时生成 credit | 可再授信容量；应用长期持有不能提前复用 |
| 关闭 | 取消、断链、连接退役 | 停止新提交、完成或错误回调、证明 DMA 不再使用资源 | 安全释放；未能证明停止的在途资源隔离 |

一个 `writeChain` 可拆成多个 WR；不能每收到一个 CQE 就调用一次 `writeSuccess`。适配器应聚合该次写入的完成，保持写批次对应与回调顺序，恰好交付一次 success／error。`writeErr(bytesWritten)` 描述该次写入已成功的字节前缀，不是任意单个 WR 的长度。Rocket 客户端按“下一个发送批次”更新请求状态，并用该字节数与请求在批次内的结束位置比较。[批次完成处理](../../thrift/lib/cpp2/transport/rocket/client/RocketClient.cpp#L1568)

上图的稳定注册源分支仅适用于另有明确不可变所有权租约的源。普通写接口的错误回调后，调用方可以复用原源；仅持有引用或 pin 不能防止其改写。首版将普通输入复制到适配器私有注册块，使 `closeNow` 可以立即失败回调，同时隔离尚未安全退役的私有 DMA 块。详细关闭时序与显式租约扩展见[接口合同](06-urma-transport-design.md)。

若采用专用 CQ worker，它只校验并发布完成信息，由连接所属 EventBase 推进 Rocket 回调。WR 的本地完成容量、对端消费后返还的 byte／slot credit、应用 RPC 的成功响应分别记账。

### 两种回压必须同时存在

Rocket 的 stream item credit 管应用流元素；传输的 byte／slot credit 管接收容量。一个大元素可占多个传输片段，一个传输批次也可含多个请求，二者不是一一对应。还需连接 ResourcePool 的请求并发限制，防止“传输有空位但业务队列无限增长”。

### 三种寿命不能合并

应用取消／超时、Rocket request／stream 生命周期、设备在途 DMA 生命周期可能不同。应用已经收到超时后，CPU handler 或设备操作可能仍未停止。只有明确取消传播、完成状态和引用释放条件，才可缩短占用；不能在超时回调中直接释放所有注册内存。

READ 模式还要区分描述发送完成、远端 READ 完成确认、RPC 结果。Redis 的实现已经展示这种区别，但 fbthrift 候选方案需要重新定义和验证自己的状态机。[READ 源寿命](/root/redis_dev/redis/docs/urma/reference/set-read.md:115)

## 5 建议的最小验证顺序

1. 固定当前 fbthrift／Folly／编译器版本，先建立 Rocket TCP 的 unary CPU 池、EVB 短任务、stream 慢消费者三类基线。
2. 传输适配首先验证有序字节流、短写／分片、错误回调、断链、关闭和资源回收；保持业务 handler 与序列化不变。
3. 分别比较 EventBase owner CQ 与专用 CQ worker；记录两端总 CPU、Q1／Q2 等待和在途内存。
4. 在同一接口合同下比较普通缓冲与注册缓冲；报告复制字节、池 hit／miss、注册次数和生命周期。
5. 仅当大字段复制仍是主要成本时，再推进原生 buffer 字段／READ 目标接管。零拷贝覆盖率、回退与语义必须一起验收。

这一步序保留了既有 URMA 经验，同时避免把 Redis 的专用优化、不同项目的硬件成绩或第三方补丁数字写成 fbthrift 的实测结论。
