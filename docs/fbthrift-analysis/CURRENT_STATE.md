# 当前工程与性能状态

核对日期：2026-10-23，Asia/Shanghai；分支`dev/urma-two-host-perf-20261021`。最新[1500-015](../../tmp_log/20261023/1500-015)已完成G轮：**43次新执行（31功能+6退役+6control），七项旧record展开齐。六个server全部20次退役/资源归零；client缺业务结束后的最终退役观察，不能判永久泄漏或全部回收。** 日志入库基点`1a0c10d9dc`，本轮未SSH/部署/执行目标负载。

G.1/G.3实测`a759218cbf`，server `d99e132e…`、client `c01cc4ff…`；G.2仍是F.2旧89bd的`381a8cc4…/48411eb6…`。新busy control没有app/record/BPF/OS节，不能移用旧热点/内存窗口作为busy证据。

本轮新增：client末尾默认关闭的有界退役等待和终态；工具独立资源判定/精简打印；adaptive idle cap单候选生成；MetadataPool回收时跳过已空lease的重复reset。**这些新增修改只有本地验证；原16次通知quota已有服务端目标回收证据。**

当前入口：[最新分析35](35-20261023-g-retirement-and-timer.md)、[当前操作19.H](19-performance-diagnostics-workflow.md)、[工程状态](engineering-status.json)。
[流程26](26-current-flow-and-load-model.md)、[SDK复审33](33-generic-sdk-redis-review.md)、[方法28](28-app-on-urma-performance-method.md)保留应用接入与性能合同；历史全景/B–F见29–34章，不合并版本、窗口或重复打印。

## 2. 已实现的传输与资源机制

| 事项 | 当前实现 | 需要保留的边界 |
|---|---|---|
| 批量与 CQE | TX/RX 批量 post、选择性发送完成、批次尾 signaled、通知合并/调节 | 配置 batch/signal 不等于实际每批数量；策略计数不等于设备 IRQ 数 |
| 轮询 | `busy`、`adaptive`、`event`；RPC factory/benchmark 默认 adaptive/timer | 直接构造适配器不传策略时默认 event；busy 在连接 EventBase 上按次数/时间预算推进并让出，不是独占线程无限自旋；event arm 后重查 CQ 防漏唤醒 |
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

最新G.3只有SEND64B/C64/K4，adaptive→busy三轮中位：QPS74,987.8→117,541.1（+56.75%），RTT798.080→453.491µs，P99桶1081.343→532.479µs；client近似业务窗CPU/RPC5.064→8.488µs（+67.61%）。client/server生命周期平均0.307/0.625→0.820/1.158核，provider poll约9.11/6.43倍。max时延没有一致改善，busy不作为全局默认。

对照支持timer退避/唤醒/事件循环安排限制该条件，尚未拆出各因素的微秒贡献。下一项保持adaptive、min10µs、spin50/8µs与turn8/25µs，只将idle max从1ms降为10µs，原值/候选各3轮。它是待实测参数，不是已证明最优值。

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

G.1证明a759通知drain生效：每wait仍1条，但每retire最多16次；server六组完成20、FD empty20，active连接、RX窗口、quarantine、import refs全0。server观察窗约2.09–2.23秒；client约0.62–0.74秒，末快照`after_workers_destroyed`后即结束，五组0completion、一组4。不能跨主机相减推导单次退役耗时。

新专项`--urma_retirement_wait_ms=5000`在所有round与worker结束后主线程有界观察；默认0，普通性能负载不追加等待。检查后台服务、native active/pending/import、TX/RX/隔离及故障，输出`retirement_wait`和`after_retirement_wait`；timeout/failed保留证据后返回2，不强制释放DMA。新工具把RPC/capture与resource验收分开，缺终态为not_observed；`--summary-only`只打印关键终态，原件保留。

已实施的MetadataPool小修只删除已空lease的重复out-of-line reset调用，真实release发布、credit/引用寿命、异常回滚均保留。不能按旧Lease热点百分比推导该小修收益，默认参数和Native quota不变。

验证见[本轮清单](validation/20261023-g-followup/validation.json)：客户端退役helper确定性/ASAN检查、完整客户端/服务端构建、默认TCP不增加等待、适配器Release/ASAN各20场景、定向/验收工具及证据复现。新增终态与idle cap候选尚未目标验收，不能用server旧成功代替新client结果。

G.2新增明确timerfd、provider/锁、回复队列、Lease/metadata与TCP VM热点，原298条权重未变；仍省略110个TID选择及10517符号行，不含完整调用链。未知libc不猜copy，rwlock无caller不删，SDK恢复并发锁保留。后续只有定位需要时才对匹配旧Build ID解析一项保存样本。

## 6. 下一步

执行19章H的一次组合脚本：空闲检查→更新/构建/31功能→6项退役终态（client等待预算各5秒）→仅在resource通过后做6轮adaptive idle cap对照。性能原值和候选都使用新制品，source plan只提供负载/资源合同。

不再打印七项旧record、全OS、不重采全景/D90/F.2/G.3 busy。退役打印精简为身份+各端终态/关键计数，六轮control仍只identity/cpu/transport/threads。业务窗口下界为退役3秒、control102秒，启动/构建/退出另计，等待非硬实时保证。失败即停并保留原件，不自动扩大池或重跑整批。

SDK边界仍按33章：同Core TXLease、无任意注册对象发送API、无通用C ABI/Redis桥。新日志没有新的Redis/SDK设备验收，不改变此前结论。
