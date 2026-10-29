# 28. 应用 on URMA：工作量、所有权与性能验收方法

当前机制与接入边界见[72独立机制](72-independent-mechanisms.md)：通用Core/native、Folly驱动及Prepared资源已迁到独立库。本章的流程/历史性能证据保留；此前标为待提取的能力以72章和公开头为准，不作为新制品硬件结果。

核对日期：2026-10-27。本章依据当前 fbthrift 源码、[AA 基线](61-20261027-aa-baseline-closeout.md)、
[AB 最终判定](62-20261027-ab-final-baseline.md)，以及平级 Redis `d06076e7ac125b41bf938220af15cf0238be37af`
的源码和实测记录。Redis 当前入口为 [URMA.md](../../../redis/docs/URMA.md)；其单机真实 UB 基线、双机旧布局和 GET 接口实验分别引用，不拼接成一套成绩。

**fbthrift 首版已按已知缺陷交付，原严格性能目标仍未通过；本版剩余候选和必需采集均为 0。**
最终选择 AA 制品，未采用随后 server timer 派发预算 16→1 的候选，也未自动回滚已安装文件。
版本、制品和部署状态见[最终交付清单](baselines/fbthrift-urma-rpc-v1-final.json)。
下面的实验模板和故障清单用于新应用或另行授权的研究，不是重新打开本版交付的条件。

可复用的部分是资源状态机、源/目标寿命、事件推进和测量方法；应用仍须适配连接、事件循环、编码输出与最终引用。
独立 `UrmaLab::core/native` 已交付 C++20 SDK 0.3.0/ABI3，**Redis 尚未接入这个 SDK**。
现有 Redis 是另一套 C stream/provider；C ABI、协议互通及任意注册对象直接提交尚未交付。
接口边界见[27章](27-reusable-urma-adapter-design.md)，构建和消费者见[32章](32-independent-urma-sdk.md)、[33章](33-generic-sdk-redis-review.md)。

## 1. 先定义一份业务工作量，而不是只填写 payload

最小可比较单位是“输入与结果合同相同的一次业务操作”。fbthrift 的 `serialize_cpu` 会物化普通 string；`echo_cpu` 使用 IOBuf，但仍经过 RPC 编解码和 handler。Redis SET 包含 RESP、字典更新和对象寿命，GET 有相反的数据方向；持久化/复制另有完成语义。

```yaml
# 实验说明模板；不是可直接交给当前 runner 的配置文件。
identity:
  server_binary_sha256: required
  client_binary_sha256: required
  linked_runtime_and_provider: required
  source_commit: recorded_separately_from_binary
work:
  operation: serialize_cpu | GET | SET
  request_body_bytes: required
  response_body_bytes: required
  actual_encoded_request_bytes: measured
  actual_encoded_response_bytes: measured
  key_distribution_or_request_mutability: fixed | changing
  input_contract: ordinary_copy | immutable_registered | reserve_commit
  output_contract: owned_object | synchronous_borrow | retained_registered_lease
  correctness: contents_and_request_identity_checked
execution:
  load_model: closed_loop | scheduled_arrivals
  connection_count: required
  global_inflight_limit_or_pipeline: explicitly_named
  client_io_threads: required
  server_io_threads: required
  server_business_threads: required
  cpu_allowlist_and_memory_policy: recorded
  persistence_replication_tls: explicitly_enabled_or_disabled
```

普通 API 允许函数返回后修改输入时，库必须拥有稳定副本或保留调用者明确授予的 lease。不可变 prepared 模板可删除这份复制，但属于不同输入合同；同步借用接收回调返回后不能持有指针，也不是普通 owned reply 的等价替换。对照时将合同差异单列，不把接口改变的收益写成纯 URMA 收益。[fbthrift 负载](../../thrift/benchmark/transport_lab/measurement-reference.md)、[Redis 测量合同](../../../redis/docs/urma/performance/measurement.md)

## 2. 统一并发单位，正确使用 Little 定律

| 名称 | fbthrift transport_lab | Redis benchmark 的本文历史实验 |
|---|---|---|
| 连接数 | `K = connections` | `C = clients/connections` |
| 在途控制 | `C = inflight` 是全局上限，按 I/O 线程分配 | `P = pipeline` 是每连接一批命令数 |
| 继续提交 | 请求完成后在限额内补请求 | 一条连接收齐当前批回复后推进下一批 |
| 最大在途 | ≤ fbthrift C | ≤ Redis C×P；不保证一直达到 |
| 业务执行线程 | 由 `*_evb` / `*_cpu` 决定 | 本文 GET/SET 的命令处理在主线程；CQ worker 不是命令线程 |

因此 fbthrift `C64/K4` 与 Redis `C4/P16` 不能因数字相乘相同就视为同负载。源代码：[fbthrift 全局限额划分](../../thrift/benchmark/transport_lab/client.cpp)、[Redis pending/pipeline 推进](../../../redis/src/redis-benchmark.c)。

```text
Little 定律：N_average = lambda * W_average

使用条件：
  同一个系统边界、相同请求总体；稳定运行、平均量存在；
  N 是实测平均在途数，不是配置上限；
  lambda 与 W 包含的成功/失败/超时总体一致；
  对有限窗口说明窗口边界未完成请求及排空处理。

仅在一个请求完成后立即发送下一个、没有主动间隔、错误可忽略时：
  C1 周期 ≈ 1 / QPS。

不成立的替换：
  C_limit / QPS == 实测平均 RTT；
  (connections * pipeline) / QPS == 每条命令 P99。
```

闭环在服务变慢时会降低到达速率，不能据此评价固定到达负载下的排队稳定性。开环要同时记录 planned、admitted、dropped、late、completed、timeout 和排空；只统计成功响应会隐藏过载。尾延迟应使用逐请求计时或明确说明 pipeline 工具的计时点，不从吞吐反推 P99。

## 3. 用三个层次定位，不能把不同层的 QPS 相减

| 层次 | 工作内容 | 需要固定的条件 | 能回答的问题 |
|---|---|---|---|
| 设备/通信基准 | 注册 buffer，SEND/WRITE/READ，指定深度和完成策略 | 操作、方向、字节、队列深度、post/CQE 策略、CPU/NUMA | 设备路径在该条件下是否有能力；不能代替应用 RTT |
| 传输适配 | 帧、credit、CQ、重排、lease、TCP 同字节对照 | 注册布局、应用写预算、copy/borrow、实际 WR 大小 | 多余复制、分片、协议和交接在哪里 |
| 完整应用 | RPC/RESP、编解码、handler/DB、回复合同 | 相同业务语义、线程、连接、到达模型、持久化等 | 用户可见收益及系统资源代价 |

Redis 历史实验中，应用写预算曾先把请求拆小，导致“把 WR 上限调大”没有验证预期机制；后来固定 2 MiB 注册布局及应用写预算，只改变本地 WR cap，并增加 copy/borrow 对照，才区分了复制与渐进交付。这一教训适用于 fbthrift：`slot_bytes`、序列化输出链、`sendChunkBytes`、provider max_msg、远端窗口和本次可用 credit 共同决定实际 WR，配置值不能替代计数。[Redis 三层分析](../../../redis/docs/urma/performance/analysis.md)、[容量/完成单位](../../../redis/docs/urma/performance/completions-and-object-pool.md)

```cpp
// 只是理想下界，真实值还受源/调用/信用边界影响。
wr_lower_bound = ceil(encoded_bytes / effective_wr_payload);
actual_wr_per_operation = delta_accepted_data_wr / same_window_operations;
wr_per_post = delta_accepted_wr / delta_successful_post_calls;
cqe_per_wr = delta_valid_tx_cqe / delta_accepted_wr;
notifications_per_cqe = delta_cq_notifications / delta_valid_cqe;
// 必须分别报告分母、方向、数据/控制及窗口；不要把空分母填成0。
```

## 4. CPU 预算：谁承担工作，是否只是换了一条线程

至少同时看客户端、服务端、业务 owner、CQ owner、CPU worker 和后台池/退役线程。允许某进程 4 个核不等于每个线程独占核心；一个 I/O owner 接近一核即可限制整个连接组，即使机器总体 CPU 很低。

```cpp
thread_cores = delta_thread_cpu_ns / observation_ns;
cpu_ns_per_operation = delta_process_cpu_ns / same_window_completed_operations;
total_cpu_ns_per_operation = server_cpu_ns_per_operation + client_cpu_ns_per_operation;
// 最后一项要求各端各自与对应业务总体对齐，不能拿生命周期CPU除以另一轮成功数。

// 受当前执行结构限制的粗上界，不是性能保证：
owner_capacity_rps <= available_owner_cpu_ns_per_second / owner_cpu_ns_per_operation;
```

保留两组资源口径：①相同业务核，URMA 允许额外 CQ 核；②相同总核预算。只看主线程 CPU 下降，会把搬到 CQ worker 的工作当作删除；只看 QPS，也会漏掉忙轮询提高 CPU/请求的代价。

Redis 1MiB GET 的同 stream 合同对照中，C1/P1 owner 为 9798.16 QPS、thread-read 为 8812.90，删除交接提高 11.18%；C4/P16 两组范围重叠，不能统一选择 owner。两者 TCP 对照都使用 owned reply，因此 stream 相对 TCP 的收益还包含消费合同变化；它不是普通 hiredis 的透明提速。[Redis owner 证据](../../../redis/docs/urma/history/performance-20261020-owner-get.md)

fbthrift 早期 `retainedWriteBytes()` 扫描预分配 `128×272` 个 Part，旧 server record self 为 30.68%–35.89%；现有 [Core](https://gitcode.com/m0_55516326/urmalib/blob/main/Core.cpp) 已改为增量计数。旧热点证明删除扫描有依据，不是最终 AA 的热点比例，也不能把多轮累计收益全归这一项。[历史热点](25-20261022-os-record-analysis.md)

选定 AA 的 C64/K4/SEND64 CPU 方法 QPS 相比 TCP 高 8.31%，但 client CPU/RPC 高 57.55%；EVB 方法 QPS 低 22.81%、client CPU/RPC 高 19.39%。业务交给 CPU worker 与直接在 EventBase 执行会改变排队、回复发布和批量形成。CPU 方法的吞吐胜出不能证明 URMA 已无额外成本，单个 owner 接近满核也不能独自证明是硬件队列容量不足。[AA 实测与边界](61-20261027-aa-baseline-closeout.md)

## 5. 批量 post、选择性 CQE 和通知合并是三种机制

| 机制 | 直接减少的量 | 不能推出的结论 | 必须维持的不变量 |
|---|---|---|---|
| 批量 post / poll | API 次数、构造/循环固定开销 | WR、CQE、网络包一定减少 | 对 accepted/unposted/uncertain 分类；批次部分接受不能整批重发 |
| 选择性发送 CQE | 发送 CQE 数及对应回收工作 | 接收 CQE、远端消费/credit 也减少 | provider 能证明尾完成覆盖哪些前缀；批尾/停止前必须有可回收锚点 |
| 通知合并/适度 moderation | 唤醒、wait/ACK/rearm 次数 | CQE 数或硬件 IRQ 与软件回调数相等 | ACK 实际收到的通知数；arm 后重查；达到公平预算仍要续调度 |
| 大 WR / 跨请求聚合 | 数据 WR 及其完成数 | 一定降低 C1 时延 | 首片交付、源持有期、头阻塞和大请求公平性可接受 |

```cpp
result = post(batch);
switch (result) {
  case Accepted: commit_local_ledger(batch); break;
  case Unposted: restore_only_proven_unposted_reservations(); retry_later(); break;
  case Uncertain: retain_all_potential_dma_resources(); fail_and_retire(); break;
}
// 某些API明确提供可信accepted-prefix时，可以按其合同结算；不能自作推断。
on_successful_anchor_cqe(id, generation) {
  validate_known_anchor_and_provider_completion_coverage();
  release_only_covered_local_sources();
}
```

Redis bond 产品仍逐 WR 请求完成，历史计划没有放开选择性完成，理由涉及物理 SQ 分流和内部记账；这不能直接判定 fbthrift 同样必须禁用。fbthrift 的完成组不跨 `postBatch`，每批强制尾 signaled；Native 请求 strong placement、完成排序，READ 加 fence。本地 UMDK 的 `bondp_post_send_wr_no_store` 对一条 WR 链只调度一次，链内同 path；`standalone-iodie` 也不能等同所有 bonding 配置。**能力须按完成组、排序域、目标 SDK 版本验证，不能由另一个项目推断启用或禁止。** 目标 SDK、`outorder_comp` 以及按 WR 增/可见 CQ 减的长期 `sqe_cnt` 合同仍须核对；正常短压测不足以证明错误和恢复路径。配置 `signal_every=16` 也不等于实测每 16 WR 只有一个 CQE。[Redis 第 8 项边界](../../../redis/docs/urma/performance/optimization-plan.md)、[fbthrift Native post](https://gitcode.com/m0_55516326/urmalib/blob/main/NativeProvider.cpp)、[Core 完成账本](https://gitcode.com/m0_55516326/urmalib/blob/main/Core.cpp)、[当前源码与负载模型](26-current-flow-and-load-model.md)

## 6. 主动 CQ 推进可以不依赖中断，仍须有预算和明确所有者

```cpp
// 方法伪代码：执行主体是连接的I/O owner，不是任意调用线程。
on_owner_turn() {
  consume_required_async_errors_and_release_notifications();
  do {
    n = poll_owned_cqs_bounded();
    dispatch_valid_completions(n);
    post_ready_work_without_waiting_for_completion();
  } while (active_work && within_time_and_count_budget());

  if (busy || more_local_work) enqueue_next_event_loop_turn();
  else if (adaptive_timer) schedule_bounded_backoff_timer();
  else { arm_cq(); if (poll_owned_cqs_bounded()) enqueue_next_turn(); }
}
```

busy 和 adaptive/timer 无须订阅 CQ 通知 fd；timer 等待或 EventBase 自身仍可能有系统调用，不能说整个应用无中断。共享 EventBase 时，忙轮询也必须让其他连接、timer、错误、关闭和普通业务回调得到进展。独占 CQ 核纯 busy 是另一种资源配置，要记录额外核与空闲成本。

fbthrift 旧实现虽然 `cq_arm_calls=0`，仍注册 CQ fd，busy/adaptive+timer 进入 `wait_jfc`，服务端 10 秒 BPF 出现百万级 epoll/ioctl。修复必须改变**订阅行为**，不只是把 arm 开关置零。当前 `PollingConfig::usesCqEvents()` 约束构造与 reattach；跨线程 lease release 和 async error watcher 仍保留。[轮询合同](../../thrift/transport/urmalab/PollingPolicy.h)、[事件接入](https://gitcode.com/m0_55516326/urmalib/blob/main/FollyTransport.cpp)

Redis 单机真实 UB 的 64KiB SET/C1/P1，owner 直接 CQ 检查 32µs 得到 49677 QPS，TCP 为 36711（+35.32%）；同组 0µs URMA 为 22800。两端活动 CPU 各接近一核，stat 近似窗合计 CPU/命令为 40.598µs，对照 TCP 24.347µs（+66.7%）。因此这是吞吐换 CPU 的实测，不是全场景效率最优；活动窗满核也不能证明空闲时持续满核。其 `OWNER_SPIN_US`（检查 readiness）、`RX_WORKER_SPIN_US`（worker 查 RX CQ）、`DIRECT_CQ_US`（owner 推进）不是同一个开关。不能以“已 busy”替代核对谁 poll 哪个 CQ，也不能把 Redis 的 32 µs 当作 fbthrift 最优参数。[Redis 轮询与资源](../../../redis/docs/urma/performance/status.md)、[owner 推进入口](../../../redis/src/urma.c)、[RX worker](../../../redis/src/urmatransport/ub_provider_rx_worker.inc)

DataSystem 也说明不能只读策略名：本地基线 `8fc5f28ae8219ad8dfbd05574622234823418323` 的 `urma_event_mode=false`，`PollJfcWait()` 默认调用 `poll_jfc`，**空 CQ 后调用请求 1 µs 的 `nanosleep`**。因此默认非事件模式不是无限纯自旋，也不是无调度等待；实际睡眠/重新调度时间不保证等于请求的 1 µs。存在 `wait_jfc` 分支亦不证明事件链可用：该基线 `Init` 创建 JFCE，但 `UrmaJfc::Create` 把 `jfcConfig.jfce` 设为 nullptr，不能从配置开关推断完成了 JFC/JFCE 绑定或实测验收。独立 `UrmaPollJfc → CheckAndNotify → 业务线程唤醒` 的发现、通知与调度跨度仍属于端到端延迟。[默认 flag](../../../yuanrong-datasystem/src/datasystem/common/flags/common_flag_define.cpp)、[poll/通知实现](../../../yuanrong-datasystem/src/datasystem/common/rdma/urma_manager.cpp)、[JFC/JFCE 创建](../../../yuanrong-datasystem/src/datasystem/common/rdma/urma_resource.cpp)

<a id="timer-dispatch-tail-lesson"></a>

### 6.1 共享 timer 的预算影响业务回调与批量，不能只数系统调用

当前 [SharedPollTimer](https://gitcode.com/m0_55516326/urmalib/blob/main/FollyTransport.cpp) 在 EventBase 的 after-loop 回调合并待重设 timer；
这里是普通 loop callback 之后，**不是保证晚于同轮所有其他 after-loop 回调**。
到期工作通过下一轮 callback 续跑，取消、重入、detach/attach 仍须维护节点与回调寿命。
每个 owner 进入 `drive()` 后可在 `Core::progress(64)` 内同步交付 RX、执行 Rocket parser 和短 handler；
`owner turn=1` 不等于一个 CQE 或一个 RPC。共享 timer 每批派发多少 owner，又是外层独立预算。

AB 只改 server 共享 timer 派发预算 16→1，client 保持 16；固定 C64/K4/SEND64、EVB、gather8、10µs timer 和 8µs spin。
三次无 profiler 对照与两次 app 轮独立记账：

| 无 profiler control 中位 | server 16 | server 1 | 变化 |
|---|---:|---:|---:|
| QPS | 269982 | 314265 | +16.40% |
| 平均 RTT µs | 199.340 | 177.134 | −11.14% |
| client CPU µs/RPC | 2.669155 | 2.633855 | −1.32% |
| P99 桶上界 µs | 311.295 | 380.927 | **+22.37%** |

实际非空 timer 批次从约 2.35–2.43 owner 降到 1；server 非零 `dispatches == dispatch_clock_reuses`，证明预算命中。
app 的同请求样本中，`writeBegin→writeSubmitted` 56.544→37.947µs，`writeSubmitted→writeEnd` 19.713→29.989µs。
它支持“更早返回事件循环，提交前等待减少”，同时表明等待可能转移到完成观察阶段；两段之和改善不能抵消 P99 回退。
后段包含完成发现、lease 和回调，不能称裸 DMA 时间；不同 app/control 窗口也不能相减拼 RTT。

预先规定 P99 回退不得超过 5%，三次实际均回退约 22%–25%，因此拒绝候选，默认 16 保持。
生命周期 WR/post 从 1.390→1.219、Part/write 从 8.423→6.370，说明聚集也变化；业务工作量不同，不能据此独自证明 P99 的唯一原因。
这给新应用的规则是：同时固定循环预算、业务回调边界、批量和尾延迟约束；机制命中及均值变好不能代替完整判定。
[最终原始证据、配对和判定](62-20261027-ab-final-baseline.md)

## 7. 大块 READ/WRITE 必须从最终数据所有权设计

先画源和目标的寿命，再选择操作；“单边”不是“无协议”。

| 路径 | 数据/控制依赖 | 源何时可复用 | 接收内存何时可再次授信 |
|---|---|---|---|
| SEND | 预投递数据 RQ；请求/回复帧 | 对应本地完成覆盖得到证明后 | 应用最后引用释放且满足接收队列协议后 |
| WRITE_IMM | 建链交换目标窗口；数据 WRITE＋通知 | 本地 WRITE 完成覆盖得到证明后 | 应用消费完目标范围；通知 RQ 可提前补，不代表数据可覆盖 |
| READ | 已有消息携源描述；接收方投 READ；本地完成；归还源确认 | 描述本地完成 **且** 对端 READ 确认/安全退役 | 目标应用引用结束且本地 DMA 已结束；源与目标分别结算 |

```cpp
// 建链时交换segment/窗口/epoch等；业务消息携索引、offset、length、sequence。
send_offer_with_existing_request_or_control_message(source);
source.keep_immutable_until(local_descriptor_done && peer_read_acknowledged);

target = try_acquire_pre_registered_final_buffer();
if (!target) apply_documented_backpressure_or_observable_fallback();
else {
  pin(target); post_read(source, target); return_to_event_loop();
  // 超时不是DMA停止证明。
  on_read_cqe() { validate(); publish_to_application(target); send_or_piggyback_ack(); }
}
```

Redis READ 让大 SET 直接填入 parser 能接管的注册 querybuf，删除 RX→querybuf 的正文复制；源 descriptor 与短 RESP 前缀共用消息，ACK 尽量随回复/credit。它仍多了 READ 操作和完成依赖。小 SET 强制逐命令 READ 曾破坏 pipeline WRITE 聚合，后来按大小保留聚合 WRITE；这不是放弃 READ，而是按复制收益与控制依赖选择路径。阈值必须扫描尺寸、并发和源连续性，不能固定照搬 256 KiB。[SET READ 实现与证据](../../../redis/docs/urma/reference/set-read.md)、[实际状态机](../../../redis/src/urmatransport/ub_stream.c)

Redis 固定基线的 1MiB SET/C4/P16、32µs 直接 CQ 配置为 URMA 36523、TCP 5025 QPS（7.269倍），
限定单机真实 UB、prepared 不可变源和 owned 回复。每连接只有一个 pending SET READ，P16 不是 16 次并行 READ。
另一次 0µs 配置的 PROF 中，注册模板使 `bench_output_append` 约 72.27→0.208µs/命令，直接 READ 消除了原约 41.31µs 的 RX→querybuf copy 活动；
这些是不同窗口、部分父子区间，不能相加成 32µs 配置的 RTT 或单位 CPU。
未满足完整三参数 SET、单注册 chunk、值长度及窗口条件时继续 WRITE；现有 256KiB 门槛不是全尺寸扫描的最优值。
[Redis 固定基线与阶段定义](../../../redis/docs/urma/performance/baseline.md)

fbthrift 当前在建链选择 SEND/WRITE/READ，尚未实现逐消息自动切换。WRITE/READ 的大包收益已有旧二进制样本，适配器零 staging copy 不代表普通 string 不物化。进一步自适应模式需要版本协商、逐消息模式标记、独立 credit/完成账本及混合尺寸公平性，不能只在发送函数按长度改 opcode。[传输设计](14-v2-transport-and-validation.md)

## 8. 零拷贝要列出每一份正文经过的存储

```cpp
// RPC：直接构造最终编码输出，避免普通序列化buffer -> 注册TX的二次搬运。
registered_output = tx_pool.try_acquire();
serialize(application_object, registered_output);
post_with_lease(registered_output);

// RX：传递注册窗口视图和lease，不自动把普通对象也变成借用对象。
rpc_iobuf = make_movable_iobuf(rx_registered_span, rx_lease);
decode_to_owned_string_or_to_supported_iobuf_view(rpc_iobuf);
```

| 复制/写入 | 如何判断 | 可消除方式及合同 |
|---|---|---|
| 应用生成/修改对象 | 应用阶段、对象容量/分配计数 | 这是业务工作；固定模板需显式声明，不能偷偷消除 |
| 序列化写入 | 生成代码写最终输出 | 直接写注册池；编码本身仍写字节 |
| 稳定发送副本 | 普通 API 返回后输入能否修改 | immutable lease 或 Reserve/Commit 可避免；普通复制合同必须保留 |
| transport staging | `copied_tx_bytes/copy_rx` 等准确范围计数 | 注册源 ownership 接管/SGE 与 movable RX |
| 接收物化到 string/reply/querybuf | parser/反序列化与 allocator/PROF | 显式 view/借用，或 READ 到最终存储；不能冒称对任意对象透明 |
| IOBuf/lease 元数据分配 | allocator、元数据池命中、调用链 | 池化和复用；正文零复制不保证零分配 |

Redis GET 注册对象源削减发送复制；显式 stream 借用又删除普通 reply 接收复制，但双方合同不同。数据库对象被覆盖/删除时仍有在途 pin，不能直接把 DB 最后引用等同物理可回收。fbthrift 的 IOBuf 最后引用可能由 CPU worker 释放，`MetadataPool` 的同步也不能因 Core 是 owner 线程私有而删掉。[Redis 注册池](../../../redis/src/urmatransport/ub_registered_pool.c)、[GET/SET 寿命](../../../redis/docs/urma/reference/registered-objects.md)、[fbthrift 序列化](13-serialization-and-registered-memory.md)

## 9. 热路径不做注册；冷路径也需要容量和建链时延预算

```cpp
// 启动/后台：只有完整准备成功的块才发布给业务。
reserve_budget(); allocate(); prefault(); register_segment(); publish_ready();

// 业务：有限、非阻塞申请。
buffer = pool.try_acquire(size_class);
if (!buffer) { count_miss(); backpressure_or_explicit_fallback(); }
// 不在此mmap/register/import，不能等待后台扩容完成。
```

容量不能只按 payload 算。头、对齐、size class、source pin、远端 credit、RX lease、pipeline 冷态模板和 quarantine 都占内存。Redis 64 KiB value 加 SDS 头/NUL 会进入更大 class；fbthrift 2 MiB 大包实测每端 HugeTLB 为 SEND 70 MiB、WRITE/READ 130 MiB，另有普通 RSS/PSS。不同采样时刻的峰值不可直接相加。[内存实测](25-20261022-os-record-analysis.md)、[Redis 注册对象预算](../../../redis/docs/urma/performance/optimization-plan.md)

```text
容量估算（平均工作集，不是突发下的安全上限）：
  retained_tx_bytes ≈ byte_arrival_rate × source_hold_time
  held_rx_bytes     ≈ byte_arrival_rate × application_hold_time

实际准入预算还应覆盖：
  posted/远端承诺窗口 + 已持有数据 + 控制/READ保留槽 + burst_headroom
  + 建链预备资源 + 退役资源 + quarantine。
```

进程池可按 device/context/NUMA/权限域共享 arena 和 segment，再按连接分配窗口/credit；不能把承诺给多个 peer 的同一 RX 范围重复借出。N 个进程完全互连时，独立 peer 导入仍可能有 O(N²) 全局规模；共享池删除每连接重复注册，不删除每个不同 peer 的授权关系。

建链 hello 一次携版本、能力、端点身份、池 epoch、segment/import 所需信息和本连接窗口，避免“先问 pool ID，再请求描述”的额外往返。JFC/JFCE/JFR 的本地指针不传给远端；只传协议实际需要的标识和授权。预备 Jetty/窗口、远端 segment cache、后台回收都要有上限、失效和隔离；缓存命中、未命中、重连、短连接及 N×N 是不同实验。[fbthrift 进程池/短连接](15-process-pool-and-short-connections.md)、[池实现](https://gitcode.com/m0_55516326/urmalib/blob/main/ProcessMemoryPool.cpp)、[建链](../../thrift/transport/urma_rpc/TransportFactory.cpp)

### 9.1 描述符也要按同时存活的工作预算，不能给每个空操作预留最坏容量

fbthrift 曾为每个 write 预分配 `maxParts` 个 Core Part 和 adapter Lease；增大容量后，两份矩阵随
`maxWrites × maxParts` 增长。没有 pool miss 仍可浪费大量普通内存，注册 arena 也解释不了这部分 RSS。
当前实现改为：

```cpp
// 实际结构的简化，初始化时分配；不是逐次 write 创建容器。
Core::parts_                 = fixed_ring(txSlots);       // 固定地址，供 Flight 引用
UrmaAsyncTransport::staging = fixed_lease_nodes(txSlots); // 每次 write 私有链
Operation_and_Pending      = fixed_entries(maxWrites);  // 只保存范围/链头等
// 总量 O(txSlots + maxWrites)，不再是 O(maxWrites * maxParts)。
```

容量证明依赖实际准入合同，不能只凭 `Lease` 是 move-only：

1. 全局 TX 池仍先占用本连接 `freeTx` 配额；写入只接受同一 Core 的 TX，拒绝 RX 和 foreign lease。
2. Part 持有 TX 到整个 operation 完成；成功按 FIFO 退役，因此环范围能按前缀复用。FIN 另占 TX 槽，只会减少可用份额。
3. Flight 的 Part 地址固定；失败/uncertain 停止新写，尚可能 DMA 的资源不复用。
4. adapter 的 `writeStarting/releaseIOBuf/完成回调` 可重入；每个操作必须保留自己的暂存链，不能替换成单个 scratch。
5. 部分 `acquireTx` 失败时，**先归还全部预留节点和已借 lease，再调用用户 `releaseIOBuf`**；否则内层重入可能在实际 TX 已空闲时遭遇假耗尽。

本地真实构造分配请求 Core＋adapter 从每连接 71278976B 降到 3242608B；这不是 RSS 或设备注册内存。
随后 AA 同容量 K4 control 实测：CPU 方法 client RSS 峰值中位 285.95→27.45MiB、server 385.59→128.85MiB；
EVB client 286.18→29.98MiB、server 301.43→43.90MiB，各约降 256MiB。注册 arena 和配置容量未缩小。
本地分配计数与目标 RSS 是两份相互支持的证据，不能把投影值冒充硬件结果，RSS 也不能直接加 HugeTLB 当总物理用量。
[实现、重入反例和软件验证](validation/20261027-y-transport-review.md)、[AA 容量实测](61-20261027-aa-baseline-closeout.md)

若新应用允许任意外部注册源、lease 切片或提前释放，`txSlots` 可能不再约束描述符总数；必须另外设置有界 reservation。
不能复用这里的数组大小，却删掉这几项容量依据。

## 10. 背压、错误和 quarantine 是性能设计的一部分

以下不变量必须与正常性能一起验收：

```cpp
assert(credits_granted <= actually_reusable_remote_capacity);
assert(!reuse_source_until_local_and_remote_lifetime_conditions_hold);
assert(!move_or_free_pending_read_target);
assert(generation_matches_before_recycling_slot);
assert(no_transparent_business_replay_after_uncertain_execution);
assert(quarantined_resources_remain_charged_to_budget);
assert(reentrant_unposted_work_has_a_future_progress_turn);
```

停止、超时、取消、收到 FIN、最后业务引用释放，都不是单独的 DMA 停止证明。无法证明安全时保留整个可能被 DMA 访问的资源闭包并隔离；设置隔离预算和拒绝准入，不能靠释放内存恢复“漂亮的 RSS”。Redis 双向 READ 特意保留本地 READ 槽，避免双方都拿满等待 ACK 的源槽而互等；fbthrift 停止/退役同样需要本地与远端条件。[Redis 故障合同](../../../redis/docs/urma/reference/set-read.md)、[fbthrift 两阶段退役](14-v2-transport-and-validation.md)

池耗尽可按已声明合同回压或回退普通复制，严格零复制模式应失败/等待可调度的资源归还，不能静默现场注册。不能把资源池 miss=0 的正常短压测当作耗尽、长持有、断连和设备异常测试。

## 11. 观测必须说明时间窗、分母与扰动

| 证据 | 正确用途 | 禁止替代 |
|---|---|---|
| 无 profiler control/formal | 吞吐、逐请求时延、错误率 | 采样轮 QPS 直接作为优化成绩 |
| 应用 PROF | 明确函数区间、关联 ID、attempts、采样率 | 父子阶段相加为 RTT；墙钟当 CPU；post→CQ 当裸 DMA |
| perf stat/proc/TID | CPU、切换、fault、PMU覆盖、runqueue | 生命周期 CPU 除另一段 RPC 数；低整机CPU排除单owner饱和 |
| record | 按 TID 的 self/inclusive 调用路径 | Self+Children；未解析地址猜成 memcpy；top未打印当零 |
| BPF syscall/offcpu | 调用频度、等待状态、runnable排队 | futex次数等于锁竞争；offcpu+runqueue相加；缺客户端当零 |
| OS/设备 | RSS/PSS/HugeTLB、NUMA、swap/reclaim、PSI、IRQ、端口 | minor fault等于内存不足；net/dev代表UB流量；磁盘分区/整盘叠加 |

严格同窗需要每个端点保存窗口起止、完成总体及对齐误差；本地 monotonic 时间不能直接跨机器相减。无法严格同步时标为 approximate 并保存偏差。finite window 还需说明 warmup、inflight-at-begin/end 和 drain；成功 cohort 与时间窗口成功数不能混用。[fbthrift 计量](../../thrift/benchmark/transport_lab/measurement-reference.md)、[Redis PROF 定义](../../../redis/src/urmatransport/ub_prof.h)

测点名还须回到实际调用者验证。历史 `requestSent` 兼容回调可能在响应时补发，不能直接作为物理发送时间；
`replyReady→processEnd`、`writeBegin→Submitted→End` 的边界也必须沿生成处理器、WriteBatcher、transport callback 核对。
已关联同请求的六个 server 阶段可校验父子和/计数/覆盖，但只覆盖 server 本地片段，并非完整跨机 RTT。
[当前流程和测点](26-current-flow-and-load-model.md)、[历史测点纠正](50-20261026-p-results-and-convergence.md)

系统干扰必须量化：采集器 CPU/磁盘/SSH 流量、CPU 共享/迁移、NUMA 页归属、频率/温控、背景负载。fbthrift 10月22日 OS 原件记录该历史采集批累计读取约 3.25 GB，URMA 条件下普通网口也有采集流量；不能把主机 I/O 全算成业务。Redis 双机 TCP 曾接近已知 10GE 上限，而 fbthrift 当前证据没有同样的链路上限结论，不跨批套用。[fbthrift OS](25-20261022-os-record-analysis.md)、[Redis 双机边界](../../../redis/docs/urma/history/performance-20261020-owner-get.md)

观察开销用 `control → app/stat/record/BPF 各自独立轮 → control` 或随机交替估计。采集、解码、业务、退出分开验收：record 原件成功但 decode 超时，不等于 RPC 失败；业务成功但 client BPF 未启动，也不等于双端诊断完整。先保全原件与结果，再解码，不为符号输出缺页重跑全部业务。

## 12. 把计数器和消融实验写成验收合同

下表中的名字是需求示例，**不表示两个项目均已有同名字段**。已有字段先复用；新增字段要说明 owner、更新成本和窗口。

| 类别 | 必要计数/分布 | 直接验证的机制 |
|---|---|---|
| 业务 | offered/admitted/completed/error/timeout/cancel、逐请求 RTT、inflight 积分 | 负载相同、Little 边界、过载未被成功率筛选隐藏 |
| 传输 | accepted WR、post calls、WR/post 分布、TX/RX CQE、signaled WR、控制字节 | 批量/选择完成/大块是否实际生效 |
| 通知/循环 | poll/empty、CQ event/arm/wait/ack、yield、timer 延迟、loop busy | 是否仍进入通知慢路径；空轮和公平预算 |
| 交接 | enqueue/dequeue、queue depth、同 ID queue wait、eventfd wake | 工作是否转移、合并是否减少唤醒与排队 |
| 源/目标 | staging copy bytes、实际 registered bytes、direct READ coverage、fallback 原因 | 零复制范围和模式覆盖，而非仅配置开关 |
| 内存/资源 | register/import/create 次数与耗时、pool ready/free/held/miss、epoch、FD/connection、retiring/quarantine | 热路径慢操作为零、冷路径有界、隔离未逃逸预算 |
| 安全/退出 | uncertain post、错误 CQE、代际不匹配、credit blocked、drain、graceful/forced | 优化没有损害回压/故障/资源寿命 |

```yaml
# 一次消融实验的验收记录示例；不是现有CLI。
hypothesis: retained_bytes_query_scan_limits_io_owner
baseline: fixed_binary_and_identical_workload
treatment: incremental_retained_slot_counter_only
repeats: at_least_3_with_randomized_or_alternating_order
control: no_profiler
mechanism_check:
  same_returned_retained_bytes_under_all_tested_lifetimes: required
  scan_work_removed_in_source_and_local_tests: required
  target_hotspot_reduction: pending_measurement
outcomes:
  qps_rtt_p99_errors: compare_per_run_and_spread
  client_and_server_cpu_per_operation: compare_same_window
  registered_memory_and_quarantine: no_unaccounted_growth
failure_matrix:
  - unposted_then_retry
  - uncertain_acceptance
  - out_of_order_completion
  - callback_reentry
  - slow_receiver_and_pool_exhaustion
  - close_with_dma_and_remote_ack_pending
```

不要一次改变 payload、线程、allocator、WR cap 和轮询后把全部变化归到某一个函数。先做可独立开关的消融，再按声明范围验证组合和交互。混合尺寸/并发、短连接、idle、长稳和故障应在立项时选择与目标相关的范围；未测项保留限制，不能在已约定的停止点不断增加前置。显著改善不要求所有指标同时减少，但必须明确交换：更多核、更高注册驻留、更长源寿命，分别换取什么吞吐/尾延迟收益。

## 13. 把失败经验转成可复用的检查

| 已观察问题 | 应检查的具体机制 | 可证伪规则与限制 |
|---|---|---|
| busy/adaptive 仍出现百万级 epoll/ioctl | CQ fd 是否仍注册、wait/ACK 是否仍进入 | 配置、订阅、arm、wait 四者一致；release/error fd 仍须进展 |
| 小包状态查询扫描全部预分配 Part | 查询频率 × 容量，而非有效字节 | 高频计数改增量维护，同时用重入/失败/FIN 参考计算校验 |
| AA 之前容量增加导致约 256MiB/端额外 RSS | operation × 最大 Part/Lease 矩阵 | 描述符也用有界总池；保留 FIFO、稳定地址与输入准入依据 |
| AB 提交前阶段缩短，P99 却一致恶化 | owner 派发、业务回调返回时机和聚集一起改变 | 固定尾延迟门槛；不能用均值或 app 样本救回失败 control |
| Redis 小 SET 逐条 READ 破坏 P16 聚合 | 每消息 offer/READ/ACK 依赖是否大于复制收益 | 看实际 READ 覆盖、WR/命令及控制字节；不能只按“单边”命名判断 |
| Redis GET stream 很快，但普通 owned reply 仍复制 | 输入/输出所有权和最终接收存储 | 同合同 owner/thread 才能归因线程；stream 收益不冒充普通 API 收益 |
| DataSystem 非事件路径仍等待 | 空 CQ 后 `nanosleep`、CQ 线程及应用通知 | 读取具体分支/关联；不能从 busy/event 名称推断无等待或已验证中断 |
| 六项短链业务成功，早期退役仍不完整 | 终态是否等到、每阶段是否有进度来源 | 业务完成、设备退役、最后 lease 分开；H/I 后续已通过相应终态，旧失败不是当前状态 |
| 乱序 CQ 先见 QUIESCED 后见 STOP | 是否过早授权 DMA 资源退役 | 缓存早到确认，匹配 STOP 的序号后才授予 quiesced；重复/不匹配仍拒绝 |
| Redis 无遗留 PID，但退出经历 SIGKILL | 主线程状态与整个线程组寿命不同 | graceful/escalated/forced 分开，强杀不是正常退役证据 |
| record 解码 300 秒超时 | 原件、decode 子步骤、符号化与采样覆盖 | 保留 capture；分步有界解码，不把 RPC 成功改成失败，不盲目重跑业务 |
| 报表源码已更新，但终端仍缺字段 | 实际导入路径、版本、哈希、分页预算 | 缺失显式 unknown；不能将未打印的线程/符号/BPF当0 |

来源：[早期系统画像25](25-20261022-os-record-analysis.md)、[资源终态36](36-20261023-h-retirement-and-idle-cap.md)、
[通知与退役37](37-20261023-i-retirement-and-timer-profile.md)、[乱序关闭回归](validation/20261027-y-transport-review.md)、
[最终对照62](62-20261027-ab-final-baseline.md)、[Redis 退出与线程证据](../../../redis/docs/urma/history/performance-20261020-owner-get.md)。

Cornflakes 多字段 SG 是另一个有用反例：固定业务结果和总字节后改变字段数、来源和 ownership；应与“直接编码到注册输出”比较，
不能只与普通堆 staging 比较。少复制可能增加 SGE/WR、源持有量和完成账本；本地 CPU 探针不代表 NIC 收益。
当前 SEND gather 只聚合同一 write 的已有注册 Part，不等于任意业务字段借用或免序列化。
[40章 SG 分析](40-cornflakes-scatter-gather-probes.md)、[41章方向审阅](41-rpc-evolution-on-fbthrift.md)

## 14. 新应用接入时，先判断公共层能否满足存储与事件合同

```text
业务对象 -> 编码/准备 -> TX 稳定源 -> WR -> 本地完成覆盖
                                            |
                                   远端完成/消费协议
RX 目标 <- 应用最后引用 <- 解码/借用 <- CQ/重排/信用
```

这张存储与事件图比“是否有连接抽象”更能决定复用范围：

| 应用合同 | 当前可复用内容 | 需要应用或接口另行完成的部分 |
|---|---|---|
| C++20、可接受本库 TX lease、有单 owner 循环 | core/native、信用、批量、注册池、退役 | 将 fd/timer/yield 接到自己的循环；把编码器输出接到 TX lease |
| Folly/Thrift RPC | 已有 AsyncTransport、IOBuf factory、Rocket routing 集成 | 普通 string 解码仍物化；CPU worker 最后释放 IOBuf 时须保留跨线程归还协议 |
| Redis C `ConnectionType` | 可复用设计和测试场景，现有 C stream 可对照 | 本 SDK 无 C ABI；需要 ae/deferred/barrier、短写/可写恢复、fork 与对象释放桥 |
| Redis GET 已注册数据库对象 | 注册 span/pin 的寿命思想可复用 | 当前 Core 只接同 Core TX；外部 source/pin 接口未交付，不能直接把 DB 对象当 TX lease |
| Redis SET 长期持有接收数据 | 接收 lease 与最后引用可复用 | 有限 RX 窗口不能长期充当数据库对象池；选择物化或直接 READ 到独立对象存储 |
| 对象存储或数据系统 | provider、注册域、区间校验、完成与退役合同 | 对象 descriptor/control 与 stream framing 分离，不必伪装成 socket 字节流 |

Redis `write/writev` 返回已接受的字节前缀，fbthrift `writeChain` 异步通知整次写；设备 Accepted/Unposted/Uncertain 又是第三层状态。
不能把“传给 Core 成功”直接映射为 Redis 所有字节可由调用者立刻释放，也不能对不确定前缀自动重发。
已有 [ub_stream.h](../../../redis/src/urmatransport/ub_stream.h) 的不可变 source pin、read-turn、RX peek/consume、pending READ、owner PID 合同，
应逐一映射，而不是仅换函数名。其 source release 明确是 owner 上的非阻塞叶回调，不允许随意执行应用重入；fbthrift 则必须处理用户写回调重入，二者不能混为一个默认回调合同。

独立 SDK 的 `stream_consumer` 使用软件 provider 在进程内模拟 SEND，证明不依赖 Folly/Thrift 的字节流、回压和释放可以工作；
它既不是 Redis wire，也不是目标 URMA DMA 测试。分别记下五种结果，避免把“通用”作为无边界结论：

```text
method_review       = 工作量、执行、存储和失败合同明确
library_reuse       = 独立构建/安装/迁移/嵌入及软件消费者通过
application_adapter = 该应用连接、事件、协议和对象寿命映射已实现
device_validation   = 声明 SDK/设备/场景中的功能、退出及安全回收通过
performance_result  = 同合同/资源/身份下的收益、代价与未测范围
```

现有 core/native 达到独立软件复用；fbthrift 有应用集成和按场景保存的目标结果。
Redis 自身实现的既有验收不属于新 SDK 的迁移验收。接入和独立交付边界见[27](27-reusable-urma-adapter-design.md)、[32](32-independent-urma-sdk.md)、[33](33-generic-sdk-redis-review.md)。

## 15. 先固定结束规则，再选择有限证据

```yaml
# 新任务的计划模板，不要求对已结束的 fbthrift 首版再执行。
scope: explicit_operations_sizes_concurrency_resources
identities: source_and_binary_and_runtime_recorded_separately
candidate: one_falsifiable_mechanism_with_effective_counter
comparison: same_contract_and_binary_when_runtime_option_allows
correctness: invalid_or_missing_evidence_cannot_pass
metrics: qps_mean_tail_cpu_memory_with_predeclared_limits
stop: fixed_repeats_and_fixed_candidate_count
fallback: immutable_known_result_with_explicit_defects
incomplete: retain_unknown_and_finish_at_declared_scope
```

先用已有全景找一个能被证伪的问题；若只是缺页/符号/分析器错误，优先只读补打印或重算原件。
不要每次修改代码就重复全量 BPF/record，也不要为解释不了的长区间不断添加无上限候选。
证据能支持净效果而不能唯一归因时，应分别写“效果成立/原因尚不唯一”；机制没命中不能称优化无收益。

AB 是已执行的例子：31 功能＋5 字节＋15 control＋2 app 已完成；每角色预算模板的分析器错误通过重放保存数据修复，未重跑 31＋5。
唯一候选确实命中且吞吐/均值改善，但触发预定 P99 拒绝条件，按规则保留 AA；app 均值不能救回 control 失败。
已知缺陷版本完成与严格性能目标不通过同时成立。后者要求的 URMA 用户态额外成本、完成观察/尾部问题仍保留，
C1、大包、短连接/mesh、长稳和同吞吐双端成本不能由这次 C64/K4 结果外推。
本版没有新的必需实验；交付入口为[19.AB](19-performance-diagnostics-workflow.md#ab-finalized)。
