# Rocket transport_lab：先定义负载，再解释结果

## 一个负载如何运行

这个 benchmark 有独立的 server 和 client 进程。以如下负载为例：

```text
client: connections=4  io_threads=2  inflight=64
server: io_threads=2   cpu_threads=2
RPC:    method=serialize_cpu  request_bytes=64  response_bytes=1024
        work_iterations=0  load_model=closed_loop
```

这里把连接总数记为 K=4、客户端在途上限记为 C=64。它们是进程总数：

| 参数 | 在这个例子中的含义 |
|---|---|
| client `connections=4` | 4 条持久 Rocket 连接，不是每次 RPC 重新建链 |
| client `io_threads=2` | 2 个工作线程，各有一个 EventBase（单线程事件循环），各自管理 2 条连接 |
| client `inflight=64` | 每个工作线程分到 32 个请求槽，最多合计 64 个未完成 RPC |
| server `io_threads=2` | 2 个处理连接和网络事件的 IO 线程；与客户端线程没有一一绑定 |
| server `cpu_threads=2` | CPU 方法使用的框架工作线程配置；不表示只有 2 个 RPC 可以在途 |
| request=64 / response=1024 | 每次调用的业务字段长度，两个方向独立，不含协议头和传输控制信息 |

[client.cpp](client.cpp) 在启动时把连接与槽按商和余数静态分给各 IO 线程。
上例每个线程在自己的两条连接间轮流提交；一条连接可以复用给多个在途 RPC。
**没有“每连接固定 16 个在途”的限制**，也不会把空闲线程的槽借给繁忙线程。
要求 `connections >= io_threads` 且 `inflight >= io_threads`；连接数可大于
在途数。改变 C 测并发压力，改变 K 测连接复用与资源成本，不能把它们混为一项。

客户端使用生成客户端的异步 callback 接口，64 个槽不对应 64 个等待线程。
下面是提交与完成的伪代码：

```cpp
// On the EventBase that owns the selected connection.
client->serializeCpu(rpcOptions, callback, request); // Submit, do not wait for reply.
// EventBase continues handling other requests and network events.
callback.replyReceived(state) { decode_and_check(state); complete(slot); }
callback.requestError(state)  { count_error_or_timeout(state); complete(slot); }
```

异步不代表调用过程没有 CPU 工作：提交时需要编码，回调中需要解码和检查。
[server.cpp](server.cpp) 的 `sync_serializeCpu()` 是**同步服务处理函数**：
它在被分配的 CPU 工作线程上算完、构造结果后返回；客户端仍异步等待。
本驱动没有“同步客户端每线程阻塞等一个 RPC”的模式，也不使用 sleep 模拟业务。

服务端的条件路径如下。CPU 方法通常经历排队和线程交接；EVB 方法直接处理，
长计算会占住事件循环，使同线程其他连接也等待：

```text
server IO EventBase: receive Rocket request, select method/resource pool
    *_evb → execute handler on this EventBase → reply on this EventBase
    *_cpu → request queue / CPU executor → execute sync_* handler
                                      → reply queue → owning IO EventBase
client IO EventBase: callback → decode/check reply → release/reuse request slot
```

方法的 EVB/CPU 选择见 [AsyncProcessorHelper.cpp](../../lib/cpp2/async/AsyncProcessorHelper.cpp#L80)。
响应若已在所属 EventBase 则直接发送，否则进入 reply queue，见
[HandlerCallbackBase.cpp](../../lib/cpp2/async/processor/HandlerCallbackBase.cpp#L213)。
图中没有规定所有解码、编码都发生在 IO 线程；它们的实际线程应由阶段采样确认。

## 闭环与开环：改变的是提交规则

闭环使用 `--load_model=closed_loop`。上例先填满各线程的 32 个槽，请求成功、
失败或超时后释放槽，在下一次 EventBase 循环补发，直到测量结束：

```cpp
on_start: fill_free_slots();
on_complete(slot):
    record_result();
    if (now < measurement_end) schedule_next_eventbase_turn(slot);
on_next_turn(slot):
    if (now < measurement_end) submit(slot);
after_measurement_end: drain_all_submitted_requests();
```

C 是上限，并非每个瞬间都恰好有 64 个在途。响应变慢会使补发变慢，因此闭环
适合回答“固定并发下能完成多少 RPC、时延多少”，不能代表固定外部到达率。

开环使用 `--load_model=open_loop --rate_rps=50000`。这是整个客户端每秒计划
50,000 次到达，不是每连接或每线程 50,000 次；C 此时限制同时接受的请求：

```cpp
scheduled_ns(k) = warmup_begin_ns + floor(k * 1'000'000'000 / rate_rps);
worker(k) = k % io_threads;
// Linux timerfd uses absolute CLOCK_MONOTONIC deadlines.
on_due_arrival(k):
    if (no_free_slot) ++dropped_inflight;
    else submit(slot, scheduled_ns(k));
// At measurement_end, remaining unprocessed arrivals become dropped_generator_late.
```

到达间隔固定，不是 Poisson。每个回调最多追赶 64 次已到期到达；落后时不把
计划重置成“现在”。在途满则丢弃该次计划，不排无限等待队列。结束时仍未处理的
计划计入 `dropped_generator_late`。纳秒 deadline 不代表纳秒唤醒精度。

```cpp
scheduled == attempt + dropped_inflight + dropped_generator_late;
latency_ns           = complete_ns - actual_start_ns; // Accepted successes.
scheduled_latency_ns = complete_ns - scheduled_ns;    // Accepted successes.
generator_lag_ns     = actual_start_ns - scheduled_ns; // All accepted attempts.
```

开环必须同时看成功时延、错误/超时、两类丢弃和发生器落后。未提交的计划没有
RPC 时延，不能把它记成 0；`dropped_inflight` 也不是服务端拒绝的请求数。

## 调用什么方法，数据从哪里来

[TransportLab.thrift](TransportLab.thrift) 只有以下六个请求/响应方法；
`void` 的 noop 仍有响应，不是 oneway。

| 客户端 `--method` | 服务端实现 | 数据与用途 |
|---|---|---|
| `noop_evb` | `async_eb_noopEvb` | EVB 上完成，无业务字段 |
| `noop_cpu` | `sync_noopCpu` | 经 CPU 调度后完成，无业务字段 |
| `echo_evb` | `async_eb_echoEvb` | EVB 处理 IOBuf 字段 |
| `echo_cpu` | `sync_echoCpu` | CPU 线程处理 IOBuf 字段 |
| `serialize_evb` | `async_eb_serializeEvb` | EVB 处理普通 binary，生成类型为 `std::string` |
| `serialize_cpu` | `sync_serializeCpu` | CPU 线程处理普通 binary，生成类型为 `std::string` |

noop 必须显式设置 `--request_bytes=0 --response_bytes=0 --work_iterations=0`。
其他方法的输入包含 sequence、响应长度、计算次数和 payload。响应返回同一
sequence、计算结果和指定长度的数据。**echo 不把任意请求原样回传**：
[Common.h](Common.h) 为两端生成确定性字节 `payloadByte(i)=(i*131+17)%251`。

| 数据路径 | 准备与每次调用的工作 |
|---|---|
| `echo_* --iobuf_mode=shared`（默认） | 预建不可变 payload，克隆 IOBuf 元数据共享存储；大字段可能直接进入编码链 |
| `echo_* --iobuf_mode=serialize_copy` | 两端用 unmanaged IOBuf 视图，协议把字段复制编码到最终输出 |
| `serialize_*` | 客户端各槽提前建请求字符串，服务端每次构造响应字符串，再编码普通字段 |

`iobuf_mode` 在两端分别设置，比较时要保持一致。共享 IOBuf 不表示 TCP、codec
或元数据零复制/零分配；普通 string 的解码和应用对象也没有自动改用注册内存池。
`work_iterations` 是整数依赖链的循环次数，不是时间单位。它没有磁盘、数据库、
锁竞争或下游 RPC；这里测的是 RPC 框架和指定处理工作，不等于真实业务模型。

默认检查响应 sequence 和长度。功能测试开启服务端 `--verify_request=true`、
客户端 `--verify_payload=true`，逐字节访问两方向数据；性能轮关闭它们，以免
把验证成本当框架成本。服务端 `max_request_bytes/max_response_bytes` 限制长度，
`max_connections/max_requests` 限制连接与活动请求，容量不足应按错误解释。

## 一轮测试的时间线与数字

```text
prepare payload / connect → warmup → [measurement_begin, measurement_end)
                                     → stop new RPCs → drain → close
```

transport 建链在共同时间线前完成，Rocket SETUP 随首个 warmup RPC 发送。
`warmup_ms=0` 时首个测量请求可能包含这部分初始化，不能称为充分预热的稳态。
`duration_ms` 只定义测量窗口；结束后仍等已提交请求完成或按 `timeout_ms` 超时。

[client.cpp](client.cpp) 在调用生成方法前记录 start，在响应解码、检查和 IOBuf
响应释放后记录 complete。因此成功时延包含客户端编码、两方向传输、服务端
排队/处理和客户端回调工作，不包含启动时模板准备、建链及最终关闭。

| JSONL 字段 | 计数范围 |
|---|---|
| `window` | complete 时间落在测量窗口内；可能包含 warmup 开始的请求 |
| `cohort` | 闭环按实际 start 入窗口；开环按 scheduled 入窗口；包含随后 drain 的完成 |
| `latency_ns` | cohort 中成功请求的 start→complete；错误/超时另有直方图 |
| `elapsed_ns` | measurement_end − measurement_begin，不是进程运行时长 |

```cpp
success_rps = window.success * 1e9 / elapsed_ns;
cohort.attempt == cohort.success + cohort.error + cohort.timeout + cohort.cancelled;
```

不能用包含 drain 的 `cohort.success` 代替 `window.success` 算 QPS。
[Histogram.h](Histogram.h) 输出桶上界、64 位计数、sum/min/max；P99 是命中桶的
上界，不能平均各轮 P99。服务端阶段统计覆盖进程生命周期，不能与客户端窗口
混用，也不能用客户端 P99 减服务端 P99 得出网络 P99。

`connection_rounds>1` 在同一进程重复整条时间线，JSON 用 process_instance 和
round_index 区分。建链 ready 不等于首个 Rocket RPC 已完成；连接样本、关闭和
进程池指标的精确定义、原始 JSON 读取示例见 [测量参考](measurement-reference.md)。

## 构建，然后运行上述负载

在仓库根目录执行。完整依赖与 prepare/configure 步骤见
[构建说明](../../../tools/fbthrift-build/README.md)。脚本默认 clang++-19、C++20、
CMake/Ninja，并要求 Python 支持 `tarfile.data_filter`；依赖版本由仓库锁定。
当前脚本始终启用 `THRIFT_BENCHMARKS`，配置时需要 Google Benchmark CMake 包，
即使只选择 RPC 目标。以下 TCP 构建无需 URMA SDK：

```sh
export BUILD_DIR="$PWD/.build-fbthrift-lab/tcp-intro/build"
python3 tools/fbthrift-build/build.py \
  --work "$PWD/.build-fbthrift-lab/tcp-intro" --lab --jobs 2 \
  --target fbthrift_transport_lab_server fbthrift_transport_lab_client \
  fbthrift_transport_lab_histogram_test fbthrift_response_factory_test ProtocolBench
python3 thrift/benchmark/transport_lab/smoke_test.py \
  --bin-dir "$BUILD_DIR/bin" --artifacts "$PWD/.build-fbthrift-lab/tcp-intro/smoke"
```

`smoke_test.py` 运行本机真实 TCP RPC 和统计守恒检查，不验证双机网卡或 URMA。
双机应使用同版制品；若已由部署入口安装，将下面两端的 `LAB_BIN` 改为
`"$PWD/install/bin"`。地址按实际环境修改；下面保持开头的 K=4、IO=2、C=64。

server1：2 个 IO 线程、2 个 CPU 工作线程；开启请求验证，先做功能检查。
`ready_file` 出现后再启动 agent1。服务保持前台运行：

```sh
LAB_BIN="$PWD/.build-fbthrift-lab/tcp-intro/build/bin"
SERVER_ADDR=76.53.151.39
OUT="$PWD/.build-fbthrift-lab/manual-tcp"
mkdir -p "$OUT"
rm -f "$OUT/server.ready"
"$LAB_BIN/fbthrift_transport_lab_server" \
  --transport=tcp --host="$SERVER_ADDR" --port=18181 \
  --io_threads=2 --cpu_threads=2 --max_connections=128 --max_requests=4096 \
  --max_request_bytes=2097152 --max_response_bytes=2097152 \
  --verify_request=true --enable_observer=false \
  --sample_every=0 --profile_every=0 --scheduler_sample_every=0 \
  --run_id=manual-tcp-functional --ready_file="$OUT/server.ready" \
  --output="$OUT/server.jsonl"
```

agent1：4 条连接分给 2 个线程、总在途上限 64，发 64 B、收 1024 B。
预热 500 ms、测量 2 s，每请求超时 2 s，逐字节检查响应：

```sh
LAB_BIN="$PWD/.build-fbthrift-lab/tcp-intro/build/bin"
SERVER_ADDR=76.53.151.39
OUT="$PWD/.build-fbthrift-lab/manual-tcp"
mkdir -p "$OUT"
"$LAB_BIN/fbthrift_transport_lab_client" \
  --transport=tcp --host="$SERVER_ADDR" --port=18181 \
  --io_threads=2 --connections=4 --inflight=64 --load_model=closed_loop \
  --method=serialize_cpu --request_bytes=64 --response_bytes=1024 \
  --work_iterations=0 --verify_payload=true \
  --warmup_ms=500 --duration_ms=2000 --timeout_ms=2000 --sample_every=0 \
  --run_id=manual-tcp-functional --output="$OUT/client.jsonl"
```

客户端退出后，服务端按 Ctrl-C 保存最终记录。退出非零、错误/超时非零或没有
成功请求均不能算通过。地址改成 `127.0.0.1` 可检查命令，但不是双机性能结果。

下一轮只改变一个问题，并保存新的 run_id 和输出目录：

| 要回答的问题 | 调整 |
|---|---|
| 字节与大包正确吗？ | 保持两端校验，分别测 64 B、64 KiB、2 MiB；方法比较 `serialize_*` / `echo_*` |
| 并发何时饱和？ | 关闭两端逐字节校验，固定 K/线程/payload，扫描 C；保持 C≥client IO |
| 成本来自连接还是线程？ | 固定 C，分别改 K 与 IO；保持 K≥client IO，不同时改三个量 |
| CPU 交接或计算占多少？ | 比较相同数据的 `*_evb` / `*_cpu`，再单独增加 work_iterations |
| 固定业务到达率能否承受？ | client 改为 open_loop，设置 rate_rps；一起查看丢弃、lag、时延 |

正式矩阵、绑核/NUMA、制品校验和结果回传使用
[双机指南](../../../docs/fbthrift-analysis/16-two-host-workflow.md)。

## 采集和 URMA 对照在功能通过后进行

基线关闭采样；应用、perf-stat、perf-record、BPF 各跑独立轮次。
`sample_every`、`profile_every`、`scheduler_sample_every` 分别观察请求/粗阶段、
处理器编码解码、执行器/EventBase，区间可能重叠，不能简单相加。
[测量参考](measurement-reference.md) 给出调用点、覆盖缺失和字段解释；
[采集工具](../../../tools/fbthrift-lab/README.md) 给出两端执行与分析操作。

默认是明文 TCP Rocket，当前默认协议为
[Compact](../../lib/cpp2/async/RocketClientChannelBase.h#L153)。本驱动没有 TLS、
压缩开关、stream/sink、自动重连或重试。URMA 构建保持同一 IDL、负载和统计。
`serialize_*` 或两端 `echo_* --iobuf_mode=serialize_copy` 把必要编码写入最终
注册 TX 输出；注册租约来自私有池或进程共享池，仍受单连接配额约束。
`shared` IOBuf 路径可能包含未注册应用存储。严格模式会拒绝不符合直接发送合同
的写，不会自动消除复制；需要两端完整计数和有 payload 的测试验证。

大包要留协议头/headroom；注册槽与 SEND 分片大小是不同参数。进程池、prepared
连接、SEND/WRITE_IMM/READ、轮询与容量说明见 [测量参考](measurement-reference.md)
和 [进程池设计](../../../docs/fbthrift-analysis/15-process-pool-and-short-connections.md)。
配对 FakeProvider 测试证明软件路径，不能代替真实 UB 功能或性能实测。

## ProtocolBench 只回答编解码问题

[ProtocolBench.cpp](../../lib/cpp2/test/ProtocolBench.cpp) 是 Google Benchmark：
固定 fixture，write 循环复用输出尾块，read 循环新建对象并解码。
它没有网络、Rocket、线程交接或 URMA factory，不能从 RPC 时延中直接减去其结果。
前面的构建包含该目标；以下先列准确名称，再运行两个小结构 case：

```sh
MICRO_OUT="$PWD/.build-fbthrift-lab/tcp-intro/codec"
mkdir -p "$MICRO_OUT"
"$BUILD_DIR/bin/ProtocolBench" --benchmark_list_tests=true \
  --benchmark_filter='^CompactProtocol_(read|write)_SmallInt$'
"$BUILD_DIR/bin/ProtocolBench" \
  --benchmark_filter='^CompactProtocol_(read|write)_SmallInt$' \
  --benchmark_min_time=0.2s --benchmark_repetitions=5 \
  --benchmark_out="$MICRO_OUT/protocol.json" --benchmark_out_format=json
```

JSON 的 `real_time/cpu_time` 按 `time_unit` 解释，是每次操作耗时，不是 RPC P99；
`benchmark_min_time` 是 case 测量预算，不是请求超时。检查 stderr 的 DEBUG 库、
CPU 频率等提示；命令能运行不等于已得到可用于优化结论的测量。
