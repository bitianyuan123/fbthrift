# 用当前 fbthrift 验证 RPC 演进方向

核对日期：2026-10-26。已经读取[分享讨论](https://chatgpt.com/share/6adea484-0fcc-83ee-b1cb-886e18790087)的对话正文，
包括后续把研究重点重新放回 RPC 数据表示、完整消息调度和资源控制的修订。
分享中的 sandbox HTML/PDF/ZIP 附件未取得，不声称已审阅附件原图或全部引用。
[读取范围与指纹](evidence/20261026-rpc-share-review.json)保留来源；下面区分论文机制、
当前源码和拟议实验。论文倍率不作为 Kunpeng/URMA 的预期收益。

**当前 fbthrift 很适合作为软件穿刺平台。** Rocket/Thrift 已提供真实调用语义，
注册输出、SEND/WRITE/READ、异步 client、EVB/CPU handler、open-loop、阶段采样及
双机工具均已有入口。优先验证多字段 SG、生产/消费布局和短方法交接，随后研究混合
负载的资源限制。UB.mem 隔离、智能网卡编解码和远端 fork 需要额外平台，不能用当前
transport 结果代替。观测是这些实现的验收手段，不单列成 RPC 技术成果。

## 1. 方向、可复用代码和最小产物

| 方向 | 当前可复用入口 | 最小纵向修改 / 对照 | 能形成的证据与边界 |
|---|---|---|---|
| Cornflakes 字段 copy/SG | 注册输出、IOBuf链、Core/Native、双机驱动 | 先同 owner 多源 SEND，再不可变注册字段借用；copy/gather/hybrid 同 wire | 局部 CPU、真实 SGE/WR 和完整 RPC；本次离线 probe 只能筛形状，见40章 |
| 编码与提交融合，zBuffer 类思路 | 生成 serializer、Compact writer、IOBuf factory | 固定一个新 schema，生成直接写 descriptor sink 的版本，与同策略 IOBuf 链比较 | 少遍历/少中间节点；换 wire 或对象类型必须单列，不能称透明替换 |
| 接收后直接使用 view | `Buffer` typedef、RX lease、movable IOBuf | 等价 string 与 IOBuf 字段；两者都校验并扫描同样字节，保持消费期相同 | 对象物化、cache、RX持有量；当前 echo 与 serialize 方法并非严格消融 |
| 短方法直接执行 / 完整消息调度 | `serialize_evb/cpu`、`noop_evb/cpu`、RequestPile/ResourcePool | 同数据与工作量比较EVB/CPU；候选再做有界短方法快速路径及长方法隔离 | 可先筛交接代价；不等于移植 Rakaia 内核调度 |
| 多资源过载控制 | client总在途、Core TX/RX credit、ResourcePool | byte limiter 与 request limiter 分开，按方法/执行阶段限制；不在IO线程阻塞 | 各类SLO内成功量、拒绝/取消/公平性；必须混合负载，单一64B闭环不够 |
| 注册与连接资源复用 | ProcessMemoryPool、PreparedConnectionPool、RetirementService | 同长寿命池开关、冷/热首调用、连接churn和资源高水位 | 首调用与常态分别测；已经有进程池，不再把“加池”算新特征 |
| 不可变对象引用 / owner端计算 | Thrift新方法、预注册arena、READ及控制消息 | 先RPC获取部分列/远端filter，对照完整取回后本地算 | 可以验证数据移动与执行放置；现有READ不是ObjectRef公开API |
| HydraRPC/RPCool式共享参数 | RPC控制面和版本/引用设计可借用 | 单独共享内存后端、访问保护、可见性与排空 | URMA注册内存不等于跨机共享CPU映射；当前不能直接验证 |
| RpcNIC编解码卸载 | schema/布局测试和host侧CPU基线 | FPGA/SmartNIC实现、设备驱动与相同业务对照 | 当前URMA设备没有已验证codec执行能力，离线模拟不能证明硬件收益 |
| mRPC类进程服务化 / remote fork | 现有进程池、建链/退出数据 | 先证实跨进程churn浪费，再引入IPC、代理和故障恢复 | 需要多进程工作负载；稳态单服务不是有说服力的需求证据 |

源码入口：[IDL](../../thrift/benchmark/transport_lab/TransportLab.thrift)、
[client](../../thrift/benchmark/transport_lab/client.cpp)、[server](../../thrift/benchmark/transport_lab/server.cpp)、
[Core](../../thrift/transport/urmalab/Core.cpp)、[独立SDK边界](32-independent-urma-sdk.md)。
表中的新方法、共享 slice、sink、byte limiter 都是设计候选，不能据表格当作已交付开关。
本次实际运行时修改是[到期timer续跑](39-20261026-j-review-and-timer-continuation.md)。

## 2. 首选：多字段 SG 与生产/消费布局

[Cornflakes（SOSP 2023）](https://sing.stanford.edu/site/assets/publications/cornflakes-sosp23.pdf)把字段选择与传输描述符放在一起：
小字段复制，大字段在注册和寿命条件满足时借用；片段数量与引用管理会抵消少复制的收益。
本工程可保留 Compact/Rocket 的编码顺序，用**同 wire**实验先隔离 NIC gather 的价值。
详细论文/源码核对、阈值和源引用设计见[40章](40-cornflakes-scatter-gather-probes.md)。

```text
输入：小字段16B + 大字段2048B，业务数据在不同allocation

当前普通string：
  Compact头 + copy(16) + Compact头 + copy(2048) -> 注册输出 -> SEND

拟议同wire hybrid：
  [已注册片段A：Compact头 + copy(16) + 大字段长度头]
  [已注册不可变片段B：原2048B字段]
       |                    |
       +------- NIC gather -+ -> 完全相同的Compact字节序列

一次SEND的源： [URMA frame头] [A] [B]
                   1 SGE     1   1   => 至少3 SGE，当前固定2不够
```

这是布局示意，实际 Rocket 头、字段后的内容以及 frame 上限还可能增加源范围或 WR。
**IOBuf chain、一次 batch post 多个 WR、一个 WR 多个 SGE 是三个不同层次。**
当前 Native 申请 2 SGE，已经将 URMA header 与单 payload 分开；Core 每个 Part 分别
分片发送，Flight只跟踪一个Part。进程池不自动赋予任意业务地址发送权限。

快速验证要回答两个独立问题：

```cpp
// 问题A：同样已经注册的字节流，跨Part聚合成更少WR是否有收益？
plan = gather_same_owner_tx_in_stream_order();
retain_all_sources_until_device_safe(plan);

// 问题B：业务字段能否从生产阶段就避免复制进编码输出？
immutable = publish_registered_field(); // 冷路径注册；发布后禁止修改
encode_field_header();
borrow_or_copy(immutable, field_size, sge_budget, calibrated_threshold);
```

A不要求改IDL，B要求buffer/serializer接口。先A后B可分别定位收益；只把数组改大，或
删除IOBuf共享检查，无法满足源回收、partial post、uncertain DMA、关闭/取消的要求。
本次已增加独立离线探针及运行入口，输出固定总字节下的布局、复制量和描述符数；
真实多源Native SEND和共享注册对象发送仍按40章的P1/P2开发步骤验收。

**最小双机组合：** 固定B=2048B，F=1/4/32；再选“16B小字段+2048B大字段”。
每种测试注册输出copy、合法gather、hybrid，保持timer、线程、页型、schema及校验相同。
首轮C1/K1，候选再C64/K4；不要同时扫busy、WRITE/READ、NUMA和所有包长。
当高碎片反例出现时，记录实际SGE/WR和源持有峰值，避免只展示大字段收益。

[zBuffer的官方论文条目](https://ppopp26.sigplan.org/details/PPoPP-2026-papers/16/zBuffer-Zero-Copy-and-Metadata-Free-Serialization-for-Fast-RPC-with-Scatter-Gather-R)提出编译期字段反射与SG协作。
这里核验了官方摘要和作者论文目录，没有取得完整论文制品，不照搬其性能数字。
fbthrift本来已有IDL生成代码，因此值得验证的是**减少中间对象和重复遍历**的增量，
不是“用代码生成替代动态反射”这一泛化描述。固定一个schema的sink原型足以初筛；
若收益只在codec microbench，完整RPC几乎不变，就不能宣传为框架吞吐收益。

## 3. 第二项：短方法的执行位置与消息就绪后的交接

[Rakaia作者制品](https://github.com/epfl-dcsl/rakaia-osdi26-artifact)提供TCP、gRPC和kTLS内核模块及
CloudLab复现入口，需要修改Linux 6.8和特定环境。可以借鉴完整消息调度机制，
但它不是URMA provider插件；不能将其内核patch直接称为本项目的快速改动。
[eRPC](https://www.usenix.org/conference/nsdi19/presentation/kalia)也说明高效软件消息路径应保留为基线。

当前最小实验不需替换网络栈：

```text
同样64B请求/响应、同样doWork(iterations)、同样client C/K
A: serialize_cpu -> server EventBase -> RequestPile -> CPU worker -> reply queue
B: serialize_evb -> server EventBase -> handler/encode -> transport

比较：完整RTT/CPU；server queue、read_tid/write_tid；相同工作量校验
不能只比较noop_cpu vs serialize_evb，也不能同时改payload/verify开关
```

入口已经存在，`sync_serializeCpu`与`async_eb_serializeEvb`调用相同`fillSerialized`。
区别还包含callback/结果对象创建形式，因此A/B先给出**执行路径整体收益上界**，不把
全部差值称为两个队列的精确开销。要做严格队列消融，需同一生成接口和结果构造，
仅改变执行executor，并保留deadline、取消、请求上下文和资源池准入语义。

真正的优化实现应是显式注册的、无阻塞且执行时间有上界的短方法路径；不根据一次
历史均值把任意handler留在IO线程。混合一个长方法，验证poll、其他连接和deadline
是否及时推进。如果长handler使IO停顿，即使纯短方法吞吐提高，也不能推广为默认。

```cpp
// 设计伪代码，不是当前自动分类器。
if (method.declared_nonblocking && method.bounded_work && turn_budget_left)
  execute_on_owner_with_request_context(request);
else
  enqueue_to_method_resource_pool(request);
```

当前J增加的自愿切换发生在IO路径，却未证明CPU worker交接为主因。该实验独立于K，
先用现有方法做小对照，再决定是否修改ResourcePool。SBB的用户中断或sched_ext不是
本实验的前置条件；目标能力未验证前不引入平台特定通知指令。

## 4. 第三项：接收view与按资源限制并发

### 4.1 消费布局：从“少staging”推进到“少物化”

```cpp
// 当前string：网络RX -> decode复制到string -> handler读取 -> response复制/编码
// 候选view：  网络RX -> decode持有IOBuf lease -> handler遍历相同字节 -> 最后引用释放
consume_all_bytes(view); // 必须读相同字节，不能只传指针后宣布更快
```

当前`Buffer`映射IOBuf可以支撑探索；但echo已有共享模板/clone路径，普通string方法
又有不同对象构造，不能把二者差值当作接收view单项收益。最小增量是新建等价的
`list<binary>`与`list<Buffer>`方法、相同checksum和响应，分别记录encode/decode、
业务访问、RX lease hold、credit停顿、retained bytes。所有CPU/容量成本都要保留。

消费期用立即、延迟释放、转交worker三档，测试池紧张与关闭。延长引用可能阻止RX
credit归还；少复制但内存或tail变差是有效反例。这个方向直接对应F.2大包仍有对象
物化与编码区间的观察，但那些区间含父子关系，不能直接求和预测可节省的RTT。

### 4.2 分开接收容量、在途字节与执行容量

[Svalinn（OSDI 2026）](https://www.usenix.org/conference/osdi26/presentation/pardeshi)区分总负载控制与各资源路径的延迟控制，
包括限制内存密集阶段的并发。[ByteExpress预印本](https://arxiv.org/abs/2610.12815)把接收credit、在途发送窗口与
注册分配器结合；其机器学习负载结论不自动适用于本工程。
[SIRD（NSDI 2025）](https://www.usenix.org/system/files/nsdi25-prasopoulos.pdf)进一步区分独占接收链路的调度和共享链路的拥塞反馈。
本工程在URMA之上只能控制自己的发送/接收与业务资源，不能宣称已实现SIRD的链路控制。

```cpp
// 拟议按请求大小分配；设备和业务额度分别归还。
if (!rpc_slots.try_acquire(1)) { reject_before_start(); return; }
if (!tx_bytes.try_acquire(encoded_bytes)) {
  rpc_slots.release(1); // 拒绝前归还已经取得的额度
  reject_before_start(); return;
}
// CQE/设备安全完成可归还本地TX占用，不能当远端业务完成。
on_device_safe() { tx_bytes.release(encoded_bytes); }
on_rpc_terminal() { rpc_slots.release(1); }
// 远端RX credit应在真实可复用时归还；不是收到本地SEND CQE就返还。
```

初筛负载用小控制请求与大对象请求混跑，固定总CPU/内存/连接预算。比较总RPC并发
限制、仅byte限制、两者组合；保持接受相同类别业务的能力，分别输出两类SLO内成功量、
拒绝率、超时、取消后工作及池高水位。只有内存带宽或锁已成瓶颈，再加阶段级限制。
不要把快速丢弃慢请求造成的成功样本P99下降称为同等服务改善。

benchmark已支持`--load_model=open_loop --rate_rps=...`及计划到达时间/排队指标；
当前一个client进程每次固定一种方法，混合方法计划与逐类SLO汇总仍需开发。
单一固定C的闭环不能证明相同外部到达率下过载表现。先测低载、接近容量、超过容量
三点，候选再展开曲线，不需要一开始全量profiling。

## 5. ObjectRef、owner端操作和UB.mem：怎样先验证业务价值

先通过现有RPC增加白名单方法，例如读取指定列或过滤后返回：

```text
对象：owner持有不可变数组，固定seed、version和分布
A: fetch全对象 -> client执行predicate
B: owner执行相同predicate -> 返回相同结果
C: 只fetch所需列/范围 -> client执行相同predicate

改变：读取比例、复用次数、串行依赖深度、owner负载
保持：快照版本、结果校验、调用权限、deadline及异常语义
```

这无需共享CPU地址空间就能判断“搬数据还是把小操作放到数据侧”。若业务全量消费
一次、owner已饱和，B/C可能无收益；若B明显减少字节/往返且CPU和tail可接受，再考虑
独立ObjectRef API。当前`transfer_mode=read`仍是协议协商后的数据传输模式，
不是任意对象的远程dereference接口。

引用需要`owner_epoch/pool/generation/offset/length/schema`、访问校验和真实源引用；
多消费者结束、设备排空和撤权后才能复用内存。generation检查不能阻止已提交的旧DMA
写入重新分配的物理槽。跨连接共享只读slice的实现应与40章共用，不能另造一套无寿命引用。

[HydraRPC（ATC 2024）](https://www.usenix.org/conference/atc24/presentation/ma)利用CXL HDM和特定共享/通知机制；
[RPCool预印本](https://arxiv.org/abs/2408.11325)针对共享参数补充权限和并发修改保护。
它们给出研究依据，当前fbthrift/URMA只能复用上层请求、校验和实验框架。UB.mem要另行
证明映射、缓存/原子范围、发布、撤销和崩溃回收；分享中提到的URMA/OBMM跨HCCS限制
没有在本轮目标机重新验证，也不能假定已经解除。当前不安排混用试验。

[RpcNIC（HPCA 2025）](https://pages.cs.wisc.edu/~mgliu/papers/RpcNIC-hpca25.pdf)的CPU与SmartNIC协作会用本地复制换取更少的细小跨PCIe访问；
[作者实现](https://github.com/RC4ML/RPCNIC)需要U280等硬件。可借鉴“批量整理字段/目标布局”的软件对照，
但不能把URMA DMA称为硬件序列化。是否做NIC卸载，应在codec/布局软件基线完成后决定。

## 6. 何种效果有说服力

```text
相同业务结果和失败语义
  -> 真实命中所声明的数据/调度路径
  -> CPU copy / SGE / WR / 队列 / 持有字节变化符合机制
  -> 同CPU及内存预算下RTT、SLO内成功量或CPU/成功RPC改善
  -> 小字段、高碎片、共享、池紧张、长handler等反例边界可解释
```

| 证据层 | 可用来作什么判断 | 不能越级的结论 |
|---|---|---|
| planner/本地单测 | 字节顺序、范围/容量、理论WR/SGE上界 | NIC时间、设备寿命、RPC收益 |
| 本地CPU微基准 | 该CPU/cache条件的copy/遍历/描述符开销 | URMA最佳阈值、双机吞吐 |
| 双机transport对照 | 已注册字节流的发送/完成机制 | 北向codec或业务接口收益 |
| 双机同schema RPC | 完整调用与资源效率 | 真实KV更新、复杂多租户/多语言业务 |
| 业务工作集与混合负载 | 目标业务的收益与退化边界 | 未测试业务与拓扑的普遍结论 |

每个候选先2–3个有区分力的shape、交错次序、各至少3次；三次只供筛选，不等于显著性
检验。范围重叠或尾部罕见时增加重复/时长，报告原始运行值与区间；不给预设提升百分比。
固定cache工作集、页型、亲和、连接与线程预算，若加入poller专核必须计入CPU预算。
只对出现差额的shape补一次app/record，而不是每个组合自动加六层采集。

终端输出保留：制品/配置身份，shape与owner类型，成功/错误/超时/取消，QPS与RTT桶，
CPU/成功RPC，实际copy/SGE/WR/CQE/回收和峰值资源，fallback原因，统计窗口与省略数。
首次输出不超过每条件一行概览和少量诊断；原件留目标目录，按需续打。

## 7. 工程顺序与复用到其他应用

本轮先验收K共享timer修改；SG离线probe独立运行。之后按40章顺序实现同owner多源
SEND与不可变字段引用，再加入一个多字段RPC方法。短方法EVB/CPU可用现有入口并行
初筛；混合资源限制在有混合负载之后推进。不要把timer、SG、wire、线程和限流同时改变
后只报一个总倍率。

通用层适合持有：注册allocation/slice、固定容量frame planner、多源DMA引用、
post结果分类、credit与完成计数。Folly的EventBase/IOBuf由桥接层处理，Thrift的
Compact字段选择仍属于codec。Redis可复用源切片与发送计划，但要补C接口、reply-chain
映射、对象更新/释放及fork语义；当前离线probe并未交付Redis适配器。
[32章](32-independent-urma-sdk.md)所述ConnectionDriver仍为待提取模块，不能把本轮
设计草案标为稳定通用SDK API。
