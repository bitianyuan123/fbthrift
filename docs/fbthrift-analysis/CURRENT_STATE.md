# 当前工程与性能状态

核对日期：2026-10-26，Asia/Shanghai；分支`dev/urma-two-host-perf-20261021`。

最新回传是[M.0首项SDK执行](evidence/20261026-m-sdk-bind-terminal.txt)：18对计划启动1对，
双方`Failed to bind jetty: 0!`后自然退出255，完成0、未启动17；无性能表、无超时/强杀。
[复算证据](evidence/20261026-m-sdk-bind.json)不把runner的0.2645秒当操作时延。
Redis同SHA的旧localhost记录有“显式参数失败、简化参数成功”，成功时也有同样warning；
当前根因仍未知，不能把循环下标0当errno，也不能据两个2051认定远端Jetty冲突。
当前按[19.M.0R](19-performance-diagnostics-workflow.md#m-bind-recovery)执行最多3对、首失败即停的绑定诊断；
原18对暂停。RPC的M.1功能/优化对照可独立推进，两类负载串行使用测试资源。

[1106-004](../../tmp_log/20261026/1106-004)两端原语CLI核对仍有效：六命令/19必需选项声明齐全；
版本不支持查询，保留unknown；不重复帮助或升级SDK。[分析45](45-20261026-m-analysis-and-optimizations.md)
第8节记录本次失败、Redis反例、诊断与RPC验证的边界。

最新独立RPC实测仍为L：1030执行16条件×3共48次，1040完整打印48次、没有新增负载；
[44章](44-20261026-l-baseline-results.md)、[证据](evidence/20261026-l-complete.json)。L checkout为26f85d7，
运行二进制与K一致、运行时代码6dec；adaptive/timer、idle_max1ms，不能混入K fixed10µs/shared1。
12个URMA条件均为实际hugetlb。2MiB WRITE/READ QPS为TCP7.36/7.25倍、client CPU/RPC约降75%/73%；
64B/C1 SEND QPS2.71倍但CPU/RPC2.94倍；64B/C64/K4 SEND仅TCP44.9%，WRITE72.4%、CPU/RPC3.41倍。
TCP64KiB/C4 client minor fault76.7万—82.3万与高system CPU是分配/触页候选，不是已证实malloc根因。
没有新增app/PMU/record/BPF、同窗server CPU或设备利用率，不能合成可加RTT拆解。

本轮新实现与旧成绩分开：

- Core默认开启`callbackBatchWrites`：仅在已poll CQ触发的同步finish/deliver回调内暂存写，范围结束立即pump；
  独立write/递归progress仍即时，FIN前flush。新增实际配置/命中计数，同制品0/1对照可关闭。
  首响应可等待同批后续回调，时延代价需验收。[Release/ASAN本地验证](validation/20261026-callback-write-batching.json)。
- benchmark可选TCP TX IOBuf池，默认关闭；每IO worker预分配/预触页、复用元数据，有界容量，耗尽无隐式堆回退。
  最后引用归还，持有者保活池；修复序列化异常时callback detach与catch重复记账。只覆盖请求编码输出，不覆盖TCP RX或对象物化。
  [本地验证](validation/20261026-tcp-tx-pool.json)。
- 已交付18对SDK原语runner，直接读取1106机上probe并核对每次哈希、期限、两端退出及原始单位；首次失败停止。
  首项已在目标bind失败，18对尚无成绩。新增显式`--bind-check`：最小配置、仅加order3、原配置，
  各1对、首失败停止；附本次已退出PID的有限journal，不自动转18对，不将配置差异平均。
  新增callback/TCP池两个2条件×3定点计划及有限终端打印。计划与软件测试不等同硬件收益。

Core Config/Counters布局改变，C++消费者须重编译。新运行时尚未目标功能/性能验收；本轮未访问、更新或部署测试环境。
默认shared仍false，轮询预算/退避参数未改；原语SG候选仍1/2/4，Core规范双机bench尚未交付。

以下K保留为独立调优验收：
[0939-001](../../tmp_log/20261026/0939-001)是新增K实测，**31功能+6同制品control完成**，
错误/超时/取消均0；下一EventBase轮次到期续跑已在设备路径命中。SEND64B/C64/K4、
固定10µs，shared0→1三次中位：QPS+7.33%、平均RTT−10.16%、client CPU/RPC−10.11%，
系统态−33.47%、用户态+5.10%。三次QPS/RTT/CPU范围不重叠，但shared1出现一次9.887ms最大RTT；
不能称所有尾延迟改善。默认shared仍false。

K目标checkout `6dec0c5aa90b402e1c0e4b87cbb129ac4058f4a5` clean，server SHA `354ef3523691…`、
client `a1ad5cdb5cf8…`，12端点二进制身份齐全，client没有独立仓库身份。
[分析42](42-20261026-k-results-and-baseline.md)、[逐次证据](evidence/20261026-k-results.json)、
[复算验证](validation/20261026-k-results/README.md)记录范围、窗口和缺项。
client实际WR/post从15.997降为8.887，post/CQE+92.18%，是下一项定向优化线索，尚未证明CPU因果比例。
自愿切换仍+74.94%，runqueue等待毫秒级；不将其等同抢占或锁瓶颈。未新增app/PMU/record/BPF/OS专项，
无法给可加的全RTT拆解或设备/内存带宽归因；`prefer_hugetlb`请求不代替实际页型。

K之后的RPC参考表已由L完成采集；打印缺口和原语能力重查以上述L状态为准。
SDK原语6条件×3次所需选项已核对，但首项bind失败；先按M.0R定位，再决定正式参数。详见[43章](43-urma-performance-baseline.md)。

历史1800-019与1719-018的393个JSON相同，新增执行0；J是旧 `3ec3ca2b0f` 制品，
[38](38-20261023-shared-timer-results.md)/[39](39-20261026-j-review-and-timer-continuation.md)保留。
K不是J新增重复，不能用两轮差额宣称续跑补丁独立收益。I/H/F.2分别保留自己的版本与窗口。

RPC演进评估见[41章](41-rpc-evolution-on-fbthrift.md)，重点[Cornflakes SG专题40](40-cornflakes-scatter-gather-probes.md)。6dec另交付离线C++布局/CPU探针：能验证字节顺序、容量限制和描述符模型，不能证明NIC/RPC收益。真实多源SEND、共享注册slice、descriptor sink、通用Redis桥尚未交付；当前Native仍固定2SGE，Core每Flight仍对应单Part。

面向汇报的[独立 HTML](urma-adaptation-briefing.html)于 2026-10-24 更新为通用接入版，保持 12 页。第 7–10 页区分：已独立的 core/native/PollingPolicy、从 UrmaAsyncTransport 拟提取但尚未交付的 ConnectionDriver、按框架实现的连接/LoopPort/BufferBridge、应用协议。用 producer/consumer/token 替代固定 RPC/编码/线程池假设，并对照 RPC、Redis、文件分块及阻塞/协程包装；通用设计与当前 API 限制见[32.6 节](32-independent-urma-sdk.md#generic-application-integration)。正文性能仍只展示用户指定的三类收益场景，完整对照与无收益记录未改写。[前版 12 页接入说明](urma-adaptation-briefing-20261024-integration.html)、[10 页完整对照版](urma-adaptation-briefing-20261024-comparison.html)、[13 页原版](urma-adaptation-briefing-20261023.html)和[计算证据](evidence/20261024-briefing-performance-comparison.json)均保留。2026-10-24这次更新仅是文档/接口设计审阅，未新增驱动实现、框架桥、运行时修改或目标实测。[校验记录](validation/20261024-urma-briefing-generic.json)。

## 2. 已实现的传输与资源机制

| 事项 | 当前实现 | 需要保留的边界 |
|---|---|---|
| 批量与 CQE | TX/RX 批量 post、选择性发送完成、批次尾 signaled、通知合并/调节 | 配置 batch/signal 不等于实际每批数量；策略计数不等于设备 IRQ 数 |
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

最新全表以44章L为准，以下K/J/H是各自配置的专项对照。L的c15已由1040补齐；
完整参考表仍不等于已知全部RTT组成或SDK设备极限。原语、Core/adapter、RPC三层分别建账。

K同制品三重复中位：QPS113416.5→121732.8，RTT511.303→459.360µs，P99桶688.127→655.359µs；
client CPU/RPC6.635804→5.964916µs，system2.585788→1.720393µs，user4.050016→4.256484µs。
client/server settime分别−57.29%/−71.08%，read−54.85%/−66.94%；continuation中位37533/30238，shared0均为真实0。
计数含预热/排空，不能当业务窗精确速率。CPU/transport打印完整，server18条线程明细省略。
实际WR/post client15.997→8.887、server13.784→13.873；批尾signaled和更早处理改变聚集，不能直接删尾完成或等满批再发送。
两端adapter copiedTX/RX、pool miss、credit stall、协议错误、uncertain post均0；client业务窗minor fault1–2、major0。
现有证据支持固定实现开始基线，不支持继续盲调timer。详细流程/瓶颈与未改原因见42章。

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

K/L与1106帮助核对已完成；M.0首项bind失败。按19.M.0R复用原probe做最多3对诊断，
失败后打印本次PID的40条以内journal，正文8KiB/错误1KiB；不再盲跑18对。
19.M.1不依赖SDK18成功：空闲资源下增量构建/部署新制品，31功能通过后，
做SEND64B/C64/K4 callback0/1（fixed10µs/shared1）共6次，
以及TCP64KiB/C4/K1 TX池0对16×128KiB共6次。回传有限baseline终端：身份、窗口、CPU/RPC、缺页、
时延、真实合批与池计数。新旧制品不拼成补丁独立收益，命中为0时不能归因。

源端请求预建/响应reserve已实现；新增TX编码池是另一处明确分配点。若仍有大量fault，再补该条件
minor-fault栈与映射汇总，检查RX路径；不直接全局改glibc阈值，也不把TCP2MiB与64KiB当同一根因。

若仍需等待归因，仅对该条件追加owner epoll/阻塞采样并保留control判断扰动。高自愿切换不自动等于低效率，不能靠人为忙等压低计数。未知锁不凭符号名删除；无JFCE保留独立能力与退役验证前提。

SG离线probe可在开发机运行，不占双机环境；随后按40章实现同owner多源SEND，再做合法共享注册字段与同schema RPC。现有EVB/CPU方法可用于短handler交接初筛；view/混合负载限流/owner端过滤按41章分别开发，不与timer同时改。源代码事实、本地测试和未来计划分别记录。

SDK仍无任意注册对象公开发送API、通用C ABI或Redis桥。共享timer属于Folly适配器；通用ConnectionDriver仍待提取，离线probe不改变这些交付边界。本轮未连接、更新或部署目标环境。
