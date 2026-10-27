# Y轮独立审阅：证据口径、描述符池与关闭顺序

2026-10-27。审阅对象为[59章](../59-20261027-y-dispatch-and-transport-cost.md)、
[当前状态](../CURRENT_STATE.md)和本轮Core/AsyncTransport修改。
审阅未修改生产代码；独立编译运行了旧Core的最小关闭反例，复核实现方保存的构建/测试日志。
目标机仍使用a8cb制品，以下本地修改和测试不是目标性能收益。

## 1. 数字、因果与分母

[Y证据](../evidence/20261027-y-results.json)支持20对完成：C256的2app＋2record、C64的4字节验证＋12control。
表格、分页和摘要完成度已核对。Top线程/符号明细限量不等于缺失self总分母；当前缺口是C64 EVB的app/record。

- C64 CPU→EVB的TCP/URMA吞吐中位改善98.89%/39.18%；EVB同方法下URMA吞吐低24.44%、平均RTT高20.29%、client CPU/RPC高21.76%。各列独立中位数与逐次配对差分开计算。
- C256同请求六段合计TCP/URMA为467.252/599.065µs；回复交接275.200/345.931µs不能解释为worker执行前排队，executor wait来自另一组样本。
- 四端record共29841样本；URMA client kernel21.78%、timerfd字面5.46%是本端事件self权重。未把children加和，也未用record权重乘独立control的CPU/RPC。
- C64 EVB对照包含分发、回复交接、IO竞争和批处理变化；不能把净差值全部归给回复队列，也不能拿C256 CPU场景的热点比例定量解释C64 EVB差距。

首轮发现的两处措辞已修正：`setMaxReadAtOnce(0)`仍受进入drive时队尾快照约束；
池满是`Status::Exhausted`/`writeErr`，没有新增等待式背压。
CURRENT_STATE尾部旧19.X指令与新19.Y重复的问题已修订；复核后操作为旧制品4对EVB定点和新制品47对，
没有再要求重跑本轮已完成的20对。

## 2. Part环容量证明

令`T=txSlots`、`R=retainedWriteSlots_`、`n=本次Part数`。

```cpp
// Core::acquireTx，包括process-pool模式：先占本连接freeTx配额。
live_local_tx_leases <= T;
// writeInput拒绝RX、foreign Resources、空lease；Lease移动转交所有权。
accepted_live_parts == R;
n <= T - R; // 除租约自身上界外，新增显式检查。
```

每个接受的Part对应一个不同的本地TX租约。成功完成只按operation的FIFO顺序归还整个operation的lease，
不会先释放某个后续operation的Part。因此存活Part在固定环中形成一个连续的环形区间，
`T-R`是尾部可用区间，`partTail+n`按T回绕不会覆盖在途Part。FIN持有单独TX租约，减少可用配额而不扩大Part需求。

`parts_`构造后不resize，Flight和SEND gather中的Part指针保持稳定。
完成路径先归还lease、减少R、退役operation，再调用用户回调；回调重入可以安全复用已退役区间。
close/uncertain停止新提交，未确认DMA的lease保持到provider退役，不能因失败回调已发出而重新借出。
这些约束同时覆盖private arena与process pool；进程注册内存共享不绕过本连接freeTx配额。

审阅入口：[Core::writeInput/finish/retire](../../../thrift/transport/urmalab/Core.cpp)、
[Operation/Part/Flight](../../../thrift/transport/urmalab/Core.h)。

## 3. Adapter暂存链与重入

`PendingWrite`持有固定节点池中的独立链；Lease搬入Core后仍保留空节点到`writeDone`，
因此`releaseIOBuf`/`writeStarting`重入不会覆盖外层尚在使用的链。
`writeDone`先清理节点和Pending，再调用用户成功/错误回调。

独立审阅发现并已修复一个失败窗口：fallback一次预留required个节点后，`acquireTx`可能部分失败。
若先调用`releaseIOBuf`，回调释放原输入并重入写时，真实TX虽已可用，外层空节点却仍占满暂存池，导致误拒绝。
当前失败顺序为：

```cpp
releasePending(pending);        // 归还部分lease及全部预留节点。
release->releaseIOBuf(input);   // 允许释放输入后重入新写。
reject(callback, Exhausted);   // 保持先releaseIOBuf、后外层writeErr。
```

新增`partialStagingFailureReleasesReservationsBeforeUserReentry`在SEND/WRITE_IMM/READ下验证：
外层仅借到1个TX后失败，释放占用后内层立即使用全部8个TX/节点，成功且字节正确。
成功路径另有三层嵌套、registered/staging、Starting/Release回调、128轮复用覆盖。
bulk成功测试使用graceful关闭，避免把正常测试资源故意留在quarantine中。

入口：[writeChain/releasePending](../../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)、
[adapter回归](../../../thrift/transport/urmalab/tests/AsyncTransportTest.cpp)。

## 4. 旧bulk关闭反例的独立身份与修复

旧实现基于`86958db08d0df4a251a257a391309b07acd9ee14`。
独立比对确认：临时旧Core.h、ArenaMemory和ProcessMemoryPool与该HEAD相同；
旧Core.cpp剥除仅用于定位的`fprintf`后与HEAD相同。
[旧文件身份](20261027-y-transport/baseline-identity.json)和[最小反例](20261027-y-transport/BulkCloseReproduction.cpp)已保存。

最小条件是`Config{4,4,64,8}`、WRITE_IMM或READ、没有任何业务写、仅左端`reverseCq=true`，
两端drain后交错3轮progress。旧实现输出：

```text
QUIESCED观察时：state=Draining peerFin=0 peerStop=0 offset=0 receiveOffset=0
WRITE_IMM: left=Failed right=Draining leftErrors=1 rightErrors=0
READ:      left=Failed right=Draining leftErrors=1 rightErrors=0
```

故障是QUIESCED先于已经发送的STOP被软件观察，触发旧`!peerStop_`检查；
与业务量、Part环和描述符优化无关。不是通过改变压力test配置或清空CQ掩盖失败。

新实现只暂存一个提前QUIESCED的offset；匹配STOP出现前不调用provider的`peerQuiesced()`，
也不据此授权内存退役。匹配后才确认静默并推进关闭。
重复QUIESCED、重复STOP、offset不一致及未发送本端STOP的QUIESCED仍失败。
[当前最小反例结果](20261027-y-transport/current-minimal-close.log)为两种模式双端Closed、协议错误0；
新增正反例另覆盖budget1/64及提前通知不能授权retire。

这是确定性软件provider的正确性反例，不证明本轮硬件出现了相同CQ顺序，也不能解释SEND性能差距。

## 5. 构造分配探针的口径

独立读取[探针源码](20261027-y-transport/StorageBudgetProbe.cpp)、编译参数及
[旧](20261027-y-transport/storage-baseline.jsonl)/[新](20261027-y-transport/storage-current.jsonl)输出。
maxWrites512行复算如下：

```python
old = 47_481_744 + 23_797_232
new =    706_872 +  2_535_736
(old / 2**20, new / 2**20)       # 67.9769287, 3.0923920 MiB/连接
(old - new) / 2**20              # 64.8845367 MiB/连接
4 * (old - new) / 2**20          # 259.5381469 MiB，4连接线性估计
```

探针使用x86_64、txSlots/rxSlots/maxParts1040、slotBytes64、gather8、fake provider。
只拦截当前线程普通`new/new[]`调用，不是全部内存分配器、mmap、posix_memalign、后台线程或native provider的总账。
它记录构造分配请求，不减去构造过程中已释放的请求，也不等于allocator retained或RSS。
目标场景slotBytes8192和注册arena预算另计；不能宣称目标连接总内存从68MiB降到3MiB。

## 6. 本地检查与结论

已复核日志：Core release五套ctest通过，Core/native ASAN＋UBSAN七套通过；
adapter release和ASAN＋UBSAN均报告43场景通过。
新增Core压力覆盖非二次幂容量、混合Part数、环跨尾、乱序CQ、批量/选择性完成、三种传输和uncertain退役；
关闭反例保留，未通过禁用reverseCq规避。
完整RPC主树构建/集成状态以[整合验证](20261027-y-integration.json)为准，不能用本文件代替目标验收。

截至本次源码审阅，未发现仍未处理的Part容量、指针寿命、重入或早QUIESCED阻断问题。
已发现的失败预留窗口和旧bulk关闭问题已修复并补回归。
尚未验证的是目标aarch64下RSS、吞吐、CPU、尾延迟及最终制品功能/性能，不把本地正确性通过写成性能基线通过。

本次审阅对应的生产文件SHA256：

```text
Core.cpp              b05f33f8331cc363480dd42a5e71958ced2a7a0f28151bb9de626437a7410c1a
Core.h                007f434d24962d052c12d969b1898f1c809e2e112dbd81e413accec63e181251
UrmaAsyncTransport.cpp 7ecfe8c80200fc781a4994eeedb9c38e023c9bcdc78ea3f3659bf9751f8911fb
UrmaAsyncTransport.h   617c8280c1288df99c34dc582b82ea7d47f6b3a03bc8a21a95ac072b7a3a4d45
```
