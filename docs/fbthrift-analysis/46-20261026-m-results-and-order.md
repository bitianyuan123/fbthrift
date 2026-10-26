# M 实测：合批未命中、TCP 池缺页下降与 SDK order 绑定差异

2026-10-26。依据[1200-005](../../tmp_log/20261026/1200-005)与[1250-006](../../tmp_log/20261026/1250-006)。
前者完成新运行时31项功能和12次定点control；后者完成默认order的一次原语通信，显式order3绑定失败。
本章更新[45章](45-20261026-m-analysis-and-optimizations.md)中的待验证假设。
本章保存M当时结果；后续N已完成SDK18项及TCP两次record，见[47章](47-20261026-n-baseline-and-readout.md)。
当前仅按[19.N.2](19-performance-diagnostics-workflow.md#n-readout)补打印，不重复已完成负载。

## 1. 覆盖、身份与可比较范围

| 来源 | 本轮新增 | 完成度与边界 |
|---|---|---|
| 1200功能摘要 | 22+7+2=31项 | 三套均passed、传输校验valid、无缺项；回传是套件摘要，没有31项逐次原件 |
| 1200 callback对照 | SEND64B/C64/K4，开/关各3次 | 6次业务/CPU/传输读数全部返回，打印无省略；错误、超时、取消均0 |
| 1200 TCP池对照 | TCP64KiB/C4/K1，关/16×128KiB各3次 | 6次业务/CPU/池读数全部返回，打印无省略；错误、超时、取消均0 |
| 1200文件开头 | 旧SDK首项失败记录 | 与上轮附件相同的执行身份，不重复计入新增实验 |
| 1250绑定诊断 | 2对实际执行 | 默认order成功，增加order3失败，第三配置未执行；不是18对基线完成 |

[RPC复算](evidence/20261026-m-runtime-results.json)与[SDK诊断复算](evidence/20261026-m-order-diagnostic.json)
保存逐条读数、行号、原件哈希与校验。RPC server checkout为`84c0d0c80e` clean，
server/client二进制SHA分别为`99d196e7c26d…`、`2e8fe1b2bac1…`；两组12次使用相同二进制。
client没有独立仓库身份，不能将部署文件等同于client checkout。
两端内核均为`6.6.0-666.0.7.138.oe2403sp3.aarch64+`，与K/L相同；L/M的boot ID也相同。
旧perf工具版本不能代替当前内核版本。M与L/K的二进制不同，不能跨轮计算某个补丁的独立收益。

两组均为闭环异步`serialize_cpu`、client 1 IO线程、server 1 IO线程与3 CPU线程，
预热2秒、测量15秒、排空上限5秒。C是总在途上限，K是连接数。
callback组固定adaptive/timer、min=max10µs、shared1、batch/signal16，实际URMA页型为hugetlb。
TCP组仅切换client请求编码池，池并非URMA注册内存；URMA相关模板参数不说明TCP使用URMA轮询。

## 2. 性能结果与机制命中

以下每列独立取3次中位，范围及逐次值保存在复算证据；P99为直方图桶上界。
max列是“每次运行最大值的中位”，不是三个运行的联合最大值。

| 指标 | callback关 | callback开 | TCP池关 | TCP池开 |
|---|---:|---:|---:|---:|
| QPS | 121436.27 | 120833.40 | 13968.20 | 13970.67 |
| 平均RTT，µs | 462.411 | 466.381 | 283.119 | 283.348 |
| P99上界，µs | 655.359 | 663.551 | 356.351 | 368.639 |
| 每次max中位，ms | 2.378 | 9.523 | 1.279 | 0.700 |
| client CPU/RPC，µs | 5.829925 | 5.835780 | 44.230552 | 46.672948 |
| client user/RPC，µs | 4.165819 | 4.143795 | 7.775882 | 7.405469 |
| client system/RPC，µs | 1.666142 | 1.691985 | 36.688758 | 38.789316 |
| client minor fault/约15秒资源窗 | 2 | 2 | 796178 | 728 |

### 2.1 callback开关没有命中这条RPC路径

三次开组双方合同flag均为1，传输汇总`callback_batch_writes`为`{"true":4}`、特征校验valid；每端4个连接的
`callback_batched_writes`均为0，字段没有缺失。client WR/post中位8.81377→8.85005，
server 13.98689→13.89254，没有形成期望的提交合并。
QPS−0.50%、平均RTT+0.86%、CPU/RPC+0.10%，主要范围重叠，不能称优化成功或显著退化。
开组有9.523/10.281ms最大RTT，关组范围2.202–5.199ms；保留此现象，但未命中的机制不能解释尾延迟差额。

实际控制流可以解释未命中。源码入口为[client完成与补发](../../thrift/benchmark/transport_lab/client.cpp)、
[RocketClient写队列](../../thrift/lib/cpp2/transport/rocket/client/RocketClient.cpp)、
[FlushManager](../../thrift/lib/cpp2/transport/rocket/flush/FlushManager.cpp)与
[Core回调范围](../../thrift/transport/urmalab/Core.cpp)：

```cpp
// 当前代码语义摘要，省略错误路径，不是新增API。
Core::progressWithCompletions() {
  defer = callbackBatchWrites;
  finish(); deliver();       // 只有此同步调用范围的Core::write能命中
  defer = previous;
  pump();
}
complete_rpc() {
  eventBase.runInLoop([...] { issue_next_request(); });
}
RocketClient::scheduleWrite() {
  flushManager.enqueueFlush(...);  // Rocket批量flush后才调用transport.writeChain
}
```

服务端响应还有CPU executor→IO EventBase交接。不能将`finish/deliver`的作用域延长到未来EventBase轮次，
否则会引入新的等待、重入和关闭顺序合同。当前保留通用Core显式合批能力，将Core与benchmark默认恢复false，
已有合批机制测试显式开启；[默认修改验证](validation/20261026-m-default-off.json)。
这不是对Rocket合批能力的否定，而是确认本次新增Core范围没有覆盖实际写入位置。

### 2.2 TCP池消除了大量缺页，但没有证明CPU或吞吐收益

开组每轮235100–240661个编码缓冲成功申请并全部归还，miss、oversized、metadata failure均0，
退出live为0，峰值5槽；每IO线程保留2MiB数据与8KiB槽内元数据，另有控制对象开销。
minor fault/RPC中位3.826914→0.003474，下降99.909%。这支持“请求编码输出缓冲复用能消除该条件的大量缺页”，
不能扩大为整个RPC零分配，或证明这些缺页全部来自某一个malloc调用栈。

QPS仅+0.018%，平均RTT+0.081%；CPU/RPC中位+5.52%，system/RPC+5.73%，且范围重叠。
TCP池开组CPU/RPC为37.939、46.845、46.673µs，低值那次有1421次非自愿切换，其他轮为5–21次。
不能只选37.939µs宣称节省CPU，也不能仅凭三个中位断言稳定回退。
缺页显著下降而system CPU仍高，本轮结果不支持“减少缺页足以解决当前主要CPU成本”的假设。
继续保留池为可选，默认关闭；不扩大16槽容量，不同时改glibc阈值或接收缓冲池。

## 3. 负载、时延与系统解释

| 层次 | 当前证据 | 可下结论及不能下的结论 |
|---|---|---|
| RPC排队与闭环补发 | callback组QPS×平均RTT约56，C上限64；TCP约3.95，C上限4 | 乘积是稳态近似，统计总体并不完全一致；可见补发/调度边界需要考虑，不能把64−56换算成等待耗时 |
| CPU | callback client约0.70核，TCP约0.54–0.65核 | 没有显示client全进程CPU饱和；不能推断server、单线程或内核局部路径不存在瓶颈 |
| 内存 | URMA copiedTX/RX、pool miss、credit stall均0；TCP池命中且fault下降 | 适配器复制与池命中计数有证据，避免的CPU成本尚未量化；对象物化、TCP RX分配及内核拷贝仍不在这些计数范围内 |
| 提交与完成 | SEND client约8.8 WR/post，server约13.9；空poll比例约98% | 不能等满batch16增加等待；空poll是策略工作量，不直接等于98% CPU浪费 |
| 系统调用与调度 | TCP system/RPC仍约31–39µs，切换次数存在波动 | 本轮没有同窗syscall/调用栈；网络、调度、映射释放等都需定向证据，不能从system占比指定一个根因 |
| 数据面原语 | SDK默认order单次64B SEND成功 | 只证明这一配置能通信；不能从RPC RTT减原语时延得到序列化或软件开销 |

本轮没有新增app span、PMU、record、BPF、设备端口流量或同业务窗server CPU。
因此无法给出可相加的RTT分解。当前可以明确的顺序仍为：

```text
client IO: issue/编码 → Rocket排队及flush → transport post/send
server IO: CQ/收包 → Rocket解析 → CPU队列
server CPU: 参数解码/业务/对象处理 → 响应编码 → reply queue
server IO: 响应封装/flush → transport post/send
client IO: CQ/收包 → 解析/完成 → 下一轮补发
```

`serialize_cpu`响应编码在[HandlerCallback::doResult](../../thrift/lib/cpp2/async/processor/HandlerCallback.h)
调用序列化函数时同步完成，再经[sendReply](../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp)
交接IO队列；不能把整个响应编码记到IO线程。CPU/fault每RPC使用近似资源窗与业务窗成功数归一化，
资源读取起止有微小偏移，逐次偏移保存在证据。
父子span、重叠的线程区间、不同run的采样权重均不能直接相加。先对TCP池两臂各补一次record，
同时读取该次QPS/CPU判断采样扰动；若系统调用类型仍不清楚，再各补一次BPF syscall计数/时长直方图。
syscall墙钟包含阻塞与调度，不当CPU时间相加；AArch64编号以目标架构解释。

## 4. SDK order差异：已定位到哪一层

1250第一步采用RC/CTP、64B、10000次、inline128及工具默认order，双端完成。
client原始表`t_avg=1.89us`、P99=2.03us、max=9.77us；这是一次工具统计，非RPC RTT或三次稳定基线。
第二步仅增加`--order_type 3`，并更换隔离端口，双端bind失败退出255；第三步未执行。
双方journal均包含：

```text
urma_tlv_ioctl: ioctl failed, ret=-1, errno=1, cmd=49, kdrv_err=0
udma_u_bind_jetty_ex: URMA command bind JETTY in export failed, ret=-1
```

对应[参考SDK命令定义](../../../umdk/src/urma/lib/urma/core/include/urma_cmd.h)及
[诊断源码记录](validation/20261026-m-order-diagnostic/README.md)。源码中49对应扩展bind命令；
`errno=1`为EPERM，不能直接解释为SSH用户没有权限，当前已经是root运行。
`kdrv_err=0`是参考SDK对特殊返回类型的布尔判定，不表示内核处理成功。
尚无目标驱动源码对应关系、内核错误分支与实际默认order证明，不能直接改驱动权限检查。

现在可以说：当前工具/环境对显式order3路径敏感，默认order的同类测试可通信。
不能说：所有OL通信都不可用；RPC Native明确配置OL却已完成本轮31功能及SEND对照，
它与perftest的资源创建、配置和库调用路径并不相同。RPC的order不随perftest降级。

已新增显式`--order-policy tool-default`正式基线合同。18项其他配置保持原样，
只省略order3；尤其第一项仍用inline0和原显式队列，先验证这个尚未测试的组合。
首项失败即停，不用inline128的成功冒充原参数通过。旧`explicit-ol`合同保留复现，
默认order成绩单独记录，不与旧OL计划混算，也不称其实际order等于RPC OL。

## 5. 工程处理与下一步

| 事项 | 本轮处理 | 原因/验收 |
|---|---|---|
| SDK基线一直被order3阻断 | 新增显式tool-default合同，首项验证原队列/inline0 | 已有单变量诊断支持；保留原合同、失败和实际参数，不自动fallback |
| Core同步回调合批 | 默认关闭，保留显式开关与机制测试 | RPC本轮未命中；不扩大到异步flush或增加凑批等待 |
| TCP TX池 | 保留可选，默认关闭，不扩大容量 | fault收益明确，但CPU/QPS收益未证实；峰值5远小于16槽 |
| 定点采集 | 同一TCP64KiB/C4/K1两臂，每层2次，最多10秒/端采样 | record优先；BPF仅在仍需区分syscall时追加，不启动全景 |
| RX池、全局allocator、busy/timer再调参 | 本轮不一起修改 | 没有新的归因证据；同时改会破坏本次可区分的假设 |
| Core独立bench、多源SG | 仍为独立工程项 | 原语、RPC与Core合同不同；此次绑定恢复和TX池对照不能代替它们 |

对通用适配方法的修正是具体的：先证明优化作用域能被应用的实际调用链触达；
再用命中计数验证机制；最后同时验证业务收益、CPU与资源成本。
“pool命中/缺页减少”是机制结果，“吞吐/CPU改善”是另一项结果；二者不能相互替代。
默认参数、显式参数与RPC生产参数也要分别记账，不能仅根据帮助选项或localhost成功推断双机配置合法。

[19.N](19-performance-diagnostics-workflow.md#n-next)提供串行一键脚本及有限打印。
下一步保留已经通过的84c RPC制品做定点采样，不为采样重新构建，也不重复M.1的31+12项。
本轮默认值调整在后续需要重建时生效；84c制品可显式设置callback0复现同等行为。
