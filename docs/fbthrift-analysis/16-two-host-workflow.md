# 16. 双机测试、采集与结果判读

本章是当前工程的执行入口。目标是在原 Redis 使用过的两台机器上，取得同一版本、同一业务和同一 CPU 预算下的 TCP、URMA SEND、WRITE_IMM、READ 数据，再定位传输、编解码、线程交接和资源管理的成本。命令均从本仓库根目录执行，不依赖开发工作区中的其他仓库。

第 11 章的 x86 虚拟机 TCP 数据用于验证方法；Core/FakeProvider、Native ABI shim 用于验证软件合同。它们都不是目标 UB 设备的性能成绩。2026-10-21 从开发机连接 `76.53.151.39` 和 `76.53.151.40` 的 SSH 均在连接阶段超时，尚未到认证阶段；真实 UB 功能、吞吐、时延与池复用收益仍待执行。可以在能访问两台机器的终端登录 server1 后运行本章流程。

## 16.0 首次使用：构建什么、测量什么

本实验没有单独部署一个通用 RPC 守护进程。构建得到服务端和客户端两个应用，它们把 fbthrift C++ 库及生成的业务代码链接进各自进程。服务端实现测试 handler，客户端负责建立连接、产生请求、记录完成；Python 工具负责双机进程管理、采集和结果汇总。

```text
TransportLab.thrift --thrift 编译器--> C++ 请求/响应类型、Client、Processor
                                              |
client.cpp --> 生成 Client --> RocketClientChannel --> TCP / URMA
                                                        |
server.cpp <-- Handler <-- 生成 Processor <-- Rocket <---+

Folly: EventBase、executor、IOBuf、Future、AsyncTransport 等基础组件
run-server1.sh / run.py: 构建分发、负载计划、进程启停、双端采集、分析
```

IDL 定义业务数据和方法；Rocket 是这里的 RPC 通道，编解码协议由通道选择；TCP/URMA 是其下的数据传输。更换传输不等于更换 IDL。当前实验为 C++ unary 请求/响应，不覆盖 TLS、压缩、stream/sink 或其他语言客户端。实际代码入口为 [IDL](../../thrift/benchmark/transport_lab/TransportLab.thrift)、[客户端](../../thrift/benchmark/transport_lab/client.cpp)、[服务端](../../thrift/benchmark/transport_lab/server.cpp) 和 [CMake 目标](../../thrift/benchmark/transport_lab/CMakeLists.txt)。

| 程序或测试 | 实际执行的工作 | 可以回答的问题 |
| --- | --- | --- |
| `ProtocolBench` | 单进程内对生成的数据结构执行编码/解码等微基准，没有网络服务端 | 固定类型与协议的编解码成本；不能给出 RPC RTT 或 URMA 收益 |
| `fbthrift_transport_lab_server/client` | 真实生成 Client/Processor、Rocket、handler 和 TCP/URMA 数据路径 | 完整 RPC 吞吐、时延、线程与传输成本；本章双机测试的主体 |
| `smoke_test.py`、histogram、FakeProvider、ABI shim 回归 | 本机 TCP 功能、统计约束、资源寿命或 SDK 调用合同 | 开发回归；软件模型通过不能证明 UB 硬件性能 |
| 双机 `functional` 套件 | 两端真实传输及请求/响应内容检查 | 当前制品、SDK、设备和对端组合能否正确运行，之后才进入性能轮 |

首次操作按以下顺序阅读，随后仍使用一键入口保存可复现的计划和制品身份：

1. [构建说明](../../tools/fbthrift-build/README.md)：工具链、系统开发包、四个固定源码依赖、URMA SDK/runtime、分步构建与产物。
2. [benchmark 说明](../../thrift/benchmark/transport_lab/README.md)：六种方法、手动启动 TCP 双机、负载参数、计时与统计口径。
3. 本章 16.1—16.4：核对机器，生成计划，通过功能检查，运行无 profiler 基线。
4. 本章 16.5—16.8 和[采集工具说明](../../tools/fbthrift-lab/README.md)：连接池、独立诊断、结果判读和重分析。

## 16.1 机器、目录和预算

| 项目 | server1：控制器与服务端 | agent1：客户端 |
| --- | --- | --- |
| 地址 | `76.53.151.39` | `76.53.151.40` |
| SSH | 从有网络入口的终端登录 | server1 通过 `root@76.53.151.40` 免交互连接 |
| CPU affinity | `48-51` | `0-3` |
| NUMA memory binding | `1` | `0` |
| 工程目录 | `/home/bty/dev_fbthrift` | `/home/bty/dev_fbthrift` |
| 运行库 | 本机已安装的 `liburma.so` | 对端已安装的 `liburma.so` |
| URMA | `bonding_dev_0`，EID index `0`，CTP | 同左，使用自身 EID |
| 默认预期 EID | `4245:4944:0000:0000:0000:0000:0100:0000` | `4245:4944:0000:0000:0000:0000:0200:0000` |
| 端口 | TCP `19390`；URMA 控制建链 `19391` | 连接 server1 |
| 结果 | `/home/bty/fbthrift_diag/<新目录>` | 私有 agent 原件，另由控制器取回 |

这些是输入配置，脚本仍核对实际 CPU、NUMA、EID、设备能力、SDK 头、运行库和二进制。两侧默认 `--urma-bonding=standalone-iodie`；不是修改系统全局 bonding。环境不同应显式改参数，不要通过改结果标签让检查通过。

四个逻辑 CPU 是每端整个被测进程的 affinity 预算。IO worker、CPU worker、setup executor、资源回收线程、共享 context 异步事件线程及 prepared refill 线程都计入进程 CPU，并按 TID 保存。URMA busy/adaptive 不能额外占用未计账的核。NIC IRQ、softirq、外部 provider daemon 属于另外的 OS/设备范围；`/proc/net/*` 等宿主计数也可能包含其他业务，不能全归给 RPC。入口不修改 IRQ affinity、THP、sysctl 或 Redis 配置。

## 16.2 取得代码并核对执行入口

在 server1 的专用新目录克隆分支：

```bash
git clone --branch dev/urma-two-host-perf-20261021 \
  git@gitcode.com:m0_55516326/fbthrift.git /home/bty/dev_fbthrift
cd /home/bty/dev_fbthrift
git rev-parse HEAD
bash tools/fbthrift-build/run-server1.sh --help
```

运行前从 server1 检查对端的非交互访问；连接超时、认证拒绝和远端命令失败是三种不同结果：

```bash
ssh -o BatchMode=yes -o ConnectTimeout=10 root@76.53.151.40 uname -m
```

入口 [run-server1.sh](../../tools/fbthrift-build/run-server1.sh) 支持直接 clone 的仓库布局，也支持历史源码包的嵌套布局。它在 server1 编译，向 agent1 分发项目私有二进制、运行工具和身份记录；不把开发机的 x86 二进制当作 ARM 制品，不覆盖系统 URMA。远端可使用新/空目录、已有本实验 ownership 标记的目录，或干净的专用 fbthrift clone。clone 中被跟踪的工具文件必须与上传字节一致，不覆盖其源码；已有未知文件时拒绝覆盖。

构建使用 fbthrift 固定的 Folly/Fizz/Wangle/mvfst 提交；首次 clone 需要下载锁定归档，或使用 [build.py](../../tools/fbthrift-build/build.py) 支持的依赖缓存。系统开发包、C++20 工具链、Python 的 `tarfile.data_filter`、URMA SDK/provider/驱动由目标环境提供。入口检查缺失项并退出，不自动安装系统包。构建细节见 [构建说明](../../tools/fbthrift-build/README.md)。

`--urma-include`、`--urma-library` 与 `--peer-urma-include`、`--peer-urma-library` 可分别指定两端实际安装；未指定时走已有安装的发现逻辑。头文件哈希相同和导出符号齐全是必要检查，不能替代真实设备上的功能 RPC。

### 16.2.1 分步理解构建与部署

依赖分四层：编译器/CMake/Ninja/Python，系统 C/C++ 开发库，固定版本的 Folly/Fizz/Wangle/mvfst 源码，以及仅在 native URMA 模式需要的 SDK、运行库、provider 和设备。第一至第三层用于 TCP 构建；URMA 构建增加第四层。Folly 不只提供线程池，IOBuf、事件循环和传输接口也直接参与本实验。[构建说明](../../tools/fbthrift-build/README.md)列出依赖来源、检查命令和失败定位；脚本不替用户安装系统软件。

若先在普通开发机理解编译过程，可以使用独立的 TCP 构建目录；以下三步依次准备源码、生成构建规则、编译应用：

```bash
# 从仓库根目录执行；此示例不需要 URMA SDK 或设备。
TCP_WORK="$PWD/.build-fbthrift-lab/tcp-intro"
python3 tools/fbthrift-build/build.py --work "$TCP_WORK" --prepare-only
python3 tools/fbthrift-build/build.py --work "$TCP_WORK" --lab --configure-only
python3 tools/fbthrift-build/build.py --work "$TCP_WORK" --lab --jobs 2 \
  --target fbthrift_transport_lab_server fbthrift_transport_lab_client \
  fbthrift_transport_lab_histogram_test ProtocolBench
"$TCP_WORK/build/bin/fbthrift_transport_lab_histogram_test"
```

默认编译器名为 `clang++-19`；环境采用其他工具链时，三步使用相同的 `--compiler`/`--c-compiler` 参数，并选择新的构建目录。`--prepare-only` 成功只说明固定源码已准备；`--configure-only` 成功只说明该配置通过 CMake 检查。最终编译成功、TCP 功能成功、native URMA 双机成功是后续独立步骤。TCP 手动 server/client 命令见 [benchmark 说明](../../thrift/benchmark/transport_lab/README.md)。

构建目录中的 `build/bin/` 是程序，`build/lib/` 是构建库，`build/compile_commands.json` 是实际编译命令，`build-manifest.json` 和 `completed-build.json` 记录输入与完成制品。入口在目标 server1 上另外构建完整的 URMA 实验制品，再分发到 agent1；它不会自动采用上述 `tcp-intro` 目录。

完整双机入口默认检查 URMA 环境；只有 TCP 条件时使用上述构建与手动 TCP 测试。需要单独构建原生 URMA 时，使用构建说明中的 `--lab --urma --urma-include ...`。只有头文件并不足以运行 native 路径；对端还需匹配的架构、动态库和设备环境。`ProtocolBench` 需显式选择，当前一键默认构建的十个目标不包括它。

## 16.3 先检查计划，再执行功能和短基线

仅生成计划，不连接远端、不构建、不发送 RPC：

```bash
PLAN=/home/bty/fbthrift_diag/plans-$(date +%Y%m%d-%H%M%S)
bash tools/fbthrift-build/run-server1.sh \
  --plan-only --scale quick --suites functional,baseline,pool --output "$PLAN"
```

查看 `$PLAN/workflow-index.json`，确认路径、传输、方法、payload、并发、重复次数和计划的实际时间窗。索引区分选中但未执行、跳过和已执行；生成成功不是设备测试通过。

首次执行使用完整阶段。以下命令先做本地环境/构建/回归和远端分发核对，再做双机功能、短基线与连接池测试：

```bash
RUN=/home/bty/fbthrift_diag/quick-$(date +%Y%m%d-%H%M%S)
bash tools/fbthrift-build/run-server1.sh \
  --stages preflight,build,deploy,run,analyze \
  --suites functional,baseline,pool --scale quick --jobs 2 --output "$RUN"
```

默认 quick 的 `functional,baseline,pool` 共生成 101 个进程对运行项：31 个功能（含 2 个条件 SEND）、16 个基线、54 个池实验；大包 SEND 能力不足时跳过对应 2 项。quick 仍是多轮矩阵，同进程短连接又包含多个内部轮次；实际数量以 `workflow-index.json` 为准。

`--output` 必须是新目录。任一必需功能失败即停止后续性能步骤，原始结果与 `status.json` 保留。默认不要求同 EID 的 URMA loopback；双机数据路径通过两端不同 EID 检查。`--local-only` 是另一个有限范围的回归入口，不是双机测试替代品。

| 选择 | 实际作用 |
| --- | --- |
| `--stages preflight` | 本机环境与 SDK 检查；不构建、不跑性能 |
| `--stages preflight,build,deploy` | 构建、本地回归、分发及对端检查；未执行双机性能矩阵 |
| `--stages preflight,run,analyze` | 复用已安装制品，仍核对构建与两端环境/二进制身份，运行新一轮 |
| `--suites functional` | TCP/URMA 数据内容、关闭与实际传输门禁 |
| `--suites baseline` | 无 profiler 的对照；运行前仍自动执行功能门禁 |
| `--suites pool` | 私有/共享池、活跃连接、同进程短连接与 prepared 消融；仍先做功能门禁 |
| `--suites app,perf-stat,perf-record,bpf-syscalls,bpf-offcpu` | 各工具独立运行；不会把多个 profiler 同时附到一轮 |
| `--scale quick` | 小规模校验：基线 64 B/64 KiB、C1/4、一次重复；连接池 K1/4、5 轮短连接 |
| `--scale full` | 展开基线和连接池矩阵；不自动执行所有编解码/轮询消融 |

任何 `run` 套件先执行 v2 payload 功能计划及 v3 共享池功能计划。两端开启 `verify_request/verify_payload`，普通 `binary/std::string` 和 IOBuf `serialize_copy` 路径逐字节核对；不能拿 strict noop 成功替代大 payload 校验。

功能计划覆盖 SEND、WRITE_IMM、READ。2 MiB SEND 单独检查两端至少 `max_jfr_depth >= 1024`、`max_jfc_depth >= 1040`，能力不足明确保存 `skipped`；不能静默缩小 payload。WRITE/READ 不使用该 SEND 分片深度门槛，但仍须通过自己的 native 能力和功能检查。

## 16.4 长连接负载：先看两个端点，再扫描参数

### 16.4.1 先写清楚业务与负载

客户端 `--method` 选择 `noop_evb/noop_cpu`、`echo_evb/echo_cpu` 或 `serialize_evb/serialize_cpu`。`noop` 无业务 payload；`echo` 使用 IOBuf 字段，返回指定长度的预制确定性数据，并非把输入原样复制回来；`serialize` 使用普通 IDL `binary`，生成 C++ `std::string`。`*_evb` 在连接的事件循环上执行 handler，`*_cpu` 经 CPU 执行器；`--work_iterations` 增加可观察的整数计算，不代表固定微秒数。字段、线程和注册内存的详细语义见 [benchmark 业务说明](../../thrift/benchmark/transport_lab/README.md)。

```text
一个负载点 = 方法 + 请求字节 R + 响应字节 S + 计算迭代数 W
           + 负载模型 + 总在途上限 C + 总连接数 K
           + 客户端 IO 线程 + 服务端 IO/CPU 线程 + 两端 CPU/NUMA 预算
           + 传输/池配置 + 预热/测量时间 + 校验/采样开关
```

例如 `R=S=65536, K=4, C=64, client_io=2` 表示整个客户端最多 64 个在途 RPC，各 IO 线程分到 2 条连接和 32 个槽位；不是每连接 64 个。C、K 按商与余数静态分配，空槽不能跨 EventBase 借用；要求 `C >= client_io` 且 `K >= client_io`。请求和响应各 64 KiB，仅指业务字段，线上的 Rocket/Thrift/传输头及控制消息还需另计。同一连接可以复用多个在途请求，增加 K 与增加 C 回答不同问题。手动例子允许 R、S 不同；已有基线计划的 `payload_bytes` 通常同时设置两者，应检查展开后的两端参数。

| 顺序与场景 | 业务及改变的量 | 固定条件与应检查的结果 |
| --- | --- | --- |
| 功能 | 六种方法的适用组合，小包/大包，两端逐字节校验 | 先确认真实使用的传输、错误、超时、长度与内容；结果不作为性能基线 |
| 空业务与线程交接 | `noop_evb` 对 `noop_cpu`，从 C1 开始 | 同连接数和 CPU 预算；观察整体 RTT 与调度证据，差值不等于纯线程切换耗时 |
| 小请求容量 | 64 B，固定方法，扫描 C，再独立扫描 K | 无 profiler；同时记录成功 QPS、尾延迟、错误和双端 CPU，定位饱和点 |
| 大数据与编码 | 64 KiB/2 MiB，`serialize_*`；另测 `echo_*` 的相应 IOBuf 模式 | 保持业务和容量约束；观察编码、复制、注册源命中、带宽及 CQ；不能跨方法直接归因传输收益 |
| 业务计算 | 固定 payload，逐级增加 W；分别测 EVB/CPU | EVB 上的计算占用 I/O 线程，可能连带延迟其他连接；记录工作量与线程 CPU |
| 接近容量的到达率 | 已知闭环结果后，固定间隔开环逐级增加 `rate_rps` | 同时报告计划/实际到达、客户端丢弃、超时和含发生器迟延的时延 |
| 连接与资源 | 同进程 active/churn/prepared 计划 | 建链、关闭和 RPC 分开；首次注册/import 与后续命中分开，见 16.5 |

上表是实验顺序，不表示默认一键套件已自动覆盖所有点。默认基线、额外生成的扫描和手动扩展必须分别保留实际计划。空业务用于定位固定成本；普通 binary 用于评估通常的编码路径；IOBuf 用于评估缓冲所有权和复制策略，三组都有必要。

`noop` 仍执行完整 RPC，并不是进程空闲测量；当前驱动没有单独的“建立连接后不发请求”阶段。客户端完成建链后进入共同的预热/测量时间线，结束后排空已提交请求；`warmup_ms=0` 会把首个请求上的 Rocket 初始化工作带入测量。QPS 按测量窗内成功完成数计算，延迟分布按入选请求统计，排空期间完成的入选请求可以进入延迟分布而不进入窗口 QPS。两者分母不同，详细定义及读取结果的命令见 [benchmark 说明](../../thrift/benchmark/transport_lab/README.md)。

### 16.4.2 执行基线与独立扫描

功能通过后，在同一制品上扩大基线。下例将正式基线设为预热 2 秒、测量 15 秒、3 次重复；它不是已经取得的结果：

```bash
BASE=/home/bty/fbthrift_diag/baseline-$(date +%Y%m%d-%H%M%S)
bash tools/fbthrift-build/run-server1.sh \
  --stages preflight,run,analyze --suites baseline --scale full \
  --warmup-ms 2000 --duration-ms 15000 --repeats 3 --output "$BASE"
```

`--warmup-ms/--duration-ms` 作用于基线与 `v3-active`；短连接保留每轮 100 ms，诊断保留 2 s 预热/15 s 测量，功能使用专用窗口。`--repeats` 作用于入口的非功能套件；额外生成但未选中的消融计划保留自身配置。最终以生成 JSON 与索引为准。基线关闭逐字节校验、请求抽样和应用 observer，保留低频 OS 采集。TCP/URMA 使用同方法、相同请求/响应字节、相同在途/连接数、线程与 CPU/NUMA 预算；本套件不含 TLS、压缩、stream/sink，也没有自动重试。

生成目录还包含可独立执行的扫描。它们不因 `--scale full` 自动全部启动：

```bash
python3 tools/fbthrift-lab/run.py "$BASE/v2-plans/concurrency-small.json" \
  --output "$BASE/concurrency-small-extra"
python3 tools/fbthrift-lab/run.py "$BASE/v2-plans/codec.json" \
  --output "$BASE/codec-extra"
```

| 轴 | 现有计划 | 读数要回答的问题 |
| --- | --- | --- |
| `inflight=C` | `concurrency-small`：C1/4/16/64 | QPS 是否继续增长；P99、CPU/RPC、credit/pool 等待如何变化 |
| `connections=K` | 同计划 K1/4 | 连接分摊与事件循环批量如何变化；不是增加业务到达率的同义词 |
| 64 B/64 KiB/2 MiB | `comparison`、`codec` | 固定开销、编解码/内存带宽、SEND 分片和 bulk 路径的变化 |
| `serialize_*` / `echo_*`，EVB/CPU | `codec` | 普通字符串编码与 IOBuf 路径、CPU 交接与内联执行的差异 |
| busy/adaptive/event | `polling` | 尾延迟变化对应多少双端 CPU、空 poll、定时唤醒或 CQ 通知 |
| batch/signal 与 CQ moderation | `batch-signal`、`moderation` | WR/CQE 比、通知次数、批量等待；不把独立消融收益相加 |

新增长包/高并发点前，先计算注册槽、RX lease 数、描述符、窗口和回收容量。当前 CTP SEND 的 `send_chunk_bytes=4072` 加 24 字节头是 4096 字节；`slot_bytes` 是内存分配容量，二者不是一个参数。2 MiB SEND 约需 516 个 RX 分片槽/单个消息；WRITE/READ 使用大槽。不能把大槽数量与高连接数直接相乘后仍声称池容量可控。

闭环是“固定在途量，完成后补发”。观察到某点 QPS 高，不足以宣布服务容量。随后可从已生成的单点复制一份计划，固定同样业务与资源，使用实际支持的客户端参数 `--load_model=open_loop --rate_rps=<速率>` 做开环。固定间隔到达的三个时间必须同时保留：

```cpp
generator_lag_ns     = actual_start_ns - scheduled_ns;
latency_ns           = complete_ns - actual_start_ns;
scheduled_latency_ns = complete_ns - scheduled_ns;
scheduled == attempt + dropped_inflight + dropped_generator_late;
```

速率从实测可持续区间逐步增加；同时增大或固定客户端 cap 要单独记录。`dropped_inflight` 是客户端未提交的到达，不是服务端拒绝。开环成功样本的 P99 不能隐藏未提交到达和超时。

当前开环按固定间隔产生全局到达序号，再分配到 IO 线程；不是 Poisson 到达。单次定时回调最多追赶 64 个到达，`dropped_generator_late` 记录测量结束仍未处理的计划到达，并非任何迟到都会立即丢弃。`generator_lag` 只覆盖实际接收并提交的到达，需连同丢弃计数解释。计划中的 `drain_ms` 用于运行工具计算超时预算，客户端结束后实际等待的是未完成 RPC 的完成或每请求超时，不是固定休眠该时长。

## 16.5 进程池与短连接：首次和复用分开看

```bash
POOL=/home/bty/fbthrift_diag/pool-$(date +%Y%m%d-%H%M%S)
bash tools/fbthrift-build/run-server1.sh \
  --stages preflight,run,analyze --suites pool --scale full --output "$POOL"
```

`connection-plans/` 内的五类计划由 [connection_pool_lab.py](../../tools/fbthrift-lab/connection_pool_lab.py) 生成。每个矩阵 case/repeat 启动新的服务端和客户端进程；同一 case 内 `--connection_rounds=N` 才保持同一个进程池反复 connect/load/drain/close。进程重启后的下一次连接不是缓存命中实验。

| 计划 | 固定/改变的量 | 实际证据 |
| --- | --- | --- |
| `functional` | 私有/共享池、三种 URMA mode、逐字节校验 | 请求/响应、关闭、池计数与完整传输捕获 |
| `active` | 连接数逐级增加；共享 TX 容量固定 | RSS/PSS、TX 高水位、RX window 占用、连接成功数 |
| `churn` / `churn-pause` | 同进程多轮；轮间 0/20 ms | 首次与后续建链、import 命中、回收占用与失败 |
| `prepared` | 共享池固定；prepared 0/4、轮间 0/10 ms（按线程约束调整） | checkout hit/miss、refill error、ready 数及建链时延 |

首次 `after_prewarm` 快照已经包含启动注册。比较 `before_round → after_workers_destroyed` 的增量，检查后续轮是否新增注册/import；不能把全进程最终累计数除以单个测量窗口的 RPC 数。prepared 提前准备本地未绑定队列，不能提前 import/bind 未知的远端 Jetty；池空时失败，不静默回退为同步申请。

```cpp
setup_ns = ready_ns - attempt_begin_ns;
// ready: transport 建立 + Rocket channel 构造。
// 首个 Rocket SETUP/请求仍发生在后续 warmup 或 measure 中。

close_ns = closed_ns - close_begin_ns;
// TCP: 本地 close 返回；URMA: 协议关闭回调。
// 不是同一硬件退役时点，也不是最终 RX/IOBuf 引用释放时点。
```

`connection_sample` 保留失败、`close_status`、进程身份和 `round_index`。建链成功但关闭失败仍保留成功建链样本，并使完整生命周期统计不成立。p50/p99 从原始连接样本求 nearest rank；少量连接的 p99 接近最大值，不能推断稳定尾延迟。`cold/churn` 是轮次标签，必须用 `import_calls/import_hits`、prepared checkout 计数证明命中。

进程池量与内存量分开：

```text
capacity_bytes = 全局 TX arena + 全部 RX/control windows
registrations = SDK register_seg 成功次数
registered_bytes = 被注册区间长度累计；重叠注册会重复计算地址区间
import_calls/import_successes = SDK import_seg 尝试/成功次数
import_hits/import_misses = 缓存查找；miss 不等于 SDK 调用
tx_in_use/receive_windows_in_use = 快照
tx_high_water/receive_windows_high_water = 显式高水位
```

私有连接模式没有同口径的进程池 SDK 计数，不能用旧 `transport_summary.registration_calls` 的 prepare 标记替代；需要另采实际 SDK uprobe。`VmHWM` 是包含启动的进程寿命高水位，低频 RSS/PSS 的最大样本可能漏峰，不把两端不同时刻的峰值相加。

容量模型必须预留 active＋prepared＋正在回收/隔离的窗口和 retirement slot。生成器按展开后的两端参数检查 arena 预算，预留一轮异步回收；业务长期持有 IOBuf 或永久隔离可能继续耗尽容量，不能据此保证任意 churn。完整网状拓扑中每个 distinct peer pool 首次导入仍存在，WRITE/READ 的全局 import 下界仍是 `O(N²)`；双机结果不证明网状扩展能力。设计及模型见[第 15 章](15-process-pool-and-short-connections.md)。

## 16.6 应用、perf、BPF 分轮采集

在无 profiler 的基线找出有代表性的低并发点与高并发点，再用相同配置做诊断。内置诊断默认普通 `serialize_cpu`、64 B、C16、K1；预热 2 秒、测量 15 秒，外部 profiler 采 10 秒。它们与自定义基线不一定相同，运行前核对 JSON，不能直接把不同负载的差值命名为工具开销。

```bash
DIAG=/home/bty/fbthrift_diag/diag-$(date +%Y%m%d-%H%M%S)
bash tools/fbthrift-build/run-server1.sh \
  --stages preflight,run,analyze --scale quick \
  --suites app,perf-stat,perf-record,bpf-syscalls,bpf-offcpu --output "$DIAG"
```

各诊断计划独立启动进程，外部 profile 配置为 `roles=["server","client"]`。`app` 是服务器 observer/processor/executor/EventBase 采样与客户端请求抽样，不是一个名为 PROF 的外部工具。

外部 profiler 的启动等待从客户端进程启动算起，应用测量窗则从全部连接 ready 后再加 warmup 算起。慢建链时，外部采集可能包含 setup/warmup；两端 profiler 也依次启动，不能假定它们与应用窗口严格对齐。判读时检查实际采集时间和覆盖范围，单独注明未覆盖区间。

| 套件 | 两端保存内容 | 先检查 |
| --- | --- | --- |
| `app` | 请求样本；服务端读/处理/写、decode/encode、TaskObserver、EventBase 分布和覆盖 | 实际 ResourcePool executor 有无任务；sample/context 丢失；不同采样是否真的可关联 |
| `perf-stat` | task-clock、cycles、instructions、context-switches、migrations、faults、cache-misses | 每事件 supported/count/running 比；硬件与 VM PMU 口径 |
| `perf-record` | `perf.data`、self/children、script、build IDs、按 TID 栈 | lost samples、未知符号、展开失败、线程覆盖 |
| `bpf-syscalls` | 按 TID/syscall 的次数、返回值及墙钟分布 | 附着是否成功；缺 FD/stack 时不要将所有 write 认作 eventfd |
| `bpf-offcpu` | offcpu 与 runnable 后的 runqueue 等待 | 当前内核 sched_switch 格式和 R+ 掩码；首尾未配对事件 |

工具用实际附着检查权限，`perf_event_paranoid=3` 不自动等于不可采。BPF 格式不支持时会关闭相应归因，保留原始状态与错误，不把缺测写成零。所选 profiler 捕获状态为 incomplete 时，工作流失败并阻止后续套件；仍保留该轮 RPC 和 profiler 原件，不改写成有效的完整诊断。诊断进程、SSH、collector、符号解码也会占 CPU；正式测量期间不要编译、安装依赖或绘图。

这些边界已经具备，不能把它们拼成未经验证的完整瀑布：

```text
客户端：start→sent callback→complete；开环另有 scheduled。
服务端：readEnd→processBegin→processEnd→writeBegin→writeEnd。
Processor：preRead→postRead，postRead→preWrite，preWrite→postWrite。
Executor：task enqueue→dequeue 与 run wall；task 不一定一一对应 RPC。
URMA：WR/CQE/credit/poll/copy/池计数；尚无逐 WR post→CQE→callback 时间戳。
```

`preWrite` 之前的 size pass/初始输出分配不在 encode 分布内。RequestPile 等待不等于 executor queue 等待；`readEnd→processBegin` 可能包含后者。offcpu 已包含 runqueue；这些范围不能重复相加。两台机器的单调时钟不能直接相减，服务端 lifetime 直方图也不是客户端 measure 窗口；尤其不能用 `client_p99 - server_p99` 求网络 p99。

下一步若需要设备时延拆解，新增有固定采样率/预分配记录的 WR 关联：`connection_generation, wr_id, post_ns, observed_cqe_ns, callback_ns, tid`，并报告记录丢失。若需要注册、import、bind 的成本，单独采 setup executor 上的 SDK 调用入口/返回。它们目前是待增采项，不能从 `cq_event_calls` 推出真实 IRQ，不能从空 poll 数反推裸 DMA 时延。

## 16.7 有效性门禁与瓶颈判读

先检查每轮 `run.json` 和双端 JSONL，再看聚合曲线：

1. 当前源码/构建清单、SDK、runtime、二进制哈希与执行 CPU/NUMA 可追溯；旧构建、更新后的源码和不完整远端部署不混组。
2. 客户端与服务端实际 transport 均匹配；服务端 `observed_transports` 对应类型大于零、其他类型为零。`configured_transport` 不是证据。
3. cohort 全部结算，错误/超时/取消与开环两类丢弃均列出；成功 QPS 使用完成落在测量窗口内的成功数。
4. URMA 两端 `transport_summary` 可用且 server capture 完整；strict 路径 TX/RX staging copy 为零，实际 mode 对应 WR 大于零，协议/写错误与 uncertain post 为零。
5. busy 或 adaptive+timer 要求 `cq_arm_calls=0`；它只证明没有请求 CQ 事件，真实 IRQ 需设备/OS 证据。批尾会 signal，低并发不能强求 `CQE/WR < 1`。
6. WRITE/READ 关闭成功；池耗尽、quarantine、prepared miss 和 profile 缺测均保留。任何字段缺失是 unverified，不是零。

```cpp
qps = window.success * 1e9 / (window.end_ns - window.begin_ns);
merged_histogram = sum_compatible_bucket_counts(all_repeats);
p99 = quantile_upper_bound(merged_histogram, 0.99); // 不平均各轮 P99
```

| 实测现象 | 下一项核对 | 当前不能直接下的结论 |
| --- | --- | --- |
| C 增大，QPS 继续增长，P99 上升 | IO/CPU TID、批量、在途与排队 | 已达到服务容量 |
| IO CPU 高，业务 worker 有余量 | Rocket/parser/codec/IOBuf 与 poll self 栈 | 网络设备一定慢 |
| worker 等待高 | RequestPile、executor wait、OS runqueue 的覆盖关系 | 三种等待相加就是 RPC 排队 |
| URMA RTT 降而双端 CPU 上升 | busy/empty polls、timer wake、通知与公平让出 | 在相同 CPU 成本下更快 |
| 短连接后续轮变快 | SDK import、cache hit、prepared hit、CPU 调度 | 单凭 round>0 证明缓存收益 |
| RSS/pool 占用上升 | active、retiring、业务持有 RX、quarantine | 仅凭 snapshot 增长判断泄漏 |
| copy=0，codec CPU 仍高 | 普通字符串构造、size pass、编码/解码 | 零传输 staging 等于免序列化 |

## 16.8 原始证据与重新分析

入口将实际选中的运行写入 `$RUN/results/<suite-plan-name>/`，例如 `v2-functional`、`v3-functional`、`v2-comparison`、`v3-active`、`v3-churn`。各矩阵目录保留自己的 `plan.json`、`analysis.json` 和每轮原件；所有计划和选择/跳过原因见 `workflow-index.json`。

```text
<run>/
  invocation.json, status.json, workflow-index.json
  preflight.json, peer-preflight.json
  binaries.json, peer-binaries.json, verified-build.json
  v2-plans/, connection-plans/
  analysis/<suite-plan>.json, <v3-plan>-connections.json
  results/<suite-plan>/
    plan.json, analysis.json
    0000-<id>/
      run.json, server-host.json, client-host.json, proc.jsonl
      server/server.jsonl, client/client.jsonl
      server/*stderr, client/*stderr, perf/BPF 原件
```

回传目录可搬到另一台机器或不同路径。入口按搬迁后的结果根目录重新定位原矩阵，并保留原路径记录；离线重分析不会访问硬件或 SSH，也不重跑 RPC：

```bash
bash tools/fbthrift-build/run-server1.sh \
  --stages analyze --results "$RUN" \
  --output /home/bty/fbthrift_diag/audit-$(date +%Y%m%d-%H%M%S)
```

单个自定义矩阵及连接数据也可直接处理：

```bash
python3 tools/fbthrift-lab/analyze.py "$BASE/concurrency-small-extra" \
  --output "$BASE/concurrency-small-reanalysis.json"
python3 tools/fbthrift-lab/connection_pool_lab.py analyze \
  "$POOL/results/v3-churn" --output "$POOL/churn-connections-reanalysis.json"
```

没有执行原件时，离线入口记录 `no_execution_evidence`，不能解释为分析通过。回传整个输出目录与本次 `completed-build.json`/构建 manifest，不只回传最终 QPS。绘图留到采集全部结束之后；每张并发-QPS、并发-p99、双端 CPU 核时、客户端近似 CPU/RPC、RSS/池高水位图都保留逐轮点和版本。客户端 `rusage` 保存测量窗边界偏差；双机服务端尚无与客户端严格同窗的 CPU/RPC，不能把服务端整个生命周期 CPU 除以客户端窗口完成数。诊断与基线、同机与双机、私有池与共享池分别成组；两次重复不能包装成可靠的置信区间。
