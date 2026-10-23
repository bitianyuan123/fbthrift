# 当前工程与性能状态

核对日期：2026-10-23，Asia/Shanghai。分支：`dev/urma-two-host-perf-20261021`。
最新证据是1400-013与1405-014；日志入库基点`63764b54af`。**F.2共165次新执行完成，旧35轮OS缺项已补回，资源退役验收仍未通过。** 本轮只做离线分析、本地修改与验证，没有SSH、部署或目标负载。

F.2 before仍为历史server `cfd1f457…`、client `98f8e93d…`；after/retirement已构建部署`89bd640bf3`，server `381a8cc4…`、client `48411eb6…`。owner-turn/RX合链组合已有目标数据，不能再标为“未回传”。完整身份、窗口和逐轮数值见[34章](34-20261023-f2-performance-and-next.md)。F.2两端都已重启，before/after内部boot一致、MemTotal固定、Available非0；旧wire内存异常保留为历史，不能用当前恢复解释其原因。

本轮新修改：冷退役每provider每轮最多16次通知wait/ACK；源码SDK嵌入头路径修复及第二个独立消费者；定向工具支持精确模式/条件与打印节选择。**这些新修改只有本地软件验证，不能当作资源回收已通过。**

入口：[最新分析34](34-20261023-f2-performance-and-next.md)、[流程26](26-current-flow-and-load-model.md)、
[SDK与Redis复审33](33-generic-sdk-redis-review.md)、[独立交付32](32-independent-urma-sdk.md)、
[方法28](28-app-on-urma-performance-method.md)、[当前操作19.G](19-performance-diagnostics-workflow.md)、[工程状态](engineering-status.json)。
旧553全景、B/C、D/wire分别保留在[29](29-20261023-performance-analysis.md)、[30](30-20261023-focused-performance-analysis.md)、[31](31-20261023-poll-wire-retirement-analysis.md)，不混合版本和重复。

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

`serialize_cpu`闭环异步负载，C为客户端总在途上限，K为连接数；F.2 after三重复control中位：

| 负载 | TCP QPS | SEND QPS | WRITE_IMM QPS | READ QPS |
|---|---:|---:|---:|---:|
| 64B/C1/K1 | 17,512 | 47,712 | 37,397 | 38,155 |
| 64B/C64/K4 | 168,594 | 75,406 | 120,232 | 107,993 |
| 64KiB/C4/K1 | 13,968 | 26,772 | 52,488 | 58,222 |
| 2MiB/C1/K1 | 185.80 | 683.00 | 1,359.07 | 1,353.87 |

SEND四类中位提高3.29%–3.56%，client近似同窗CPU/RPC下降；K4范围仍重叠。WRITE C1中位−2.18%，READ K4−2.52%但范围重叠，均保留。TCP自身也变化，顺序before/after和组合修改不能归因给某一项。2MiB WRITE/READ约零变化，没有新的可确认吞吐收益。

小包K4 SEND的server/client生命周期平均约0.619/0.308核，最忙已打印IO线程runqueue等待中位不到1ms；未显示整个进程CPU饱和。client约50万次timer请求、平均约89–95µs，实际唤醒迟到均值约14µs；server约74–76µs/19–21µs。多连接timer重叠且会取消，累计请求时长不等于实际睡眠，迟到不能加到RTT。策略只看本地CQ进展/active窗口，timer退避与业务交接是下一项可证伪假设；默认budget仍8。

2MiB app：URMA decode约127–151µs、handler区间71–75µs、encode98–102µs。READ server write区间约383µs、WRITE约136µs，而client RTT均约731–733µs；完成/ACK/源寿命边界不同。普通对象物化、编码写入没有被零staging删除。父子区间、不同采样总体不能相加，不能用未知残差命名网络时延。

F.2 control的192个端点OS段无预算省略，旧35轮缺项由1405补回。swap/reclaim scan/TCPTimeouts为0，process major fault为0；TCP 2MiB server minor fault约475万，URMA数千，需具体allocator/触页调用证据。PSI缺失、UB端口与JFC/IRQ归属仍未知。全部16个record/32端点解码有效，耗时0.90–1.16秒；默认Top4线程×Top3符号不足以确认具体调用路径，应只展开已有七个条件。

## 5. 新代码、验证与交付边界

F.2六项退役、12端点全部completion0。attempts、wait_calls、wait_events、FD ready和notification-empty blocked相等；wait错误/空返回均0。89bd已允许CQ/flush推进，但每次wait只取得一条通知，通知未排空。当前新增每轮最多16次wait/ACK并保留CQ/flush和最终FD独立判空；通知积压得到更快推进，尚未证明目标最终回收。

| 改动 | 验证 | 仍未证明 |
|---|---|---|
| 冷退役有界多批通知排空 | Native优化构建与ASAN/UBSAN各2/2；35条积压16+16+3，257条不阻止另一provider；quota变异检查 | 目标SDK通知行为、真实DMA退役与短链长稳 |
| SDK公共头与独立字节流消费者 | core静态/native共享、安装迁移与源码嵌入；软件背压、Unposted、worker释放、close | Redis接入、通用C ABI、任意注册对象直接发送、真实设备零拷贝 |
| 定向选择/打印 | 24项测试；multi SEND adaptive/busy各3次；TCP不按mode重复；原始合同先校验 | 六次目标control的结果与busy代价 |
| 新证据复现 | 业务/阶段及OS/record独立脚本保留原行号、身份、窗口、省略/unknown | 未打印的完整调用链、PSI和设备计数不能补造 |

专项证据：[退役](validation/20261023-retirement-notification-quota.json)、[SDK](validation/20261023-sdk-redis-review.json)、[本轮汇总](validation/20261023-f2-integration.json)。89bd此前完整构建、TCP功能、Core/adapter和Python检查继续按[原验证](validation/20261023-modular-optimization.json)保存，不声称本轮重复所有检查。

Core/native没有Folly/Thrift链接依赖，但`write`只接收同Core的TXLease。Redis注册SDS/source pin、GET既有对象、SET长期DB所有权、ae/AOF/fork都需要应用适配；独立消费者不是Redis迁移。详见[33章](33-generic-sdk-redis-review.md)的命令、API和缺口表。

## 6. 下一步

按19章G执行一次更新/构建与31功能，再只验六个退役条件；若仍completion0，停止扩大负载，仅追退出阶段。已有record选K4四传输、SEND64KiB/2MiB、TCP2MiB七项，单项128KiB、主体合计不超过896KiB；只读已解码符号表，不重新采样、不混用新二进制解旧样本。

退役通过后，仅SEND64B/C64/K4比较adaptive/timer与busy各3次control，仍budget8；终端只打印身份、CPU/业务、策略与线程。六轮业务窗口下界102秒，另有启动/排空/收集；不给固定总耗时承诺。若busy改善再选一个adaptive折中参数；若无改善转查Rocket批次/交接。全量553、D90、F.2矩阵不重复；候选稳定后再扩展混合尺寸、长稳和故障验证。
