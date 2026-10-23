# 当前工程与性能状态

核对日期：2026-10-23，Asia/Shanghai；分支`dev/urma-two-host-perf-20261021`。最新[1619-017](../../tmp_log/20261023/1619-017)已完成I轮：**39次执行（31功能+6退役+2 record），双端资源终态与采样/解码均通过。** client剩余退役等待从H的566–1042ms降到30.5–46.3ms；实际通知工作量没有消除。

I实测`219f6fa14b`，server SHA `2ac90014…`、client `d9855c7f…`；日志入库基点`f970a1e87c`。仅从返回终端分析，未连接或部署目标。H control为227250e，G busy为a759，F.2旧record为89bd，不混合制品或窗口。

本轮工程：新增同EventBase共享polling timer，可显式A/B；默认仍每连接timer。I已经验证前轮时钟复用及按进展退役，本轮新共享timer只有本地软件验证，设备收益待J。吞吐最近无采样对照仍取H，不用I采样权重替代。

当前入口：[最新分析37](37-20261023-i-retirement-and-timer-profile.md)、[当前操作19.J](19-performance-diagnostics-workflow.md)、[工程状态](engineering-status.json)。[流程26](26-current-flow-and-load-model.md)、[SDK复审33](33-generic-sdk-redis-review.md)、[方法28](28-app-on-urma-performance-method.md)保留应用接入与性能合同。

## 2. 已实现的传输与资源机制

| 事项 | 当前实现 | 需要保留的边界 |
|---|---|---|
| 批量与 CQE | TX/RX 批量 post、选择性发送完成、批次尾 signaled、通知合并/调节 | 配置 batch/signal 不等于实际每批数量；策略计数不等于设备 IRQ 数 |
| 轮询 | `busy`、`adaptive`、`event`；RPC factory/benchmark 默认 adaptive/timer | 直接构造适配器不传策略时默认 event；busy 在连接 EventBase 上按次数/时间预算推进并让出，不是独占线程无限自旋；event arm 后重查 CQ 防漏唤醒 |
| 共享timer | 可选同EventBase共用timerfd，每连接策略/截止时间独立 | 默认false；不是共享CQ，不承诺K倍收益；目标性能待J |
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

本轮共享timer采用owner内有序节点、绝对deadline、到期有界派发和取消/销毁/迁移保护；不修改Core/native/wire。物理FD操作只归属单个连接，和逻辑timer请求分别计数；新代码本地验证见[本轮清单](validation/20261023-i-integration.json)，目标结果待J。公共PollingConfig布局变化需要相关C++消费者重编译。

按JFC不绑定JFCE有参考实现路径，但公开头Required、provider能力和无FD退役合同尚未验收；不能直接设默认或宣称硬件免中断。SDK bonding physical wait固定请求1，应用不能绕开ACK直接读物理FD。[具体源码/实现前提](validation/20261023-i-retirement/README.md)

## 6. 下一步

执行19章J：空闲检查→更新/构建→31功能显式shared=1→固定10µs、shared0/1各三轮control。共37次执行；control业务窗下界102秒，构建/功能/启动/退出另计。只回传身份、CPU、transport、threads摘要，不重跑全量性能层、I退役或record。

检查CPU/RPC、吞吐、P99/max及实际timer操作能否同时改善；没有目标收益前默认仍0。未知libc/锁/网络队列的精确来源需调用链，不凭名字删锁。无JFCE独立功能候选留有明确合同，后续单独验证，避免叠加实验。

SDK边界仍按33章：同Core TXLease、无任意注册对象发送API、无通用C ABI/Redis桥。共享timer属于Folly适配器，不能直接作为Redis事件循环实现；I没有新增Redis设备结果。
