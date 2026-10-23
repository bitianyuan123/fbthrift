# 35. G轮实测：服务端退役完成，busy提高吞吐但增加CPU

后续H已完成双端退役终态与10µs cap对照，当前结论见[36章](36-20261023-h-retirement-and-idle-cap.md)；本章保留G当时的证据和不确定项。

输入：[1500-015](../../tmp_log/20261023/1500-015)，867KiB、1681行；日志入库基点`1a0c10d9dc`。本轮只分析返回终端，未连接目标、部署或启动负载。证据分别保存在[退役](evidence/20261023-g-retirement.json)、[六轮timer对照](evidence/20261023-g-timer.json)、[七项旧record](evidence/20261023-g-record.json)。[34章](34-20261023-f2-performance-and-next.md)保留上一批F.2，不把G.2补打印算新实验。

## 35.1 执行与身份

| 步骤 | 目录 | 结果 |
|---|---|---|
| G.1构建/功能 | `retire-notify-VxaK9eoc/functional` | 31通过，22v2+7v3+2大包；行68–71 |
| G.1退役 | 同根`retirement` | 六条件RPC/采集/身份/池打印完成；server资源已回收，client终态观察不足；行103–126 |
| G.2旧record | `owner-rx-retire-RVaAs3uZ/after` | 七项/14端点打印完整，退出0；行148–1278；没有新采样 |
| G.3 timer | `send-k4-timer-XUivjzSA/run` | 两条件各3次control，业务/策略/线程/身份均完整；行1293–1680 |

目录前缀均为`/home/bty/fbthrift_diag/`。本批新增43次执行（31+6+6）。G.1/G.3为`a759218cbf`，server checkout clean；server SHA256为`d99e132ebcb7dc2c9931d6db74f75811c970a3a38d966c9e825876c810e37c1f`，client为`c01cc4ffe6cfbbf6dc4509320076fa1eea7a6ad77a324baa542b894810b3f43d`。两组各12份身份记录无缺失；client没有仓库记录，不用server HEAD代替client源码证明。

两端内核仍打印`6.6.0-666.0.7.138.oe2403sp3.aarch64+`。当前精简打印未包含OS/boot/PSI，不把F.2的内存/IRQ窗口移用过来。G.2仍是89bd的`381a8cc4…/48411eb6…`制品；当前安装的新binary不可用于重解旧samples。采集器、业务与资源判定是不同结果。

## 35.2 退役：有界多批通知排空确实生效

下表来自六份`pool_counters`的各端本地观察窗，不能跨主机相减。所有server末值：`retire_completions=20`、`retire_notify_fd_empty=20`，active连接、RX窗口、quarantine和import active refs均0；此前F.2十二端点completion0的状态已被新证据更新。

| 模式/pause | server attempts/wait calls/completions | client attempts/wait calls/completions | client末窗口/隔离窗口 |
|---|---:|---:|---:|
| SEND/0ms | 4780 /76348 /20 | 2104 /33664 /0 | 20 /16 |
| READ/0ms | 8497 /135833 /20 | 2084 /33344 /0 | 20 /16 |
| WRITE/0ms | 8045 /128617 /20 | 2142 /34261 /0 | 20 /16 |
| SEND/20ms | 4784 /76385 /20 | 2347 /37497 /4 | 16 /12 |
| READ/20ms | 8430 /134745 /20 | 2475 /39600 /0 | 20 /16 |
| WRITE/20ms | 8117 /129727 /20 | 2476 /39616 /0 | 20 /16 |

每次SDK wait仍只返回1条，但现在每次retire最多可wait16次。例如SEND/0ms client `33664=2104×16`；server最终FD empty20，说明已部署的限额有效，通知通道可以排空。不再增大quota或绕过FD/CQ/flush安全条件。

client只观察约0.617–0.741秒，server约2.086–2.227秒；这不是逐连接退役耗时。client原代码在最后一轮worker析构后打印`after_workers_destroyed`，随即结束进程，没有等待后台服务的终态。`close_status=success`只表示协议关闭回调成功；业务引用结束、provider退役、池窗口归还仍是后续步骤。五个client的completion0以及一个client的4，既不能证明最终泄漏，也不能证明退出前全部回收。[客户端关闭/round流程](../../thrift/benchmark/transport_lab/client.cpp)、[后台退役](../../thrift/transport/urmalab/Core.cpp)

本轮工程补齐观测与验收，而不再次改传输quota：

```cpp
// 新专项flag默认0，普通性能负载不增加这段等待。
// 只允许URMA process_pool且prepared_connections=0。
all_rounds_finished();
workers_destroyed();
snapshot("before_retirement_wait");
result = wait_until_deadline(5000ms, [&] {
  return retirement_service_pending == 0
      && native_active_connections == 0 && imported_active_refs == 0
      && native_retire_pending_total == 0
      && memory_tx_in_use == 0 && memory_rx_windows_in_use == 0
      && quarantined_tx_slots == 0 && quarantined_rx_windows == 0
      && no_recorded_fault_or_retirement_error;
});
emit_retirement_wait(result);  // complete/timeout/failed +预算/时间/终态指标
snapshot("after_retirement_wait");
return result.complete ? 0 : 2;
```

实现见[客户端](../../thrift/benchmark/transport_lab/client.cpp)、[等待helper](../../thrift/benchmark/transport_lab/RetirementWait.h)。等待在主线程、业务窗口之外；不手工并发调用owner progress，不强制free，不把引用计数归零等同DMA安全。5000ms是一次观察预算，不是性能SLA或“最多5秒必须安全释放”的承诺。

`retirement_workflow.py`给专项client追加该flag并增加runner预算，终态检查独立于capture。server用`after_serve`，client必须同时有`after_retirement_wait`和`retirement_wait`结果；核对身份、时间、预期20次完成、所有在用/隔离/待退役指标及错误。不仅检查completion。旧版缺终态明确`not_observed`，不补零；新候选timeout/failed返回非零。`--summary-only`只打印身份和这些关键证据，完整pool原件仍保存。[验收实现](../../tools/fbthrift-lab/retirement_acceptance.py)

## 35.3 六轮对照：去掉timer等待可以提高小包K4吞吐

`serialize_cpu`，64B请求/响应，客户端总在途C64、连接K4；闭环异步，2秒预热+15秒测量。双方turn预算仍8次/25µs、batch16/signal16，只有poll mode从adaptive/timer改busy。run顺序为A/B/A/B/B/A，A为adaptive；以下是三轮统计的中位，不是合并后的分位数或置信区间。

| 指标 | adaptive | busy | 变化 |
|---|---:|---:|---:|
| QPS | 74,987.8 | 117,541.1 | +56.75% |
| RTT均值，µs | 798.080 | 453.491 | −43.18% |
| P99桶上界，µs | 1081.343 | 532.479 | −50.76% |
| 每轮max时延的中位，µs | 3714.225 | 5550.718 | +49.44%，不能声称所有尾部都改善 |
| client近似同窗CPU，µs/RPC | 5.064 | 8.488 | +67.61% |
| client生命周期平均核数 | 0.307 | 0.820 | 不属于15秒业务窗 |
| server生命周期平均核数 | 0.625 | 1.158 | 不可与client不同窗直接相加 |
| client provider poll总数 | 12.07M | 110.00M | 约9.11倍 |
| server provider poll总数 | 11.14M | 71.67M | 约6.43倍 |

QPS三轮范围adaptive74,978–75,547、busy117,437–117,573，无重叠；六轮无业务错误。client近似CPU读取边界偏离约54–59µs，保留原resource/cpu_bounds，不叫精确业务窗CPU。server缺同一请求窗CPU；proc包括warmup/drain，不能直接除15秒成功数。

adaptive的client请求timer均值约90µs、server约74µs，唤醒迟到均值约14/20µs。busy的timer/arm/CQevent均0，但大量额外空poll消耗CPU。已打印的client owner自愿切换约11万→2–6，server IO约14–15万→58–65；相应CPU约6.13→16.10秒、8.40→17.33秒。busy下owner runqueue等待增加到几至十几毫秒，max时延没有一致降低。不能将busy解释成“解决所有延迟”或免费收益，也不能将软件CQevent0解释为设备无IRQ。

此次对照支持**timer退避、唤醒和事件循环安排共同限制该条件的吞吐**，尚不能拆出每个因素的微秒贡献。busy并非专用CQ线程，而是在同一EventBase上按预算让出。当前没有busy的app/record/BPF，不拿G.2旧adaptive热点当busy热点；不从旧TCP168.6k减去当前busy117.5k来量化“剩余网络损失”。

下一项仅调整现有adaptive参数：

```text
baseline:  minSpin=8us, activeSpin=50us, turn=8poll/25us,
           idlePollMin=10us, idlePollMax=1000us
candidate: 上述均不变，只将idlePollMax改为10us
```

候选关闭指数退避的扩张，仍允许timer等待，未改变默认策略。它可能减少等待并保留部分CPU节省，也可能被实际唤醒迟到限制；结果未知。新工具`--idle-poll-max-ns 10000`保留原值与单候选各3次，先核验两端实际flag/原始合同，明确打印min/max身份。如果请求timer已变10µs但成绩仍在adaptive范围，就转查wake lateness/owner调度，不继续扩大参数矩阵。

## 35.4 已有record补充了哪些瓶颈证据

七项旧record全部展开，14端点capture/decode valid；原Top3的298条权重一致，新增438条展示。没有新增实验。仍为Top8符号×Top4 TID，省略110个TID选择、10517条符号行，没有完整调用链。[逐项对齐和源码行号](validation/20261023-g-record/README.md)

| 路径 | 已观察到的原报告Self权重 | 能采取的动作与边界 |
|---|---|---|
| SEND K4 timer | client `do_timerfd_settime.part.0` 2.23% | timer设置有CPU成本；不是睡眠百分比，配合G.3做单参数对照 |
| provider与锁 | SEND client `bondp_poll_jfc`4.21%、spin lock2.34% | 轮询不是零开销；未识别锁地址/caller，不能删除SDK恢复并发需要的锁 |
| IO↔worker交接 | server队列addWithPriority1.58%、worker回复队列2.12% | 属于RPC调度成本；没有证明每个请求都产生一次唤醒syscall |
| Unix datagram | WRITE server `unix_dgram_sendmsg`2.03%、`skb_queue_tail`1.46% | 需caller/FD才能判SDK日志或控制消息，当前不关闭日志或通信 |
| SEND大包lease/元数据 | server worker Lease::reset6.26%、metadata deallocate2.76%；client2.57%/2.34% | 合链后仍有逐片寿命管理，不能据热点放松跨线程引用/通知同步 |
| TCP大包VM | `handle_mm_fault`3.40%、`do_anonymous_page`2.99%、`__pi_clear_page`1.78%；另有拆映射/回收 | 与F.2约475万minor fault互相支持触页/拆映射CPU成本；不等于磁盘IO或内存耗尽 |
| 大包libc未知地址 | SEND server worker两地址22.21%/14.18%，client37.46%/8.89% | 必须匹配原Build ID再解析，不能猜为memcpy/memset |

源码审查确认`MetadataPool::release()`已经reset payload，正常PMR归还节点又reset同一空lease。本轮在`returnSlot()`保留`if (slot.lease)`判断，只省空的out-of-line调用；异常回滚仍reset未转移的lease。现有适配器Release与ASAN/UBSAN各20场景通过。它没有删去真实release原子、最后引用或credit，不能按Lease热点百分比预测收益。[实现](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp#L119)

这些权重以各端原采样事件权重为分母，不是线程CPU利用率、wall time或可相加的RTT阶段。G.3没有新app轮，时延分解仍按F.2原总体保留，不能把新RTT填进旧阶段表。

## 35.5 当前工程与下一步

本轮落实：客户端业务结束后的有界退役观测；独立资源验收及精简输出；adaptive idle cap的单候选生成与可辨识条件打印；MetadataPool归还节点时跳过已空lease的重复reset调用。Native quota、hot consumeEvents、wire、注册/信用合同及应用默认策略均不改。验证记录见[本轮清单](validation/20261023-g-followup/validation.json)，真实设备对新增终态观测/候选参数的结果尚未回传。

下一步按[19章H](19-performance-diagnostics-workflow.md)：一次构建/31功能和六条件退役终态验收，成功后仅六次adaptive cap对照。G.2七项已经齐，不再重复打印；没有理由重跑全景、D90或F.2。终态timeout只补失败端的退出证据；参数不改善才按具体调用方解析已有perf.data/符号，避免继续打印无上下文的大TopN表。
