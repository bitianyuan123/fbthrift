# 应用 on URMA：从工作量、所有权到性能验收的方法

2026-10-26新场景复审：[Cornflakes多字段SG](40-cornflakes-scatter-gather-probes.md)要求固定业务结果/总字节，再改变字段数和ownership；注册输出copy是公平基线，不能只与heap staging比较。少复制可能增加SGE/WR和源持有量；本地CPU探针不能外推NIC收益。[41章](41-rpc-evolution-on-fbthrift.md)把方法用于短handler交接、接收view、混合资源限制和owner端过滤，分别给出反例及停止条件。

2026-10-23 I更新：31功能、六项双端退役、两项record全部通过；退役收尾降到30.5–46.3ms而通知数量级不变。短周期timer系统调用得到采样支持，本轮新增可选同EventBase共享timer，目标收益待J；详见[37章](37-20261023-i-retirement-and-timer-profile.md)。以下H/G/F.2状态按各自版本保留，当前步骤为19.J。

本文提炼 fbthrift 和 Redis 适配中已经遇到的问题，供后续应用使用。性能目标是减少每次有效业务操作的 CPU 工作、复制、完成发现延迟和不必要交接，并明确占用的核、注册内存及连接资源。低开销传输不自动消除应用分配、序列化和调度成本。

源码审阅基线为 fbthrift `3626c9fe2c`、平级 Redis `d06076e7a`；10月23日后续实测见[29](29-20261023-performance-analysis.md)、[30](30-20261023-focused-performance-analysis.md)、[31](31-20261023-poll-wire-retirement-analysis.md)。
全景、A–E和F.2均已完成，包括历史客户端BPF。F.2的owner-turn/RX链组合多数SEND点约提高3.5%，资源退役仍未通过；本轮新增有界多批通知排空只有本地验证。[新实测34](34-20261023-f2-performance-and-next.md)
Redis实测来自各自固定负载和窗口，不做跨应用速度排名。本轮用独立字节流消费者和Redis GET/SET存储合同再次审查通用方法与SDK，[具体结果33](33-generic-sdk-redis-review.md)；没有远程操作或新的Redis设备实验。

1256补打印另说明两条检查不能省略：报表源码更新不等于实际调用了新reporter，应打印导入文件路径、版本、哈希及预算；同内核/boot也不等于同内存环境，wire前后两端MemTotal各少4GiB，而HugeTLB总量不变。应保留环境差异与未知原因，不把原始Available0解释成耗尽、不把亚百分比变化归功于补丁。[证据与内核计算](31-20261023-poll-wire-retirement-analysis.md#317-1256补充旧os重复打印与内存状态变化)

Redis 引用指向工作区平级 `redis/`，其当前入口为 [URMA.md](../../../redis/docs/URMA.md)，不能用早期 `/docs/redis-urma-design.md` 的“拟议/未实现”覆盖后来的实现和验收。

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

Redis 的 owner GET 对照在同 stream 接口下确认 C1 删除跨线程交接可获益；C4 owner/thread-read 范围重叠，没有统一胜者。fbthrift 已测的小包 C64/K4 中 `retainedWriteBytes()` 占 server self 30.68%–35.89%，旧代码每次查询检查预分配的 `128×272` 个 part；增量计数删除的是工作本身。该修复已本地验证，目标收益仍待采集。[Redis owner 证据](../../../redis/docs/urma/history/performance-20261020-owner-get.md)、[fbthrift 热点](25-20261022-os-record-analysis.md)、[Core](../../thrift/transport/urmalab/Core.cpp)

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

Redis bond 产品仍逐 WR 请求完成，历史计划没有放开选择性完成，理由涉及物理 SQ 分流和内部记账；这不能直接判定 fbthrift 同样必须禁用。fbthrift 的完成组不跨 `postBatch`，每批强制尾 signaled；Native 请求 strong placement、完成排序，READ 加 fence。本地 UMDK 的 `bondp_post_send_wr_no_store` 对一条 WR 链只调度一次，链内同 path；`standalone-iodie` 也不能等同所有 bonding 配置。**能力须按完成组、排序域、目标 SDK 版本验证，不能由另一个项目推断启用或禁止。** 目标 SDK、`outorder_comp` 以及按 WR 增/可见 CQ 减的长期 `sqe_cnt` 合同仍须核对；正常短压测不足以证明错误和恢复路径。配置 `signal_every=16` 也不等于实测每 16 WR 只有一个 CQE。[Redis 第 8 项边界](../../../redis/docs/urma/performance/optimization-plan.md)、[fbthrift Native post](../../thrift/transport/urmalab/NativeProvider.cpp)、[Core 完成账本](../../thrift/transport/urmalab/Core.cpp)、[当前源码与负载模型](26-current-flow-and-load-model.md)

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

fbthrift 旧实现虽然 `cq_arm_calls=0`，仍注册 CQ fd，busy/adaptive+timer 进入 `wait_jfc`，服务端 10 秒 BPF 出现百万级 epoll/ioctl。修复必须改变**订阅行为**，不只是把 arm 开关置零。当前 `PollingConfig::usesCqEvents()` 约束构造与 reattach；跨线程 lease release 和 async error watcher 仍保留。[轮询合同](../../thrift/transport/urmalab/PollingPolicy.h)、[事件接入](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp)

Redis 64 KiB/C1/P1 的 owner 直接 CQ 检查 32 µs 在同组条件改善吞吐，但两端活动 CPU 各接近一核；其 `OWNER_SPIN_US`（检查 readiness）、`RX_WORKER_SPIN_US`（worker 查 RX CQ）、`DIRECT_CQ_US`（owner 推进）不是同一个开关。不能以“已 busy”替代核对谁 poll 哪个 CQ，也不能把 Redis 的 32 µs 当作 fbthrift 最优参数。[Redis 轮询与资源](../../../redis/docs/urma/performance/status.md)、[owner 推进入口](../../../redis/src/urma.c)、[RX worker](../../../redis/src/urmatransport/ub_provider_rx_worker.inc)

DataSystem 也说明不能只读策略名：本地基线 `8fc5f28ae8219ad8dfbd05574622234823418323` 的 `urma_event_mode=false`，`PollJfcWait()` 默认调用 `poll_jfc`，**空 CQ 后调用请求 1 µs 的 `nanosleep`**。因此默认非事件模式不是无限纯自旋，也不是无调度等待；实际睡眠/重新调度时间不保证等于请求的 1 µs。存在 `wait_jfc` 分支亦不证明事件链可用：该基线 `Init` 创建 JFCE，但 `UrmaJfc::Create` 把 `jfcConfig.jfce` 设为 nullptr，不能从配置开关推断完成了 JFC/JFCE 绑定或实测验收。独立 `UrmaPollJfc → CheckAndNotify → 业务线程唤醒` 的发现、通知与调度跨度仍属于端到端延迟。[默认 flag](../../../yuanrong-datasystem/src/datasystem/common/flags/common_flag_define.cpp)、[poll/通知实现](../../../yuanrong-datasystem/src/datasystem/common/rdma/urma_manager.cpp)、[JFC/JFCE 创建](../../../yuanrong-datasystem/src/datasystem/common/rdma/urma_resource.cpp)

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

建链 hello 一次携版本、能力、端点身份、池 epoch、segment/import 所需信息和本连接窗口，避免“先问 pool ID，再请求描述”的额外往返。JFC/JFCE/JFR 的本地指针不传给远端；只传协议实际需要的标识和授权。预备 Jetty/窗口、远端 segment cache、后台回收都要有上限、失效和隔离；缓存命中、未命中、重连、短连接及 N×N 是不同实验。[fbthrift 进程池/短连接](15-process-pool-and-short-connections.md)、[池实现](../../thrift/transport/urmalab/ProcessMemoryPool.cpp)、[建链](../../thrift/transport/urma_rpc/TransportFactory.cpp)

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

系统干扰必须量化：采集器 CPU/磁盘/SSH 流量、CPU 共享/迁移、NUMA 页归属、频率/温控、背景负载。fbthrift 已回传 OS 原件本批累计读取约 3.25 GB，URMA 条件下普通网口也有采集流量；不能把主机 I/O 全算成业务。Redis 双机 TCP 曾接近已知 10GE 上限，而 fbthrift 当前证据没有同样的链路上限结论，不跨批套用。[fbthrift OS](25-20261022-os-record-analysis.md)、[Redis 双机边界](../../../redis/docs/urma/history/performance-20261020-owner-get.md)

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

不要一次改变 payload、线程、allocator、WR cap 和轮询后把全部变化归到某一个函数。先做可独立开关的消融，再测组合和交互；生产候选还需混合尺寸/并发、短连接、idle、长稳和故障。显著改善不要求所有指标同时减少，但必须明确交换：更多核、更高注册驻留、更长源寿命，分别换取什么吞吐/尾延迟收益。

## 13. 已踩问题如何转成可验证规则

| 已观察问题 / 项目 | 为什么发生 | 后续设计原则 | 不变量或证据 |
|---|---|---|---|
| fbthrift busy/adaptive 仍有百万级 epoll/ioctl | 无条件 CQ fd 订阅，arm=0 没有取消通知入口 | 轮询策略同时约束订阅、arm、wait/ACK | 非 event 策略 CQ event=0；release/error/关闭仍有进展 |
| fbthrift 多连接小包扫描占 30% 以上 self | 背压 getter 扫预分配容量而非有效数据 | 高频状态查询 O(1)，单调前缀用游标 | 与逐项参考计算相等；重入/失败/FIN 不漏记；新目标热点待验 |
| Redis 大 WR 未自动使应用更快 | 写预算先分片，或大块完成推迟复制起点 | 固定注册布局/应用预算，统计实际 WR；copy/borrow分别对照 | 相同字节/接口、WR 分布及逐阶段证据 |
| Redis 小 SET 逐条 READ 破坏 P16 聚合 | 删除复制的收益小于描述/READ/完成依赖 | 尺寸和并发联合选模式，允许小块聚合 WRITE | 实际 READ 覆盖、WR/命令、CPU/命令，混合负载不能饥饿 |
| Redis C1 CQ worker 增加交接 | 一个请求串行跨 owner→worker→owner | 并行收益与交接代价分别实测 | 同输出合同 owner/thread；两端总 CPU、handoff、idle |
| DataSystem“非事件=纯busy”的旧印象 | 默认poll分支空CQ仍nanosleep；wait分支存在不代表JFC关联JFCE | 查实际分支、对象关联、执行线程及调度动作 | poll/empty/sleep/wakeup分开；源码事实不替代目标事件模式验收 |
| “零拷贝”仍有普通输入/回复复制 | 原 API 承诺可修改输入或独立回复寿命 | 用存储图逐份标注，显式新增借用/注册合同 | copy字节分范围；prepared/borrow不冒充ordinary接口 |
| TCP 大包 minor fault 很高 / 两项目 | 分配、触页、回收/内核路径；不是自动证明内存不足 | 结合调用栈、allocator消融、reclaim/PSI与RSS | 同窗fault/system CPU、相同业务对象、实际allocator身份 |
| fbthrift record 300 秒耗尽 | 重复调用树/inline外部符号化；不是业务窗口持续300秒 | capture/decode分离，摘要先行、原件保全、full按需 | 每步耗时/退出/字节、TID覆盖、未解析符号显式标记 |
| fbthrift client BPF 未启动仍称 completed | 工具只看业务退出，缺采没有进入诊断验收 | workload/capture/decode三个状态分开 | 请求端点都有有效启动和非空聚合，缺失不能补零 |
| Redis “无遗留 PID”掩盖强杀 | 主线程Z态不等于线程组结束，清理状态过粗 | 退出码/线程组/升级信号分别保存 | graceful、escalated、forced不同；SIGKILL不是退役验收 |

当前实现、本地软件验证、目标功能、目标收益必须分别记账，[CURRENT_STATE](CURRENT_STATE.md)是当前入口。
以下把最新证据变成通用规则：

| 新证据 | 可以复用的规则 | 不能据此做什么 |
|---|---|---|
| D预算8→32→64，小包C1 SEND约46.3k→33.3k→24.0k；K4 SEND约73.3k→74.5k→79.0k | 每turn预算同时影响完成发现、其他连接、业务回调和补发；按C/K/尺寸与CPU一起评价 | 不能把一次K4收益变成全应用默认busy/更大预算 |
| D64KiB SEND个别轮ThriftIO runqueue等待1.18–1.71秒 | 对离群先核对TID调度/背景负载，区分源代码成本与运行环境 | 不把被抢占的吞吐中位当协议的固定性能 |
| wire整数访问局部微基准变快，2MiB control前后近乎不变 | 以端到端control确认收益，函数Self和微基准只验证机制 | 不按微基准比例预测RPC涨幅；不能把未知libc地址猜成copy |
| SEND实际15.6 WR/post、2MiB约516 WR/transport write | 同时数WR/业务、WR/post、CQE/WR、回调/数据片 | 已有批量不意味着分片/上层回调成本已消除；继续增加batch未必有效 |
| 6项短链server通知empty阻塞次数等于全部retire尝试，完成为0 | 回收每个阶段必须有进度来源；通知、CQ、flush都要有界推进和独立完成证明 | 业务valid或连接close成功不等于资源回收通过；不能绕过DMA安全强制free |
| 大量临时veth挤掉512项OS预算 | core与高基数设备指标分预算；按窗口有效delta投影，省略数和unknown保留 | 打印partial不是RPC失败；修reporter不能把历史缺失数字补成0 |
| MemAvailable恒0而MemFree很高、无reclaim/swap | 标记字段异常，核对保存原件/采集器/内核语义 | 既不能断言内存耗尽，也不能用MemFree替代Available |
| 独立core/native可以不链接Folly/Thrift | 可把provider/lease/credit/pool/retire作为同源库交付，应用保留六个合同 | 库能编译不等于C ABI、Redis互通或目标设备性能已验收 |

新应用的最小工程闭环为：

```text
固定业务与存储合同
  → 画线程/事件/内存寿命图
  → 冷准备和有界准入，明确失败/不确定提交语义
  → 一个owner有界推进，接入最终编码输出与RX最后引用
  → 先协议/错误/释放测试，再control和分层采集
  → 用同窗工作量找瓶颈，单项消融后测组合
  → 故障、短链、idle、多连接、混合尺寸验收
  → 携源码/制品/SDK身份、容量模型、计数器、测试与指南交付
```

复用软件测试也要复用负向场景：回调重入、Unposted后无新CQE、未知接受范围、最后跨线程release、arm竞态、通知/CQ互相推进、旧epoch、注册池耗尽、远端死亡与不确定DMA隔离。
已实现的独立交付与下一阶段接口见[32章](32-independent-urma-sdk.md)。后续目标操作以[19章](19-performance-diagnostics-workflow.md)为单一入口；旧全量日志不重跑，缺失原件优先只读补打印。

## 14. 用F.2与第二个消费者复审方法

上述方法可以借鉴，但“有连接抽象和IOBuf”只是入口条件。必须继续核验每个API的输入所有权、可重试状态、事件来源与最终释放条件。本轮新场景没有验证一个通用Redis适配器；它暴露并修复了一处源码集成问题，也暴露了现有Core API与Redis对象路径的差距。

| 新场景/实测 | 对原方法的检验 | 可执行的规则与本轮处理 |
|---|---|---|
| F.2小包K4低生命周期CPU、约50万次timer请求，均值约89–95µs | 只看CPU热点不能解释等待；生命周期CPU不是15秒CPU | 先复用已存record，再以同条件adaptive/busy各3次control证伪；不重复全景 |
| 退役wait请求16，实际每次只返回1且FD持续ready | “批量API”不保证实际批量；通知进度与DMA安全仍须分别证明 | 按调用次数限额，一轮最多16次wait，仍推进CQ/flush并最终独立判空；原6条件验收 |
| 独立consumer可安装链接，改目录名后add_subdirectory失败 | 安装包成功不代表源码包可嵌入 | 修复build-tree公共头路径；同时测安装、迁移和嵌入方式 |
| 模拟GET/SET字节流、Unposted、worker最后RX释放、关闭取消与持有RX跨Core析构 | 应用事件源与lease寿命可以脱离Folly/Thrift验证 | 新软件例子用小池与背压覆盖合同，不把模拟device copy称为DMA零拷贝或性能结果 |
| Redis GET发送已存在的注册对象 | 同为注册内存，不代表现有Core接受该来源 | 当前write只接收同Core的TXLease；新增external registered source/pin API前不能承诺直接借用Redis对象 |
| Redis SET把注册接收内存变成DB长期对象 | 最后引用正确不等于容量可持续；有限RX窗口会被长期占用 | RX credit与DB对象池须分开管理；选择物化、对象池或直接READ合同并计量代价 |
| Redis ae/AOF、ConnectionType短写、fork与主线程对象销毁 | C++ transport返回值不能直接套C连接层语义 | C桥、待发队列、AOF阶段、PID检查和主线程source release均需独立适配/故障测试 |

建议以五项结果交付，而不是笼统标为“已通用”：

```text
method_review       = 业务、执行、存储和失败合同明确
library_reuse       = 不依赖原应用，可构建/安装/嵌入并有独立软件消费者
application_adapter = 对应应用API、控制面、事件、对象寿命与错误映射已实现
device_validation   = 目标SDK/设备、双机功能、退出与资源回收通过
performance_result  = 同业务/身份/资源条件下的收益与代价实测
```

本次core/native达到独立软件复用层；fbthrift已有应用适配与设备业务结果，退役仍是未通过项；Redis尚没有接入这个SDK的应用适配。原Redis URMA实现的既有验收继续有效，不能算作新库迁移验收。接口的负向测试和资源归还结果，应与吞吐数字一起成为后续应用的交付条件。


## 15. G轮补充：验收等待与吞吐/CPU交换

G轮server六组均回收，而client没有等待后台终态。必须把“没采到末态”和“预算内未回收”分开；前者补明确观测阶段，后者才进入退出路径诊断。不能因client早快照非零继续盲增drain quota，也不能只见server成功就替client验收。新的stage、时间、身份、所有权指标及非零退出合同见[35章](35-20261023-g-retirement-and-timer.md)。

同一制品的SEND K4 busy对照：吞吐+56.75%、client CPU/RPC+67.61%、P99下降但max不一致改善。这支持按吞吐/时延/CPU资源预算选择，而不支持“busy适用所有RPC”。先保持spin与turn预算，只改adaptive idle cap；请求timer计数与实际唤醒迟到、采样CPU各有分母，不能相加成为RTT。

旧TopN补打印增加438个符号行，没有增加实验次数。明确timerfd、lease和VM路径后应转向具体调用关系；未知libc地址和未归属的rwlock不能靠名称猜测或删锁。方法的下一步由可证伪问题决定，而不是每改一次代码就再做全量采集。

## 16. H轮复审：资源终态、进展与退避分别建模

[H轮](36-20261023-h-retirement-and-idle-cap.md)的六项双端终态全部通过，更新了14/15节当时尚未完成的验收状态。通用方法需要同时记录下面三个结果，不能用其中一个替代其余两个：

```text
RPC/close callback complete  // 业务层完成或取消
native queues retired      // 设备不再访问相关内存
last lease released        // 应用最后引用结束，池窗口可以再分配
```

H client末尾等待566–1042ms证明有限测试最终回收，不是逐连接退役时延或长期抖动容量。容量模型需要逐连接的关闭→设备退役→最后引用区间，再结合到达率、峰值和故障隔离预算；不能直接用末尾等待乘连接速率宣称精确池大小。

| H的新证据 | 对通用实现的要求 |
|---|---|
| 低CPU的1ms adaptive cap有明显等待，10µs吞吐+50.88% | 不把“CPU不饱和”当作没有优化空间；同时验证配置实际进入策略 |
| 10µs用户态CPU/RPC约+3.8%，系统态约+107.5% | 同时看用户/系统CPU、实际唤醒、切换和代价；不能只看QPS或把所有增量归SDK轮询 |
| 关闭仍消费每端数万条通知 | 应用不arm、不订阅CQ fd不代表设备不生成通知；检查运行模块配置和SDK实际批量 |
| 已有进展的退役仍固定睡2ms | provider报告可重试进展，调度器有界公平重试；无进展、错误、业务持有仍退避 |
| 默认false的provider提示 | 提示只改变调度，不放宽DMA/ACK/最终判空；C++接口变化需重新构建消费者 |

公共层可以复用上述状态与资源合同；应用仍须提供连接、buffer寿命和owner事件循环适配。H没有新增Redis迁移验证，也没有证明固定10µs适合数据库的真正空闲连接。下一步用两个定向record定位系统态成本，达到决策所需证据后再做共享timer或线程模型修改。

## 13. 用I轮回顾方法：唤醒聚合与资源回收是两个问题

I使一个常见推断得到纠正：通知队列最终排空快了，不等于每RPC通知更少，也不等于退役CPU更低。H→I尾部观察下降约95%，但总wait/ACK几乎不变；应该分别记录“工作量、调度间隔、最终安全条件”，保留每一项分母。

第二个例子是K4小包timer。H短cap提高吞吐同时增加系统态CPU，I再用定向record发现timerfd_settime和syscall入口；据此做同owner共享timer的单变量实现与对照，比继续扫描budget/cap更直接。共享节点在冷路径准备，热路径不分配，取消/重入/迁移与公平派发是接入合同的一部分；仅替换系统调用而遗漏寿命处理不能称为优化完成。

可复用方法是owner内按最早deadline聚合唤醒，应用桥决定如何接EventBase或Redis ae。它不要求共享CQ、统一协议或改北向序列化，也不使Folly实现成为Redis可直接链接的产物。NULL JFCE则属于provider能力层，必须单独验证创建/失败/退役及通知语义，不能与timer候选叠加后共同归因。[I分析与下一项](37-20261023-i-retirement-and-timer-profile.md)

## 2026-10-26：用P结果复审测量与聚集方法

[P结果50](50-20261026-p-results-and-convergence.md)新增两条必须落实的检查：

```text
指标函数名 -> 实际调用者和状态机 -> 时间点语义 -> 同请求覆盖 -> 因果实验
输入Part数 -> 接受的WR数 -> 成功post数 -> CQE -> CPU/RPC和RTT
```

`requestSent`名字不能证明发送时间：当前RequestCallback兼容层在响应时补调它。
同样本阶段算术相等也不能证明物理含义正确。新channel统计须继续核对响应早于写完成的合成路径。
SG后WR/post变小与吞吐提升同时出现，不能只据“批量更小”调大post参数；
先核对每个WR承担了多少Part，以及生命周期计数是否可与业务窗分母相除。

语义等价的空路径优化也需要检查编译结果：只写early-return未必阻止大栈帧和批次初始化提前执行。
本轮把重体分离并检查GCC/Clang汇编，再测本地空progress成本；设备收益仍须真实复测。
