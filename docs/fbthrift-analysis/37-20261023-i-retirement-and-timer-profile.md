# 37. I轮：退役收尾缩短，短周期timer的系统调用成本得到采样支持

输入：[1619-017](../../tmp_log/20261023/1619-017)，487行、257165字节。日志入库基点`f970a1e87c`；本轮只读取终端，没有连接、部署或运行目标机。上一轮control在[36章](36-20261023-h-retirement-and-idle-cap.md)，原始证据不覆盖。

## 37.1 采集是否完整

`/home/bty/fbthrift_diag/retire-progress-profile-SXWBwrgA`完成31功能、6退役、2 record，共39次新执行，486行有完成标记。31功能由22个v2、7个v3、2个大包组成。六项退役的12个端点全部通过独立资源验收；两项record的4个端点capture、decode和线程覆盖全部valid。没有新的control、app、perf-stat、BPF或OS全表。

server checkout为`219f6fa14bc7c643be26e084eda740ed17e7df4c`且clean，server SHA256为`2ac900141ec87134d93efb4b9232a016fdaf450cf435a51540eff7198b94cd48`，client为`d9855c7ff84f85e68598950f03c906ce4c92878312d2e09adcb9d6aa401e6b11`。退役和profile身份一致，无缺失；client没有独立仓库记录。构建`--jobs 128`是编译并发，不是RPC线程数。两端运行内核均打印`6.6.0-666.0.7.138.oe2403sp3.aarch64+`，perf工具版本不同，分别保留在证据中。

record解码约1.00–1.16秒，原始表无截断、无报告的lost；终端分页完成2/2，remaining=0。Top8符号×Top4线程仍省略了36个TID的符号明细（跨4个端点采样累计，不按self/children重复计数）；选中线程内两类表另省略3808条符号行。不同采样的TID不能合并成独立线程总数。没有打印调用链，部分符号仍是DSO偏移。**本轮预定采集与打印完成，不代表所有CPU路径已精确归因。** [采样证据](evidence/20261023-i-record.json)、[复现与边界](validation/20261023-i-record/README.md)

## 37.2 退役：等待减少，通知工作量仍在

六条件为4连接×5轮；每个端点均有20次完成、20次通知FD最终判空。在用连接、TX槽、RX窗口、两类隔离资源、import active refs及待退役计数均为0；wait/notify错误和异步故障为0。client有`after_retirement_wait`和`status=complete`，不是仅从退出码推断。

| 模式 / round间隔 | H client收尾，ms | I client收尾，ms | 等待下降 | I server/client wait调用 |
|---|---:|---:|---:|---:|
| SEND / 0ms | 573.646 | 30.506 | 94.68% | 77089 / 77078 |
| READ / 0ms | 1026.474 | 45.320 | 95.58% | 134753 / 134756 |
| WRITE / 0ms | 976.938 | 45.267 | 95.37% | 128475 / 128469 |
| SEND / 20ms | 566.446 | 30.542 | 94.61% | 75672 / 75674 |
| READ / 20ms | 1042.152 | 46.342 | 95.55% | 133787 / 133782 |
| WRITE / 20ms | 988.402 | 45.285 | 95.42% | 129630 / 129633 |

这是所有worker结束后的**剩余退役观察时间**，不是RPC RTT、逐连接关闭时间或全部退役CPU。H/I不同制品顺序运行，不能把每项差值视为重复的孤立消融；但“真实通知处理有进展时取消固定2ms退避”的实现与等待量级变化一致。通知数逐端变化仅约−0.87%至+2.08%，`wait_events == wait_calls`仍为1条/调用。新调度缩短了排空间隔，没有删除SDK调用和ACK成本；本轮没有该退役窗口的CPU读数，不声称CPU减少。[退役证据](evidence/20261023-i-retirement.json)

```cpp
// Core.cpp / RetirementService：已在I目标制品验收。
while (turn_calls < 32 && elapsed_between_calls < 250us) {
  entry = next_eligible_entry(cursor); // 跨turn保留cursor
  result = retireResources(entry, &made_progress);
  if (result == done) release_entry();
  else entry.retry_after = made_progress ? now : now + 2ms;
}
// NativeProvider：每次wait先确认FD有POLLIN，ACK真实通知，推进CQ/flush。
// 最终独立判空 + peer静默 + DMA完成 + 最后lease，仍是销毁前提。
```

预算在provider调用之间检查，不中断单次SDK调用。短时间集中处理仍可能与业务争CPU或SDK锁，六项有限测试不替代长时间连接抖动/并行业务验收。

## 37.3 通知来源：运行参数已确认，SDK路径仍有边界

67、71行探针确认两端`cdma`和`udma`的`jfc_arm_mode=0`。逐模块srcversion与加载GNU build-id note的SHA256在两端相同；探针没有修改参数。note的SHA256不是ELF Build ID，也不是整个模块文件哈希。

本地参考驱动的0值对应always-armed分支，这与“不主动arm仍有大量通知”相容。但相同运行参数/模块指纹不证明它与本地参考源码逐字匹配，也不证明两个已加载模块都承载本连接的实际路径。不能把策略`arms=0`写成设备IRQ为0。

源码审查发现`urma_create_jfc`和bonding的部分路径允许`jfce=nullptr`，内核通知处理会跳过没有JFCE的用户事件队列。这是可以继续实现的**每JFC可选无用户通知通道**方向，不是“URMA完全没有该能力”。但公共头把该字段标为Required，当前provider创建/退役路径也依赖JFCE；需要显式能力验收、拒绝event fallback、处理无FD的退役证明。即使成功，也不能称硬件IRQ关闭。参考physical wait支持批16，而bonding固定请求1；应用直接读取子FD会绕开虚实映射与ACK归属，不能作为安全替代。[源码审查与实现前提](validation/20261023-i-retirement/README.md)

本轮不修改共享主机驱动全局参数、不删除ACK、不把未确认的null-JFCE设为默认。先单独验证timer改动，以免两个不同机制混在同一对照。

## 37.4 CPU热点与时延：哪些得到证实，哪些仍未知

两项都为SEND、`serialize_cpu`、64B、闭环异步C64/K4，adaptive/timer、min10µs，cap分别1ms和10µs；batch/signal16、turn8次/25µs、spin50/8µs保持。每项2秒warmup、15秒measure，perf为99Hz `cycles:P`、DWARF8192、10秒采样，summary解码、不展开inline。两组同I制品。

下列是端点perf事件权重下的self百分比，**不是CPU占用率或每RPC耗时**；分母没有重新归一到Top8。

| 路径 | client 1ms | client 10µs | 解释 |
|---|---:|---:|---|
| `el0_svc` | 3.43% / 15样本 | 7.45% / 50样本 | 系统调用入口，多种syscall共用 |
| `do_timerfd_settime.part.0` | 2.78% / 12 | 4.01% / 31 | 定时器设置路径确实被采到 |
| `bondp_poll_jfc` | 3.38% | 2.63% | 占比变化不等于绝对CPU成本下降 |
| 两个vdso偏移合计 | 7.78% | 7.45% | 地址未解析，不按函数名强行归因 |

10µs client还见`skb_queue_tail`2.54%/9样本、`pthread_spin_lock`2.28%/18、`fput`2.01%/16；缺调用链不能直接命名为SDK日志、指定某把锁或断言可删除。server `el0_svc`3.34%→3.80%；1ms组还见`eventfd_read`1.70%、`__wake_up_common_lock`2.03%。server某函数未进Top8不等于没有该路径。

client主IO线程权重99.90%→99.94%，server IO约64.89%→65.85%；CPU worker仍见`ThrottledLifoSem`、RequestContext、任务队列和元数据包装。退休线程的0.00%是打印精度，不是零工作证明。当前稳态采样没有转为退休线程主导。children祖先权重重叠，不能相加或与self重复累计。

H是最近无profiler的吞吐对照：1ms→10µs QPS75,631.8→114,114.9（+50.88%），RTT均值790.359→504.798µs，P99桶1081.343→679.935µs；client近似业务窗CPU/RPC5.068→6.586µs，system部分1.278→2.653µs。I支持“短周期timer带来系统调用成本”这一机制，不把I权重乘H的CPU秒数，不据此声称系统态增加全部来自timerfd。

```text
一次RPC的时延区间（不能用下面箭头长度当作可相加测量值）：
client encode/post → 完成发现与链路 → server Rocket parse
 → RequestPile/CPU worker → decode/handler/encode
 → server EventBase/write → 完成发现与链路 → client parse/complete

timer迟到 = owner drive入口时间 − 本连接timer deadline
          = 内核通知/调度 + EventBase其他工作 + 已到期连接派发等待
```

I没有新app区间、同步网络时钟或每WR post→CQE样本；完整RTT仍不能细分为单独链路、DMA和调度数值。F.2的2MiB decode/handler/encode及OS内存结论保留在[流程26](26-current-flow-and-load-model.md)，不是本轮小包阶段拆解。I没有新的主机PSI、UB端口/IRQ归属、allocator栈，不补造“无内存/IO压力”。

## 37.5 工程：同EventBase合并timer，保留每连接策略

I运行制品仍为每连接timerfd。本轮增加`PollingConfig::sharedPollTimer`与benchmark开关`--urma_shared_poll_timer=1`；默认false保留原实现，便于同制品0/1对照。共享范围是EventBase，不是整个进程、共享JFC或共享注册池。

```cpp
// 语义伪代码，细节以 SharedPollTimer/UrmaAsyncTransport 实现为准。
connection.schedule(deadline):
  owner_timer.update(connection.preallocated_node, deadline);
  if (need_earlier_deadline_or_no_timer)
    timerfd_settime(owner_timer.fd, absolute_earliest_deadline);

owner_timer.ready():
  read_timerfd_once();
  dispatch_due_connections_with_original_deadlines();
  // 每个连接仍自行执行有界Core::progress和PollingPolicy。
  arm_next_deadline_if_needed();

connection.cancel_or_close_or_detach():
  remove_node_and_pending_callback(); // 取消后不得触及已销毁transport
```

每连接节点在建链时分配，侵入式有序树更新为O(log K)，K是本EventBase已安排timer的连接数；schedule/cancel/dispatch不临时注册内存、不按次堆分配。定时器处理必须容许回调销毁自身或其他到期连接，不能用失效指针遍历；detach必须取消旧owner安排，attach在新owner重新建立联系。共享不允许丢掉更早deadline，也不主动提前未到期连接去轮询。每次FD回调固定cutoff、最多派发16个连接，剩余已到期节点安排立即到期的下一次通知；每连接预算保留，但16个连接的处理仍可能影响其他事件，不是整个回调25µs的硬上限。

取消只撤节点，通常不立即disarm；允许保留更早的内核deadline，最多引来一次无到期节点的stale wake，随后按剩余最早deadline重设。这样避免每次local work都形成disarm/arm系统调用对。最后一个连接释放时关闭共享FD；更早新deadline仍立即重设。这是本轮共享timer实现的一部分，0/1对照不能继续拆分成“共享FD”与“延迟取消”的各自独立收益。

收益目标是让近邻deadline共用物理`timerfd_settime/read`，不是取消timer或增加busy预算。单连接或到期时间分散时可能无收益，数据结构和派发有自己的成本，硬件收益须由J决定。计数必须区分逻辑timer请求与实际FD操作，且不能把同一owner累计值复制到四连接后再求和。

本地软件验证与源码哈希见[集成清单](validation/20261023-i-integration.json)。本轮新共享timer尚无目标结果；I通过的是前轮时钟复用和退役调度。独立core/native SDK不包含Folly timer实现；新PollingConfig布局仍要求使用相关C++接口的消费者重编译，不承诺旧二进制ABI。

## 37.6 下一步：37次执行，只回传对照所需摘要

[19章J](19-performance-diagnostics-workflow.md)安排31功能（显式shared=1）后，同一新制品固定min=max10µs，只变shared=0/1，各3轮control，共37次。只打印identity/cpu/transport/threads；不再执行I两项record、六项已通过的退役或全景OS/BPF。

同时判断QPS、RTT/P99/max、client近似同窗CPU/RPC、两端生命周期CPU、实际timer操作、逻辑请求/迟到。物理调用减少但吞吐/CPU变差应保留失败结果，不自动启用默认。若对照仍有无法解释的差额，再围绕单一候选采栈或syscall计数；无需预先重跑完整profiling矩阵。

通用经验是“同一调度owner可合并唤醒，连接协议状态仍独立”。它可用于Redis或其他有清晰连接抽象的应用，但绑定EventBase的实现不能直接塞进无Folly的C++ core，更不能把C ABI、Redis对象寿命、fork及事件循环桥接省略。[方法28](28-app-on-urma-performance-method.md)、[SDK复审33](33-generic-sdk-redis-review.md)
