# transport_lab 测量与采样参考

先读 [README](README.md) 中的负载、线程与时间线。本页记录字段定义、采样覆盖、
源码调用点和 URMA 资源边界；用于解释已有结果，不替代功能验证或双机实测。

## 输出合同

JSONL 中 `record_type=summary` 每个测量轮次一条；`--connection_rounds>1`
时保留相同 run_id，并以 process_instance/round_index 区分：

```cpp
struct Summary {
  uint64_t elapsed_ns;              // measurement_end - measurement_begin
  Counts window;                   // completion timestamp in [begin, end)
  struct {
    uint64_t attempt;
    uint64_t success, error, timeout, cancelled;
    uint64_t drain_ns;
  } cohort;
  Histogram latency_ns;            // Successful accepted cohort, start→complete
  Histogram error_latency_ns;
  Histogram timeout_latency_ns;
};
success_rps = window.success * 1e9 / elapsed_ns;
```

闭环 cohort 按实际开始时间落入窗口划分；开环 cohort 按原计划到达时间划分。
两者均等待已提交请求完成或超时后结算。顶层 `attempt/success/error/timeout/
cancelled` 与 cohort 相同，不能将包含 drain 的 cohort success 直接除以
measurement 时间作为窗口吞吐。

`window.inflight_at_begin/end` 在所有请求结算后根据各请求的实际
`[start_ns, end_ns)` 区间重建，不依赖定时回调恰好在边界执行。
`cancelled` 当前恒为零：harness 没有主动取消，使用每请求超时完成 drain。

URMA 请求 drain 后调用 `closeGracefully()` 并继续运行 EventBase。
WRITE_IMM/READ 等待双方 STOP/QUIESCED 与相关完成事件后，才释放连接；
超过关闭期限则 abort 并返回失败。`transport_shutdown` 保存
`attempt/success/timeout/unavailable/error`，这一阶段不进入 RPC 测量窗口。
客户端 `transport_summary.capture_point` 明确为请求 drain 后、传输关闭前，
服务端则在连接销毁时采集，不能假设两端关闭控制帧计数覆盖完全相同。

[UrmaMetrics.h](UrmaMetrics.h) 统一两端输出实际传输方式、轮询配置、
严格复制策略、batch/signal 配置、copy/registration、WR/CQE 与控制消息计数。
`poll_policy` 的 `poll_calls` 是 Core progress 调用数；
外层 `poll_calls` 是 provider 轮询数，二者不可混加。
忙轮询把继续工作排到下一个 EventBase 轮次；自适应轮询默认以 timerfd
等待空闲，输出实际 timer 唤醒次数和累计迟到时间。纳秒参数不代表内核
具有纳秒唤醒精度。`cq_arm_calls=0` 只能证明未请求 CQ 事件通知，
真实中断量仍需设备与 OS 采集。

[Histogram.h](Histogram.h) 保留各桶纳秒上界、64 位计数及 count/sum/min/max。
0..63 ns 是精确桶，后续每个 2 倍区间分为 64 桶。P99 等值只能解释为命中桶
上界；分析器可以合并同方案桶，不能平均各轮 P99。

`--sample_every=N` 导出请求样本的 `request_id`、`start_ns`、`end_ns`、
`request_sent_ns`、`reply_received_ns`；开环增加 `scheduled_ns`。采样按每线程递增序列间隔取样，
不是独立随机抽样。最多保存 `max_samples` 条/线程；超过时增加
`samples_dropped`。`request_sent_ns=0` 表示没有观测到发送回调；
`reply_received_ns=0` 表示没有观测到响应回调，例如超时。新增响应回调时间仅在被采样请求读取，
`sample_every=0` 的control不读取这两个额外时钟；旧33bb制品仍无条件读取requestSent时钟，
当前源码已经改为仅采样请求读取。新旧二进制应分别记录，不能当作同制品开关。

```cpp
// ClientStageProfile.h：负载结束后聚合已保留样本，不在请求路径更新直方图。
// t0: generated method 提交前；t1: requestSent；t2: replyReceived 入口；t3: complete。
if (success && t0 > 0 && t0 <= t1 && t1 <= t2 && t2 <= t3) {
  submit_to_sent = t1 - t0;
  sent_to_reply_callback = t2 - t1;
  reply_callback_to_complete = t3 - t2;
  total = t3 - t0;
  assert(submit_to_sent + sent_to_reply_callback + reply_callback_to_complete == total);
}
```

`summary.client_stages` 的四个直方图只使用上述同一组成功、有序样本。最后一段包含
`recv_*` 响应解码、校验与响应 IOBuf 释放；不包含更早的 Rocket 收帧、帧解析及回调安排。
`RequestCallback::onResponse()`在响应到达后先调`requestSentHelper()`，再调`replyReceived()`。
因此本驱动的第一段已经包含RPC往返等待，第二段只是兼容层的响应回调分发间隔，
不能表示发送排队、服务端执行或网络耗时。1621旧文档把它写成传输写回调的解释已更正。`valid_samples` 之外依次互斥计入
`excluded_unsuccessful`、`missing_request_sent`、`missing_reply_received`、`invalid_order`。
原始记录保留失败和无序时间，不通过排序或补零制造可加阶段。
同样本的均值可相加，分位数不可相加；这些样本也不等于全请求 `latency_ns` 的总体。

新增`request.channel_timing`与`summary.client_channel_timing`直接复制Rocket已有
`RpcTransportStats`，不增加请求路径时钟或直方图操作。`request_write`为channel开始发送到
其写完成回调，`response_round_trip`为该回调到响应交付，`first_response_payload_frame`
为其中到首个响应payload frame的区间。它们不是完整client RTT的切片。

```cpp
// Rocket RequestContextQueue::markAsResponded
if (response_arrives_before_write_callback) {
  req.onWriteSuccess(); // 合成完成；公共stats不暴露这个来源
}
```

因此channel区间也不能称为纯网络、内核发送或DMA耗时。首帧值0可以是未填充或被夹到0，
`zero_first_frame`单列，不能用0证明无等待。Rocket非零请求metadata/payload大小标记观测到stats；
未成功、未观测、负值或首帧大于响应区间分别排除，三个直方图只汇总相同有效样本。
保留原始值可复算；旧文件没有该字段时输出not_available，不用旧callback时间补造。

`resource_window` 保存两次 `getrusage(RUSAGE_SELF)` 的 CPU、context switch、
minor/major fault 差，以及两次读操作前后的单调时钟。它包含客户端所有线程。
实际采样时刻可能晚于目标窗口边界，字段保留该偏差；CPU/RPC 比率不能假定
这些采样边界与 RPC 统计窗口完全一致。

### 读取客户端结果

手动命令生成的是原始 JSONL。下面逐轮输出窗口 QPS、cohort 计数和成功时延桶上界；
`OUT` 使用 [README](README.md) 客户端命令定义的目录。完整 runner 目录的联合分析见采集工具说明。

```sh
python3 - "$OUT/client.jsonl" <<'PYTHON'
import json
import sys

def upper_percentile(hist, percent):
    if not hist["count"]:
        return None
    target = (hist["count"] * percent + 99) // 100
    total = 0
    for bucket in hist["buckets"]:
        total += bucket["count"]
        if total >= target:
            return bucket["upper_bound"]

with open(sys.argv[1]) as source:
    for line in source:
        row = json.loads(line)
        if row.get("record_type") != "summary":
            continue
        print(json.dumps({
            "round_index": row.get("round_index", 0),
            "window_success_rps": row["window"]["success"] * 1e9 / row["elapsed_ns"],
            "cohort": row["cohort"],
            "p50_upper_ns": upper_percentile(row["latency_ns"], 50),
            "p99_upper_ns": upper_percentile(row["latency_ns"], 99),
            "first_error": row.get("first_error"),
        }, ensure_ascii=False))
PYTHON
```

时延计时在客户端提交生成方法前开始，在响应解码、校验和 IOBuf 响应释放后完成；包含客户端
编码、往返和服务器处理，不包含启动时的 payload 模板准备与 transport 建链。
暖场后停止新增请求的时刻由 `duration_ms` 决定，随后 drain 已提交请求；
不能用整个进程运行时长计算本轮 QPS，也不能把两台机器的单调时钟相减。

## 服务端阶段计时

[server.cpp](server.cpp) 安装
[`TServerObserver`](../../lib/cpp/server/TServerObserver.h)。
`sample_every=N` 是每 N 个请求采一次，0 关闭阶段计时；
`--enable_observer=false` 同时关闭健康计数，用于测量 observer 自身开销。

```cpp
read_end_to_process_begin = processBegin - readEnd;
process_begin_to_process_end = processEnd - processBegin;
process_end_to_write_begin = writeBegin - processEnd;
write_begin_to_write_end = writeEnd - writeBegin;
read_end_to_write_end = writeEnd - readEnd;
```

直接使用 `steady_clock::time_point` 纳秒差，避免 helper 的微秒截断。
这些是 wall 时间；CPU 抢占、线程交接和等待都会进入适用区间。
`processEnd` 是 Thrift 回复边界，`writeEnd` 可能来自发送成功或发送错误。
`callCompleted` 覆盖被抽样且开始处理的请求，不覆盖所有拒绝和队列超时。
健康事件另行计数。

应用诊断可加 `--observer_records=4096`，在启动时预分配保留上述五个原始时间。
默认 0 不保留记录；只有 observer 和阶段采样都启用才分配。每条
`server_stage_sample` 来自同一个 `CallTimestamps`，用 `sample_id` 标识本进程采样序号，
`ordered_complete` 检查全部时间存在且单调。对于有效记录，四个连续差严格加为
`write_end_ns-read_end_ns`；它仍是服务端本地处理区间，不是完整 RPC RTT。
`completed_tid` 只是完成回调线程，不能据此把所有阶段归给此线程。
`server_summary.stage_samples` 输出容量、采样次数、保留数、超限数和无效时间数；
`complete` 只有采样存在且无缺失时为真。达到容量后不扩容，原有阶段直方图仍继续累计。

原始阶段直接复制已有时间，不增加时钟读取。`TServerObserver::callCompleted` 没有原请求
`root_id`，故不读取回调现场的 `RequestContext` 冒充原请求。`sample_id` 不能与客户端
`request_id` 或 `processor_sample.context_id` 连接；后两者序号相同也不是关联证据。
同主机 `processor_sample` 与 `executor_sample` 的 `request_context_root_id` 可以按实际匹配
研究 CPU 任务与 codec 的关系，但必须报告匹配数、一对多和未匹配样本。

服务器输出的 `phase=server_lifetime` 包含 warmup、measurement 和 drain；
当前没有跨进程请求 ID 配对。**不可用客户端 P99 减服务端 P99 得到网络 P99，
也不可把服务端生命周期分布写成客户端 measurement 窗口的分布。**
各阶段的精确调用位置见
[`ThriftRequest.cpp`](../../lib/cpp2/transport/core/ThriftRequest.cpp)。
解码、编码、Rocket 发送批次和传输完成之间的细分仍需实例事件 handler、
Rocket observer 或外部 USDT/perf/BPF 采集；本 collector 不伪造这些分项。

当前最小 app 采集参数为客户端 `--sample_every=1000 --max_samples=4096`，服务端
`--enable_observer=true --sample_every=1000 --observer_records=4096`
`--profile_every=1000 --profile_records=4096 --scheduler_sample_every=1000`。
这些采样包含额外时钟、现有 observer 锁和存储开销，必须与相同负载、制品、放置的
无采样 control 对比；不能把 app 运行吞吐直接当最终性能基线。终端打印阶段分布、
覆盖、同样本求和校验及最慢少量原始样本即可，不必回传所有 4096 条。
Core/provider 的 post/poll 调用 wall 耗时、IO 队列逐请求交接、双端同业务窗 CPU 和设备
带宽仍需独立测量；现有调用次数、生命周期计数和不同主机的时钟不能补出这些结果。

`SIGTERM/SIGINT` 只设置 signal 标志，控制线程调用 `server.stop()`；
`serve()` 返回后导出 observer 结果。`ready_file` 在 `preServe()` 中写出，
不需要通过建立额外 TCP 连接探测就绪。

`server_summary.configured_transport` 是启动配置；`transport` 来自
`TServerEventHandler::newConnection()` 中对实际 `Cpp2ConnContext` transport
的统计，取值为 `tcp`、`urma`、`mixed` 或 `none`。
`observed_transports` 保存各类型累计连接数，即使关闭 observer 也会输出。
URMA 服务在自定义前缀路由之后安装拒绝 handler，拒绝直接 TCP Rocket
连接，记录 `rejected_transport_connections`；URMA 建链使用的 TCP 控制
连接仍由首个 handler 接受。运行器必须同时验证客户端和实际服务端
transport，不能只依据启动参数命名 URMA 性能结果。

服务端 [ServerTransportProfile.h](ServerTransportProfile.h) 在
`connectionDestroyed()` 的连接所属 EventBase 上保存快照，服务结束后输出
每连接一条 `transport_summary`。字段与客户端同名，包括 app/raw 字节、
URMA copied TX/RX、registration、post/WR/CQE、poll/arm/event 和池状态；
额外标记 `role=server`、`capture_ns`、`capture_tid`。`connection_index`
是本进程的销毁序号，不是客户端连接号，不能用相同序号跨端配对。

```cpp
// RocketServerConnection member declaration order:
AsyncTransport::UniquePtr socket_;
unique_ptr<RocketServerHandler> frameHandler_;

~RocketServerConnection() {
  socket_->closeNow(); // Transport object remains alive.
}
// Reverse member destruction:
// ~frameHandler -> connectionDestroyed(context) -> snapshot const counters
// ~socket -> transport destruction and asynchronous resource retirement
```

`--transport_records=4096` 在启动时分配固定记录数组；连接销毁只用原子序号
领取独占记录槽，不在 RPC 处理路径增加 hook、日志或锁。超过容量不扩容，
增加 `transport_coverage.records_dropped`。覆盖记录还包含已观察连接数、
capture 次数、不可用记录、capture 错误和未完成 capture；存在缺失时
`complete=false`。context 不再提供 transport 时输出 `available=false`，
省略未知计数，不把它们写成零。

快照涵盖该数据连接的 warmup、measurement、drain 和截止捕获时的 close；
不包含后续异步资源回收，也不覆盖尚未进入 Rocket handler 的握手失败。
URMA `raw_*` 是 Core 记录的数据传输字节，TCP `raw_*` 来自 AsyncSocket，
不能把它们当成包含全部链路头和建链控制流量的 NIC 字节数。传输复制计数
也不覆盖 codec、应用和内核复制。双向传输复制判断要求两端的有效记录及
完整覆盖；仅客户端 `copied_tx_bytes=0` 不足以证明服务端没有复制。

## 应用解码与编码采样

`--profile_every=N` 通过实例 `ServerModule` 安装
[StageProfile.h](StageProfile.h) 中的 `TProcessorEventHandler`。默认 0 关闭。
context 池和保留记录容量在 `serve()` 前分配；不足时计入
`context_pool_misses` 或 `records_dropped`，不在采样路径扩容。

```cpp
Context* getServiceContext(...) {
  if (++thread_local_ordinal % sample_every != 0) return nullptr;
  auto* c = preallocated_context_pool.try_acquire();
  c->context_id = next_id++;
  c->root_id = folly::RequestContext::get()->getRootId();
  return c;
}
decode = postRead - preRead;
encode = postWrite - preWrite;
after_decode_before_encode = preWrite - postRead;
```

每个 `processor_sample` 保留四个原始时间、读/写线程 TID、方法、编码字节数、
context_id 和 Folly root_id。context_id 只在本进程中唯一；root_id 不等于
IDL sequence，也不自动等于 Rocket stream ID。此采样与 TServerObserver
采样独立，不能把同序号样本配成同一 RPC。

`preWrite` 位于响应 size pass 和初始 IOBuf 分配之后，因此 `encode` 不覆盖
这两项，亦不覆盖网络发送。`preWrite - postRead` 包含 handler、可能的等待、
响应构造及 size pass/初始分配；不能将它命名为 handler CPU 时间。
`readEnd → processBegin` 已可能包含 executor 等待，不能再把独立 executor
wait 时间叠加一次。相关实现：
[`GeneratedAsyncProcessorBase.h`](../../lib/cpp2/async/processor/GeneratedAsyncProcessorBase.h)、
[`AsyncProcessorHelper.cpp`](../../lib/cpp2/async/AsyncProcessorHelper.cpp)。

`--scheduler_sample_every=N` 安装
[SchedulingProfile.h](SchedulingProfile.h) 的 CPU TaskObserver 和 IO
EventBaseObserver。它读取正常创建的 executor，不更换线程池；如果实际
启用了 ResourcePool，则遍历所有池并按 executor 指针去重后安装 observer。
`executor_summary.executors` 保留每个执行器的类型、线程数、关联池名、
安装结果、任务回调总数和采样数；没有 executor 的同步池也保留在
`scheduler_coverage.resource_pools`，其 `executor_index=null`。
非 Folly ThreadPoolExecutor 标记 `unsupported_executor`。已有 EventBase
observer 会保留并报告覆盖缺口。`--scheduler_sample_every=0` 不创建此 profile。

```cpp
executor_sample = {
  executor_index, task_id, request_context_root_id, tid,
  wait_ns, run_wall_ns, observed_end_ns, expired
};
ordinal = executor.processed_callbacks.fetch_add(1);
sample = ordinal % sample_every == 0; // First callback, then every N callbacks.
```

CPU task 采样使用每个执行器自己的连续回调序号。Folly `task_id` 来自进程共享
ID 发生器，其他对象也消耗 ID；用 `task_id % N` 可能因固定步长与 N 的关系
漏掉全部任务，不能将空直方图解释成零等待。`tasks_processed` 记录所有回调，
`tasks_sampled` 记录命中数；安装成功但没有回调明确标记
`installed_no_tasks_observed`。原始记录上限由所有执行器共享，超过后计入
`records_dropped`，直方图仍继续累积。

`wait_ns` 是 task 入队到出队，`run_wall_ns` 是任务执行的 wall 区间，不是
线程 CPU 时间，也不保证覆盖整个异步 RPC 生命周期。ResourcePool 的请求
可能先在 RequestPile 等待，再由 concurrency controller 提交给 executor；
此处 `wait_ns` 只覆盖后者的队列，不覆盖提交前的 RequestPile 等待，也不能
与 `readEnd → processBegin` 相加。EventBase observer
收到的是已截断为整数微秒的 busy/idle，输出乘 1000 统一成 ns，并标记
`input_resolution_ns=1000`；不能据此声称亚微秒精度。两个 observer 的
采样均与请求采样独立。可用 root_id 分析实际关联，但不能按行号拼接。

## URMA 参数与目前的零拷贝边界

两端使用 `--transport=urma --urma_device=... --urma_eid_index=0`；
`--urma_tp_type=0|1` 指定 RTP/CTP，须与设备映射一致。
`--urma_bonding=none|standalone-iodie` 显式选择 context 聚合方式，默认 `none`；
原 Redis 测试环境的 `bonding_dev_0` 使用 `standalone-iodie`，且必须选择 CTP。
Native provider 在创建 context 后、创建 queue/segment 前调用公开的
`urma_set_context_opt(URMA_OPT_AGGR_MODE, STANDALONE)`，不修改进程外的
全局设置。此参数不会自动改变设备、EID 或传输模式。
`--urma_library` 指向测试使用的 runtime，默认 `liburma.so`。其他固定资源
参数是 `urma_tx_slots`、`urma_rx_slots`、`urma_slot_bytes`、
`urma_max_writes`、`urma_max_connections`。
服务器两种传输均设置 `--max_connections=128` 的 admission 上限；URMA 模式
要求它不超过 `urma_max_connections` 退休容量。不能只限制已建好数据连接，
却让等待 endpoint 交换/注册的连接无限进入控制线程队列。

[TransportConfig.h](TransportConfig.h) 为每个进程建立一个控制线程 executor
和一个退休资源服务，所有连接共享。客户端注册、建链与 endpoint 交换在测量
时间线开始之前完成；负载期间只使用已建立连接。URMA 未编入时明确报错，
不会回退成 TCP 后仍标记 `transport=urma`。

客户端将该连接的注册 IOBuf factory 传给 `GeneratedAsyncClient::Options`。
`echo_* --iobuf_mode=shared` 的业务 payload 由可共享 IOBuf 模板提供，
在 Request 和序列化链间存在共享所有权。自动直发要求工厂持有的有效注册租约
且独占，因此这一模式仍可能触发 staging copy；服务端 response 模板也不是
注册输出。`serialize_*` 和 `echo_* --iobuf_mode=serialize_copy` 的必要编码
写入则进入最终注册输出，见下节“注册输出与大包”。`--urma_strict_zero_copy=true` 要求遇到不满足合同的写失败，
不是自动消除复制的开关。性能报告必须连同真实 copy 计数解释结果；
不能因使用注册 factory 就声称 echo 的整条路径零拷贝。

`--urma_max_parts` 是每次 write 的预分配节点容量，0 选择 `urma_tx_slots`；
不再固定为 16。Rocket 可把 SETUP、metadata 和多条 RPC 合并提交，请求数不等于
IOBuf 节点数。容量不足明确失败，不在热路径扩容或静默复制。严格成功样本还需
两端完整捕获、实际 URMA mode、copied TX/RX bytes 为零和有效关闭。

### 注册输出与大包

URMA 客户端的 `AsyncClient::Options::setIOBufFactory()` 与服务端
`ScopedResponseIOBufFactory` 使用该连接的工厂取得注册 TX 租约：未启用进程池时
来自私有池，启用时来自进程共享预注册池，单连接配额仍有效。编码过程如下：

```cpp
auto output = registered_factory(encoded_size + headroom);
CompactProtocolWriter writer;
writer.setOutput(output_queue);
writer.writeBinary(application_string); // Necessary encoding into final output.
rocket.writeChain(std::move(output));    // Transfer owned registered leases.
assert(transport.counters().copiedTxBytes == 0); // No extra transport staging.
```

`echo_* --iobuf_mode=serialize_copy` 在两端把不可变应用存储包装为 unmanaged
IOBuf；CompactProtocol 默认 `COPY_EXTERNAL_BUFFER` 将其编码到上述输出工厂。
`shared` 模式的大 IOBuf 可能直接插入未注册的应用 backing，严格模式会拒绝，
兼容模式则记录 `copied_tx_bytes`。这两条路径必须分别测试，不能用 noop 结果
代表业务 payload 已零暂存复制。

`slotBytes` 表示注册分配容量，SEND 的 `sendChunkBytes` 表示每次 SEND 的
payload 上限；两者独立。2 MiB 普通字段的输出还包含协议头和 headroom，
应配置更大的分配槽，例如 4 MiB。SEND 直接引用注册大槽并分片，WRITE_IMM
与 READ 使用各自的批量传输协议。单次链节点上限由冷启动的 `maxParts` 配置，
不再固定为 16；超出预分配容量或池耗尽时显式失败，不临时注册或回退堆内存。

[ResponseFactoryTest.cpp](ResponseFactoryTest.cpp) 使用配对 FakeProvider，
验证 64 KiB/2 MiB 普通 binary 的真实序列化、Rocket 元数据与帧、工厂来源、
严格传输、内容一致性和跨线程接收缓冲释放。
[独立库 `AsyncTransportTest.cpp`](https://gitcode.com/m0_55516326/urmalib/blob/main/tests/AsyncTransportTest.cpp)
另覆盖 48 个注册节点的批量写入。这些测试不替代真实设备功能和性能验证。

## 进程池、prepared 与同进程短连接

```text
--urma_process_pool=true
--urma_pool_tx_slots=256
--urma_pool_rx_windows=128
--urma_pool_max_bytes=1073741824
--urma_pool_import_cache=256
--urma_prepared_connections=0
--connection_rounds=20                 # client
--connection_round_pause_ms=0         # client
```

这些是小消息容量示例，不能直接用于大槽/高连接数。TX payload 从全局池借用，
`urma_tx_slots` 仍限制单连接配额；RX/control 按窗口数预留。启动先触页和注册。
`urma_prepared_connections>0` 可提前创建未绑定 Core，checkout 空时失败；
补充线程有独立成本，容量还要覆盖 active、prepared、retiring 和被业务持有的引用。

`connection_rounds` 默认 1。每轮连接、预热、测量、RPC drain、关闭，随后可暂停；
双端进程池在同一 case 内保留。ready 时间是 transport 建立和 Rocket channel
构造结束，首次 Rocket SETUP 仍随后续请求发送。`connection_sample` 将 setup
与 close 状态分开，TCP close 返回与 URMA 协议关闭回调不表示相同硬件退役时点。

`process_pool_snapshot` 保存实际 Native 注册/import、cache hit/miss、容量、
高水位、隔离与 prepared 计数。`registered_bytes` 可包含重叠注册地址，不能当 RSS。
旧传输 `registration_calls` 是 Core prepare 标记，不是 SDK uprobe。
`transport_records` 应覆盖各轮累计连接数；记录截断不能证明双端零复制。

[connection_pool_lab.py](../../../tools/fbthrift-lab/connection_pool_lab.py) 提供容量模型、
计划和原始连接记录分析。[第 15 章](../../../docs/fbthrift-analysis/15-process-pool-and-short-connections.md)
说明资源回收和 import 边界，[第 16 章](../../../docs/fbthrift-analysis/16-two-host-workflow.md)
给出双机功能、负载、诊断与回传步骤。真实 UB 性能仍需目标机器实测。

