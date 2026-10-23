# 当前工程与性能状态

核对日期：2026-10-23，Asia/Shanghai。分支：`dev/urma-two-host-perf-20261021`。
最新补充分析基于用户日志提交`7337f11898`；运行时修改已提交`89bd640bf3`。
最近已回传并确认的历史制品为server `cfd1f457…`、client `98f8e93d…`，
对应wire优化/退役诊断；**不包含89bd的owner-turn、RX合链、退役推进修复**。当前F.2具体阶段和安装制品尚未回传。
完整SHA256、内核/boot、窗口与逐轮数值见[31章](31-20261023-poll-wire-retirement-analysis.md)。

**A–E及六项退役采集已完成；用户已开始F.2。** 保持运行中的checkout、agent、二进制与环境参数不变。本轮没有SSH、部署或目标负载。
五份新日志共有159次新执行：D90、wire-before12、功能31、wire-after20、退役6；1107只读补打印不重复计数。
D的23轮/31端点、before的12轮/24端点OS指标省略，是网络接口挤占报告预算，不是RPC失败。
1256的102条OS汇总与原打印逐字段相同，35轮缺项尚未补回；没有新增RPC执行或F.2结果。
8条保存meminfo已确认首个after control两端首末MemAvailable=0，且两端MemTotal前后各减少4GiB。
已有全组窗口显示HugeTLB总量未变，同boot不能证明内存环境未变；原因待查，不能解释成RPC内存耗尽。

89bd已完成三项传输源码修改：有界turn内合并release通知守护、已就绪连续RX片组成≤16节点IOBuf链、
退役时通知/CQ/flush有界推进并在删除前独立检查通知FD。另修OS预算，增加9个退役诊断计数器，
交付可单独构建/安装的core/native SDK原型。**本地软件通过不等于目标功能或性能已通过。**

入口：[当前分析31](31-20261023-poll-wire-retirement-analysis.md)、[流程26](26-current-flow-and-load-model.md)、
[独立交付32](32-independent-urma-sdk.md)、[方法28](28-app-on-urma-performance-method.md)、
[操作指南19](19-performance-diagnostics-workflow.md)、[工程状态](engineering-status.json)。
旧553项全景见[29](29-20261023-performance-analysis.md)，B/C同内核对照见[30](30-20261023-focused-performance-analysis.md)，保留各自身份。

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

`serialize_cpu`闭环异步负载，C为客户端总在途数，K为连接数；三重复control中位：

| 证据/负载 | TCP QPS | SEND QPS | WRITE_IMM QPS | READ QPS |
|---|---:|---:|---:|---:|
| D、budget8、64B/C1/K1 | 16,495 | 46,297 | 38,615 | 37,397 |
| D、budget8、64B/C64/K4 | 166,098 | 73,317 | 115,427 | 111,466 |
| wire-after、2MiB/C1/K1 | 184.53 | 657.00 | 1,355.93 | 1,347.67 |

D小包C1预算8→64使SEND/WRITE/READ吞吐约下降48%/54%/42%；实际poll/turn也接近8/32/64。
K4 SEND提高约7.7%，但client CPU/RPC升约12%、P99未改善；WRITE/READ多数点退化，默认仍为8。
64KiB SEND/8有两轮server IO runqueue累计等待1.18–1.71秒，不能删除离群或把它当固定传输瓶颈。
wire前后URMA大包吞吐范围重叠，变化−0.22%至+0.27%，**未显示明确端到端收益**。

新2MiB app轮：URMA decode约128–151µs、handler区间73–75µs、encode104–105µs；
READ server write区间约383µs，WRITE约135µs，而client RTT接近，反映完成/ACK/源寿命边界不同。
阶段总体、父子区间、不同轮次不能相加为RTT；未知残差不能叫网络延迟，P99不相加，跨机monotonic不相减。

SEND仍约516数据WR/2MiB transport write、15.6 WR/post，批量与选择完成已经生效；逐片完成、交付和lease成本仍在。
普通对象物化/编码写入并未被零staging消除。TCP server大包minor fault约472万，URMA约数千；
无swap/reclaim主因证据，但PSI缺失、部分meminfo异常及未知libc符号保留，不据此更改allocator默认。

软件CQ event/arm=0仍伴随`ubase2-ceq-0`主机增量。缺JFC到IRQ/队列归属、UB端口计数和sendto栈/FD，
不直接关闭设备中断、SDK日志或并发恢复需要的锁。新大包没有PMU/BPF，不把旧全景结果贴到新制品。

旧54池数值支持注册/import复用，prepared4后续建链可到约0.67–0.72ms但预热在计时外。
新6条件的12端点`retire_completions=0`，6个server有20个notification-empty pending，
attempts与blocked约1.52万–1.63万，**不能通过持续短链资源验收**。
89bd已修源码中通知前置门槛阻止CQ/flush进度的问题；F.2正在验证，目标具体wait/errno/FD行为及修复效果尚未回传。

## 5. 新代码、验证与交付边界

| 改动 | 已完成工作 | 当前限制 |
|---|---|---|
| `Core::ProgressBatch` | 同owner turn减少重复releaseArmed RMW，保留跨线程发布、最终acquire/recheck和重入 | 独立单次API有额外分支/调用成本；局部ns微基准不推导目标RPC收益 |
| movable RX链 | 同一次deliver合并已ready连续片，≤16节点立即交付，不等待下一poll | 每片lease/WR仍存在；普通不可移动read保留复制合同 |
| Native退役 | 先有界ACK再推进CQ/flush，最终JFCE poll判空；9个新冷计数器 | 不把EAGAIN/EINTR当空，不提前释放DMA；目标新结果尚未回传 |
| OS终端 | core512与网络1024身份独立预算，按有效流量Top16，显式保留省略/unknown | 真正身份上限溢出仍partial；旧打印不回写，补打印原件即可 |
| 独立SDK | core静态、native静态/共享、安装迁移和外部消费者 | Linux C++20，同ABI工具链；没有通用C ABI、Redis互通或独立仓库发布 |

最终组合树的构建、C++程序、TCP功能、无设备握手、Python、独立SDK及文档验证见
[总清单](validation/20261023-modular-optimization.json)。专项含Core/adapter sanitizer、退役故障变异和并发通知回归，
分别见[owner/RX证据](validation/20261023-owner-rx-optimization.json)、[退役证据](validation/20261023-retirement-progress.json)。
只报告本地验证范围，不宣称目标DMA、SDK故障恢复、持续短链长稳或性能收益。

设计/修改说明：[14章](14-v2-transport-and-validation.md)、[15章](15-process-pool-and-short-connections.md)；
通用适配六合同：[27章](27-reusable-urma-adapter-design.md)；实际源码包、安装SDK与接口：[32章](32-independent-urma-sdk.md)。
编解码、零拷贝和普通对象物化的区别继续按第3节，不改变北向IDL工作量取得表面收益。

## 6. 下一步

继续已启动的19章F.2：48 control对照、构建部署31功能、6退役专项及80个hotpath+large定向，不重复启动。
结束后再按F.1核验独立reporter并补D末23轮/before12轮OS；8条meminfo已有，不再重复打印。
F.3先核对新轮内存环境是否一致，必要时只读取zone水位/保留参数；当前状态不能代替历史窗口。
打印和RPC成功不等于退役归零，按快照stage判断server最终回收与client最后连接。
不重跑D90/全景553；组合补丁结果只评价组合，需要单项归因再做同源单项构建消融。
默认8、SDK锁/IRQ、allocator不同时调整。后续CEQ/栈/FD/allocator专项分别补证据；跨负载广覆盖和长稳在候选稳定后进行。

1256的范围、原始内存与内核参考见[31.7](31-20261023-poll-wire-retirement-analysis.md#317-1256补充旧os重复打印与内存状态变化)及
[补充证据](evidence/20261023-os-supplement-1256.json)。本轮仅分析、文档和离线复现检查，未重做89bd的运行时测试，未宣称新目标收益。
