# 当前工程与性能状态

核对日期：2026-10-28，Asia/Shanghai；分支`dev/urma-two-host-perf-20261021`。

**首版已按用户授权完成带已知缺陷的交付；原严格性能目标仍未通过。**
[1325最终分析62](62-20261027-ab-final-baseline.md)、[最终交付清单](baselines/fbthrift-urma-rpc-v1-final.json)、
[AA不可变快照](baselines/fbthrift-urma-rpc-v1-known-defects.json)固定选定制品、性能、缺陷与未测范围。

最后一轮恢复成功：5组原始字节数据重新分析全部有效，未重跑31功能或5字节；
新15control＋2app全部validated，所需摘要完整。唯一候选server共享timer16→1命中，
吞吐+16.40%、平均RTT−11.14%、client CPU/RPC−1.32%，但P99+22.37%，三次均回退22%–25%。
按事先固定的5%P99上限不采用，不新增候选或本版采集。默认16、独立SDK0.3.0/ABI3保持。

- 选定AA是1235的原制品：server `353e4575…`、client `05486757…`；不可变快照不被新对照数值覆盖。
- AA描述符RSS放大已关闭，每端约减少256MiB，容量和注册arena不变。
- AA C64/K4/SEND64 CPU方法QPS181309对TCP167400，但client CPU/RPC高57.55%。
- AA同负载EVB QPS266320对TCP345018，RTT202.22对171.73µs；CPU/RPC高19.39%，吞吐低22.81%。
- 最后候选新制品app提交前56.544→37.947µs、提交后19.713→29.989µs；这是新制品同请求样本，不能填入AA RTT。
- 剩余用户态CPU、完成观察/尾部、C1、大包、短连接/mesh和同吞吐双端成本保留缺陷/范围限制；不声称不存在优化点。

**当前入口[19.AB](19-performance-diagnostics-workflow.md#ab-finalized)：交付物和可选只读核验，无必须运行的下一轮。**
版本选择并未回滚安装文件；最后观测安装的是新server `a81ac922…`、client `47bfa860…`，
旧AA副本分别保存在两端`urma-aa-final-A45TJUZ4/fallback/server`、`fallback/client`。
实现、本地验证、目标实测、选定基线和部署状态分开记录；后续研究不能自动重新打开本版交付前置。

## 1. 基线文档与专家接手入口

2026-10-28文档修订：现有Core/native可用于原生Redis字节流适配；应用内C/C++桥即可调用。
公共C ABI和通用驱动未交付是复用实现的缺项，不是无法接入的架构结论；外部对象零拷贝另需接口扩展。
68章按文件/接口/状态列修改量，69章按原生测试名称与断言选择验收集合；不采用人周估算。
本文历史简称EVB指EventBase事件循环线程内执行的方法，CPU方法指提交给工作线程执行的方法。
修订校验见[文档审阅记录](validation/20261028-handoff-review.md)。

[70公共内存设计](70-shared-registered-memory-model.md)进一步明确：注册属性、存储分配、业务对象引用和设备访问寿命分离。
现有Core只接收本连接TX lease；跨连接业务源、多region SGE及最终对象接收仍是待实现接口，不属于已交付能力。
[32.7拆库设计](32-independent-urma-sdk.md#rpc-database-delivery)已将临时编码缓冲与长期业务对象纳入共同交付要求；
27章同步模块/接口，69章新增三种内存消费者及设备寿命验收，源包SDK.md自带当前能力与目标合同。
本次为文档同步，SDK仍为0.3.0/ABI3，未实现外部对象接口或新增实测；见[拆库文档校验](validation/20261028-independent-memory-contract-review.md)。

[66开发交接](66-developer-handoff-and-open-work.md)新增性能后续思路、责任和未尽事项；
[67连接池/事件循环](67-connection-pooling-and-event-loop.md)区分未连接资源池与已连接会话池；
[68原生Redis](68-native-redis-sdk-migration.md)给出真实适配边界和工作包；
[69测试计划](69-sdk-functional-stability-test-plan.md)说明上游用例怎样覆盖URMA。
本轮只做文档和源码审阅；通用driver、C ABI、原生Redis接入和新增长稳测试仍未交付/执行。

[63性能总览](63-baseline-performance-and-document-map.md)汇总选定AA负载、表现、系统压力与缺陷；
[26流程](26-current-flow-and-load-model.md)按当前源码重整线程/CQ/写提交与寿命；
[28方法](28-app-on-urma-performance-method.md)对照Redis/RPC经验；
[64接入](64-urma-sdk-application-integration.md)区分已交付core/native与待提取公共驱动；
[65手工指南](65-developer-performance-manual.md)供新专家构建、运行和采样，不新增本版实验要求。

## 2. 已实现的传输与资源机制

| 事项 | 当前实现 | 需要保留的边界 |
|---|---|---|
| 批量与 CQE | TX/RX 批量 post、选择性发送完成、批次尾 signaled、通知合并/调节；P增加成功post与Part分布 | 配置 batch/signal 不等于实际每批数量；策略计数不等于设备 IRQ 数 |
| SEND gather候选 | 同一write的连续注册Part可共用一个WR；默认1，显式最多12个payload SGE | 不跨write/连接、不等批、不复制；Native能力校验；P已测SG8收益，S已测SG8/12 small/multi功能与对照，SG12 multi CPU改善仅0.70%；其他负载及最终制品待验，不等于任意业务字段零拷贝 |
| 轮询 | `busy`、`adaptive`、`event`；RPC factory/benchmark 默认 adaptive/timer | 直接构造适配器不传策略时默认 event；busy 在连接 EventBase 上按次数/时间预算推进并让出，不是独占线程无限自旋；event arm 后重查 CQ 防漏唤醒 |
| 共享timer | 可选同EventBase共用timerfd；新增到期next-turn续跑 | 默认false；不是共享CQ；K已验收新续跑，性能收益只覆盖SEND64B/C64/K4 fixed10µs |
| 大块传输 | SEND、WRITE_IMM、READ | 当前模式在建链时选定，未按消息大小自动切换；READ 有 offer/ACK 和源内存寿命要求 |
| 注册池 | 可选进程池共享 arena、context、local/exported segment；全局 TX 槽 | `--urma_process_pool=1` 启用，默认关闭；可按设备/NUMA/权限域建立不同池，不是全系统单池 |
| 连接资源 | RX/control window、Jetty、JFR、JFC/JFCE 和信用仍属于连接 | 共享 context 不等于共享 CQ；承诺给远端的 RX 窗口容量不能同时重复借出 |
| 导入与建链 | 有界远端 segment 缓存、pool epoch、窗口范围、预备连接池 | 首次 import 和 Jetty import/bind 仍是冷路径；预备连接默认 0，需配置；不同 peer 的导入数量不会因缓存变成常数 |
| 内存页 | `system`、`hugetlb`、`prefer_hugetlb`；显式映射、预触页、预算和回退记录 | 默认 system；指南推荐 prefer_hugetlb。实际页型参与结果分组，HugeTLB 独立收益未测定 |
| 寿命 | lease、代际校验、两阶段停止、后台退役及不确定 DMA 隔离 | RPC 完成、业务最后引用释放和设备可安全回收是不同事件 |

源码入口：[PollingPolicy](../../thrift/transport/urmalab/PollingPolicy.h)、[Core](../../thrift/transport/urmalab/Core.cpp)、[AsyncTransport](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)、[ProcessMemoryPool](../../thrift/transport/urmalab/ProcessMemoryPool.cpp)、[NativeProvider](../../thrift/transport/urmalab/NativeProvider.cpp)、[建链](../../thrift/transport/urma_rpc/TransportFactory.cpp)。协议和资源合同见[第 14 章](14-v2-transport-and-validation.md)、[第 15 章](15-process-pool-and-short-connections.md)。

每次 hello 内联远端池和本连接所需描述，缓存未命中可直接 import，不先查询池 ID 再补描述。READ 仍有 offer/ACK，信用没有捎带机会时也会单独发控制帧；预注册与缓存不能解释为“没有额外控制通信”。SEND 不需要远端数据段导入；WRITE/READ 对每个不同远端池仍可能需要一份 import。N 个进程完全互连时，缓存不能消除 distinct peer 的 O(N²) 全局导入规模。

## 3. 零拷贝的准确含义

当前路径可概括为：

```cpp
// 启动/建链阶段，伪代码；不是每 RPC 执行。
arena = allocate_prefault_register(config);
factory = transport.makeIOBufFactory();

// 请求/响应编码：从已注册的池借用最终输出。
encode(object, registered_output(factory));
validate_and_post(tx_leases);            // 严格模式不隐式 staging copy

// 接收：IOBuf 持有注册 RX 窗口的 lease。
deliver_movable_iobuf(rx_lease);
decode_to_application_object_or_iobuf(); // 普通 string 仍可分配/复制
```

要消除的是“编码到普通堆，再搬入注册 TX”以及适配器接收搬运。普通协议编码写入仍存在；普通 `std::string` 反序列化不因此变成注册池内对象。任意业务 IOBuf 也不自动属于可发送的注册段；严格的 IOBuf `serialize_copy` 把其数据编码到最终注册输出。

`copiedTxBytes == 0` / `copiedRxBytes == 0` 只证明对应适配器计数范围；整个 RPC 零分配、零复制尚未证明。benchmark 的 `strict_zero_copy` 默认关闭，严格验收需明确启用；普通 borrowed/shared 输入在非严格模式仍可 staging。池耗尽不能用热路径临时注册掩盖。[序列化接口与边界](13-serialization-and-registered-memory.md)

Frozen2、Lazy、IOBufChain 和 FlatBuffers 原位访问属于不同机制。当前公共 Rocket RPC 没有直接启用 Frozen2 协议；免反序列化涉及北向接口、校验和接收数据寿命，仍是独立研究方向。

## 4. 当前性能与系统认识

最新EVB写阶段与系统计数见62章AB；选定AA性能值见61章。60章Z的record热点是旧制品证据，不能换算成本轮CPU占比。
执行位置对照见59章Y，容量与成本范围见58章X，57章W及更早各轮保留历史，全负载参考仍以44章L为准；以下K/J/H是历史专项对照。L的c15已由1040补齐；
完整参考表仍不等于已知全部RTT组成或SDK设备极限。原语、Core/adapter、RPC三层分别建账。

K同制品三重复中位：QPS113416.5→121732.8，RTT511.303→459.360µs，P99桶688.127→655.359µs；
client CPU/RPC6.635804→5.964916µs，system2.585788→1.720393µs，user4.050016→4.256484µs。
client/server settime分别−57.29%/−71.08%，read−54.85%/−66.94%；continuation中位37533/30238，shared0均为真实0。
计数含预热/排空，不能当业务窗精确速率。CPU/transport打印完整，server18条线程明细省略。
实际WR/post client15.997→8.887、server13.784→13.873；批尾signaled和更早处理改变聚集，不能直接删尾完成或等满批再发送。
两端adapter copiedTX/RX、pool miss、credit stall、协议错误、uncertain post均0；client业务窗minor fault1–2、major0。
K支持以固定制品采集对照，但不满足当前性能验收。P按单变量对照继续解释轮询与实际提交成本；详细历史流程和证据见42章。

以下J是旧制品结果，保留历史，不再称最新对照：

J固定SEND64B/C64/K4、min=max10µs，各3次，shared0→1：QPS113,256.7→115,319.5（+1.82%），RTT505.893→494.472µs，P99桶712.703→704.511µs，各次max中位5.112→3.794ms。QPS范围重叠，不作显著吞吐收益或长期尾延迟承诺。client近似业务窗CPU/RPC6.662888→6.341395µs（−4.83%），system2.591064→2.236959µs，user3.974613→4.104436µs；各列独立取中位，不能把user/system中位相加重建total。server无同业务窗CPU/RPC。

client/server的settime中位分别−35.47%/−52.43%，read−32.25%/−45.62%；逻辑timer请求反而+5.01%/+6.01%。client自愿切换568,481→1,479,501（+160.26%），需进一步归因。物理timer计数含预热/排空且不含部分销毁收尾，不能当业务窗syscall速率。CPU/transport打印完整，线程续页完成但累计省略18条明细。未新增app/record/BPF/OS，不把I采样权重乘J CPU。证据包含每次读数、源行号及原件哈希。

以下H是退避上限单变量对照，不再称最新control：

H的SEND64B/C64/K4，adaptive cap1ms→10µs三轮中位：QPS75,631.8→114,114.9（+50.88%），RTT790.359→504.798µs，P99桶1081.343→679.935µs；client近似业务窗CPU/RPC5.068→6.586µs（+29.96%）。client/server生命周期平均0.309/0.632→0.608/1.013核；client系统态CPU/RPC1.278→2.653µs，用户态3.789→3.933µs。额外成本主要在系统态，max没有一致改善。

两端实际timer请求均值已变10µs，client/server迟到均值仍约5–6/8–9µs。client timer请求约50.7万→269.7万，自愿切换约5倍；迟到包含内核唤醒、调度和EventBase安排，不能相加为RTT。I另有新record；H仍没有同窗app/record/OS，不能跨制品相乘得CPU耗时或相减拼RTT。10µs只作为已测SENDK4明确配置，不全局改变空闲连接的轮询默认。

G busy的吞吐/CPU取舍仍有效，但制品不同，不能用H与G的差值定量比较cap与busy。I已完成同制品1ms/10µs各一次record：client timerfd_settime self2.78%→4.01%、el0_svc3.43%→7.45%，支持减少系统调用；无栈仍不能把系统态差额全部归timer。四端点decode约1秒，Top8×Top4省略3808符号行和36个TID明细，保留原件不再全量打印。

以下F.2数据保留为其他负载的最近完整系统画像，不把它们当作G.3 busy阶段或同批TCP对照：

`serialize_cpu`闭环异步负载，C为客户端总在途上限，K为连接数；F.2 after三重复control中位：

| 负载 | TCP QPS | SEND QPS | WRITE_IMM QPS | READ QPS |
|---|---:|---:|---:|---:|
| 64B/C1/K1 | 17,512 | 47,712 | 37,397 | 38,155 |
| 64B/C64/K4 | 168,594 | 75,406 | 120,232 | 107,993 |
| 64KiB/C4/K1 | 13,968 | 26,772 | 52,488 | 58,222 |
| 2MiB/C1/K1 | 185.80 | 683.00 | 1,359.07 | 1,353.87 |

SEND四类中位提高3.29%–3.56%，client近似同窗CPU/RPC下降；K4范围仍重叠。WRITE C1中位−2.18%，READ K4−2.52%但范围重叠，均保留。TCP自身也变化，顺序before/after和组合修改不能归因给某一项。2MiB WRITE/READ约零变化，没有新的可确认吞吐收益。

小包K4 SEND的server/client生命周期平均约0.619/0.308核，最忙已打印IO线程runqueue等待中位不到1ms；未显示整个进程CPU饱和。client约50万次timer请求、平均约89–95µs，实际唤醒迟到均值约14µs；server约74–76µs/19–21µs。多连接timer重叠且会取消，累计请求时长不等于实际睡眠，迟到不能加到RTT。策略只看本地CQ进展/active窗口，timer退避与业务交接是当时提出的假设，现由G.3和35章继续检验；默认budget仍8。

2MiB app：URMA decode约127–151µs、handler区间71–75µs、encode98–102µs。READ server write区间约383µs、WRITE约136µs，而client RTT均约731–733µs；完成/ACK/源寿命边界不同。普通对象物化、编码写入没有被零staging删除。父子区间、不同采样总体不能相加，不能用未知残差命名网络时延。

F.2 control的192个端点OS段无预算省略，旧35轮缺项由1405补回。swap/reclaim scan/TCPTimeouts为0，process major fault为0；TCP 2MiB server minor fault约475万，URMA数千，需具体allocator/触页调用证据。PSI缺失、UB端口与JFC/IRQ归属仍未知。全部16个record/32端点解码有效，耗时0.90–1.16秒；七个定向条件已由1500的G.2展开，新增热点见35章，不再重复打印。

## 5. 退役、工程与验证边界

I六组server/client均完成20次、FD empty20，active连接、RX/TX、quarantine、import active refs、pending全部0；client有完整等待记录和末快照。末尾等待30.5–46.3ms不等于逐连接延迟或退役CPU。每端仍约7.6万或12.8–13.5万wait/ACK，events/call=1。两端cdma/udma的jfc_arm_mode均0，支持参考源码的always-armed解释；参数与note哈希不能代替目标源码及实际物理路径匹配。

RetirementService有进展快重试、无进展2ms退避已经在I验收，32次/250µs预算仍仅在provider调用之间检查。Native最终独立判空、ACK、peer静默、DMA及最后lease条件保留。原G/F.2失败与观察缺口按版本保存。

共享timer采用owner内有序节点、绝对deadline和有界派发。6dec新增已到期工作next-turn续跑，不修改Core/native/wire；本地[集成验证](validation/20261026-integration.json)与[28场景sanitizer验证](validation/20261026-shared-timer-continuation.json)通过，现已由K的31功能+6control验收。物理FD操作只归属一个连接，续跑批次另计；dispatch/read比值现在也包含用户态续跑。从旧运行时升级到6dec的C++消费者需重新编译；以上是6dec历史；M新增Core配置/计数与benchmark内存池，需要重新构建。

按JFC不绑定JFCE有参考实现路径，但公开头Required、provider能力和无FD退役合同尚未验收；不能直接设默认或宣称硬件免中断。SDK bonding physical wait固定请求1，应用不能绕开ACK直接读物理FD。[具体源码/实现前提](validation/20261023-i-retirement/README.md)

## 6. 下一步

本版候选验证和交付已经结束，新增候选数与必需采集对数均为0。
[19.AB](19-performance-diagnostics-workflow.md#ab-finalized)提供交付清单与可选只读核验。
[第62章](62-20261027-ab-final-baseline.md)保存最后候选的收益、尾部代价和剩余缺陷；不再执行历史AA/AA.R采集入口。
