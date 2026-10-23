# 当前工程与性能状态

核对日期：2026-10-23，Asia/Shanghai。分支：`dev/urma-two-host-perf-20261021`。
本轮修改基于 `552323e72a`（用户提交四份新日志）；目标 B/C checkout 为 `58e4302bb4`。
源码 HEAD 不等于二进制身份：B 安装制品仍旧，C 构建后已改变。两端 SHA256、内核/boot ID及逐轮结果见[30 章](30-20261023-focused-performance-analysis.md)。

**A–C 完成，D 的轮询预算 8/32/64 正在执行。**
[0906](../../tmp_log/20261023/0906-003)补齐旧全景54池数值、16条件扩展record和六层936端点身份；
[0921](../../tmp_log/20261023/0921-004)旧制品36 control；[0925](../../tmp_log/20261023/0925-005)新构建31功能；
[0949](../../tmp_log/20261023/0949-006)新制品60+20定向，全部完成、打印成功。
先前“池只有状态”“IRQ仍partial”“Completion scratch/IOBuf合槽未目标验证”已过时。
B/C在相同内核和boot实例下比较，小包C1有1%–4%吞吐改善；小包K4 SEND基本不变，64KiB WRITE/READ变化仍在波动内。
大包C有三重复，但B无同批三重复，不宣称大包前后收益。

本轮进一步实现固定宽wire整数读写、Native退役阶段/失败重试计数，修正池报告`HugetlbPages`字段，
增加六条件短链复测入口。[本地验证](validation/20261023-focused-optimization.json)与C制品分开记账；
**这些新修改尚未在ARM/UB执行，不宣称目标收益。** 不主动更新D的目标checkout、agent或二进制。
IRQ已有效并发现大量`ubase2-ceq-0`增量；软件CQ event为0不能推出无设备中断。
池注册/import复用有数值支持，短链末态16个quarantined窗口仍需区分SDK退役与外部引用寿命。

入口：[当前分析](30-20261023-focused-performance-analysis.md)、[下一步指南](19-performance-diagnostics-workflow.md)、
[结构化证据](evidence/20261023-focused-summary.json)、[工程状态](engineering-status.json)。
[29章](29-20261023-performance-analysis.md)保留旧553项全景，不能将其PMU/BPF直接归到新制品。
测试环境只允许文件传入，证据继续以终端打印回传；D结果不在已收到四份文件中。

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

`serialize_cpu`、adaptive/timer、batch16/signal16、control三重复中位：

| 条件 | TCP QPS / avg µs | SEND | WRITE_IMM | READ |
|---|---:|---:|---:|---:|
| 64 B / C1 / K1 | 17,581 / 56.51 | 46,326 / 20.28 | 38,918 / 23.68 | 37,272 / 24.75 |
| 64 KiB / C4 / K1 | 13,803 / 285.87 | 25,582 / 143.42 | 49,750 / 67.32 | 57,507 / 61.83 |
| 64 B / C64 / K4 | 168,321 / 348.60 | 73,151 / 818.50 | 114,996 / 491.14 | 111,484 / 512.25 |
| 2 MiB / C1 / K1 | 186 / 5385.87 | 657 / 1476.10 | 1359 / 733.66 | 1344 / 741.71 |

C 是总在途上限，不乘K。K4 SEND仅为TCP约43.5%吞吐，executor wait/run仍仅微秒量级；
不能把长processor区间全部归到业务计算，也没有持续worker/IO满核、CPU runqueue拥塞的证据。
D正检查推进预算，25µs时间上限仍约束每turn工作，不能只看次数参数。

SEND 2MiB约516WR/transport write、15.6WR/post，选择性完成已生效；逐片解析和lease/元数据成本仍放大。
`get64`在新record中client5.53%、server3.79%，本轮据此优化固定宽字段访问，线协议不变。
普通对象解码/序列化写入、TCP复制/触页仍存在；unknown libc地址不能直接写成memcpy。
TCP2MiB server三重复minor fault中位约475万；allocator单变量验收仍待做。

B/C control共168端点IRQ有效。64KiB WRITE/READ每端主机窗口约18.5秒，`ubase2-ceq-0`各有约280万–294万计数；
这是主机行级证据，尚无JFC/进程归属，不能据此关闭中断。TCP64KiB主机softirq CPU server/client中位17.55/11.79秒，
URMA约0.39–0.44/0.21–0.23秒；不能把含其他业务的全CPU主机计数直接加到RPC CPU/RPC。
未见swap/直接回收/kswapd/allocstall主因。PSI、UB端口计数及部分libc符号仍缺失。

旧54池数值：private C1建链均值235–256ms，process C1约5.2ms，prepared4后续轮约0.67–0.72ms；
预热在setup计时之外。共享池context=1，SEND注册1/bulk注册2，bulk20连接仅一次成功import、19次缓存命中。
churn C4最后receive_windows_in_use20、quarantined16，不证明永久泄漏，也不能验收持续短链稳定。
退役成功后外部引用也可保持窗口，必须结合新pending/completion计数再定位。

各层观察窗分开，P99不相加，跨机monotonic不相减，10秒perf/BPF不除以15秒独立RPC数。

## 5. 已验收补丁与本轮新改动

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

本轮追加wire `get/put32/64`的固定宽`memcpy`与字节序转换，保持不对齐、别名与网络字节不变；
新增Native冷路径退役阶段gauge/blocked累计计数，不放宽任何DMA释放条件，也不增加poll锁。
池报告读取正确`HugetlbPages`，新`retirement_workflow.py`只选6个K4共享池churn场景，默认生成、显式执行。
本轮11个集成C++程序、TCP15项、无设备建链6项及Python376项通过；Core Release5/5、ASan/UBSan7/7，
Native专项Release及ASan/UBSan各2/2（故意保留SDK资源的末例关闭leak检查）。
详见[新记录](validation/20261023-focused-optimization.json)，前述356项等数量属于上一提交验证。

## 6. 下一步

D结束后先读取其真实输出和结束标记，不重复A–C，不提前切默认预算。
按19章E保留当前大包12个control，再构建/部署、31功能，之后20个大包定向及6个短链原因实验。
CEQ归因、SDK日志用户栈/FD、unknown libc符号分别补证据；不因spinlock热点而绕过SDK后台恢复同步。
不需要每次重采553项；局部收益确认及功能通过后再安排一次版本级广覆盖回归。

当前流程、通用适配边界和方法仍见[26](26-current-flow-and-load-model.md)、[27](27-reusable-urma-adapter-design.md)、[28](28-app-on-urma-performance-method.md)。
通用库尚未新发布，目标长稳/故障合同仍需专门验证。
