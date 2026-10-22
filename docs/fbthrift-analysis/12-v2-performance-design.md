# 12. URMA v2：轮询、通知合并与分层采集

本章记录本次源码修改和可复现的测量方法。`PollingPolicy` 已实现并通过独立确定性测试；目标双机上的吞吐、P99、CPU 及硬件通知效果仍需实测。此前第 11 章的 TCP 结果属于原构建，不能归到本章的新实现。普通 `binary`、`IOBuf` 和传输 staging copy 的区别见 [第 13 章](13-serialization-and-registered-memory.md)。

历史 Core/Native 清单见 [v2 源码与验证](../../thrift/transport/urmalab/validation/v2-core-native.json)。2026-10-22 根据两端性能日志修正 CQ fd 订阅和通知消费，当前合同见下节；目标性能验收见[最新分析](24-20261022-performance-analysis.md)。早期测试数量仅属于当时版本。

## 12.0 CQ 事件订阅与批量消费（2026-10-22）

旧代码在三种轮询模式下都注册 CQ fd。`cq_arm_calls=0` 并不阻止该 fd 可读后进入 SDK `wait_jfc`。日志的 busy/adaptive 条件仍有百万级 `epoll_pwait/ioctl`；因此不能仅凭策略名称认定已避开通知路径。

```cpp
// PollingPolicy.h；构造及 attachEventBase 均使用此条件。
bool usesCqEvents() const noexcept {
  return mode == PollingMode::Event ||
      (mode == PollingMode::Adaptive && idleFallback == PollingIdleFallback::Event);
}
// 伪代码：其他唤醒源仍按原合同注册。
if (polling.usesCqEvents()) subscribe(jfce_fd);
subscribe(rx_lease_release_fd); // CPU worker 释放最后引用后通知 owner
subscribe(async_error_fd);
// busy/adaptive(timer) 保持 poll_jfc、预算、公平让出及定时器。
```

实现见 [PollingPolicy.h](../../thrift/transport/urmalab/PollingPolicy.h) 和 [UrmaAsyncTransport.cpp](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)。event 与 adaptive/event 保留 `arm → poll 再查 → 等待`，避免 arm 与 CQ 到达之间漏唤醒；CQ 通知可合并，不是一通知对应一完成。

`NativeProvider::consumeEvents()` 每次 readiness 回调执行一次 `wait_jfc(jfce, 16, 0, ready)`，按实际返回记录 ACK；同一 JFC 的记录合并为一次计数 ACK。旧实现每次取一条，最多重复 16 次 SDK 调用。剩余记录由 level-triggered fd 下一轮处理；不直接 `read(jfce_fd)`，也不把返回 EINTR 当作已排空。退出时后台 retire 必须再取得空通知队列证据，才能进入可能等待 ACK 的删除操作。

SDK bonding 路径的 `wait_jfc` 内部有 epoll 与 URMA ioctl；`poll_jfc` 读取 CQ 完成是另一条路径。移除非事件模式订阅不等于禁用所有 epoll：Folly、定时器、释放通知及 SDK 内部仍可能使用它。验收同时比较 `cq_event_calls`、实际 syscall、吞吐/P99 和两端 CPU，不能把函数调用数直接称为硬件中断次数。

## 12.1 datasystem 的实际入口和轮询路径

当前工作区的入口为：

```cpp
// common/rdma/fast_transport_manager_wrapper.cpp
InitializeFastTransportManager(hostport) {
  if (IsUrmaRuntimeConfigured()) { // USE_URMA 且 enable_urma 或客户端请求
    auto& manager = UrmaManager::Instance();
    manager.Init(hostport);
    manager.InitClientPortHealthMonitor();
    PublishClientUrmaRuntimeReady();
  }
}

// common/rdma/urma_manager.cpp
UrmaManager::Init(hostport) {
  UrmaInit();
  urmaResource_->Init(device, eidIndex, isBondingDevice);
  InitLocalUrmaInfo(hostport);
  serverEventThread_ = Thread(ServerEventHandleThreadMain);
  serverEventThread_->set_name("UrmaPollJfc");
}
```

可定位到 [fast_transport_manager_wrapper.cpp:127](/root/redis_dev/yuanrong-datasystem/src/datasystem/common/rdma/fast_transport_manager_wrapper.cpp:127)、[fast_transport_base.cpp:132](/root/redis_dev/yuanrong-datasystem/src/datasystem/common/rdma/fast_transport_base.cpp:132)、[urma_manager.cpp:321](/root/redis_dev/yuanrong-datasystem/src/datasystem/common/rdma/urma_manager.cpp:321)。
这不是每条连接新建一个 CQ worker。初始化 manager 后有独立的 `UrmaPollJfc` 线程，`ServerEventHandleThreadMain` 轮询完成，再通过 `CheckAndNotify` 通知等待方。参见 [urma_manager.cpp:1149](/root/redis_dev/yuanrong-datasystem/src/datasystem/common/rdma/urma_manager.cpp:1149)。

`urma_event_mode` 默认 `false`，但当前非事件分支也不是纯忙轮询：

```cpp
// PollJfcWait，省略状态检查及诊断
if (FLAGS_urma_event_mode) {
  wait_jfc(jfce, 1, timeout, &event);
  n = poll_jfc(jfc, batch, completions);
  if (n > 0) {
    ack_jfc(event);
    rearm_jfc(jfc, false);
    classify(completions);
  }
} else {
  n = poll_jfc(jfc, batch, completions);
  if (n == 0) {
    timespec requested{0, 1000};
    nanosleep(&requested, nullptr);
  }
}
```

来源：[默认 flag](/root/redis_dev/yuanrong-datasystem/src/datasystem/common/flags/common_flag_define.cpp:90)、[PollJfcWait](/root/redis_dev/yuanrong-datasystem/src/datasystem/common/rdma/urma_manager.cpp:2122)。
这里请求休眠 1µs，实际休眠由定时器和调度共同决定；源码已经保存 `sleepStartUs`、`sleepEndUs`、`pollBeginUs`、`pollEndUs`。源码中关于 `usleep(0)` 平均 50µs 的注释不能直接当成本次机器的测量。复用的是“保存请求时间和实际返回时间”的方法，而不是照搬一个假定精确的微秒 sleep。

## 12.2 Redis 的源码机制与已有反例

Redis 的 [ub_poll_policy.h](/root/redis_dev/redis/src/urmatransport/ub_poll_policy.h) 只计算预算，不访问设备、不读取时钟、不申请内存。预算来自有效 RX 发布间隔：

```cpp
if (first_completion || gap > 4 * cap || clock_regressed) {
  samples = 0;
  gap_ewma = 0;
} else {
  gap_ewma = samples ? (3 * gap_ewma + gap) / 4 : gap;
  samples = min(samples + 1, 4);
}
budget = samples < 4
    ? cap
    : clamp(gap_ewma * 1.5 + 4000ns, 8000ns, cap);
```

初始使用完整 cap，避免串行往返尚未完成就睡眠，以至始终学不到有效间隔。空 poll 不更新统计，也不延长活跃期限。实际 worker 在 [ub_provider_rx_worker.inc:917](/root/redis_dev/redis/src/urmatransport/ub_provider_rx_worker.inc:917) 中按连接轮转，最多 16 次直接推进后检查 epoll；退出活跃集合前 arm 并重查 CQ。直接轮询不凭空生成 ACK，事件消费和 CQ 处理分别计数。

现有实机记录并不支持“adaptive 一定更快”。[Redis 2026-10-19 报告](/root/redis_dev/redis/docs/urma/history/performance-20261019-1130.md) 的 64KiB、C1/P1、GET 正式轮中，URMA direct-CQ/batch1 为 50.813kQPS，固定 100µs/batch1 为 44.189kQPS，adaptive/batch1 为 44.131kQPS；后两者重复范围重叠，不能归因出独立的 adaptive 收益。该报告的另轮 adaptive PROF 记录约 142.70 次 RX poll/命令、150.86 次时钟读取/命令，stat 两端接近持续使用两个 CPU。预算变短并不意味着持续流量下 CPU 必然下降。

同一历史报告还记录了大 SET 的 CQ 发布到 owner 消费交接。多个帧的交接墙钟有重叠，不能乘帧数后当成请求关键路径。这正是本次 fbthrift 让连接 owner EventBase 直接处理 CQ 的依据：增加传输能力不必再增加一个 RX worker 和一次跨线程通知。

这些是 Redis 在其当时构建及负载下的证据。fbthrift 的线程、Rocket 批处理和二进制编码不同，本章没有把 Redis 的 QPS、CPU 或交接时延当作 fbthrift 预测值。Redis 策略现有确定性用例也已重新独立运行，见 [验证记录](/root/redis_dev/.build-fbthrift-lab/v2-policy-validation/validation.json)。

## 12.3 已实现的 owner EventBase 策略

代码：[PollingPolicy.h](../../thrift/transport/urmalab/PollingPolicy.h)、[UrmaAsyncTransport.cpp](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)。

```cpp
struct PollingConfig {
  PollingMode mode = Adaptive;          // Event | Busy | Adaptive
  PollingIdleFallback idleFallback = Timer; // Timer | Event
  uint64_t activeSpinNs = 50000;
  uint64_t minSpinNs = 8000;
  uint32_t maxPollsPerTurn = 8;
  uint64_t maxTurnNs = 25000;
  uint64_t idlePollMinNs = 10000;
  uint64_t idlePollMaxNs = 1000000;
};
```

| 模式 | CQ 有进展后 | CQ 空时 | CQ arm |
|---|---|---|---|
| `busy` | 继续推进，次数或墙钟预算耗尽后让出 | 下一次 EventBase 迭代继续 | 不主动 arm |
| `adaptive` + `timer` | 重启活跃期限，四个有效间隔后调整预算 | 期限内继续；到期请求定时轮询，连续空轮询指数退避 | 不主动 arm |
| `adaptive` + `event` | 与上相同 | 到期切入事件等待 | arm 一次后立即重查 |
| `event` | 排空当前可见工作，同时遵守让出预算 | arm、重查、等待事件 | 仅在未 arm 时请求 |

`adaptive/timer` 是默认，空闲时不以 CQ 中断是否及时交付作为唯一进展来源。默认最大退避 1ms 是 CPU 与空闲后首请求延迟的可调取舍，不是低延迟保证；C1、间歇到达和纯空闲必须分别采集。`busy` 的空闲 CPU 成本预期较高，仍需把实际 owner 线程 CPU 记入两端总成本。

策略本身只读调用方提供的单调时钟，不创建线程、事件、timer、锁或堆对象：

```cpp
// 在连接 owner EventBase 上执行；adapter 实际代码负责生命周期和失败处理。
policy.beginTurn(monotonic_ns());
for (;;) {
  auto count = core.progress(bounded_cq_budget);
  auto d = policy.afterPoll(monotonic_ns(), count);
  switch (d.action) {
    case Continue: continue;
    case Yield:    evb.runInLoop(this, false); return;
    case Timer:    arm_timerfd_absolute(now + d.delayNs); return;
    case ArmEvent:
      if (!core.arm()) { fail_connection(); return; }
      policy.noteArmed();
      continue; // 必须重查，关闭 arm 与睡眠之间的丢唤醒窗口
    case WaitEvent: return;
    case Stopped:   return;
  }
}
```

`Yield` 是下一轮事件循环，不是在当前回调里再次调用自己。单轮同时限制 `maxPollsPerTurn` 和 `maxTurnNs`；一个 provider 调用本身不能被策略抢占，因此这是两次推进之间的让出条件，不是硬实时上限。arm 后的强制重查也必须执行，不能因为预算恰好用完而直接睡眠。

事件回调只在实际消费完成事件后调用 `onWakeup(CqEvent)`；该操作清除逻辑 armed 状态。arm 后重查发现 CQE 时，可能仍有已产生的通知待消费，因此不能立即重复 arm。`Timer`、空 CQ 通知和 RX 释放唤醒本身不续活跃期限；有效 CQ 进展或新提交的本地工作才续期。`stop()` 是终态，晚到 callback 不可重启策略。

timerfd 用 `CLOCK_MONOTONIC` 绝对到期时间，避免将 ns 参数先截成毫秒；这也不意味着设备、内核和调度能达到 ns 精度。adapter 的 requested timer、实际唤醒延迟要与 `/proc` 线程 CPU、BPF runqueue 一起解释。

## 12.4 三种合并控制分别测量

以下控制作用不同，不能统一写成“减少 CQ 开销”：

| 参数 | 修改的位置 | 能减少什么 | 不代表什么 |
|---|---|---|---|
| `urma_batch_size` | native post WR 链 | provider 提交调用数 | 不必减少 WR、payload bytes 或 CQE |
| `urma_signal_every` | WR completion 标志，批尾仍 signal | 在支持顺序完成的路径上减少发送 CQE | 不改变接收端通知协议；不能丢失尾部完成 |
| `urma_cq_moderation_count` / `urma_cq_moderation_period_us` | 创建 JFC 后 `urma_modify_jfc` | 设备通知触发频率或合并方式，需实测 | 不等于 CQE 消失，也不是 IRQ 的已测次数 |

SDK 接口为 [urma_api.h:128](/root/redis_dev/umdk/src/urma/lib/urma/core/include/urma_api.h:128)，属性为 [urma_types.h:439](/root/redis_dev/umdk/src/urma/lib/urma/core/include/urma_types.h:439) 的 `JFC_MODERATE_COUNT` / `JFC_MODERATE_PERIOD` mask。默认 `-1` 不修改该项；显式请求在冷路径创建 JFC 后应用，失败必须使准备失败，不能保留 requested 参数却继续假装已经生效。实现与诊断见 [NativeProvider.cpp](../../thrift/transport/urmalab/NativeProvider.cpp)。

本工作区 UDMA 的 [udma_u_jfc.c:925](/root/redis_dev/umdk/src/urma/hw/udma/udma_u_jfc.c:925) 接受 period `{0,4,16,64,256,1024,4096,16384}`µs，count 小于 1024，见 [udma_abi.h:15](/root/redis_dev/umdk/src/urma/hw/udma/kernel_headers/udma_abi.h:15)。这不是所有 provider 的通用取值保证，设备实际返回结果优先。忙轮询没有反复 arm，不能期待调大 moderation 自动降低它的空 poll CPU。

## 12.5 原始计数、窗口与仍需补齐的时间戳

两端都保留 `transport_summary`，但捕获时点不同：客户端在 RPC drain 后、传输 shutdown 前捕获，服务端在 connectionDestroyed 捕获完整连接统计。客户端另有 `transport_shutdown` 成功、超时等计数，正常 Bulk 关断失败会使运行失败；关闭不进入 RPC 测量窗口。服务端未捕获、记录溢出、未完成 capture 必须显式保留；只有覆盖记录完整时才能讨论所覆盖窗口的 `copied_tx_bytes == 0`。该值仍只表示传输 staging copy，不覆盖业务构造、Thrift 编解码、metadata 移动或其他库复制。字段定义见 [UrmaMetrics.h](../../thrift/benchmark/transport_lab/UrmaMetrics.h)。

| 计数 | 实际含义 | 使用约束 |
|---|---|---|
| policy `pollCalls`、`emptyPolls` | adapter 向 policy 报告的 `Core::progress` 结果 | Core 内部可多次调用 SDK poll，不能混为一项 |
| Core `poll_calls`、`empty_polls` | Core 的 provider 轮询计数 | 按实际 JSON 字段保存，分别计算空转比例 |
| `turns`、`yields`、两种 budget yield | 事件回调推进与让出 | 时间与次数条件可同时满足，不能相加成独立 yield 次数 |
| `adaptiveUpdates`、`selectedSpinNsTotal` | 有效进展后的预算更新次数与所选预算之和 | 两者相除是平均预算，不是 CPU 时间 |
| `requestedTimerNs`、timer wake 延迟 | 请求休眠总量、实际迟到 | 请求总量不是进程睡眠总时长 |
| `cq_event_calls` | `Core::consumeEvents()` 调用次数 | 不是 IRQ 次数 |
| `rx_release_wakeups`、`release_drain_calls` | RX lease 归还产生的成功 eventfd 写、owner 排空调用次数 | 多个释放合并，不等于 RPC 数；一次排空可有多次 read |
| `rx_scan_steps` | RX 状态检查的槽扫描次数 | 无状态变化的空轮询不触发全 RX 扫描；活跃消息处理仍有线性扫描 |
| `registration_calls` | Core prepare 成功后的预期注册数：SEND 为 1，bulk 为 2（本地 arena 与远端窗口） | 不是实际 SDK 调用时序，更不是稳态 `register_seg` uprobe 计数 |
| `rx_held_slots`、`tx_held_slots` | 捕获瞬间槽占用 | 不是 high-water；`peak_buffered_bytes` 才是已有高水位指标 |
| `post_calls`、`send_wrs`、`send_cqes` | 提交 API、发送 WR、发送 CQE | 三者不得互换；对 read/write 还须结合实际操作类型 |

现有数据不能直接给出每个 WR 的 `post → CQE → callback` 完整时延。若要补齐，需要固定容量记录关联 ID 和时钟：

```cpp
struct WrSample { // 设计约定；不能把本段当作已有输出 schema
  uint64_t connection_id, generation, wr_id, rpc_id_if_known;
  uint64_t post_enter_ns, post_return_ns, cqe_observed_ns;
  uint64_t callback_enter_ns, callback_return_ns;
  uint32_t bytes, operation, completion_status;
};
```

采样在启动期预分配 ring，按固定间隔挑 WR，callback 不写文件、不申请内存；结束后导出 `records_dropped`。一个 Rocket flush 可包含多个 RPC，一个 RPC 也可含多个 WR，`rpc_id_if_known` 不能靠邻近时间猜测。READ 的请求、数据完成和对端释放确认也不是同一事件。两机时钟未校准时，仅用本机区间，不能跨机相减。

观察内存注册慢路径则在独立诊断轮对实际加载的 `urma_register_seg`、`urma_import_seg` 等地址采 uprobe，并明确“建链/预热/measure/关闭”窗口和符号缺失。若未采到，不用 `registration_calls` 的固定预期值代替稳态无注册证据。

READ 的 source offer、读取和完成 ACK 是独立操作。响应尚未进入发送队列时，当前实现会发独立 ACK；不能宣称 READ 与 SEND 有相同的通信次数。逐模式报告 `read_offers`、`read_acks`、`credit_frames`、`control_wrs`、`batch_posts`、`signaled_wrs` 和 `unsignaled_wrs`，结合相同捕获窗口解释每 RPC 传输开销。

当前 READ source 与 WRITE credit 使用 56 位上限，继续复用已有 24 字节数据头中的 64 位 `flags`，不扩头、不新增交换：

```cpp
constexpr uint64_t kWatermarkLimit = (uint64_t{1} << 56) - 1;
flags = (watermark << 8) | control_type; // 高 56 位 watermark，低 8 位类型
watermark = flags >> 8;
control_type = flags & 0xff;
```

定义与编码见 [Core.h:20](../../thrift/transport/urmalab/Core.h#L20) 和 [Core.cpp:675](../../thrift/transport/urmalab/Core.cpp#L675)。达到有限上限时仍显式拒绝，不通过截断或回绕复用正在使用的序号；尚未实现跨上限重置协议。

空轮询路径现在先检查已发布的 release 唤醒计数，只有与已排空计数不同时才读取 eventfd；RX repost 以 `releaseEpoch` 和 `needsRepost_` 判断是否需要扫描。没有释放、新接收状态或待重试 repost 的空 busy poll，不再反复读取 eventfd 或扫描整个 RX 池。真实消息的范围检查、按 offset 交付和状态变化后的 repost 仍可能线性扫描；尤其大包 SEND，应联合 `rx_scan_steps`、RX 深度、分片数和两端 CPU 分析，不能把这部分开销归给 DMA。实现见 [Core::repostReleased](../../thrift/transport/urmalab/Core.cpp#L916)、[Core::progress](../../thrift/transport/urmalab/Core.cpp#L959)。

## 12.6 双机实验的次序与可比性

每份 v2 计划继承已成功入口的两端地址、设备、运行库、CPU/NUMA、元数据路径。新建独立 artifact root，不覆写 v1 结果；二进制和源码 hash 要记录新构建。

1. 功能轮：两端逐字节校验开启，先 C1/K1，覆盖普通 `serialize_cpu`、`serialize_evb` 和 `echo_*` 的 `serialize_copy`；按传输模式检查真实 transport、两端 copy、错误与 capture coverage。
2. 正式轮：相同方法、payload、工作量、CPU/NUMA、连接数和在途上限，TCP 与 URMA 成对。关闭逐字节校验和应用/系统 profiler。普通 binary 与 IOBuf 共享模式分开统计。
3. 消融轮：每次只改轮询模式、batch、signal 或 moderation 的一个控制项，保留未修改的 URMA 基准；TCP 参考用于环境变化检查，不能称它具有同样的 URMA 参数效果。
4. 应用、perf stat、perf record、BPF syscalls、BPF offcpu 各自单独运行。两端均采，按 TID 包括 IO、CPU worker、建链、退役线程；不能只计业务线程而遗漏持续轮询。
5. 对固定策略增加 C1 间歇到达、连续流量与纯空闲窗口。空闲后第一个 RPC 的延迟，和稳定流量 P99 分开统计。

大包必须按槽的实际寿命预算，不能只用 arena 总字节估算。例如 SEND 以 4072 字节分片时，2MiB 在协议开销前已需至少 516 帧；若每帧保留一个 RX lease 到上层整包解析，16 个大槽不等于可以接收 516 个小帧。READ/WRITE 的槽占用、完成及归还协议另算。计划必须等实现验证后选择资源组合，不能在设备上靠扩大超时掩盖资源耗尽。

已实现的 [v2_plans.py](../../tools/fbthrift-lab/v2_plans.py) 只派生计划，不连接远端、不启动 RPC：

```sh
# 在已部署的工程根目录执行；BASE 指向该环境原入口生成的 two-host-plan.json。
python3 tools/fbthrift-lab/v2_plans.py --base "$BASE" --output "$V2"
cat "$V2/index.json"
bash "$V2/RUN-DEFAULT.sh"  # functional 成功后才运行 comparison
```

| 计划 | 轮数 | 选择 |
|---|---:|---|
| `functional` | 22 | 默认；两端验证 payload，普通 binary 与 IOBuf serialize_copy，64B/64KiB/2MiB |
| `comparison` | 38 | 默认；普通 binary，64B/64KiB 的 C1/4，2MiB 的 C1，各 2 repeat |
| `functional-send-large` | 2 | 条件选择；TCP/URMA 2MiB SEND 功能，URMA 需 RX≥1024、CQ≥1040 |
| `codec` | 88 | 单独选择；两种编码表示、EVB/CPU、三种大小 |
| `legacy-staging` | 16 | 单独选择；共享 IOBuf 的兼容复制路径，明确非 strict |
| `concurrency-small` | 64 | 单独选择；64B，C1/4/16/64 × K1/4 |
| `polling` | 52 | 单独选择；busy、adaptive/timer、adaptive/event、event |
| `batch-signal` | 36 | 单独选择；batch16/signal16 对照 batch1/signal16 与 batch16/signal1 |
| `moderation` | 16 | 单独选择；event 模式下保持默认/改 count/改 period/组合 |
| `app` / `perf-stat` / `perf-record` / `bpf-syscalls` / `bpf-offcpu` | 各 8 | 独立诊断，2s 预热、15s measure，系统 profiler 10s，两端同时采 |

默认计划中的 2MiB 使用 WRITE/READ，SEND 大包单列条件计划。新 SEND 布局让 TX slot 与 RX frame stride 分开：大包 TX 为 4MiB、16 槽；SEND RX 按 4072B payload 加 24B header 分配，2MiB C1 给 1024 槽。WRITE/READ 的 RX 仍为大槽。计划中的 arena 字节估算只计数据区，不包括控制区、descriptor、provider 或驱动；实际 `reservedBytes`、RSS、memlock 和设备深度必须核对。设备不满足条件时记录明确 skip，不悄悄降低 payload 再保留原结果标签。

`concurrency-small` 使用 8KiB slot，TX 至少 `4*C+16`、RX 至少同等数量且不低于 128；不会将 4MiB 大包池套给 C64/K4。每份计划保留不同的 host artifact root。`index.json` 保存精确轮数、输入 hash、计划 hash、默认运行标记、验收要求和数据区估算。

每一轮 URMA 要求实际两端传输类型、完整连接捕获和选定模式一致。strict 计划另要求 staging copy 为零；busy 与 adaptive/timer 要求 `cq_arm_calls == 0`。小并发下批尾每次都可能产生发送 CQE，不能强制所有配置 `send_cqes/send_wrs < 1`。硬件通知参数请求、实际应用成功和设备效果分开验证。

吞吐使用 measure 完成窗口；时延按 cohort 合并完整原始直方图，不平均 P99。`/proc` 插值、perf 窗口与应用窗口的偏差保留，重叠阶段不相加。开环记录计划到达、实际提交、完成三个时间及发生器丢弃；`dropped_inflight` 是客户端上限，不是服务端拒绝。

## 12.7 本地验证范围

[PollingPolicyTest.cpp](../../thrift/transport/urmalab/tests/PollingPolicyTest.cpp) 的 13 项确定性测试覆盖事件 arm/recheck、尚未消费事件下的重查、纯忙轮询次数与墙钟让出、初始完整预算、空闲指数退避、真实进展重置、空唤醒不续期、显式事件 fallback、EWMA 边界、deadline 饱和、stop 终态、非法配置和 1000 轮热方法无 `new/new[]`。断言不受 `NDEBUG` 关闭影响。

独立编译使用 `-std=c++20 -O2 -Wall -Wextra -Werror`；同时独立运行 Redis 原策略测试。命令、退出码、stdout/stderr 与源码 hash 保存在 [validation.json](/root/redis_dev/.build-fbthrift-lab/v2-policy-validation/validation.json)。这些测试不执行真实 URMA 设备、不证明 timer 唤醒精度、不证明硬件 moderation 生效，也不替代 adapter 生命周期与 native 失败路径测试。

计划生成器另有 8 项单测：检查双端 host/library/NUMA 继承、artifact 隔离、功能与正式 flags、TCP 对照负载、SEND RX 数量和大包内存预算、profiler 窗口、全部生成选项在当前 C++ 源码中有定义，以及非法输入拒绝。14 份计划均通过 `run.py --validate-only`，原始输出和 hash 在 [plan-validation.json](/root/redis_dev/.build-fbthrift-lab/v2-policy-validation/plan-validation.json)。这证明计划可展开和静态约束一致，不证明设备支持这些参数。

另提供测试专用 [NativeShim.cpp](../../thrift/transport/urmalab/tests/NativeShim.cpp)，导出 NativeProvider 所需的 33 个 liburma 符号。[编译及符号记录](/root/redis_dev/.build-fbthrift-lab/v2-policy-validation/shim-validation.json) 与 [NativeLoadTest 运行日志](/root/redis_dev/.build-fbthrift-lab/v2-validation/urmalab_native_load_test-api.log) 分开保存。测试检查 SEND/WRITE_IMM/READ 的 WR 链、SGE 方向及注册范围、signal mask、READ fence、moderation 参数、大小能力校验、部分提交错误不重放，以及未取得 peer quiescence 时不得注销暴露窗口。shim 不搬运数据、不生成 CQE、不模拟网络，因而不证明真实设备的 DMA 可见性、ordered completion、fence 或通知行为。

后续 Core/Native 修订已独立完成 Debug 与 ASan+UBSan 验证，各 4/4 个 CTest 通过，包含 20 个 Core 场景、13 个 polling 用例、native 装载失败测试和 native ABI shim 测试。20 个场景包括 56 位 watermark、过期 RX WQE generation、重叠 WRITE/READ 范围拒绝、READ 源保留、交叉 STOP/QUIESCED、2MiB 分片与空轮询不增加 release 排空及 RX 扫描。见 [Debug 日志](../../thrift/transport/urmalab/validation/v2-core-native-debug.log)、[ASan+UBSan 日志](../../thrift/transport/urmalab/validation/v2-core-native-asan-ubsan.log) 和 [对应源码 hash](../../thrift/transport/urmalab/validation/v2-core-native.json)。这是独立 Core/Native 构建的验证范围，与主工程重建、adapter、TCP 回归及实机验收分别记录。
