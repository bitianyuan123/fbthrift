# Rocket transport_lab：先定义负载，再解释结果

本页说明负载、测量口径和性能归因；环境准备与双机执行分别见
[构建指南](../../../tools/fbthrift-build/README.md)和
[第 16 章](../../../docs/fbthrift-analysis/16-two-host-workflow.md)。
当前性能收敛命令、下一步和结果检查放在[性能操作指南19.AA](../../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md#aa-final-dispatch)；
遇到的问题单独记录在[故障说明](../../../docs/fbthrift-analysis/16-two-host-troubleshooting.md)。
本页作为负载与分析参考，不是操作前必须读完的步骤。软件检查不证明真实 URMA 数据面已通过；
下文性能瓶颈和优化方向须由对应版本的双机实测验证。

## 2026-10-27 AA：完成内存验证，只剩一次派发预算对照

[1235分析61](../../../docs/fbthrift-analysis/61-20261027-aa-baseline-closeout.md)确认新制品4字节/12control完成，
31功能SHA明确，描述符RSS每端约减少256MiB。已有AA快照承认C64EVB吞吐/CPU与CPU方法成本缺陷。
新`--urma_shared_timer_dispatch_limit=1..16`默认16；候选只server1/client16，同EventBase必须统一。
实际值逐连接输出`shared_timer_dispatch_limit`；`dispatches/dispatch_clock_reuses`为非空共享timer批次平均owner数。
它不是CQE数，也不限制一个owner内RPC数。按[19.AA](../../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md#aa-final-dispatch)
最后一次固定对照后定版；失败/无收益回退AA，不新增候选。独立SDK ABI3不变。

## 2026-10-27 Z：EVB诊断完成，只接候选16对

[1156分析60](../../../docs/fbthrift-analysis/60-20261027-z-evb-and-print-completeness.md)将回复交接与flush/完成等待分开；
旧制品EVB四对完成，31功能摘要通过。新候选16对未见结果，不能把旧RSS算为总描述符池收益。
[19.Z](../../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md#z-retest-and-printing)核验SHA后接续，
已有完成只读打印。工具会明确摘要是否完整、Top省略和证据缺项，并输出准确的后续命令。

## 2026-10-27 Y：EVB剩余差距与有界总描述符池

[1055分析59](../../../docs/fbthrift-analysis/59-20261027-y-dispatch-and-transport-cost.md)完成20对。
CPU→EVB使TCP吞吐+98.89%、URMA+39.18%；EVB下URMA仍比TCP低24.44%，client CPU/RPC高21.76%。
当前C256 CPU方法record完整，不能用其热点比例直接解释C64 EVB差距。
[19.Y](../../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md#y-evb-and-descriptors)只补旧制品4对EVB app/record，
再验证总Part/lease池。新`reply-retest`以旧参考保留负载/资源，以新31功能门禁核验新SHA，
执行4字节正确性＋12control；不复用旧二进制功能结论，不把跨版变化自动归因给内存修改。

## 2026-10-27 X：容量已测，保持制品做因果对照

[1009分析58](../../../docs/fbthrift-analysis/58-20261027-x-capacity-bottlenecks-and-acceptance.md)的57对完整；
C64/256的URMA client CPU/RPC仍高50.17%/60.68%，C256吞吐优势消失但尚未证明平台。
三点K4/C16、64、256固定C256资源：TX/RX1040、maxParts1040/maxWrites512。
这消除了三点间按并发扩池的混淆，却暴露描述符乘积预留；每端RSS比W旧预算增约250MiB，需独立优化。

[19.X](../../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md#x-causal-attribution)保持a8cb制品，
保存匹配ELF后，只做C2562app＋2record、C64CPU/EVB的4对字节验证＋12control，共20对。
两种方法共用`fillSerialized`，区别是CPU worker与EventBase执行；线程配置、资源和负载保持一致。
这是执行位置净效应，含IO竞争和batch变化，不是纯queue时延实验，不自动推广到重计算handler。
后续按结果仅选两个条件采app/record；不重建、不重复标准门禁、不补全景BPF。
capacity点app observer预留200000条、旧small/multi4096，仍核验cap/drop及仪表内存。
写完成语义详见[源码审阅](../../../docs/fbthrift-analysis/validation/20261027-x-transport-review.md)：
TCP内核接受与URMA CQE/lease完成不同，不以局部写后差额代替设备时延。

client原`sequence%sample_every`会与连接轮转重合，N1000/K4只命中一条连接。
新[RequestSampling](RequestSampling.h)使用可复现hash，N>1预计约1/N概率，N1全采、N0关闭；
不保证每N次恰好一个样本。选择在issue时完成、独立于结果；既有cohort和完成顺序cap不变。
`summary.sample_policy`保存版本、seed范围、selected_in_cohort、retained、每worker cap；
`samples_dropped`继续计量超限。控制轮issue热路不计算hash，无系统随机调用或新增分配。
hash消除确定性连接重合，仍需比较样本和完整cohort，不能保证短窗口/截断样本代表性。
旧文件缺策略字段打印not_available。回归包括[百万序列测试](request_sampling_test.cpp)与
[实际TCP三场景](request_sampling_integration_test.py)（N1000/K4、N1/cap7、N0）。

V目标已验证RX owner状态relaxed、首次dispatch复用cutoff和hash采样；2463/2611条样本全部保留，无drop。
`poll_timer_dispatch_clock_reuses`已命中，但整体CPU成本未收敛，不能按计数换算性能收益。
新共享timer只在自身after-loop回调合并此前的deadline更新；已到期且无旧物理arm时使用next-turn续跑。
该timer修改已由W目标验证，独立收益边界见57章；未改公开布局、Core SDK0.2.0/ABI2或业务参数。

## 2026-10-26 T历史：保留选定配置，只补定点证据

[2020结果54](../../../docs/fbthrift-analysis/54-20261026-t-turn-budget-and-write-stages.md)的`bb29b00d4d`制品完成
31标准功能、6候选功能、18control、2app、2record，共59对，所有打印页已续完。
small的50µs窗口下每轮progress8→1，使QPS48,824→52,183、client CPU/RPC20.426→19.104µs。
multi的8µs窗口下，同一修改使QPS181,585→178,580、CPU/RPC3.319→3.196µs、P99434.175→409.599µs。
multi仍比同制品TCP多56.26% client CPU/RPC，不能因功能通过或归档完成而标记性能验收。

新app仍为multi turn8。TCP/URMA的write段分别为`40.315+4.706`与`59.142+24.907`µs，
即入WriteBatcher→实际提交前、实际提交前→完成回调。完整六段来自同请求server样本，
不能拿这些turn8数值证明turn1已减少了某一段。两端新字段全部有效，旧文件缺失不能补零。

下一步[19.T](../../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md#t-selected-turn)：
先只读现有record，按符号字面filter和全self汇总打印，不重新record或decode；
新制品仅31标准功能+4候选字节验证+12交错control，再做multi TCP/turn1两对app，共49对。
small仍50µs、multi仍8µs，选定`--urma_polls_per_turn=1`；不重复turn8、SG12、RX yield或全景。
本轮共享timer只消减正常schedule/armNext的保活引用操作，错误与事件回调继续保活，目标收益待这次复测。

## 2026-10-26 S历史：按负载选择轮询窗口，继续拆分写段

[1915结果53](../../../docs/fbthrift-analysis/53-20261026-s-spin-window-and-write-handoff.md)的新control/app为
`0a13aad013`，日志开头还补印了旧R app，读取时必须按运行目录和制品区分。
64B/C64/K4、SG8下，活跃窗口50→8µs使client CPU/RPC中位3.893024→3.308616µs（−15.01%），
QPS179177.9→179805.6（+0.35%）；C1/K1则吞吐下降39.40%、mean RTT19.269→32.632µs。
8µs不能作为全局默认。SG12已命中并减少WR，但multi CPU/RPC仅改善约0.70%，仍须保留尾CQE与DMA释放证明。

新app的`replyReady`已把server局部准备与交接分开：TCP/SG8准备1.126/1.390µs、
交接106.562/95.649µs。后者包括队列和IO消费，不能叫作纯handler时间。
原写段43.424/70.784µs仍含WriteBatcher；下文的S新增`sendSubmitted`还需新制品采集。

下一项[19.S](../../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md#s-io-turn)固定
small活跃窗口50µs、multi8µs，只比较`--urma_polls_per_turn=8/1`，gather8和RX yield关闭保持。
这是每turn调用`Core::progress`的次数；每次progress的64 CQE上限未改，provider每批最多16个CQE。
25µs时间预算在progress返回后检查，不能硬抢占内部provider调用或回调。
更早让出能否缩短回复等待，须同时看实际计数、吞吐、RTT、client CPU/RPC和双端生命周期CPU。

本轮Native SGE一次完整构造、private Core::write省去无读取方的`txSafe=false`写入只完成
[本地验证](../../../docs/fbthrift-analysis/validation/20261026-s-native-work.json)，目标收益未测。
此前私有TX成功完成按word归还与Lease直接移动已包含在0a13aad，但没有单项收益对照。
新server时间戳和回调接口要求完整重编框架、benchmark及相关RPC消费者；独立URMA SDK仍为0.2.0/ABI2。
软件测试、目标功能和目标性能分别记账；不因新增仪表重跑历史全矩阵。

## 2026-10-26 M历史：定点优化开关

`--urma_callback_batch_writes=1`显式启用，当前默认关闭：Core同步CQ回调产生的写请求在本回调批结束时一起pump，
没有等满批或跨轮次等待。0恢复逐write即时pump，两臂均需同一新制品。实际配置输出
`callback_batch_writes`，命中数`callback_batched_writes`不是WR/post；首响应会有等待同批其余回调的可能。

1200对照显示本RPC两端合批命中为0，见[结果46](../../../docs/fbthrift-analysis/46-20261026-m-results-and-order.md)。

TCP client可用`--tcp_tx_pool_slots=16 --tcp_tx_pool_bytes=131072`预备请求编码输出池。
参数均为0时关闭，必须同时为正且transport=tcp；每IO worker有独立16槽×128KiB，
总数据上限512MiB，另计固定元数据。连接共享同worker池；不是每连接池，也不是URMA注册内存。
冷启动分配并触页；`RequestChannel`使用`IOBufFactory`借槽，最后IOBuf引用/元数据释放才归还。
池耗尽、请求超槽容量或元数据容量不足均失败，不隐式扩容或走堆回退。

`summary.tcp_tx_pool`报告实际enabled/status、worker数、申请/归还、miss/oversized/metadata failure、
结束live slots及保留字节。计数含预热与排空，结束快照在连接销毁后；`peak_live_slots_sum`是各worker峰值之和。
只覆盖TX编码输出，TCP RX分配、普通对象编解码和业务字符串仍在；普通TCP的内核复制也仍在。
`serialize_cpu`的64KiB/C4/K1是当前定点实验，不能将其结论外推2MiB或所有RPC。

[池实现](TcpTxBufferPool.h)、[本地五场景集成测试](tcp_tx_pool_integration_test.py)、
[完整设计与证据边界](../../../docs/fbthrift-analysis/45-20261026-m-analysis-and-optimizations.md)、
[一键实验](../../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md#m-next)。
两项本地功能测试已通过，双机性能收益待测；不改轮询预算/退避默认值。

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
[构建说明](../../../tools/fbthrift-build/README.md)。工程要求 C++20；编译器可显式选择，
已有目录复用配置中的工具链。更新后的 `build.py --lab` 默认构建两个应用及配套
回归测试（包含请求采样测试）；只有启用 `--benchmarks` 或目标含 `ProtocolBench` 时才要求 Google Benchmark。
TCP-only 构建无需 URMA SDK。以下命令**只用于已按构建指南配置好的 TCP 工作目录**，
不会再次调用旧构建脚本覆盖其中的编译器、Benchmark 或 LibUring 设置：

```sh
BUILD_DIR="$PWD/.build-fbthrift-lab/tcp-intro/build"
cmake --build "$BUILD_DIR" --parallel 2 \
  --target fbthrift_transport_lab_server fbthrift_transport_lab_client \
    fbthrift_transport_lab_histogram_test fbthrift_response_factory_test &&
SMOKE_OUT=$(mktemp -d "$PWD/.build-fbthrift-lab/tcp-intro/tcp-smoke-XXXXXX") &&
python3 thrift/benchmark/transport_lab/smoke_test.py \
  --bin-dir "$BUILD_DIR/bin" --artifacts "$SMOKE_OUT"
```

`smoke_test.py` 只调用 server/client，自动启动和关闭本机服务。脚本退出 0、
本次输出目录中的 `test-result.json` 含 15 项 `passed` 才算通过。
它覆盖六种方法、大小包、开环计数、重连、过载、超时、拒绝连接和传输记录覆盖；
超限/超时/拒绝连接场景故意产生错误，由脚本核对，不能逐个原始日志都要求零错误。
两个回归测试须另行运行，见构建指南；本 smoke 不验证双机网卡或 URMA。
手工 `cmake --build` 不刷新构建身份清单，正式双机分发按第 16 章重新完成构建核验。

下面的双机手工示例使用[操作指南第 2 步](../../../docs/fbthrift-analysis/16-two-host-workflow.md#2-更新代码构建部署并做功能测试)
已部署到两端 `install/bin` 的同版制品。两端均从 `/home/bty/dev_fbthrift` 执行；
地址沿用已采集的 server1 环境，负载保持开头的 K=4、IO=2、C=64。

server1：2 个 IO 线程、2 个 CPU 工作线程；开启请求验证，先做功能检查。
`ready_file` 出现后再启动 agent1。服务保持前台运行：

```sh
cd /home/bty/dev_fbthrift
LAB_BIN="$PWD/install/bin"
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
cd /home/bty/dev_fbthrift
LAB_BIN="$PWD/install/bin"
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

URMA 注册内存可在两端设置 `--urma_memory_mode=prefer_hugetlb`：显式大页不可用时记录原因并回退普通分配，通信仍走 URMA。`system` 保留原默认行为，`hugetlb` 禁止回退用于专项验收；`--urma_hugepage_bytes=0` 读取主机默认尺寸。实际分配写入 `transport_summary` 与启用的进程池快照，不能仅凭启动参数认定大页成功。双机组合入口使用连字符形式 `--urma-memory-mode`，完整说明见[内存分配与大页](../../../docs/fbthrift-analysis/17-memory-allocation.md)。

## 采集和 URMA 对照在功能通过后进行

基线关闭采样；应用、perf-stat、perf-record、BPF 各跑独立轮次。
`sample_every`、`profile_every`、`scheduler_sample_every` 分别观察请求/粗阶段、
处理器编码解码、执行器/EventBase，区间可能重叠，不能简单相加。
其中client的`sample_every=N`现为hash预计1/N取样，N1全采/N0关闭；server observer仍由既有机制控制。
二者同为N不表示同一请求或同一总体，不能按序号配对；有限打印保留实际sample_policy和覆盖计数。
客户端采样增加 `reply_received_ns`，用于区分响应回调前和回调内的解码、校验及 IOBuf 释放；
`summary.client_stages` 在负载结束后汇总同一组成功、有序样本的三个连续区间与总 RTT。
服务端可显式加 `--observer_records=4096`，预分配保留同一请求的五个粗阶段时间。
默认 0 不保留原始阶段；超出容量计数，不扩容。`server_summary.stage_samples` 保存覆盖情况，
不能把独立采样的 processor、executor 和 client 记录按序号拼成同一次 RPC。
同样本连续区间可以相加，P99不可相加。本驱动的旧`requestSent`由兼容层在响应时补调，
因此中间区间只是回调分发，不能分析网络或服务端耗时。新增`client_channel_timing`复制Rocket既有
写入/响应/首帧时间，仍注明响应抢先时可合成写完成；不是纯网络时延或完整RTT分割。
control关闭采样后不再读取旧requestSent时钟；这改变benchmark制品，需按新版本复验。
两项仪表的缺失/无序/超限处理由无依赖 `client_stage_profile_test.cpp` 验证，
`smoke_test.py` 另在真实 TCP RPC、失败及超时路径重算原始样本与汇总。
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

### R新增server回复准备与交接拆分

原`processBegin→processEnd`跨CPU工作和回复交接，不能解释为纯handler耗时。
[HandlerCallbackBase::sendReply](../../lib/cpp2/async/processor/HandlerCallbackBase.cpp)在普通unary响应
payload已提取/变换、尚未直接交给所属IO或发布reply queue时记录`replyReady`：

```cpp
if (reqCtx_->getTimestamps().getSamplingStatus().isEnabled()) {
  timestamps.replyReady.store(steady_clock::now());
}
// 随后执行原直接调用或reply queue发布；不新增调度阶段。
```

`--sample_every`仍控制原observer请求采样，`--observer_records=4096`仍预分配有界存储。
默认未采样时这个分支不读钟、不store；observer仅在还有保留容量时load新字段。
每请求内部结构多一个时间戳及初始化，不能称绝对零成本。CPU准备与IO超时复制可能并发，
[ReplyReadyTimestamp](../../lib/cpp/server/TServerObserver.h)使用relaxed原子load/store及可复制快照；
成功队列仍承担原发布同步，没有新全局锁，也没有取消既有线程交接。

新增输出保持原五个时间点和原四段含义：

| 输出 | 含义 |
|---|---|
| `server_stage_sample.reply_ready_ns` | 新时间点；0或旧记录无字段均为未观察到 |
| `server_summary.stage_samples.reply_ready` | `valid_samples / missing / invalid / excluded_invalid_base`，作用于实际保留样本 |
| compact `server_local.process_split` | 同一有效子集的三段统计、覆盖核验及`partition_sum_check`；未采到数据的数值为null |

```text
process_begin_to_reply_ready + reply_ready_to_process_end
    = process_begin_to_process_end  // 每个有效样本、同一server时钟
```

第一段包含解码、handler、编码、payload准备及抢占；第二段包含直接调用或投递、队列等待与IO消费到
原`processEnd`的处理。它不是精确队列独占时间，两段也不是CPU用时。三段必须来自同一成功校验时间顺序的子集；
这里的时间顺序有效不保证RPC成功，observer仍可能包含写失败。不能把不同总体的均值或P99拼成总RTT。

支持范围是普通unary `sendReply`，包括该路径内同步payload变换；异步CPU压缩分派、stream/sink或其他异常回复
未覆盖时明确记missing。`sample_id`仅为server进程内编号，不用于和client或processor的root ID直接关联。
原`stage_samples.complete`仍只验证原五点覆盖；新拆分必须另查`process_split.status/counts/coverage_check`，
不能仅看到旧complete为true就接受新测量。旧1750数据不可能通过重新打印产生replyReady值。

[ServerStageProfile](ServerStageProfile.h)与[stage_evidence.py](../../../tools/fbthrift-lab/stage_evidence.py)
分别完成有界保存和离线同样本汇总；[本地验证记录](../../../docs/fbthrift-analysis/validation/20261026-r-reply-ready.json)
包含正常/并发原子快照、ThreadSanitizer、阶段守恒和旧字段缺失回归。
1915的0a13aad已采到目标TCP/SG8同请求拆分，数值见本页开头；不能用旧1750数据补造该字段。

### S新增server实际提交前观测

[RocketServerConnection::flushWrites](../../lib/cpp2/transport/rocket/server/RocketServerConnection.cpp)
及refactored实现，在`socket_->writeChain`前遍历本次传入的`WriteBatchContext.sendCallbacks`，
调用新增`sendSubmitted()`。它对应本次实际写批；不会从可能尚未完成的前一批
`inflightWritesQueue_.front()`取得回调。该时间点仍在transport调用之前，不是WR post或CQE时间。

```cpp
// flushWrites，伪代码；真实实现包含DestructorGuard和回调销毁检查。
for (auto& callback : context.sendCallbacks) callback->sendSubmitted();
inflightWritesQueue.push_back(move(context));
socket->writeChain(writeCallback, move(writes));

// LogRequestSampleCallback只改自身IO线程快照，未采样请求不创建该采样回调。
timestamps.writeSubmitted = steady_clock::now();
```

新增`server_stage_sample.write_submitted_ns`和`server_summary.stage_samples.write_submitted`
覆盖计数，compact输出`server_local.write_split`。对同一有效样本检查：

```text
write_begin <= write_submitted <= write_end
write_begin_to_write_submitted + write_submitted_to_write_end
    = write_begin_to_write_end
```

第一段包含WriteBatcher排队和提交前框架处理；第二段含transport同步调用、等待及完成派发。
两段均为墙钟，不能将第二段标成纯网络或DMA时间，P99也不能相加。
FD批次会拆成多个transport write，回调跟随最后一段，当前保留该路径missing；旧记录无字段或0也计missing。
必须另查`write_split`覆盖、顺序和守恒，原五点`complete=true`不能证明新字段完整。
1915制品未包含这一观测，不能通过重打印补齐；2020新app已经覆盖TCP2826/URMA3097条server样本，
均有序、无missing/invalid/drop，六段可按同样本相加。该app是turn8，
下一轮按[19.T](../../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md#t-selected-turn)采turn1两对app。
Native元数据优化、轮询次数候选和采样开销不能混作同一个收益。

### 公平比较时固定什么、报告什么

先在同一版本通过两端 payload 与关闭检查，再比较相同 IDL、方法、请求/响应大小、
`work_iterations`、K、C、两端 IO/CPU 线程、CPU/NUMA 预算、预热和测量时长。
TCP 与 URMA 使用同一套支持 URMA 的制品切换 `--transport`，避免把编译版本差异
混入传输差异。设备、runtime/provider、传输模式、轮询和池配置应随原件保存。
URMA 的 poller、prepared 补充线程属于端点 CPU 预算；进程外驱动、IRQ/softirq
另行观察。保持明文、无压缩；本驱动没有可供对照的 TLS/压缩开关。

在固定并发下同时比较吞吐和尾延迟，在固定开环到达率下同时比较丢弃、超时和两种
时延。每个点重复运行，查看逐轮离散程度；需要追加实验时交替运行 TCP/URMA，
记录次序和环境变化，避免只取最快一轮。每次只改一个参数，正式基线保持采样配置一致。

| 要报告的量 | 现有字段或原件 | 使用边界 |
|---|---|---|
| 成功吞吐与稳定性 | `window.success * 1e9 / elapsed_ns`；分析结果 `successful_rpc_per_second`、`qps_per_run` | 只用测量窗内成功完成数；保留逐轮值，不把 drain 成功数当窗口吞吐 |
| 成功/失败的时延与比例 | `cohort`、`latency_ns`、`error_latency_ns`、`timeout_latency_ns`；聚合结果 `latency.summary.p50_ns/p99_ns` | 分别报告 error/timeout/cancelled；P99 是直方图桶上界，不能平均各轮 P99 |
| 开环是否跟上 | `rate_rps`、`scheduled`、`dropped_inflight`、`dropped_generator_late`、`generator_lag_ns`、`scheduled_latency_ns` | 检查计划数守恒；成功请求很快但丢弃很多不算承载该到达率 |
| 两端 CPU 与调度 | client `resource_window`；两端 `/proc`、逐 TID、独立 perf/BPF 原件 | 分析器的客户端 `cpu_seconds_per_successful_rpc` 是近似窗口，须看边界偏差；服务端生命周期 CPU、perf 窗口不能直接除以客户端窗口成功数 |
| 内存与注册资源 | 两端 RSS/PSS/VmHWM；`process_pool_snapshot` 的容量、高水位、registrations、registered_bytes | RSS 采样可漏峰值；注册范围可重叠，不等于 RSS；不能相加两端不同时刻的峰值 |
| 真实传输行为与代价 | 两端 `transport_summary`、服务端 `transport_coverage`、URMA WR/CQE/poll/copy 计数 | 多为连接生命周期累计；不能直接除以 measurement RPC 数，也不能当 NIC 线上字节 |
| 建链和关闭 | `connection_sample`、`connection_coverage`、`transport_shutdown` | 与 RPC 时延分开；建链 ready 不含首次 Rocket SETUP/RPC，TCP/URMA close 边界不同 |

[analyze.py](../../../tools/fbthrift-lab/analyze.py) 按 `parameters` 归并相同配置的
桶和窗口，但不会替代对制品、CPU 预算及完整 argv 的审查。`aggregate` 中有结果
不代表零错误，也不代表验证了计划未声明的 URMA 要求；同时检查 `runs` 内的状态、`transport_validation`、
`urma_feature_validation`、错误和采集覆盖。`unverified`、`not_collected`、空桶、
权限不足及不支持的 PMU 事件都不应补成零。原始手工 JSONL 的读取示例见
[测量参考](measurement-reference.md)，runner 结果分析命令见第 16 章。

### 怎样证明跑的是 TCP 或 URMA

先核对 client measure summary 的 `transport` 与服务端 `server_summary.transport`
一致，且 `observed_transports` 中预期传输计数为正、其他类型为零。
`configured_transport` 和结果文件名只是配置标签。服务端混入其他传输、两端不一致
或缺少观测记录时，应先解释该轮有效性，再讨论速度。

URMA 还需两端有效的 `transport_summary`，以及服务端
`transport_coverage.complete=true`。核对实际 `transfer_mode`、`poll_mode`、
`poll_idle_fallback`、`batch_size`、`signal_every`。WRITE_IMM/READ 的两端
`write_wrs` / `read_wrs` 应分别有正值；`uncertain_posts`、`protocol_errors`、
`write_errors` 应为零，客户端 bulk 关闭应有完整成功的 `transport_shutdown`。
基准计划中的 `urma_requirements` 可让 runner/分析器核对所声明的能力，不能仅改标签。

声称严格传输无复制时，还要用**有业务 payload** 的功能轮验证两端
`copied_tx_bytes/copied_rx_bytes=0`、完整记录覆盖和注册缓冲所有权。
这只说明这些传输计数覆盖的复制为零，不说明 codec、应用对象或内核没有分配/复制。
`cq_arm_calls=0` 只说明没有请求 CQ 通知，不证明硬件零中断。
目前没有逐 WR 的 post→CQE→callback 时间戳；不能从累计计数推导裸 DMA 时延。

### 从现象提出可验证的瓶颈假设

先用关闭采样的重复基线找到变化点，再对同一点单独开 app、perf-stat、perf-record
或 BPF。诊断轮用于定位，不并入正式成绩。`perf self/children` 不能相加，
futex/epoll 的等待墙钟不是消耗的 CPU；服务端阶段和 executor 等待也可能重叠。

| 现象与候选原因 | 需要的佐证 | 下一次只改一项的试验与判据 |
|---|---|---|
| 增加 C 后 QPS 不再增长，IO 线程繁忙：可能是编解码、内存或 EventBase 热点 | 逐 TID CPU、perf self 栈、processor decode/encode，检查客户端同样是否饱和 | 固定负载先比较 `serialize_*` 与 `echo_*` 的指定 IOBuf 模式，或单独增加 IO 线程并保持 K/C 合法；要求同 CPU 预算下成本下降且尾延迟/错误不恶化 |
| `*_cpu` 比 `*_evb` 尾延迟高：可能是排队或跨线程回复 | `read_end_to_process_begin`、executor `wait_ns/run_wall_ns`、OS runqueue、实际 ResourcePool 覆盖 | 固定业务工作量改变 CPU 线程分配或降低 C；检查相应等待随之下降。executor wait 不含提交前 RequestPile 等待，不能只看一个空直方图 |
| URMA 忙轮询 CPU 高、低负载收益小：可能在空转或唤醒策略不匹配 | `empty_polls/poll_calls`、`poll_policy`、timer wake/late、两端 CPU 和固定到达率尾延迟 | 用 `polling.json` 分别对比 busy/adaptive/event；在同 CPU 预算、可比吞吐与错误下比较 CPU 和 P99，不以 poll 次数减少单独认定更快 |
| post/CQE 开销高：可能批量不足或完成通知过密 | `send_wrs/post_calls`、`batch_posts`、`signaled_wrs/send_cqes` 及相关调用栈 | 用 `batch-signal.json` 单独改变 batch 或 signal；核对实际 WR/CQE 比率，并检查小负载等待、尾延迟和关闭仍正确 |
| 大包收益消失或报容量错误：可能复制、信用等待或池不足 | 两端 copied bytes、`pool_misses`、`remote_credit_stalls`、TX/RX held slots、池高水位及错误 | 固定 payload/在途量先核对容量与生命周期，再单独试传输模式或池预算；要求降低瓶颈计数且不增加错误、不超出 RSS 预算、没有回收失败 |
| TCP CPU/尾延迟高：可能端点处理或网络拥塞 | 端点栈、同范围网络重传、softirq/IRQ、NIC 计数，先确认这些共享计数确属测试时段 | 固定同一链路负载分别改变 K 或 IO 分配，观察对应栈与指标是否一起改善；不能仅凭 TCP 较慢断定是协议栈或设备瓶颈 |
| 后续短连接比首轮快：可能复用注册/import 或 prepared 资源 | setup 原始样本、同一 `process_instance` 的池计数差、import hit/miss/calls、prepared checkout | 分开执行私有池/进程池、prepared=0/>0 和有/无轮间暂停；改善必须同时具备命中证据、关闭成功及可接受的保留内存 |

现有定点计划 `codec.json`、`concurrency-small.json`、`polling.json`、
`batch-signal.json` 和可选 `moderation.json` 的执行方式见第 16 章。
这些实验之间可能相互影响，不能将各自收益相加。需要改代码时先保留定位原件，
给出一个可证伪的预期（例如“同负载下减少复制计数并降低相关栈占用”），再只做该项
修改，重跑功能、无 profiler 基线及原诊断点。收益需在重复轮中成立，并同时报告
CPU、尾延迟、错误和内存代价；不预设 URMA、更多线程或更大批量一定更快。

### 长连接、短连接和池分别回答什么

| 对照 | 测量范围 | 必须一起看 |
|---|---|---|
| 长连接稳态 | 每轮建链后预热，再固定 K/C 反复 RPC | 窗口 QPS/P99、两端 CPU、payload 与传输代价；连接准备成本未摊入 RPC 时延 |
| 同进程短连接 | `connection_rounds>1` 重复 connect/load/drain/close | setup/close 原始分布、每轮成功/失败、连接覆盖；这是完整连接轮次，不是纯 connect-only 极限 |
| 私有池与进程池 | 固定 K/C/消息/模式，比较注册与内存复用 | `process_pool_snapshot.metrics.registrations/import_calls/import_hits/import_misses`、每轮差值、容量和 RSS；缺失字段为未知 |
| prepared 与非 prepared | 固定进程池，另改 `urma_prepared_connections` | `prepared.checkout_hits/checkout_misses/refill_errors`、setup 时延和额外 CPU/资源，避免把预先做的工作当消失 |

同一 case 的后续轮可复用池和缓存；新的 case/repeat 会重启两端进程。
`round_index=0` 与后续轮只是序号，是否命中缓存必须用计数证明。
`registration_calls` 是旧 Core prepare 标记；实际 SDK 注册成功数来自
`process_pool_snapshot.metrics.registrations`，不能相互替代。
进程池减少重复分配/注册，不消除不同 peer pool 的首次 import；更多连接、prepared
资源、异步 retiring 和隔离对象都会占预算。扩大配置前使用
[connection_pool_lab.py](../../../tools/fbthrift-lab/connection_pool_lab.py) 的容量模型，
再用实际高水位和关闭结果校验，模型本身不是实测。

建链和关闭时间须与稳态 RPC 分开报告；TCP `local_close_return` 与 URMA 协议关闭
回调不是同一个设备退役时刻。池开销、资源安全回收和独立连接分析输出见
[第 15 章](../../../docs/fbthrift-analysis/15-process-pool-and-short-connections.md)
及第 16 章的 pool 套件，不能把短连接改善写成长连接吞吐改善。

## ProtocolBench 只回答编解码问题

[ProtocolBench.cpp](../../lib/cpp2/test/ProtocolBench.cpp) 是 Google Benchmark：
固定 fixture，write 循环复用输出尾块，read 循环新建对象并解码。
它没有网络、Rocket、线程交接或 URMA factory，不能从 RPC 时延中直接减去其结果。
该目标不在 TransportLab 默认构建中。确需微基准时，先准备 Google Benchmark
开发库和 CMake package，再显式配置和构建；以下沿用 Clang 17，使用其他工具链时
同步替换两项编译器参数。它仍在独立的 `tcp-intro` 教学目录中，不覆盖正式双机
完整目标的构建身份记录。

```sh
python3 tools/fbthrift-build/build.py --work .build-fbthrift-lab/tcp-intro \
  --compiler clang++-17 --c-compiler clang-17 --linker default \
  --lab --benchmarks --configure-only &&
cmake --build .build-fbthrift-lab/tcp-intro/build --parallel 2 --target ProtocolBench
```

配置和编译成功后，先列准确名称，再运行两个小结构 case：

```sh
BUILD_DIR="$PWD/.build-fbthrift-lab/tcp-intro/build"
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

## 同EventBase共享轮询timer

`--urma_shared_poll_timer=1`启用同EventBase的共享timerfd，默认0保持每连接timer。
它只合并调度设施，不共享JFC、不变更各连接的CQ轮询策略、截止时间或turn预算。
每连接在构造时准备节点，调度/取消/到期处理不按次分配；关闭、回调重入及owner迁移必须保持节点寿命。
本地软件验证与硬件验收分开，当前对照入口为[19.J](../../../docs/fbthrift-analysis/19-performance-diagnostics-workflow.md)。

双方transport摘要输出实际`shared_poll_timer`及六个计数：
`poll_timer_settime_calls`（包括置零的disarm子集）、`poll_timer_disarm_calls`、
`poll_timer_read_calls`（包括重试）、`poll_timer_read_events`（成功读到expiration）、
`poll_timer_stale_wakeups`和`poll_timer_dispatches`（到期连接派发）。
共享timer每次物理操作只记到一个选定的存活连接（read选最早待处理或首个仍注册连接），
全端连接求和不重复，归属仅用于记账，不据此计算某连接的独立系统调用成本；它们是在各transport快照前的寿命计数，
不是perf/BPF的同窗系统调用计数，快照之后的最后清理不保证包含。
`poll_policy.timer_waits`仍是逻辑请求，不能拿它直接当timerfd_settime次数。
共享模式取消节点时可保留更早内核deadline以避免disarm/arm对，最多一次stale wake，单次FD回调最多派发16个到期连接；这与有序合并一起作为0/1整体对照，不分别归因。
多线程各EventBase各有timer，连接跨owner不共享；同一owner上deadline分散时也不保证成倍节省。
