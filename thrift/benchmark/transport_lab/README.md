# Rocket transport_lab

当前双机入口：[执行指南](../../../docs/fbthrift-analysis/16-two-host-workflow.md)、
[构建与部署](../../../tools/fbthrift-build/README.md)、
[采集与分析](../../../tools/fbthrift-lab/README.md)。以下是驱动的业务和统计合同；
双机使用入口生成的计划，不把本机示例当作正式性能结果。

这是两个独立进程：`fbthrift_transport_lab_server` 与
`fbthrift_transport_lab_client`。默认传输为明文 TCP Rocket，协议使用
[`RocketClientChannelBase::protocolId_`](../../lib/cpp2/async/RocketClientChannelBase.h#L153)
当前默认的 Compact Protocol。当前未实现 TLS、压缩开关、stream、sink、
自动断线重连与重试。同进程多轮建链由 `--connection_rounds` 显式控制。`THRIFT_URMA=ON` 构建还提供原生 URMA 连接，保留同一
IDL、负载与统计口径。

## 构建与功能检查

以下命令在 fbthrift 仓库根目录执行。依赖准备、C++20 编译器和系统开发包见
[构建说明](../../../tools/fbthrift-build/README.md)；入口默认使用 clang++-19、
CMake、Ninja，并要求 Python 提供 `tarfile.data_filter`。辅助脚本按仓库锁定的
版本准备 Folly/Fizz/Wangle/mvfst，构建产物留在指定 work 目录。这里不启用
URMA，因此不要求 URMA SDK 或设备。当前 `build.py` 始终启用
`THRIFT_BENCHMARKS`，即使目标不含 `ProtocolBench`，配置阶段也需要 Google
Benchmark 的 CMake 包。

```sh
export BUILD_DIR="$PWD/.build-fbthrift-lab/tcp-intro/build"
python3 tools/fbthrift-build/build.py \
  --work "$PWD/.build-fbthrift-lab/tcp-intro" --lab --jobs 2 \
  --target fbthrift_transport_lab_server fbthrift_transport_lab_client \
  fbthrift_transport_lab_histogram_test fbthrift_response_factory_test ProtocolBench

"$BUILD_DIR/bin/fbthrift_transport_lab_histogram_test"
"$BUILD_DIR/bin/fbthrift_response_factory_test"
python3 thrift/benchmark/transport_lab/smoke_test.py \
  --bin-dir "$BUILD_DIR/bin" --artifacts "$PWD/.build-fbthrift-lab/tcp-intro/smoke"
```

`--lab` 启用 `THRIFT_TRANSPORT_LAB`。已有正确配置的构建可用
`cmake --build "$BUILD_DIR" --target fbthrift_transport_lab_server fbthrift_transport_lab_client`
增量构建；部署入口使用的完整制品清单仍应由构建脚本生成。
[CMakeLists.txt](CMakeLists.txt) 将驱动链接到当前构建的 `thriftcpp2`、
`Folly::folly` 和同目录 IDL 生成代码；URMA 构建再链接原生传输适配器。
`histogram_test.cpp` 还可单独构建；
它不验证网络、IDL 或服务器行为。

```sh
c++ -std=c++17 -O2 -Wall -Wextra -Werror \
  thrift/benchmark/transport_lab/histogram_test.cpp -o /tmp/histogram-test
/tmp/histogram-test
```

## benchmark 测量什么

完整 RPC 的调用链由 [client.cpp](client.cpp)、生成的
[TransportLab.thrift](TransportLab.thrift) 客户端/处理器和 [server.cpp](server.cpp)
组成。服务端 CPU 方法由 fbthrift 的执行器调度；EVB 方法直接在服务端事件循环
处理。`cpu_threads` 控制框架工作线程配置，实际线程与资源池覆盖应查看采样结果。

```text
client EventBase: slot → generated client → Compact encode → Rocket → transport
server:          transport → Rocket → decode → handler(EVB or CPU executor)
server:          response → Compact encode → Rocket → transport
client EventBase: response decode/check → completion → reuse slot
```

| 工具 | 输入与测量范围 | 不包含的工作 |
|---|---|---|
| `ProtocolBench` | 固定 Thrift 结构的协议编码或解码，每次操作耗时 | 网络、Rocket、线程交接、RPC 排队、URMA 工厂 |
| `transport_lab` | 可配请求/响应长度、处理方法、连接数与在途量的完整 RPC | 真实业务数据库、磁盘访问、应用自身的缓存与锁 |
| `smoke_test.py` | 本机真实 TCP RPC、内容和统计守恒检查 | 双机网卡性能、真实 URMA 设备验证 |

协议微基准与 RPC 测试的负载不同，不能把两者耗时直接相减得到“网络耗时”。

## 手动双机 TCP 功能检查

两端使用同一源码与依赖构建的可执行文件。以下以 server1 的业务地址
`76.53.151.39` 为例；按实际可达地址修改。每台机器在自己的仓库根目录执行，
`LAB_BIN` 指向本节构建结果；使用双机入口部署时改为 `"$PWD/install/bin"`。

server1 前台启动；`ready_file` 出现后再启动客户端：

```sh
LAB_BIN="$PWD/.build-fbthrift-lab/tcp-intro/build/bin"
SERVER_ADDR=76.53.151.39
OUT="$PWD/.build-fbthrift-lab/manual-tcp"
mkdir -p "$OUT"
rm -f "$OUT/server.ready"
"$LAB_BIN/fbthrift_transport_lab_server" \
  --transport=tcp --host="$SERVER_ADDR" --port=18181 \
  --io_threads=1 --cpu_threads=2 --max_connections=128 --max_requests=4096 \
  --max_request_bytes=2097152 --max_response_bytes=2097152 \
  --verify_request=true --enable_observer=false \
  --sample_every=0 --profile_every=0 --scheduler_sample_every=0 \
  --run_id=manual-tcp-functional --ready_file="$OUT/server.ready" \
  --output="$OUT/server.jsonl"
```

agent1 发起带业务字段的 RPC，逐字节检查响应：

```sh
LAB_BIN="$PWD/.build-fbthrift-lab/tcp-intro/build/bin"
SERVER_ADDR=76.53.151.39
OUT="$PWD/.build-fbthrift-lab/manual-tcp"
mkdir -p "$OUT"
"$LAB_BIN/fbthrift_transport_lab_client" \
  --transport=tcp --host="$SERVER_ADDR" --port=18181 \
  --io_threads=1 --connections=1 --inflight=1 --load_model=closed_loop \
  --method=serialize_cpu --request_bytes=64 --response_bytes=1024 \
  --work_iterations=0 --verify_payload=true \
  --warmup_ms=500 --duration_ms=2000 --timeout_ms=2000 --sample_every=0 \
  --run_id=manual-tcp-functional --output="$OUT/client.jsonl"
```

客户端成功退出后，在服务端终端按 Ctrl-C，让服务器输出最终摘要与连接记录。
客户端退出码非零、错误/超时非零或没有成功请求，都不能当作通过。
这组命令是功能检查；本机将地址改为 `127.0.0.1` 只能验证命令与 RPC，不能代表
双机成绩。正式对照使用双机入口记录两端制品、绑核、NUMA、系统和采集状态。

建议按下表逐步改变单一因素，完整矩阵由
[双机指南](../../../docs/fbthrift-analysis/16-two-host-workflow.md) 生成：

| 阶段 | 修改 | 检查内容 |
|---|---|---|
| 功能 | `serialize_cpu` 与 `serialize_evb`；64 B、64 KiB、2 MiB；保持两端逐字节校验 | 内容、错误/超时、服务端长度上限 |
| TCP 基线 | 关闭两端逐字节校验与采样；固定方法和 payload，扫描 `inflight=1,4,16,64` | 吞吐、成功时延、客户端与服务端 CPU |
| 调度与负载 | 固定总在途，分别改变连接数、IO 线程数；再比较 `*_evb` / `*_cpu` 与 `work_iterations` | 连接复用、线程交接、处理工作量 |
| URMA 对照与采集 | 功能通过后使用同一负载的 TCP/URMA 计划；应用/perf/BPF 分开运行 | 实际传输、两端覆盖、copy/池/CQ 与 OS 瓶颈 |

长度是业务字段字节数，不含协议头、Rocket 帧和传输控制信息；请求、响应长度
可不同。`work_iterations` 是整数运算循环次数，不是纳秒或真实业务服务时间。
性能轮次应重启服务端，设置 `--verify_request=false`，客户端设置
`--verify_payload=false`；两端使用新的输出文件，避免覆盖功能证据。

## 业务语义与资源

[TransportLab.thrift](TransportLab.thrift) 定义六个方法：

| IDL 方法 | 客户端 `--method` | 处理线程 | 参数与响应 |
|---|---|---|---|
| `noopEvb` | `noop_evb` | 服务端 EventBase | 无业务 payload，无 CPU 工作 |
| `noopCpu` | `noop_cpu` | 服务端 CPU executor | 无业务 payload，无 CPU 工作 |
| `echoEvb` | `echo_evb` | 服务端 EventBase | IOBuf Request → Response |
| `echoCpu` | `echo_cpu` | 服务端 CPU executor | IOBuf Request → Response |
| `serializeEvb` | `serialize_evb` | 服务端 EventBase | 普通 binary SerializedRequest → SerializedResponse |
| `serializeCpu` | `serialize_cpu` | 服务端 CPU executor | 普通 binary SerializedRequest → SerializedResponse |

六个方法都是请求/响应调用；`void` 的 noop 仍有响应，不是 oneway。
运行 noop 必须显式设置 `--request_bytes=0 --response_bytes=0 --work_iterations=0`；
默认请求、响应长度均为 64 B。

`echo` 返回请求 `sequence`、CPU 工作结果和指定长度的已准备响应 payload。
**它不把任意输入数据复制到响应中。** 输入和输出使用同一确定性字节模式，
便于两方向使用不同长度，并在功能测试中逐字节验证。

```cpp
struct Request {
  int64_t sequence;
  int32_t response_bytes;
  int32_t work_iterations;
  folly::IOBuf data;
};
struct Response {
  int64_t sequence;
  int64_t work_result;
  folly::IOBuf data;
};

// Handler::fill(), server.cpp
require(request.response_bytes <= max_response_bytes);
response.sequence = request.sequence;
response.work_result = doWork(request.sequence, request.work_iterations);
response.data = immutable_response_pool.cloneAsValue();
response.data.trimEnd(max_response_bytes - request.response_bytes);
```

`echo_* --iobuf_mode=shared` 是默认路径：服务器启动时分配、填充
`max_response_bytes` 的不可变后备存储；响应克隆 IOBuf 元数据并共享它。
客户端启动时创建输入存储，各在途槽位持有共享克隆。
这消除了 harness 每次复制业务 payload 的必要性；它**不表示**整个 Thrift
编码路径、TCP 内核路径或 IOBuf 元数据分配为零拷贝、零分配。
[Common.h](Common.h) 的 `doWork` 是返回值可观察的整数依赖链，没有 sleep。
默认只检查响应 sequence 和长度；`--verify_payload` 与服务端
`--verify_request` 会实际读取每个字节，须单独报告它们的 CPU 开销。

`--method=serialize_evb|serialize_cpu` 使用普通 IDL `binary`，生成类型为
`std::string`。`request_bytes`、`response_bytes`、`work_iterations` 和校验开关
与 echo 方法同义。客户端每个在途槽在负载开始前构造请求字符串；服务端每次
构造响应字符串。字符串构造、协议编码写入和接收端反序列化仍有开销。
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
[`AsyncTransportTest.cpp`](../../transport/urmalab/tests/AsyncTransportTest.cpp)
另覆盖 48 个注册节点的批量写入。这些测试不替代真实设备功能和性能验证。

`--io_threads`、`--connections`、`--inflight` 分别控制客户端线程总数、
连接总数、在途上限总数。连接和槽位均匀分配到各 IO 线程，RPC 轮流使用该
线程拥有的连接；要求 `connections >= io_threads` 且
`inflight >= io_threads`，避免把没有连接或槽位的线程计入有效发生器线程数。
每条连接可以同时存在多个 RPC。客户端发送回调、反序列化、验证和重新提交均
在拥有该连接的 EventBase 上执行。

TCP `connect` 在共同负载时间线开始前完成；连接失败作为 setup 失败退出，
不会生成虚假的 RPC 测量窗口。Rocket SETUP 帧随第一个 warmup RPC 发送，
没有为 readiness 额外插入业务 RPC。设置 `warmup_ms=0` 时，首个被测请求
仍可能包含 Rocket 初始化工作，不能将它当成连接已充分热身的稳态数据。

服务端 `--max_connections=128`、`--max_requests=4096` 分别限制连接数和
框架活动请求数，都必须为正数。URMA 的 `max_connections` 不得大于
`urma_max_connections` 回收服务容量。这里调用现有
`ThriftServer::setMaxConnections()` / `setMaxRequests()`，不修改调度策略。
它们与客户端 `dropped_inflight` 含义不同：后者是发生器未提交的计划到达，
不是服务端 admission 拒绝。

## 闭环

以下是另一次本机闭环示例，先结束前面的服务端。`BUILD_DIR` 使用构建节定义；
双机运行时服务端绑定业务地址，客户端 `--host` 填该地址。

```sh
"$BUILD_DIR/bin/fbthrift_transport_lab_server" \
  --host=127.0.0.1 --port=18181 --io_threads=2 --cpu_threads=4 \
  --enable_observer=false --sample_every=0 --ready_file=/tmp/fbthrift.ready \
  --output=/tmp/fbthrift-server.jsonl

"$BUILD_DIR/bin/fbthrift_transport_lab_client" \
  --host=127.0.0.1 --port=18181 --io_threads=2 --connections=8 --inflight=64 \
  --method=echo_cpu --request_bytes=64 --response_bytes=1024 \
  --warmup_ms=2000 --duration_ms=10000 --timeout_ms=2000 \
  --sample_every=0 --output=/tmp/fbthrift-client.jsonl
```

```cpp
while (now < measurement_end) {
  if (a_slot_is_free) submit(slot);
  // Completion schedules a reusable EventBase LoopCallback.
  // It replenishes released slots without recursive failure callbacks.
}
drain_all_submitted_requests(); // Per-request timeout remains active.
assert(cohort.attempt == cohort.success + cohort.error +
       cohort.timeout + cohort.cancelled);
```

闭环用于固定在途量下的吞吐与响应时间。请求完成变慢时，发生器自然降低到达率；
此模型不估计外部业务到达率固定时的排队时延。

## 开环

```sh
"$BUILD_DIR/bin/fbthrift_transport_lab_client" \
  --host=127.0.0.1 --port=18181 --io_threads=2 --connections=8 --inflight=256 \
  --load_model=open_loop --rate_rps=50000 \
  --method=echo_cpu --request_bytes=64 --response_bytes=1024 \
  --warmup_ms=2000 --duration_ms=10000 --timeout_ms=2000 \
  --sample_every=1000 --output=/tmp/fbthrift-open.jsonl
```

[client.cpp](client.cpp) 使用 Linux `timerfd(CLOCK_MONOTONIC)` 的绝对
deadline，经 Folly `EventHandler` 进入连接所属 EventBase。到达是固定间隔，
不是 Poisson 到达。每个 IO 线程处理一个交错子序列：

```cpp
scheduled_ns(k) = warmup_begin_ns + floor(k * 1'000'000'000 / rate_rps);
worker(k) = k % io_threads;

// Each timer callback processes at most 64 already due arrivals.
// The original absolute schedule is never reset to now().
if (now >= measurement_end) {
  count_remaining_arrivals_as_dropped_generator_late();
} else if (no_free_slot) {
  ++dropped_inflight; // Do not enqueue an unbounded application backlog.
} else {
  actual_start_ns = now;
  submit(slot, scheduled_ns);
}

assert(scheduled == attempt + dropped_inflight + dropped_generator_late);
```

Linux 调度和事件循环会使实际提交晚于 deadline，不能把 timerfd 的纳秒参数
解释为纳秒级定时精度。发生器落后时仍按原计划处理；在途满时拒绝该次到达，
结束时未被执行的计划到达计入 `dropped_generator_late`。没有自动降低目标速率、
重置计划、隐藏丢弃或无限排队。

开环同时输出三个可合并分布：

```cpp
latency_ns           = complete_ns - actual_start_ns; // Accepted successes.
scheduled_latency_ns = complete_ns - scheduled_ns;    // Accepted successes.
generator_lag_ns     = actual_start_ns - scheduled_ns; // All accepted attempts.
```

比较两个传输时，除了成功响应的 P99，还必须比较计划到达数、两类丢弃、
错误、超时和发生器落后。丢弃没有响应时间，不能作为零时延样本。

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
`request_sent_ns`；开环增加 `scheduled_ns`。采样按每线程递增序列间隔取样，
不是独立随机抽样。最多保存 `max_samples` 条/线程；超过时增加
`samples_dropped`。`request_sent_ns=0` 表示没有观测到发送回调。

`resource_window` 保存两次 `getrusage(RUSAGE_SELF)` 的 CPU、context switch、
minor/major fault 差，以及两次读操作前后的单调时钟。它包含客户端所有线程。
实际采样时刻可能晚于目标窗口边界，字段保留该偏差；CPU/RPC 比率不能假定
这些采样边界与 RPC 统计窗口完全一致。

### 读取客户端结果

手动命令生成的是原始 JSONL。下面逐轮输出窗口 QPS、cohort 计数和成功时延桶上界；
`OUT` 使用客户端命令定义的目录。完整 runner 目录的联合分析见采集工具说明。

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

时延计时在客户端提交生成方法前开始，在响应解码、校验和释放后完成；包含客户端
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

服务器输出的 `phase=server_lifetime` 包含 warmup、measurement 和 drain；
当前没有跨进程请求 ID 配对。**不可用客户端 P99 减服务端 P99 得到网络 P99，
也不可把服务端生命周期分布写成客户端 measurement 窗口的分布。**
各阶段的精确调用位置见
[`ThriftRequest.cpp`](../../lib/cpp2/transport/core/ThriftRequest.cpp)。
解码、编码、Rocket 发送批次和传输完成之间的细分仍需实例事件 handler、
Rocket observer 或外部 USDT/perf/BPF 采集；本 collector 不伪造这些分项。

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
写入则进入最终注册输出，见前文。`--urma_strict_zero_copy=true` 要求遇到不满足合同的写失败，
不是自动消除复制的开关。性能报告必须连同真实 copy 计数解释结果；
不能因使用注册 factory 就声称 echo 的整条路径零拷贝。

`--urma_max_parts` 是每次 write 的预分配节点容量，0 选择 `urma_tx_slots`；
不再固定为 16。Rocket 可把 SETUP、metadata 和多条 RPC 合并提交，请求数不等于
IOBuf 节点数。容量不足明确失败，不在热路径扩容或静默复制。严格成功样本还需
两端完整捕获、实际 URMA mode、copied TX/RX bytes 为零和有效关闭。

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

## ProtocolBench：单独测协议编解码

[ProtocolBench.cpp](../../lib/cpp2/test/ProtocolBench.cpp) 使用 Google Benchmark。
它的结构和数据由 [ProtocolBenchData.thrift](../../lib/cpp2/test/ProtocolBenchData.thrift)
与测试 fixture 固定，不能通过 transport_lab 的 `request_bytes` 改变。
前文构建命令已包含该目标；先列出准确名称，再运行少量 case：

```sh
MICRO_OUT="$PWD/.build-fbthrift-lab/tcp-intro/codec"
mkdir -p "$MICRO_OUT"
"$BUILD_DIR/bin/ProtocolBench" --benchmark_list_tests=true \
  --benchmark_filter='^CompactProtocol_(read|write)_SmallInt$'
"$BUILD_DIR/bin/ProtocolBench" \
  --benchmark_filter='^CompactProtocol_(read|write)_SmallInt$' \
  --benchmark_min_time=0.2s --benchmark_repetitions=5 \
  --benchmark_out="$MICRO_OUT/protocol.json" --benchmark_out_format=json

python3 - "$MICRO_OUT/protocol.json" <<'PYTHON'
import json
import sys
with open(sys.argv[1]) as source:
    for row in json.load(source)["benchmarks"]:
        print(row["name"], row.get("iterations"), row.get("real_time"),
              row.get("cpu_time"), row.get("time_unit"),
              row.get("aggregate_name", "iteration"))
PYTHON
```

`writeBench` 在循环前准备对象，循环内编码并复用 IOBufQueue 的尾块；
`readBench` 在循环前编码并 coalesce，循环内新建对象、解码和析构。
输出的 `real_time` / `cpu_time` 按 `time_unit` 解释，是每次操作耗时；
重复轮次的汇总不是 RPC P99。`benchmark_min_time` 是每个 case 的测量预算，
不是请求超时。检查标准错误中的优化、CPU 频率与库构建提示；例如
`Library was built as DEBUG` 时，只能把此次运行作为命令检查，不能据此给出正式
优化收益。RPC 开销仍使用同方法、同 payload 的双机 transport_lab 对照。
