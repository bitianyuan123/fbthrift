# 1156-004：EVB 回复等待与 URMA 推进边界审阅

2026-10-27，只读源码审阅。本轮不修改 C++。
输入为 [1156-004](../../../tmp_log/20261027/1156-004)，复算数据见
[Z evidence](../evidence/20261027-z-results.json)。
源码核对点为 `13095f4bd7d2d69f8dfad2d247de605312c73bb0`；以下 CQ、timer、Rocket 解析和
WriteBatcher 行为也存在于实测 `a8cb96776672e606f0564ccabae908036647f847`。

## 1. 测量和制品边界

本次 C64/K4、64B、`serialize_evb` 的 2 app、2 record 仍运行旧 a8cb 二进制：
server SHA256 `68037ade8026fbb16af971ba73ce701fcbb90851ea192b47fbed0035d9b3ea1e`，
client SHA256 `40dfffbbd18d21c3aa0b3edad3cb09998b82efd2e04467096d5c69cf39854af2`。
server checkout `faa439be96ec646758991702230b5bb3b166a891` 不改变该判断。
随后出现构建部署与 31 项功能完成摘要；它们不能把前面的 profile 变成新描述符池的性能结果。
本日志没有新池的 4 byte + 12 control 结果；同名 functional 目录的第二次执行被 EEXIST 拒绝。

四端新 record self 表完整，分别有 TCP server/client 4874/4327、URMA server/client 4575/4185 个
Samples 列样本，共 17961；lost as reported 为 0。以下 self 百分比沿用各自 `cycles:P` 表的事件权重，
不重归一化，不乘独立 app/control 的 CPU 时间。children 不累加。
旧 C256 `profile_focus` 的 4191 个样本中 476 个空栈，状态仍是 partial；其调用者只作路径证据，
不用于给 C64 EVB 分摊比例，也不把无 sized-function interval 的 libc 地址猜成 malloc。

## 2. EVB 已经排除的主要等待路径

app 每条件一次；同请求有效 server 样本 TCP 5529、URMA 4187。下表为墙钟均值，单位 µs。

| 区间 | TCP | URMA | URMA − TCP |
|---|---:|---:|---:|
| readEnd → processBegin | 1.000454 | 1.100517 | 0.100062 |
| processBegin → replyReady | 0.460404 | 0.510389 | 0.049985 |
| replyReady → processEnd | 0.048220 | 0.053047 | 0.004827 |
| processEnd → writeBegin | 0.544292 | 0.591368 | 0.047075 |
| writeBegin → writeSubmitted | 39.937778 | 61.713442 | 21.775664 |
| writeSubmitted → writeEnd | 4.322641 | 15.507183 | 11.184542 |
| 同请求局部合计 | 46.313789 | 79.475945 | 33.162156 |

局部均值差中 99.39% 落在最后两个写区间。这是当前最明确的定位，不等于解释了端到端 RTT 差的
99.39%：client 与 server 的采样未按同一请求跨机连接，不能将两个均值相减作为网络时间。

[HandlerCallbackBase::sendReply](../../../thrift/lib/cpp2/async/processor/HandlerCallbackBase.cpp:175)
在 `replyReady` 之后，发现已经位于 IO EventBase，直接执行 QueueReplyInfo；
[ThriftRequestCore::sendReply](../../../thrift/lib/cpp2/transport/core/ThriftRequest.cpp:354)
处理终止/超时状态后记录 `processEnd`。
48/53ns 的区间与这个同步路径一致，不能再把数十微秒差距归于 CPU→IO reply queue。
这不撤销历史 `serialize_cpu` 的回复交接问题；两者执行模型不同。

executor wait 15.160/13.970µs 每端都只有 **1 个样本**，tasks_processed 仅 3。
该 observer 不能表示每个 EVB RPC 的排队等待，也不能与表内区间相加。

## 3. 真实调用顺序及尚未被预算限制的工作

```cpp
// 一个 owner drive；省略错误、关闭和重新注册读取的分支。
SharedPollTimer::dispatchDue(cutoff) {
  for (owner : at_most_16_due_owners_at_fixed_cutoff) {
    owner->drive();                    // 同步，返回前不执行别人的 loop callback
  }
}

UrmaAsyncTransport::drive() {
  Core::ProgressBatch release_scope;
  done = core.progress(64);            // 本次最多 64 CQE，不是 64 RPC
  decision = polling.afterPoll(now(), done); // 到这里才检查 1 poll / 25 us
  // Yield -> runInLoop(this, false); Timer -> 保存绝对期限。
}

Core::progressWithCompletions(64) {
  repostReleased(); pump();
  while (CQE_count < 64) {
    n = provider.poll(min(16, remaining_budget));
    if (!n) break;
    complete(all_n_CQEs);
    finish();                         // 写完成回调，可同步触发业务回调
    deliver();                        // 连续 RX 前缀，同步调用 readDone
    repostReleased(); pump();
  }
}

UrmaAsyncTransport::readDone(lease) {
  wrap_in_pooled_IOBuf(lease);
  // 合并已经 ready 的最多 16 个 RX lease；不等待未来数据。
  parser.readBufferAvailable(chain);
}

Parser::readBufferAvailable(chain) {
  append(chain);
  while (complete_frame_present) {
    owner.handleFrame(frame);         // EVB handler、序列化、排队回复均在本栈
    // 第一个回复安排 WriteBatcher 的 runInLoop(this, true)。
  }
}
// 上述栈及其所属 callback 返回，EventBase 才能执行排好的 WriteBatcher。
```

对应源码为
[SharedPollTimer::dispatchDue](../../../thrift/transport/urmalab/UrmaAsyncTransport.cpp:204)、
[drive](../../../thrift/transport/urmalab/UrmaAsyncTransport.cpp:987)、
[Core::progressWithCompletions](../../../thrift/transport/urmalab/Core.cpp:1493)、
[Core::deliver](../../../thrift/transport/urmalab/Core.cpp:1621)、
[readDone](../../../thrift/transport/urmalab/UrmaAsyncTransport.cpp:762)、
[FrameLengthParserStrategyBase::drainReadBuffer](../../../thrift/lib/cpp2/transport/rocket/framing/parser/FrameLengthParserStrategy.h:104)。

关键边界：

* `polls_per_turn=1` 限制的是一次 `Core::progress`，内部仍可进行多次 SDK poll、回收、解析和业务回调。
  25µs 在这些调用返回后检查，不是可抢占的解析时间上限。Core::deliver 也可处理此前因 stream offset
  缺口积存的 ready RX；CQ 数量并非 ready lease 数量或 RPC 数量的严格上界。
* `yield_after_rx` 只在 `afterPoll` 返回 Continue 时生效。turn1 已先返回 Yield 的分支不命中它，
  不应再将单开这个开关当作新的公平性实验。
* 仅将 `readyReadCount_ < 16` 的合链阈值降到 1，Core 仍同步调用下一个 readDone，
  EventBase 并不能在两次 readDone 之间插入 WriteBatcher。它改变 parser 调用次数，未必缩短 flush 等待。
* C64 是全局在途上限，K4按连接轮转发出，均匀时约16个/连接，并非每连接硬上限；未打印逐连接瞬时分布。SG8又能把多个RPC放进一个WR。
  现有日志没有每次 progress CQ 数量分布、是否耗尽预算、同步 read callback 的 wall/帧数。
  因而“上限64”是可疑机制，**不是本次经常处理满64的证据**。

TCP 也会在读取 callback 里同步解析多个帧。
本地 Folly [AsyncSocket::handleRead](../../../../folly/folly/io/async/AsyncSocket.cpp:3650)
默认最多 16 次 read，遇 EAGAIN 或 callback 卸载等条件返回；它没有按一个 RPC 让出的保证。
不能用“TCP一帧、URMA64帧”的假设解释结果。

## 4. 写批次等待与完成语义

[WriteBatcher::enqueueWrite](../../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.h:292)
先 `sendQueued()` 记录 writeBegin，interval=0 时将 flush 安排为本轮普通 loop callback。
其 size/byte 提前 flush 判断仅在 interval 非零时启用。直接设置 batchingSize 不会改变本次默认路径。
Folly [runInLoop](../../../../folly/folly/io/async/EventBase.cpp:908)
把 thisIteration callback 加入当前待执行队列，**不抢占当前 C++ callback**。

[flushWrites](../../../thrift/lib/cpp2/transport/rocket/server/RocketServerConnection.cpp:205)
在逐一 `sendSubmitted()` 后才进入 `socket_->writeChain`。
所以 61.713µs 是发送排队、继续解析/处理其他请求、其他 IO callback 和批次提交准备的墙钟区间；
不等于 WriteBatcher 自身 CPU。新 record 的 WriteBatcher self 为 TCP 0.04%、URMA 0.21%，
小 self 不能否定长等待。对照表已支持优先定位这个等待，而不是继续缩短约0.5µs的 handler 区间。

writeSubmitted 后 TCP writeSuccess 表示 AsyncSocket 将全部字节交给内核；
URMA SEND 需要 CQ 完成、Part 完成、FIFO operation 退役、lease 可回收，才调用 writeDone/writeSuccess。
URMA 15.507µs 包含提交路径、观察 CQ 的等待及完成回调安排；不是“硬件发送耗时15.507µs”。
即使远端已经收到请求/回复，本地写完成仍可能更晚。
目标应同时缩短对业务有影响的等待、控制 CPU 和 DMA 所有权；不能为匹配 TCP 的测点而提前归还正在 DMA 的 lease。

## 5. CPU、timer 和 malloc 的新证据

app 业务窗 client 单位成本：

| 项目 | TCP | URMA |
|---|---:|---:|
| QPS | 323432.533 | 246176.000 |
| mean RTT µs | 183.324 | 218.448 |
| CPU µs/RPC | 2.259628 | 2.785266 |
| user CPU µs/RPC | 1.680702 | 2.256259 |
| system CPU µs/RPC | 0.578925 | 0.529006 |
| 业务窗约平均 CPU 核 | 0.730837 | 0.685666 |

本次 client 单位 CPU 差 +23.26%，主要出现在 user；system 反而低约8.62%。
CPU 核数并不支持 client 已达到纯计算极限，仍有事件等待、闭环依赖及利用率问题。
client 业务窗 voluntary context switches 为 TCP129556、URMA742141，按同窗成功 RPC
为约0.02670/0.20098次；可支持继续检查轮询睡眠/唤醒，但它不是 timer 专属计数。
线程记录中的 runqueue wait 总量较小，不能据此将整段等待归给 OS 抢占；其窗口还包含 warmup/drain。

新 record 权重：

| self 分类 | TCP server | URMA server | TCP client | URMA client |
|---|---:|---:|---:|---:|
| kernel DSO | 25.08% | 12.57% | 28.19% | 15.50% |
| urmalab literal | 0 | 8.26% | 0 | 10.44% |
| timerfd literal | 0 | 1.57% | 0 | 2.81% |
| malloc literal | 3.17% | 1.75% | 4.25% | 2.96% |
| RequestContext literal | 7.22% | 7.81% | 2.19% | 1.69% |
| unresolved address | 14.20% | 18.30% | 17.72% | 24.37% |

分类可能重叠，不能逐行求和。URMA client SDK DSOs 合计约4.12%，其中仍含匿名符号。
不能继续把旧 C256 CPU 条件的 timerfd5.46%、kernel21.78% 直接套给 C64 EVB。
URMA server drive children72.90%、Core progressWithCompletions children72.21% 包含同步 Rocket/handler；
对应 self 只有0.37%/0.31%。TCP processNormalRead children71.76% 也含上层业务。
不能据 children 宣称传输代码自身耗掉72% CPU。

timer 优化仍有明确成本对象：app 生命周期 client/server 分别 settime884734/585082次，
read events 与之相同，due continuation102984/30997次，空 poll88.85%/85.64%。
但生命周期计数不能除以单独业务窗口成功 RPC。
现有共享 timer 已合并普通 loop callback 后的 arming，已到期且无旧物理期限时通过 next-turn callback 推进。
剩下的未来期限需要 timerfd_settime，物理到期仍需要 read；取消时保留较早期限允许至多一次 stale wake，
避免每次本地唤醒都 cancel/rearm。没有发现本轮可以直接删除且保持同一策略的重复 syscall。
纯 busy 或改变 idle10µs 会改变 CPU/唤醒/尾时延合同，属于需要测量的策略对照。

malloc 也不能由此宣布为 URMA 特有主要回退。两端 TCP 的 literal self 比例均高于 URMA，
但不同吞吐下的百分比不是单位请求成本。
[serializeEvb](../../../thrift/benchmark/transport_lab/server.cpp:150) 创建普通 response 对象，
[fillSerialized](../../../thrift/benchmark/transport_lab/server.cpp:170) 为 data 字段构造 std::string；
Rocket 请求/回调、RequestContext、解析 split 等也有各自对象生命周期。
注册 serializer output 和 `copied_tx_bytes=0` 不等于整个 RPC 无 malloc。
现有 MetadataPool 为 IOBuf/SharedInfo 提供预留节点；descriptor 矩阵则是连接初始化预分配。
新总 Part/staging 池应减少初始化和保留内存，不能用它声称消除了上述 per-RPC 分配热点。

## 6. 下一项工程与验证建议

已落实而仍必须验收的是总 Part/staging 池：先完成同制品 4 byte + 12 control，确认 RSS/单位 CPU/吞吐、
CPU 与 EVB 两种路径都没有回退。31功能摘要不足以关闭这项性能优化，不能跳过已确认的主要资源问题。

之后优先做一个有命中证据的推进公平性实验，而非新增全量 panorama：

1. 默认关闭、采样开启的 owner 观测记录 progress 的 CQ 数、预算耗尽、read callback wall/bytes、
   一个 drive 内接收字节、Shared timer 单批 owner 数；最好使首个 reply enqueue 与当前 drive 返回可关联。
   同时区分 transport write entry、provider post accepted、CQ observed、write callback。
   后三者的观察差仍不是硬件完成时间，不能命名为 DMA latency。
2. 固定当前资源、SG8、post/signal16、spin/idle、线程等，先只改变 **server progress CQ 总预算64→16**，
   client 保持64；再视结果测试 client。若大多数 progress 已少于16且没有 backlog，应停止该候选，
   转查 Shared due-owner 串行批次或一个 parser 调用中的多帧，而不是重复 sweep 无效上限。
   参数必须是新的显式 CQ 预算，不能再用已有 polls_per_turn 冒充。
3. 若证据显示 Shared timer 同步派发多个 owner 推迟首个写 flush，可独立比较 due-owner 批量；
   将尚到期 owner 安排下轮并保持 fixed cutoff、销毁/取消/重入保护。先保留现默认，不能顺带改 spin 或 busy。
4. 每个实验至少同时看配对 QPS、mean/P99、两端 CPU、写前区间、实际 Part/write 与 WR/post/CQE、
   timer/poll 命中和错误计数。早 flush 如果仅缩短等待但使WR/CQE变碎、单位 CPU上升，不算成功。
   未命中不是“优化无用”，也不能算“已优化”。
5. malloc/RequestContext 先从已采 record 做带 BuildID 的调用者归因；没有完整栈不补造百分比。
   只有确定对象类型、所有权和回收时机后再做对象池/批量回收；把普通应用 std::string 改成另一种负载
   应作为独立北向实验，不能伪装成同一个 serialize_evb 的传输收益。

本轮未发现必须立即修复的确定性 C++ 正确性缺陷。
保留当前默认的原因是本轮已定位到具体等待边界，但尚缺候选是否触发以及净收益证据；
不是将该等待排除出性能基线，也不是认为现状已经没有优化空间。

## 7. 19.Z 接续脚本只读审阅

检查了 [19.Z](../19-performance-diagnostics-workflow.md#z-retest-and-printing) 的实际 Bash/Python，
`bash -n` 通过；`PY_Z_IDLE`、`PY_Z_CONTINUE` 均通过 AST 解析。本审阅未执行目标脚本或 RPC。

* 固定 Y root 与本日志一致；旧参考固定指向 X `reply-c64`，不会误用新池 SHA 验证旧性能原件。
* `functional_gate` 验证三套标准功能原件和相同二进制身份，`assert_gate_unchanged` 再核快照；
  打印 `binary_requirements` 后才进入新对照，实际每对启动还受二进制 SHA 要求限制。
* 候选目录存在时要求 completed，再由 `validated_reference` 验证已保存 byte/control 原件、
  新功能门禁及旧参考快照；核对路径/身份后只调用 print_results。
* 未完成/失败/缺 index 返回诊断并退出；仅目录不存在才进入 prepare/execute。
  prepare 内 `mkdir(exist_ok=False)` 仍拒绝竞态创建后的覆盖。
* 新脚本没有对旧 `build-functional.log` 的重定向；保留原件。
  脚本验证失败与已有采集失败分开报告，没有隐含重跑。

未发现阻断问题。存在/缺失/失败等动态分支测试由根任务单独记录，不计入本只读审阅结果。
