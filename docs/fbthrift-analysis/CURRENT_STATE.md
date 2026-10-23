# 当前工程与性能状态

核对日期：2026-10-23，Asia/Shanghai。分支：`dev/urma-two-host-perf-20261021`。
本轮修改基于 `6429b2107b`（用户提交新日志）；目标采集记录 server checkout `3626c9fe2c`、clean。
源码 HEAD 不等于二进制构建身份；两端 SHA256、内核与数据边界见[29 章](29-20261023-performance-analysis.md)。

**当前全景553项已完成，可以转向定向优化。**
[0837](../../tmp_log/20261023/0837-001)是执行，[0840](../../tmp_log/20261023/0840-002)是同一目录的打印，不能算两次实验。
31功能、54池实验、78条件×六层全部通过；record156端点解码有效，两个BPF层312端点工具有效。
先前“客户端BPF缺失”“新结果未回传”“当前仅改文档”不再适用。
54池实验仍只有状态回传、数值需只读打印；IRQ仍partial、PSI不存在、部分libc地址未解析，UB端口/严格同窗分项仍缺失。

本轮新增 Core 完成数组复用（重入独立scratch）、IOBuf元数据合槽、ARM64 IRQ `Err` 解析、六层制品身份打印，
以及只读补打印/定向实验工具。实现与本地验证见[记录](validation/20261023-targeted-optimization.json)，
**新修改尚未在ARM/UB测量，不能用0837/0840声明其收益。**
前版getter扫描已退出当前打印Top、非event策略的CQ arm/event为0，是机制观察；
跨日内核和二进制同时改变，吞吐涨幅不全归因代码。

入口：[当前分析](29-20261023-performance-analysis.md)、[一键指南A–D](19-performance-diagnostics-workflow.md)、
[结构化证据](evidence/20261023-performance-summary.json)、[工程状态](engineering-status.json)。
历史25章保留旧样本，不覆盖其测量值。测试环境只能传入文件，证据以终端打印回传。
开发端没有运行新的ARM/UB负载，不主动更新正在运行的目标checkout。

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

## 4. 本轮性能与系统认识

`serialize_cpu`、adaptive/timer、batch16/signal16、control单次15秒：

| 条件 | TCP QPS / avg µs | SEND | WRITE_IMM | READ |
|---|---:|---:|---:|---:|
| 64 KiB / C4 / K1 | 13,441 / 293.41 | 25,118 / 146.07 | 50,237 / 67.09 | 58,264 / 61.42 |
| 64 B / C64 / K4 | 166,859 / 351.77 | 72,779 / 821.68 | 114,477 / 491.49 | 110,101 / 516.48 |
| 2 MiB / C1 / K1 | 186 / 5388.43 | 656 / 1474.01 | 1359 / 733.58 | 1355 / 735.85 |

64 KiB WRITE/READ明显高于TCP；小包K4仍落后TCP；2MiB没有同步改善。
C是总在途上限，不乘连接数K。小包SEND进程平均核数不高，不能继续说单IO线程持续满核；
应检查推进等待、EventBase周转与回调/批量时机。executor wait/run只是微秒量级，未证明CPU worker池饱和。

空poll占比高，Core::progress与SDK poll进入Top；默认每turn8次、25µs预算可能带来频繁EventBase周转。
高频sendto/getpid/gettid有SDK syslog候选，需同一进程的用户栈和fd证据确认，不能直接归为数据TCP或通知。
TCP echo_evb的链长/capacity扫描属于TCP路径，不能改URMA适配器来消除；业务长度校验不能删除。
TCP2MiB仍有约474.7万次server minor fault与内核复制热点；allocator阈值只是待验证机制，不先全局改默认。

未见本轮swap、直接回收/kswapd、allocstall压力。HugeTLB不在普通RSS/PSS内，2MiB SEND每端70MiB、WRITE/READ每端130MiB。
主机IP接口不是UB端口计数，软件CQ事件不是IRQ数；不能据现有数据宣称内存带宽、UB链路饱和或无IRQ开销。
每层观察窗与总体不同，P99不相加，跨机monotonic不相减，10秒perf/BPF不除以15秒独立RPC数。

## 5. 本轮改动与正确性边界

1. `Core::progress`：16项完成数组在每个Core冷初始化，普通空poll不反复清零；重入使用独立栈数组，避免覆盖外层未处理CQE。
   本地FakeProvider每次空progress少约9–11ns，仅为x86软件循环结果；0预算路径有小额守护开销，记录未隐藏。
2. `MetadataPool`：lease holder和PMR storage共用槽，每个IOBuf减少一组位图申请/释放。
   data-free不发布槽；最后PMR deallocate才可复用，原node/clone寿命、跨线程原子和pool强引用保留。
   注册payload、协议和batch/signal策略不变，使用有界冷内存换取热路径操作减少。
3. 采集与分析：ARM64 `Err` 标量解析，partial/error原因保留；旧partial不补判有效；identity读全六层。
   `saved_supplement.py`只读池数值/IRQ原因；`focused_workflow.py`从原计划精确选点、校验业务合同并串行运行/分析/打印。
4. 不改默认busy/adaptive、不删release原子或SDK锁、不取消批尾signal、不省略READ寿命条件。
   具体未改原因与试验见29章；未知libc符号、SDK高频日志和Folly缓存问题先补明确归属。

构建13目标、11个集成C++程序、TCP15项、无设备建链6项、本地Python356项通过。
Core独立Release5/5、ASan/UBSan7/7；适配器17场景Release及ASan/UBSan通过，均有负向变异检验。
Folly依赖并非全库sanitizer插桩；软件测试不替代设备DMA/错误完成/长稳验证。
[设计增补14.9](14-v2-transport-and-validation.md#149-20261023-空轮询与-iobuf-元数据)、[验证清单](validation/20261023-targeted-optimization.json)。

## 6. 下一步

按19章A只读补打印，不重复全量。新代码在同内核/SDK上先保留旧二进制control三重复，再构建部署、31功能和12重点条件。
新版本默认control3次、app/record各1次，共60轮，业务窗口下界17分钟；large显式增加4条件。
轮询8/32/64、IO线程1/2、allocator分别作单变量实验，不同时改内核/协议/工作量。
BPF只对具体问题使用：其本轮QPS差值中位约−6.6%，不能替代无采样control。
通过定向验收后才安排版本级全矩阵回归，或在协议/SDK/内核/拓扑大改时重建全景。

当前流程、通用适配边界和方法论仍见[26](26-current-flow-and-load-model.md)、[27](27-reusable-urma-adapter-design.md)、[28](28-app-on-urma-performance-method.md)。
通用库是设计方案，尚未新发布；SDK选择性完成、长期计数及故障合同仍需要匹配目标版本的验证，不能用此次553状态替代完整能力矩阵。
