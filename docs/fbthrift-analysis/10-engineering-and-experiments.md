# fbthrift TCP 实测工程和 URMA 实现

本章是 v1 工程与测量记录。新增的传输和严格业务 payload 路径见[第 12—14 章](14-v2-transport-and-validation.md)，旧 TCP 测量不能用来表示 v2 的性能。

工程分成四个可独立构建、执行的部分：

```text
tools/fbthrift-build/build.py
    → 固定依赖、生成 thrift 编译器、编译 RPC 和 ProtocolBench

thrift/benchmark/transport_lab
    → 同一 IDL、Rocket client/server、负载与应用计时

tools/fbthrift-lab
    → 本地或 SSH 启停、原始结果、/proc、perf、BPF、统计

thrift/transport/{urma_rpc,urmalab}
    → 建链、AsyncTransport、注册池、WR、CQ、退役
```

代码与构建状态见 [engineering-status.json](engineering-status.json)。该文件区分编译、软件状态机测试、TCP RPC 实测和真实 URMA 实测。源码中的 `native` 只说明调用真实 liburma API，不表示已经通过 UB 硬件测试。

## 1 构建和实验制品

[build.py](../../tools/fbthrift-build/build.py) 使用 fbthrift 提交中的依赖锁定文件。当前 Folly 依赖是 `c517b06a4bfc8ff1fdb0b27557ed0cba560ef3e3`，不是按目录名猜测版本。源码归档 SHA256、编译器和请求的编译参数写入 `build-manifest.json`；每条实际编译命令保存在 `compile_commands.json`。例如 Folly 会追加 `-g`，不能只用顶层 `-g1` 描述最终制品。

```sh
python3 tools/fbthrift-build/build.py --lab --jobs 2 \
  --target fbthrift_transport_lab_server fbthrift_transport_lab_client \
           fbthrift_transport_lab_histogram_test ProtocolBench

python3 tools/fbthrift-build/build.py --lab --urma --jobs 2 \
  --urma-include /path/to/matching/urma/headers \
  --target fbthrift_transport_lab_server fbthrift_transport_lab_client \
           urmalab_core_test urmalab_transport_test
```

URMA 构建不覆盖运行库或驱动。目标设备需要与编译头匹配的 liburma/provider。TCP 默认使用 EventBase 的 libevent 后端；本次没有启用 io_uring。开发机的 liburing 2.9 缺少当前 Folly 所需的 ZCRX API，不能把“发现 liburing 头”当成该后端可用。

构建脚本使用 `CMAKE_DISABLE_FIND_PACKAGE_{folly,fizz,wangle,mvfst}=ON` 强制使用固定源码归档，使用 `CMAKE_DISABLE_FIND_PACKAGE_LibUring=ON` 固定本实验的 libevent 条件。归档中包含这四项主要依赖，其他系统开发依赖仍由 CMake 检查；这不是完整离线 SDK。运行时还依赖目标系统的 OpenSSL、Boost、fmt、glog、libevent、libatomic 等库，入口保存 `ldd`、ELF 和哈希并检查对端兼容性。

构建接线包括：[顶层 CMake](../../CMakeLists.txt) 在父作用域解析 fmt；[cpp2 CMake](../../thrift/lib/cpp2/CMakeLists.txt) 允许 `THRIFT_BENCHMARKS=ON` 单独启用 `ProtocolBench`，并在 Linux 传播 `libatomic` 依赖；[基准 CMake](../../thrift/benchmark/transport_lab/CMakeLists.txt) 在自身作用域载入 Thrift 编译器目标。`THRIFT_TRANSPORT_LAB`、`THRIFT_URMA` 默认关闭。

本机 clang 19 + libstdc++ 14 将 `ParallelConcurrencyController::Counters` 的部分 compare-exchange 生成为通用 `__atomic_compare_exchange` 调用，因此最终可执行文件需要 libatomic。该调用的真实 CPU 成本应看性能栈，不根据 `is_always_lock_free` 推断调用一定被内联。成功构建后另写 `completed-build.json`，将二进制 SHA256、构建清单和实际 SDK 头文件摘要关联；目标机复用旧制品时必须验证该关联。

本轮没有叠加 BoostKik 的旧版优化补丁，也没有在 x86_64 上验证 SVE2 收益。那些补丁的适用版本与流程位置仍以第 5 章为准；后续迁移应作为独立变量，避免与 TCP/URMA 传输替换混在一次对照中。

## 2 TCP 负载模型

[TransportLab.thrift](../../thrift/benchmark/transport_lab/TransportLab.thrift) 的四个方法分开测量：

```thrift
service TransportLab {
  @cpp.ProcessInEbThreadUnsafe
  void noopEvb();
  void noopCpu();
  @cpp.ProcessInEbThreadUnsafe
  Response echoEvb(1: Request request);
  Response echoCpu(1: Request request);
}
```

`noopEvb` 保留协议处理，不经过普通 CPU handler；`noopCpu` 用来观察 I/O→CPU→I/O 交接。`echo` 的请求字节数、响应字节数和计算迭代数独立配置。功能轮逐字节校验，性能轮是否校验必须在 TCP、URMA 两组保持一致。响应使用不可变预置内容时，需要在实验名称中说明；它不等于每次重新生成业务对象。

[客户端](../../thrift/benchmark/transport_lab/client.cpp) 将 I/O 线程数、连接数和总在途数分开配置：

```text
T = io_threads
K = connections
C = inflight             // 所有线程合计，不是每连接 C
Sreq = request_bytes
Srsp = response_bytes
W = work_iterations
```

闭环模型：

```cpp
start C requests;
on_complete(request) {
    record_status_and_latency(request);
    if (now < measurement_end) submit_next();
}
```

在同一稳态窗口，`C ≈ throughput × mean_response_time` 可以检查发生器和统计是否自洽。达到吞吐平台后继续增大 C，主要可能增加排队与尾时延；不能把并发数增加本身视为吞吐优化。

开环模型：

```cpp
scheduled_ns(k) = warmup_begin_ns + floor(k * 1e9 / rate_rps);
actual_ns(k) = timestamp_immediately_before_submit();
complete_ns(k) = timestamp_in_completion_callback();

if (inflight == max_inflight) ++dropped_inflight;
else submit(k);
// 不在落后时重新设置 scheduled_ns(k)。
```

实现使用绝对时间 timerfd。每次回调处理有限个到达事件，让 EventBase 继续处理完成事件。输出分别保留：

```text
rpc_latency       = complete - actual
scheduled_latency = complete - scheduled
generator_lag     = actual - scheduled

scheduled = attempted + dropped_inflight + dropped_generator_late
attempted = success + error + timeout + cancelled  // 含测量后 drain
```

成功 RPC/s 使用实际测量窗口内完成数。发起于窗口内的请求另作 cohort，等待其完成或超时后计算时延。不能把 cohort 总数除以更短的测量窗口，再称为完成吞吐。原始直方图保留桶边界、计数和总和；[analyze.py](../../tools/fbthrift-lab/analyze.py) 合并桶，不平均各轮 P99。

## 3 时延拆解和关联

[服务端](../../thrift/benchmark/transport_lab/server.cpp) 使用原有 `TServerObserver::CallTimestamps`：

```text
t0 = readEnd
t1 = processBegin
t2 = processEnd
t3 = writeBegin
t4 = writeEnd

queue_wall      = t1 - t0
process_wall    = t2 - t1
reply_to_write  = t3 - t2
write_wall      = t4 - t3
server_observed = t4 - t0
```

这些是服务端同一时钟的墙钟区间。`process_wall` 包含线程被调度出去的时间；`writeEnd` 不是客户端收到响应。`queue_wall` 已经包含相关 executor 等待，不能再加一遍 TaskObserver 的等待。不能将客户端 RTT 减去未经同请求关联的服务端平均值，命名为“网络时延”。

[StageProfile.h](../../thrift/benchmark/transport_lab/StageProfile.h) 使用 `TProcessorEventHandler`，保留 `context_id`、Folly root ID、方法、线程、序列化与反序列化的时间端点。上下文和记录数组在启动时分配；容量不足计数，不在采样路径扩容。

```cpp
getServiceContext() -> acquire_fixed_context();
preRead(ctx)        -> ctx.read_begin = now();
postRead(ctx)       -> ctx.read_end = now();
preWrite(ctx)       -> ctx.write_begin = now();
postWrite(ctx)      -> ctx.write_end = now();
freeContext(ctx)    -> publish_bounded_record_and_release(ctx);
```

`preWrite` 之前还有序列化尺寸计算和初始 IOBuf 分配，参见 [GeneratedAsyncProcessorBase.h](../../thrift/lib/cpp2/async/processor/GeneratedAsyncProcessorBase.h)。`postWrite` 只代表序列化 hook 结束，不代表 transport 写完成。此采样与 TServerObserver 采样各有记录，不按样本行号强行配对。

TaskObserver 的 `task_id/root_id/TID/wait/run_wall` 用来识别 CPU executor 的交接；EventBaseObserver 的 busy/idle 用来检查事件循环压力。未安装成功的 observer 要输出明确状态。两类 observer 都是墙钟观察，CPU 消耗仍由线程 CPU、perf task-clock/cycles 等度量。

[ServerTransportProfile.h](../../thrift/benchmark/transport_lab/ServerTransportProfile.h) 在 `connectionDestroyed()`、transport 尚未析构时记录每连接统计。数组在启动时按 `--transport_records` 分配；记录耗尽、transport 不可用和采集异常分别输出，不补成零。`transport_summary.phase=connection_lifetime` 包含建链后预热、测量和 drain，不能直接除以测量窗口的成功数。`configured_transport` 是配置，实际连接类型另由 `transport`、`observed_transports` 和 `transport_coverage` 验证。

## 4 OS 采集和瓶颈判断

[采集工具说明](../../tools/fbthrift-lab/README.md) 给出本机和双机命令。正式吞吐轮先关闭高开销采样，再以相同负载另跑应用 PROF、perf stat、perf record、BPF；应比较开关前后的吞吐和尾时延，量化采样扰动。

| 观察 | 原始数据 | 判断时必须同时检查 |
| --- | --- | --- |
| I/O 线程接近一核 | 逐 TID CPU、EventBase busy、perf 栈 | 协议解码、批量 flush、通知、CQ poll 各自占比 |
| CPU 线程接近容量 | TaskObserver、线程 CPU、handler work | 计算、序列化、锁；不能只看进程总 CPU |
| CPU 未满但时延高 | schedstat、BPF off-CPU/runqueue | 睡眠等待与可运行但未被调度；两者不重复求和 |
| futex 多 | syscall/BPF、调用栈 | semaphore 等待、锁争用、线程回收分别归因 |
| eventfd/epoll 多 | syscall、EventBase 栈、通知计数 | 一次通知可能合并多个任务，不能按 RPC 一比一换算 |
| RSS 随 C 或 K 增长 | smaps_rollup、线程数、池预算、在途数 | 注册池、保留 IOBuf、排队请求、allocator 滞留 |
| fault 或 NUMA 压力 | minflt/majflt、numa_maps、绑定配置 | 池预触页是否生效、远端内存、部署节点选择 |
| 网络或 socket 压力 | TCP 重传、丢弃、接口计数、socket 栈 | 宿主机共享流量不能直接归给本进程 |
| URMA CPU 高 | poll/空 poll/CQE/post/通知计数 | completion 发现、JFCE 消费、CQE 处理、跨线程释放分别计数 |

`/proc` 采样边界不与 RPC 测量边界完全重合。分析器使用同钟采样给出 CPU 区间上下界；不能声称由粗采样得到逐请求精确 CPU。跨主机不直接相减两个 `steady_clock` 时间戳。perf record 保存原始 data、build ID、self/children 报告和逐 TID 栈。

BPF 的 off-CPU 时间含运行队列等待，两者不能相加。`host_agent.py` 从目标内核的 `sched_switch/format` 解析 runnable 状态与 preempt 位，覆盖 `R` 和 `R+`；格式原件、SHA256 和位掩码随结果保存。无法识别时禁用 runqueue 归因并标记原因，仍保留 off-CPU 观察，避免把漏采误报成没有调度压力。

## 5 URMA 建链和代码边界

[TransportFactory.cpp](../../thrift/transport/urma_rpc/TransportFactory.cpp) 使用已有 `TransportRoutingHandler` 扩展，不给 Cpp2Worker 伪造 TLS：

```text
client cold executor:
  reserve retirement slot
  allocate + prefault arena
  create context/JFCE/JFC/JFR/Jetty
  register arena

client EventBase → TCP: magic[16] + endpoint[64]

server EventBase:
  existing admission + TransportPeekingManager
  select URMA handler; keep handshake in ConnectionManager
server cold executor:
  reserve retirement slot; prepare local resources
  import/bind peer; prepost receive WQEs
server EventBase → TCP: magic[16] + endpoint[64]

client cold executor:
  import/bind peer; prepost receive WQEs
client EventBase:
  construct UrmaAsyncTransport; send original Rocket SETUP
server EventBase:
  original RocketRoutingHandler → RocketServerConnection
```

这里的 `cold executor` 指 `Options::setupExecutor`：专门执行建链和设备资源准备的执行器，区别于 RPC 业务 CPU executor；运行时数据与 CQ 回调仍归连接所属 EventBase。

两个固定 80 字节消息完成应用层端点交换。这里没有把 TCP 建链、URMA 内部建链和应用层握手混为“一次通信”。RPC 数据不经过控制 TCP；失败不自动重放或改走 TCP。

建链 timeout 使对外操作失败，但不能取消已经进入驱动的同步控制 API。Future 的 EventBase keepalive 保证冷任务返回后能处理结果；driver API 无限阻塞仍会阻碍该任务退出。因此需要目标机器上的慢建链、失败建链及停止测试。

[BufferedTransport.h](../../thrift/lib/cpp2/transport/core/BufferedTransport.h) 为没有 AsyncSocket 的 transport 提供缓冲变化通知。两版 RocketServerConnection 保留原 TCP 的 underlying AsyncSocket 记账，对 URMA 使用 transport 自身的保留字节与发送 timeout。此改动没有改变 Folly 的 AsyncTransport vtable。

## 6 已实现的 SEND 数据路径

[Core.h](../../thrift/transport/urmalab/Core.h)、[Core.cpp](../../thrift/transport/urmalab/Core.cpp)、[NativeProvider.cpp](../../thrift/transport/urmalab/NativeProvider.cpp) 分别定义固定容量资源、顺序/完成状态和 liburma 调用。

```cpp
enum class State {
  Prepared, Ready, Draining, Closed, Failed, Retired
};

struct Operation {
  Part parts[kMaxParts];   // each Part owns a registered Lease
  size_t count;
  WriteCallback callback;
  bool active;
};

// SEND 帧，网络字节序，不能直接传输 C++ struct 的 padding。
struct WireHeader {
  uint32_t magic;
  uint32_t payload_bytes;
  uint64_t stream_byte_offset;
  uint64_t flags;                 // DATA=0; FIN=1且payload_bytes=0
}; // 24 bytes
```

这 24 字节是本实现的实际传输开销；offset 用于将乱序观察到的 CQE 恢复为字节流顺序。不能称为“零协议开销”。多个 WR 汇聚成一次 write callback，错误时 `bytesWritten` 只计算已确认连续前缀。

正常关闭在已排队 DATA 之后发送一条 FIN，接收端在连续前缀完成后报告 EOF；强制关闭不等待 FIN。FIN 是连接关闭控制消息，不是每次 RPC 的附加 ACK。

```cpp
writeChain(chain):
  if every buffer is eligible registered owned storage:
      move leases into preallocated Operation
  else if strict_zero_copy:
      fail explicitly
  else:
      copy into preallocated registered TX slots
      copied_tx_bytes += copied_bytes
  post available WRs

owner EventBase:
  poll bounded CQ batch
  validate completion status and IDs
  mark completed TX parts
  release head write only when all its parts completed successfully
  order RX by stream_byte_offset
  deliver movable IOBuf to parser
  re-post RX only after final lease release
  arm notification
  poll again                         // close notification race
```

JFCE 不是 eventfd。native provider 使用 `urma_wait_jfc`/`urma_ack_jfc` 消费事件；跨线程释放 RX lease 的本地唤醒另用 eventfd。CPU executor 不直接执行 Rocket read callback。

SEND/RECV 使用设备的接收队列机制，没有另加每 RPC 的应用 ACK。RNR 重试的具体行为必须由目标 provider 验证，不能套用 RDMA 上 `rnr_retry=7` 的解释。沿用 Redis 的 CTP 环境时，还必须检查 4096 字节 SEND 限制、设备 `max_msg_size`、RC/OL/TP 和 priority 映射；64KiB 或 2MiB 不能直接作为 CTP SEND 帧提交。

`NativeConfig::bonding` 与命令行 `--urma_bonding=standalone-iodie` 已接线：native provider 在 `create_context` 后、任何队列或 segment 创建前，调用公开 `urma_set_context_opt` 设置 `URMA_OPT_AGGR_MODE`。入口沿用 Redis 的独立 IODIE 模式；不能使用 SDK 默认的 PORT 模式后仍声称配置相同。实际设备是否接受该选项仍需真机确认。

完成顺序也影响资源占用。[Core::complete/finish](../../thrift/transport/urmalab/Core.cpp#L532) 先标记分片 CQE，只有队首 write 的全部分片成功后才整体释放 lease 并执行 callback。后续 write 即使先完成，也不能越过队首退休。应测量“CQE 到达→write callback”和池占用；不能用 CQE 计数直接推算可复用 slot 数。

| 输入 | 处理与执行线程 | 输出、等待和资源寿命 |
| --- | --- | --- |
| 控制 TCP 的 endpoint | setup executor 创建、注册、导入和 bind | `Prepared/Ready`；EventBase 等待异步结果，驱动同步 API 占 setup 线程 |
| 待编码 unary 结果 | CPU executor 从注册工厂取 slot，同步编码 | 注册 IOBuf；耗尽明确失败，不临时注册或转普通堆 |
| Rocket `writeChain` | owner EventBase 验证 lease，填固定 Operation，post SEND | 待 CQE 的 WR；源 lease 保留到整个 write 可退休 |
| TX CQE | owner EventBase 标记分片，按 write 顺序推进 | callback；队首未完成会延迟后续已完成 write 的资源释放 |
| RX CQE | owner EventBase 校验状态、按 offset 排序，交付 movable IOBuf | Rocket parser；应用持有期间对应 RX slot 不重新投递 |
| 跨线程最后一个 RX 引用释放 | 释放线程标记 Released，合并 eventfd 通知 | owner EventBase 重投 RX WQE；不把 Rocket 回调迁到释放线程 |
| 失败或 `closeNow` | owner EventBase 停止推进，恰一次失败回调 | DMA 相关 lease 继续保留；析构时交退役服务 |
| 退役 closure | 控制 worker 停止队列、消费完成、按依赖销毁 | DMA 停止且应用引用释放才可回收；不能确认则隔离保留 |

## 7 零拷贝和退役条件

零拷贝至少有三项独立条件：

```cpp
bool eligible = registered_in_this_provider_context
             && immutable_until_dma_retired
             && receiver_can_retain_the_registered_storage;
```

上式是必要条件示意。当前 `writeChain` 的实际直接发送条件更窄：相同 `MetadataPool` 的 TX lease、`!isSharedOne()`、非空节点不超过 `kMaxParts=16`，且未安装 `ReleaseIOBufCallback`。工厂单次申请不得超过 `slotBytes`，池耗尽或尺寸超限明确失败；并未实现自动从普通堆获取备用缓冲。

客户端已有的 `GeneratedAsyncClient::Options::setIOBufFactory` 会传播到参数序列化、Rocket 元数据和 framing，参见 [原有工厂集成测试](../../thrift/lib/cpp2/transport/rocket/client/test/IOBufFactoryIntegrationTest.cpp)。URMA 工厂从预注册池取 payload，用有界 PMR 池构造 IOBuf 元数据。

服务端增加了 [ResponseIOBufFactory.h](../../thrift/lib/cpp2/transport/core/ResponseIOBufFactory.h)。连接在所属 EventBase 上取得共享工厂，请求保留工厂所有权；CPU handler 返回时只在同步编码调用周围安装作用域：

```cpp
// 示意；准确调用见 HandlerCallback.h/.cpp。
{
    detail::ScopedResponseIOBufFactory scope(
        request_context->getResponseIOBufFactory());
    response = Helper::call(cp_, ctx_, result); // 同步完成编码
}
sendReply(std::move(response));                // scope 已退出
```

不能让线程局部工厂跨越 coroutine 挂起，也不能在 CPU 线程上解引用可能已经销毁的 transport。工厂自身捕获 pool/resource 的共享所有权。[GeneratedAsyncProcessorBase.h](../../thrift/lib/cpp2/async/processor/GeneratedAsyncProcessorBase.h) 按编码尺寸上界从工厂取得初始 IOBuf；池耗尽抛出明确错误，不退回普通堆分配。

这一接线仍给普通 TCP 增加了工厂为空的判断和作用域状态维护。TCP 字节一致性测试不证明新增分支的性能成本为零；本次 TCP 数据来自修改后的同一套制品。若要评价补丁对原版 TCP 的回归，应另构建同提交的未修改版本，保持依赖、参数和测量条件一致做 A/B。

这里有一个实际测试发现的 Folly 边界：[Cursor.h 的 QueueAppender](/root/redis_dev/.build-fbthrift-lab/deps/folly/folly/io/Cursor.h:1942) 在 `ensureSlow()` 中直接调用 `IOBuf::create()`，因此 `IOBufQueue::setIOBufFactory()` 不能保证该路径的后续增长也来自工厂。`packCompact` 现在在 factory 非空时显式预留 `serializedSizeZC()` 上界的首块；默认 TCP 保持原实现。测试同时比较编码字节、检查各 backing 的分配来源和分配失败行为，不能只数工厂调用次数。

| 编码路径 | 当前接线 | 需要保留的边界 |
| --- | --- | --- |
| 客户端普通 unary 参数与 frame | 原有 `setIOBufFactory` | 用户传入的共享 binary IOBuf 可能仍需复制 |
| 服务端普通 unary 成功响应 | `HandlerCallback` scope + generated serializer | 工厂只约束编码缓冲，不消除业务对象分配 |
| 服务端 setup metadata 与 frame | `packCompact(factory)`、`serialize(factory)` | Compact `serializedSizeZC` 是上界，实际 metadata 仍有小范围 memmove |
| 服务端异常、客户端部分 stream/control metadata | 尚未完整传播 | strict 模式可能拒绝；未验证为零拷贝 |
| stream/sink、压缩、TLS | 未完成集成验证 | 不能从 unary 测试外推 |

服务端 refactored connection 的共享 `OutgoingFrameHandler` 没有携带每连接工厂。拥有注册工厂的连接使用原有 `WriteBatcher` 路径；TCP 仍保留原分支。因此实验也要记录 refactored server 与 flush handler 开关，不能把路径变化带来的 CPU 差异全部归因于网卡。

```mermaid
sequenceDiagram
    participant IO as Server EventBase
    participant CQ as URMA JFC
    participant CPU as CPU executor
    participant Pool as Registered pool
    CQ->>IO: RX CQE
    IO->>IO: offset排序 / movable IOBuf / Rocket解析
    IO-->>CPU: 提交handler任务（异步）
    Note over IO,CPU: TaskObserver记录入队、开始与结束；等待不重复加到queue_wall
    CPU->>Pool: CAS取得TX slot和IOBuf metadata
    Pool-->>CPU: 已注册lease；耗尽则失败
    CPU->>CPU: 同步编码成功响应
    CPU-->>IO: sendReply任务（异步交接）
    IO->>CQ: post SEND WR
    CQ-->>IO: TX CQE
    IO->>Pool: 队首write全部分片完成后释放lease / callback
    CPU-->>Pool: 最后一个RX IOBuf引用释放
    Pool-->>IO: 合并eventfd通知
    IO->>CQ: 重新post RX WQE
```

池化也有 CPU 成本。当前 TX slot 与 metadata block 使用有限数组的 CAS 扫描；数组容量、缓存行争用、共享引用计数和跨线程释放均应在 perf 中观察。“没有 malloc”不等于“没有资源管理开销”。普通 fbthrift 的 RequestContext、业务返回值等仍可能分配内存，本实现没有证明整个 RPC 的堆分配次数为零。

普通共享 IOBuf 的引用计数不能证明内容不可变。尤其 `closeNow()` 必须立即报错，而设备可能尚未停止读取。自动直发因此需要独占可移交的注册存储；共享源要有显式不可变 lease 合同，或者计数复制。把 `strict_zero_copy=true` 后拒绝请求，只证明规则得到执行，不证明业务已经支持零拷贝。

```cpp
closeNow():
  stop callbacks/poll scheduling
  fail each pending write exactly once
  keep registered source leases for possibly submitted DMA

transport destructor / RetirementGuard:
  submit resource closure to a previously reserved retirement slot

retirement worker:
  move Jetty to error
  drain/flush completions
  unbind/delete/unimport queues
  unregister segment only after DMA termination is established
  free arena only after outstanding application leases disappear
```

`writeSuccess`、本地 CQE、对端读完和 RPC 完成是不同事件。退役失败保留资源，不能为了恢复池容量提前注销。设备退役成功后，如果应用仍保留 factory 或 IOBuf/Lease，该资源也继续占用 retirement 名额，直到只剩回收服务自身的引用。否则应用可以持续关闭连接并保留缓冲区，使物理内存增长脱离连接上限。

`closeNow()` 本身不提交设备退役；[RetirementGuard 析构](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp#L128) 才提交 closure。应用保留已经关闭的 transport 对象时，设备资源仍被保留，需要在长连接反复失败测试中同时检查对象寿命与连接数。

`RetirementService` 和 setup executor 由进程级 runtime 持有，在 EventBase 与连接停止后于控制线程销毁，避免 EventBase 析构时同步 join。注册 arena、队列和 endpoint 的准备在 cold executor；`UrmaAsyncTransport` 仍在连接所属 EventBase 的初始化阶段创建 metadata pool、pending 数组、factory 及 EventHandler。这些不是已建立连接的逐 RPC 分配，但不能描述成“所有资源申请都离开了 EventBase”。

每连接预算由 [Core 的 arena 布局](../../thrift/transport/urmalab/Core.cpp#L68) 和 [adapter 的 metadata pool](../../thrift/transport/urmalab/UrmaAsyncTransport.cpp#L18) 决定：

```cpp
N = tx_slots + rx_slots;
stride = align_up(slot_bytes + 24, 64);
registered_arena_bytes = N * stride;
metadata_bytes = N * sizeof(Holder) + 2 * N * sizeof(Block);
// Block 含 512 bytes PMR 数据，另有管理字段和 padding。
pending_bytes = max_writes * (sizeof(Core::Operation) + sizeof(PendingWrite));
```

`tx_slots=rx_slots=128, slot_bytes=4072` 时，arena 为每端每连接 1 MiB，metadata 中仅 PMR 数据区就有 256 KiB。128 个 admission 名额对应最高 128 MiB arena/进程；还需加上 metadata、状态数组、provider 队列、Rocket 和业务对象，不能把 arena 大小当作 RSS 或总 pinned memory。`max_writes=128` 不增加 payload 池容量；16 个分片可表示最多 65,152 字节的一个 write，但单次工厂分配仍限于 4,072 字节。

此限制作用于 Rocket 聚合后的 `writeChain`，不是单个 RPC 的业务 payload。多个小 RPC 聚合后也可能超过 strict 模式的 16 个非空节点，或兼容模式的 65,152 字节上限而失败；还需扣除 RPC 元数据和 framing。当前双机计划的较小并发和 payload 不能证明任意 flush batch 都受支持。扩大范围前，应实现保留同一次 write 顺序、所有权和恰一次 callback 的有界分批提交，再测试大 batch 与池耗尽。

## 8 大消息 WRITE 和 READ 设计的约束

SEND 原型不能代替大消息优化。WRITE/READ 的 wire 字段、通知 WQE、信用更新和退役步骤详见 [urmalab/README.md 第 8 节](../../thrift/transport/urmalab/README.md)。这些路径尚未实现，需要独立协议和资源安全测试，尤其不能直接复用 SEND 的 `delete local Jetty → free local arena` 证明：对端可能还持有写入本地窗口的权限。

待实现的大消息描述至少包含：

```cpp
struct RemoteWindow {
  uint32_t generation;
  uint32_t slot_count;
  uint32_t slot_bytes;
  uint64_t base_address;
  ExportedSegment segment;   // 使用 URMA 明确的可导出字段；不传本地指针
};
struct Progress {
  uint32_t generation;
  uint64_t consumed_sequence; // 最后连续释放的 RX slot，不是最后收到的 CQE
};
```

`RemoteWindow` 随建链交换；`Progress` 随反向数据或已有控制帧捎带。TX 必须同时满足本地 WR、源 lease 和远端可写 slot 的容量限制。接收端将 slot 交给业务后，要到最后一个引用释放才能推进 `consumed_sequence`。

```cpp
can_post_write =
    local_wr_available &&
    source_lease_valid &&
    next_sequence - peer_consumed_sequence < peer_window_slots;
```

对持续单向流，有限窗口和无限期由应用持有的 RX lease 不可能同时保证“永不等待、永不发送信用更新、永不增加内存”。如果没有可捎带的反向帧，就需要协议允许的信用控制消息，或选用有硬件接收流控的 SEND。设计必须说明适用负载；不能删除信用确认来满足表面上的少一次通信。

READ 适用于接收端已知最终目标长度且有可直接接管的注册目标。它引入“描述到达→发 READ→READ 完成”的依赖，是否优于 WRITE 由尺寸、并发、CQ 和 CPU 数据决定。不能把 Redis 1MiB SET 的结果套到 Rocket unary。压缩、加密、反序列化生成普通 string/容器也会改变直接目标条件。

## 9 复用 Redis 测试环境

双机参数沿用 [Redis 原配置](/root/redis_dev/redis/tools/urma/plans/two-host-server1-agent1.json)：

```json
{
  "server": {"ssh":"root@76.53.151.39","cpus":"48-51","numa_node":1},
  "client": {"ssh":"root@76.53.151.40","cpus":"0-3","numa_node":0},
  "urma": {"device":"bonding_dev_0","eid_index":0,"tp":"CTP","bonding":"standalone-iodie"},
  "fbthrift_ports": {"tcp":19390,"urma_control":19391}
}
```

执行端是 server1，agent1 通过其已有 SSH 配置访问。新工程、结果使用 `/home/bty/dev_fbthrift`、`/home/bty/fbthrift_diag`。CPU 绑定不表示这些核已经被独占；正式实验要保留同机其他负载与 NUMA 信息。

先功能校验，再按 `C={1,4,16,64,256}`、独立连接数、EVB/CPU、请求/响应尺寸、计算量进行闭环扫描；以观测到的吞吐平台为参照选择开环速率，分别检查平台以下、附近和以上的拒绝与排队。TCP/URMA 保持同一 IDL、Rocket、序列化、压缩/TLS条件、线程预算、校验策略及测量窗口。

每轮保留二进制 SHA256、源码/变更、运行库映射、配置、原始直方图、失败状态及清理状态。结果齐全之前，比较表中的 URMA 吞吐、P99、每 RPC CPU 和收益比保持未填写。

在 server1 将源码包解压到专用目录后运行：

```sh
cd /home/bty/dev_fbthrift
bash tools/fbthrift-build/run-server1.sh \
  --output /home/bty/fbthrift_diag/run-$(date +%Y%m%d-%H%M%S)
```

[入口说明](../../tools/fbthrift-build/README.md) 包括工具链、已有 SDK、对端 Python、私有部署目录和分阶段执行参数。入口先验证环境、构建与功能，再运行双机 strict noop 和交错 TCP/URMA 小消息对照。业务 payload 轮当前允许兼容复制并记录复制字节，不能把它当作端到端零拷贝实测。当前默认入口不覆盖大消息 WRITE/READ、stream/sink 或双机开环扫描。

## 10 已执行验证与未执行项目

| 验证 | 实际结果与原件 | 证明范围 |
| --- | --- | --- |
| 完整本机构建 | [最终构建日志](/root/redis_dev/.build-fbthrift-lab/logs/build-executor-coverage.log)、[完成清单](/root/redis_dev/.build-fbthrift-lab/pre-v2-version/completed-build.json) | clang 19，x86_64，固定依赖，真实 SDK 头；没有访问 UB 设备 |
| TCP RPC | [11 项功能结果](/root/redis_dev/.build-fbthrift-lab/results/tcp-functional-executor-fixed/test-result.json) | EVB/CPU、非对称 payload、开环、超时、客户端限流、连接失败、传输统计容量及实际 DefaultAsync 采样覆盖 |
| URMA 建链失败与关闭 | [6 项结果](/root/redis_dev/.build-fbthrift-lab/results/handshake-functional-validated/result.json) | 无隐式 TCP 回退、错误版本、部分 hello 超时、资源准备失败、关闭；不是原生数据面成功测试 |
| 注册工厂、直方图、Core/adapter/loader | [最终单元程序记录](/root/redis_dev/.build-fbthrift-lab/results/unit-tests-final.json) | 编码来源与语义、软件状态机、动态加载失败行为 |
| 内存与未定义行为检查 | [sanitizer 记录](../../thrift/transport/urmalab/validation/local-20261020.json) | Core 和 adapter 使用 fake provider；链接的 Folly 静态库没有 sanitizer 插桩 |
| ProtocolBench | [12 项执行结果](/root/redis_dev/.build-fbthrift-lab/results/protocolbench.json) | 可执行性已验证；其 Google Benchmark 库报告 `debug`，这些耗时不作为性能基线 |
| 测量与部署工具 | [测量工具 17 项](/root/redis_dev/.build-fbthrift-lab/tool-validation/unittest-final.log)、[部署入口 11 项](/root/redis_dev/.build-fbthrift-lab/logs/entry-tests.log)通过 | 直方图归并、采集失败状态、计划和目标机入口约束 |
| 真实 URMA | 尚未执行 | 本机无设备，开发机到原两台服务器 SSH 超时；历史模式是 server1 执行后回传结果 |

原始失败记录也保留：注册工厂测试曾发现 metadata 首块绕过 factory；新增 noop 测试曾遗漏零 payload 参数。这些问题修复后的结果使用独立目录，不能删除失败日志后宣称首次全部通过。

当前代码实现的是 SEND/RECV，WRITE_IMM/READ 仍是第 8 节的设计。异常、stream/sink、TLS/压缩及任意共享业务 IOBuf 的零拷贝覆盖尚未完成。设备队列退役、RNR、CQ 通知竞争、长时间资源稳定性和 TCP/URMA 收益需要在原双机环境取得证据，不能从 fake provider 或本机 loopback 外推。
