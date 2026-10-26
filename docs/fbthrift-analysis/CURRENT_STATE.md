# 当前工程与性能状态

核对日期：2026-10-26，Asia/Shanghai；分支`dev/urma-two-host-perf-20261021`。

**首版性能基线尚未验收。** 用户明确目标为性能表现、时延拆解、系统分析及瓶颈分析完成，
主要性能问题收敛，在约定负载/资源内不存在相对TCP显著的URMA引入瓶颈。
[验收标准49](49-performance-baseline-acceptance.md)与[逐项状态](performance-baseline-acceptance.json)
是当前完成判定。L48次及其`fbthrift-urma-rpc-v1.json`仅是历史参考归档，`--check`通过不代表性能通过。
小包K4吞吐/CPU差距、C1轮询代价、实际chain/WR/post、SDK波动及定量时延/系统缺口均未关闭。
当前推进同制品定点收敛、客户端/服务端局部时延证据和已有Part的SEND gather候选；本地实现不代替目标收益。

P已实现SEND多源gather、成功post/Part分布、客户端与服务端同请求局部阶段，以及有界定点工作流。
本地610项Python、62个Core场景、Native及ASan/UBSan、29项AsyncTransport、15项真实TCP smoke通过；
SDK0.2.0/ABI2独立安装/消费者检查通过。见[本轮验证](validation/20261026-p-integration.json)。
当前[19.P](19-performance-diagnostics-workflow.md#p-convergence)需要空闲后重建部署，目标新制品功能与性能仍未执行。

最新回传[1421-008](../../tmp_log/20261026/1421-008)是N轮只读补打印，新增负载执行0次。
[分析48](48-20261026-baseline-v1-and-bottlenecks.md)、[补打印复算](evidence/20261026-o-readout-results.json)
给出性能、线程、时延定义、热点及优化决定；1403的18对SDK和2对TCP record无需重跑。

- **历史参考已归档（不构成首版性能验收）**：[基线文件](baselines/fbthrift-urma-rpc-v1.json)固定L的16条件×3次、6dec运行时、
  两端制品哈希、实际页型、窗口和同批TCP对照；[校验工具](../../tools/fbthrift-lab/baseline_v1.py)离线复算并核验。
  它是已测RPC参考，不是最新源码或全部三层的性能验收。K固定10µs/shared调优、M/N的84c诊断另列。
- SDK SEND64三次argv及实际队列/inline配置一致，原始输出哈希核验通过；0.698149/7.475691/3.244699 Mpps
  仍相差10.71倍，不能称稳定容量。大块READ/WRITE参考保留；默认order及目标SDK源码对应仍未知。
- TCP两次record业务、制品和双端热点已返回。池关→开：QPS13956.6→13817.9、平均RTT282.978→286.426µs、
  client CPU/RPC45.623→47.030µs；两次各一采样运行，不能作为稳定回退证明或与M混成四重复。
  client系统态占82.82%–83.97%；缺页/RPC降99.842%，仍没有稳定业务收益，TX池保持默认关闭。
- client两个具名copy函数self合计39.13%/31.25%，server23.85%/22.65%；server IO线程约80%，
  CPU worker约19%，client IO约100%。结合源码指向TCP内核复制和收发；无逐条栈，不能独占归因或换算RTT。
  Top外行、未解析libc地址仍有限制，不能称全部符号/系统问题已解释。
- O轮交付历史归档校验和有界SDK资源诊断；P轮已新增C++传输和测量修改。独立[19.O](19-performance-diagnostics-workflow.md#o-baseline-v1)
  原参数SEND64三次仅处理SDK稳定性；独立RPC收敛工作流见指南P。
  新诊断仅本地验证，目标未执行；此前只把O列为下一步不足以达到用户目标。

上轮[1200-005](../../tmp_log/20261026/1200-005)完成M.1的31功能与12次定点control，
[1250-006](../../tmp_log/20261026/1250-006)完成两步SDK order诊断；[分析46](46-20261026-m-results-and-order.md)、
[RPC逐次证据](evidence/20261026-m-runtime-results.json)、[SDK证据](evidence/20261026-m-order-diagnostic.json)。
1200头部是此前SDK首项失败原记录，新增执行0，不重复计数。31功能由三套overview报告passed，
未打印31项逐次身份；12control的窗口、制品、CPU与机制计数完整返回，无省略，业务错误/超时/取消均0。

M运行时为84c0d0c80e；server/client二进制SHA分别99d196e7c26d…/2e8fe1b2bac1…。
两端内核与K/L相同，L/M boot相同；二进制已变，不能跨轮计算独立补丁收益。
闭环async serialize_cpu；client1 IO，server1 IO+3 CPU。两组3重复各自同制品：

- SEND64B/C64/K4 fixed10µs/shared1：callback0→1，QPS121436.27→120833.40，
  RTT462.411→466.381µs、client CPU/RPC5.829925→5.835780µs；各端实际flag正确，
  但callback_batched_writes全部0，机制未命中。实际client WR/post约8.8，server约13.9。
  开组最大RTT有9.523/10.281ms，但不能归因没有命中的合批逻辑。
- TCP64KiB/C4/K1：请求编码池命中，每轮约23.5–24.1万次租借全部归还，peak5/16、miss/live等均0。
  minor fault/RPC3.826914→0.003474，降99.909%；QPS13968.20→13970.67近乎不变，
  CPU/RPC44.230552→46.672948µs、system36.688758→38.789316µs，范围重叠，没有稳定CPU/吞吐收益。
  池开首轮非自愿切换1421，其他TCP轮5–21；不挑单次低CPU当收益。
- SDK默认order、64B/inline128完成10000次，client工具t_avg1.89µs；加order3后双方bind255，
  journal定位到bind_jetty_ex ioctl的ret−1/errno1/cmd49，第三步未执行。
  不能将EPERM等同权限不足；实际默认order、目标源码和具体内核拒绝分支仍未知。
  RPC Native OL不改变，其功能已独立通过。

当前实现调整：Core及benchmark的callbackBatchWrites默认恢复false，保留显式true及完整机制测试。
Rocket的next-turn/FlushManager写入在Core同步finish/deliver范围以外，不扩大同步范围跨异步调度。
[本地默认修改验证](validation/20261026-m-default-off.json)5个Core测试目标通过；
目标84c尚保留原默认true，可显式callback0；旧N轮TCP采样无需重建，当前P轮须重建部署。
TCP TX池仍默认关闭、每IO worker有界预分配/预触页、最后引用归还；不扩容或修改RX/global allocator。

显式SDK`--order-policy tool-default`已完成18项，与旧explicit-ol分开记录。
TCP池定点record已完成2对，1421补打印已齐；当前不需要追加BPF。
本轮无直接目标访问/部署；SDK资源采样及P候选仅本地验证，目标M制品尚未部署这些新修改。

当前全负载参考已冻结为L的48次RPC v1，见[48章](48-20261026-baseline-v1-and-bottlenecks.md)。
N热点已返回；本轮回传无新app/PMU/BPF、server同业务窗CPU或设备计数，仍不能合成可加RTT拆解。
默认shared仍false，轮询预算/退避参数未变；P新增SEND多源SG候选待目标验收，Core规范双机bench与通用Redis桥仍未交付。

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
SDK原语在M曾首项bind失败，N已通过tool-default合同完成18项；原显式OL故障保留，详见[43章](43-urma-performance-baseline.md)。

历史1800-019与1719-018的393个JSON相同，新增执行0；J是旧 `3ec3ca2b0f` 制品，
[38](38-20261023-shared-timer-results.md)/[39](39-20261026-j-review-and-timer-continuation.md)保留。
K不是J新增重复，不能用两轮差额宣称续跑补丁独立收益。I/H/F.2分别保留自己的版本与窗口。

RPC演进评估见[41章](41-rpc-evolution-on-fbthrift.md)，重点[Cornflakes SG专题40](40-cornflakes-scatter-gather-probes.md)。6dec另交付离线C++布局/CPU探针：能验证字节顺序、容量限制和描述符模型，不能证明NIC/RPC收益。P新增同一write的注册Part多源SEND候选，默认1、显式最多12个payload，目标待验。共享注册slice、descriptor sink、通用Redis桥仍未交付；此前固定2SGE/单Part Flight描述只适用于P之前实现。

面向汇报的[独立 HTML](urma-adaptation-briefing.html)于 2026-10-24 更新为通用接入版，保持 12 页。第 7–10 页区分：已独立的 core/native/PollingPolicy、从 UrmaAsyncTransport 拟提取但尚未交付的 ConnectionDriver、按框架实现的连接/LoopPort/BufferBridge、应用协议。用 producer/consumer/token 替代固定 RPC/编码/线程池假设，并对照 RPC、Redis、文件分块及阻塞/协程包装；通用设计与当前 API 限制见[32.6 节](32-independent-urma-sdk.md#generic-application-integration)。正文性能仍只展示用户指定的三类收益场景，完整对照与无收益记录未改写。[前版 12 页接入说明](urma-adaptation-briefing-20261024-integration.html)、[10 页完整对照版](urma-adaptation-briefing-20261024-comparison.html)、[13 页原版](urma-adaptation-briefing-20261023.html)和[计算证据](evidence/20261024-briefing-performance-comparison.json)均保留。2026-10-24这次更新仅是文档/接口设计审阅，未新增驱动实现、框架桥、运行时修改或目标实测。[校验记录](validation/20261024-urma-briefing-generic.json)。

## 2. 已实现的传输与资源机制

| 事项 | 当前实现 | 需要保留的边界 |
|---|---|---|
| 批量与 CQE | TX/RX 批量 post、选择性发送完成、批次尾 signaled、通知合并/调节；P增加成功post与Part分布 | 配置 batch/signal 不等于实际每批数量；策略计数不等于设备 IRQ 数 |
| SEND gather候选 | 同一write的连续注册Part可共用一个WR；默认1，显式最多12个payload SGE | 不跨write/连接、不等批、不复制；Native能力校验；目标功能及性能待验，不等于任意业务字段零拷贝 |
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

按19.N.0显式运行tool-default SDK18；首项验证此前未测的inline0/原队列组合，失败停止并附有限journal。
按19.N.1沿用84c制品，对TCP池关/开各一次record，两端每次10秒，有限打印CPU/热点；
若仍不明确syscall，再各一次BPF。两条任务不互设成功门禁，但设备资源串行使用。
不重复M.1的31+12、L48、帮助或全景profile；打印有next_offset时只读续页，不能重跑补输出。

TCP剩余system CPU先用同层证据定位，不能因minor下降而预设RX池、全局allocator或busy必有收益。
Core同步合批在本RPC未命中，不继续盲调batch或等满批；生产多源SG和规范Core基线须独立定义所有权、
完成及测量合同，不能以SDK或离线fake的成功冒充RPC收益。
