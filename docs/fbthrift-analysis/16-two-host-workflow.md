# 16. 双机操作指南

本章在 server1 上构建应用，通过 SSH 控制 agent1，依次完成 TCP/URMA 功能、长连接基线、连接池测试和性能采集。每节完成一项操作，命令后说明结果和下一步。除特别注明外，命令都在 **server1 的 fbthrift 仓库根目录**执行；不要在开发机生成一份包含开发机绝对路径的计划后直接拿到 server1 运行。

需要理解参数或手动定位问题时，查下面两份说明；本章不重复依赖清单和负载模型：

| 要解决的问题 | 文档 |
| --- | --- |
| Folly 等依赖从哪里来，是否联网，如何分步构建 RPC 库、IDL 和测试 | [构建说明](../../tools/fbthrift-build/README.md) |
| 客户端怎样发请求，连接/线程/并发是什么关系，哪些调用同步或异步 | [benchmark 说明](../../thrift/benchmark/transport_lab/README.md) |
| JSON 计划格式、采集文件、CPU 与时延统计细节 | [采集工具说明](../../tools/fbthrift-lab/README.md) |

只有普通 TCP 环境时，先执行构建说明中的 TCP 路径及 benchmark 的手动 TCP 示例。本章的组合入口要求两端 URMA 环境，即使选择的部分 case 使用 TCP。

## 16.1 取得代码

首次在 server1 的专用目录克隆：

```bash
git clone --branch dev/urma-two-host-perf-20261021 \
  git@gitcode.com:m0_55516326/fbthrift.git /home/bty/dev_fbthrift
cd /home/bty/dev_fbthrift
git rev-parse HEAD
```

结果应是该分支的一份完整 checkout；记下输出的提交。已经有这份专用 checkout 时进入目录并检查当前提交，不要再次 clone 到非空目录。后续应用、生成代码和实验工具都来自这份源码。

agent1 不必预先编译。分发步骤会上传同架构的应用和运行工具；目标目录应为空、由本实验管理，或是工具文件与待分发版本一致的干净专用 clone。不能借用 Redis 等其他应用的目录。

## 16.2 核对两端地址与 SSH

从 server1 验证非交互访问：

```bash
uname -m
ssh -o BatchMode=yes -o ConnectTimeout=10 root@76.53.151.40 uname -m
```

两行应输出两端架构，且 SSH 无需输入密码。当前分发方案要求两端架构和动态库兼容；SSH 超时要先修复网络入口，认证失败要先修复 SSH 配置。成功后，对照本次环境核对以下默认值：

| 项目 | server1：服务端及控制器 | agent1：客户端 |
| --- | --- | --- |
| 地址 | `76.53.151.39` | `76.53.151.40` |
| 工程目录 | `/home/bty/dev_fbthrift` | `/home/bty/dev_fbthrift` |
| 进程 CPU / 内存 NUMA | `48-51` / `1` | `0-3` / `0` |
| 设备 / EID index | `bonding_dev_0` / `0` | `bonding_dev_0` / `0` |
| 预期 EID | `4245:4944:0000:0000:0000:0000:0100:0000` | `4245:4944:0000:0000:0000:0000:0200:0000` |
| 传输设置 | CTP、`standalone-iodie` | 同左 |
| 服务端口 | TCP `19390`，URMA 建链 `19391` | 连接左侧端口 |

四个 CPU 是每端整个应用进程的预算，包括 URMA 后台线程。设备中断、softirq 和进程外 provider 的开销另行观察。入口不调整系统 IRQ、THP 或 Redis 设置。

默认值不符合当前环境时，后面每次命令使用相同的地址、CPU/NUMA、设备及 EID 参数；可用 `bash tools/fbthrift-build/run-server1.sh --help` 查看选项。

## 16.3 准备构建依赖

先按[构建说明](../../tools/fbthrift-build/README.md)安装工具链和系统开发依赖，并确认两端已安装匹配的 URMA SDK/runtime/provider/驱动。然后根据 server1 能否访问源码下载地址，选择一个操作。

server1 可以联网时：

```bash
python3 tools/fbthrift-build/build.py --prepare-only
```

这一步准备锁定提交的 Folly、Fizz、Wangle、mvfst，保存在 `.build-fbthrift-lab/deps/`；没有编译 RPC 库或应用。系统开发包也不会由这条命令安装。

server1 不能联网时，先按构建说明准备并传入四份匹配的归档，然后在 server1 执行：

```bash
python3 tools/fbthrift-build/build.py --prepare-only --offline \
  --dependency-cache /path/to/pinned-archives
```

将缓存路径换成实际目录。成功只说明四份源码可用；CMake 缺少其他依赖时仍可能尝试下载。因此离线机器必须同时备齐系统开发依赖，不能只复制这四个压缩包。分步编译、IDL 代码生成和离线检查见构建说明，后面的入口会复用这里的默认工作目录。

## 16.4 生成计划，确认即将执行的负载

```bash
PLAN=/home/bty/fbthrift_diag/plans-$(date +%Y%m%d-%H%M%S)
bash tools/fbthrift-build/run-server1.sh \
  --plan-only --scale quick --suites functional,baseline,pool --output "$PLAN"
python3 - "$PLAN/workflow-index.json" <<'PYTHON'
import json, sys
with open(sys.argv[1]) as f:
    workflow = json.load(f)
print("workflow:", workflow["status"])
for item in workflow["plans"]:
    if item["selected"]:
        print(item["id"], item["process_pair_runs"], "runs;",
              item["status"], item["plan_relative"])
PYTHON
```

这一步不访问设备或 SSH，不构建，不发送 RPC。应看到 `prepared_not_executed`，被选计划为 `not_executed`。它们表示计划已生成。默认 quick 共列出 101 个进程对运行项，包含功能、基线、池测试；2 个大包 SEND 项是否能运行，要等设备检查。

这份目录用于预览。后续入口会按自己的命令参数重新生成计划，不会自动读取或沿用你对 `$PLAN` 的修改。需要定制时，在后续调用中传相同配置，或像 16.8 那样明确指定要执行的 JSON。

实际业务参数在计划文件中。查看短基线的 case 和两端命令：

```bash
python3 - "$PLAN/v2-plans/comparison.json" <<'PYTHON'
import json, sys
with open(sys.argv[1]) as f:
    plan = json.load(f)
for case in plan["cases"]:
    print({k: case[k] for k in
           ("transport", "transfer_mode", "method", "payload_bytes", "connections", "inflight")})
for role in ("server", "client"):
    print(role, plan[role]["argv"])
PYTHON
```

当前 quick 基线是 `serialize_cpu`、请求和响应各 64 B/64 KiB、总连接 K=1、总在途 C=1/4；客户端 IO=1，服务端 IO=1/CPU=3，比较 TCP 与 URMA SEND/WRITE_IMM/READ。它使用异步客户端闭环发压，`serialize_cpu` 是服务端 CPU handler。各参数的具体执行含义见 benchmark 说明。该矩阵共 16 个 case；不要把它误认为已经扫描全部线程数和连接数。

## 16.5 构建、运行本地回归并分发

```bash
BUILD=/home/bty/fbthrift_diag/build-$(date +%Y%m%d-%H%M%S)
bash tools/fbthrift-build/run-server1.sh \
  --stages preflight,build,deploy --jobs 2 --output "$BUILD"
python3 -m json.tool "$BUILD/status.json"
```

这条命令在 server1 编译十个应用/测试目标，核对源码、SDK 和二进制，把程序复制到本机 `install/bin`，执行八个测试程序及 TCP/握手 smoke，再上传到 agent1，检查对端环境、测试程序和二进制哈希。它不运行双机性能矩阵。

成功时 `status=completed`、`two_host_executed=false`。检查 `$BUILD/workflow-index.json` 的 preflight/build/deploy 均为 `passed`；两端环境与制品分别保存在 `preflight.json`、`peer-preflight.json`、`binaries.json`、`peer-binaries.json`。失败时先看 `status.json` 的错误，再看相应日志；不要跳过检查继续测试。

SDK 路径不能自动发现时，本条及后续实际执行命令统一加 `--urma-include /实际/include --urma-library /实际/liburma.so`，对端分别用 `--peer-urma-include`、`--peer-urma-library`。入口不会安装或替换系统 URMA。十个目标、分步构建产物、额外 native shim 测试见构建说明。

## 16.6 只运行双机功能检查

```bash
FUNC=/home/bty/fbthrift_diag/functional-$(date +%Y%m%d-%H%M%S)
bash tools/fbthrift-build/run-server1.sh \
  --stages preflight,run,analyze --suites functional --scale quick --output "$FUNC"
python3 -m json.tool "$FUNC/status.json"
```

这里复用上一步构建和部署的制品；本地完整构建目录仍须存在。入口仍核对源码/SDK/哈希、运行本地及对端回归，但不会替你更新对端二进制。代码或 SDK 变化后应重新执行 16.5。

本轮执行 v2 payload 与 v3 共享池功能计划：两端开启请求/响应逐字节校验，检查实际使用的传输和关闭结果。结果位于 `$FUNC/results/v2-functional/`、`v3-functional/` 及条件执行的 `v2-functional-send-large/`。

可以复用 16.4 的索引读取命令，把输入改成 `$FUNC/workflow-index.json`。必需功能应为 `passed`；失败则保留原件并停止。2 MiB SEND 需两端 `max_jfr_depth >= 1024`、`max_jfc_depth >= 1040`，不足时记录 `skipped/device_capacity`。这类跳过不能作为该场景通过；WRITE/READ 仍要通过各自的功能检查。

## 16.7 运行无 profiler 的 TCP/URMA 短基线

```bash
BASE=/home/bty/fbthrift_diag/baseline-$(date +%Y%m%d-%H%M%S)
bash tools/fbthrift-build/run-server1.sh \
  --stages preflight,run,analyze --suites baseline --scale quick \
  --warmup-ms 2000 --duration-ms 5000 --repeats 3 --output "$BASE"
```

这一步执行 16.4 展示的 16 个 case，每个预热 2 秒、测量 5 秒、重复 3 次，即 48 个基线进程对；开始前仍自动执行功能检查。请求/响应逐字节校验、应用 observer 和请求采样关闭，保留低频 OS 采集。

每轮重启两端进程，测量窗口内复用长连接。QPS 使用窗口内成功完成数；成功时延分布按入选请求统计，包含其中在排空阶段完成的请求。不要用整个进程运行时间重新计算 QPS，具体时间线见 benchmark 说明。

先检查 `$BASE/workflow-index.json` 中 `v2-comparison` 是否 `passed`，再读 `$BASE/analysis/v2-comparison.json`；原始两端 JSONL 位于 `$BASE/results/v2-comparison/<run-id>/server/` 和 `client/`。同时看错误/超时、两端 CPU、时延和 URMA copy/WR/CQE，不能只比较 QPS。

用下面的命令列出各配置的结果，先确认所有运行的状态，再比较相同方法、大小与并发下的传输：

```bash
python3 - "$BASE/analysis/v2-comparison.json" <<'PYTHON'
import collections, json, sys
with open(sys.argv[1]) as f:
    data = json.load(f)
print("run status:", dict(collections.Counter(r["status"] for r in data["runs"])))
for group in data["aggregate"]:
    hist = group["latency"]
    print(group["parameters"], "QPS=", group["successful_rpc_per_second"],
          "p50_ns=", hist.get("p50_ns"), "p99_ns=", hist.get("p99_ns"))
PYTHON
```

分位数来自合并后的同布局直方图，不是各轮 P99 的平均值。`None` 或缺失指标表示没有对应可用数据，不能当成零。

需要扩大基线时，另开结果目录，将 `--scale quick` 改为 `--scale full`，增加测量时长；先用相同参数的 `--plan-only` 检查规模。`full` 不会自动执行所有编解码、轮询和批量参数实验。

## 16.8 扫描并发和连接数

在同一版本的双机功能已通过后，执行入口额外生成的扫描：

```bash
python3 tools/fbthrift-lab/run.py "$BASE/v2-plans/concurrency-small.json" \
  --output "$BASE/concurrency-small-extra"
```

这项扫描比较 C=1/4/16/64、K=1/4，用于判断增加在途量与增加连接数分别带来什么变化。它复用已部署制品，不重新构建和分发。先观察 QPS 何时不再增长、尾延迟如何变化，再对照 IO/CPU 线程、队列和传输等待。

下一次实验只选一个要回答的问题，使用新的输出目录：

| 问题 | 同目录中的计划 | 操作时检查 |
| --- | --- | --- |
| 普通 binary 与 IOBuf、CPU 与 EVB 方法成本 | `codec.json` | 方法、两端字段大小及 IOBuf 模式一致可比 |
| busy/adaptive/event 对 CPU 和尾延迟的影响 | `polling.json` | 两端轮询模式、CPU 预算、空 poll、通知计数 |
| 批量 post 与选择性 CQE | `batch-signal.json` | batch/signal 实际值、WR/CQE 和排队变化 |
| CQ 通知合并 | `moderation.json` | 设备是否支持，实际配置与通知覆盖 |

按上面的 `run.py <计划> --output <新目录>` 形式执行。扩大 payload/C/K 前先核对计划中的 TX/RX 槽与窗口预算；SEND 分片和 WRITE/READ 大槽的预算不同，容量设计见[第 14 章](14-v2-transport-and-validation.md)。开环实验按 benchmark 说明设置 `load_model/rate_rps`，并同时报告未提交到达和超时。

## 16.9 测试进程池和短连接

```bash
POOL=/home/bty/fbthrift_diag/pool-$(date +%Y%m%d-%H%M%S)
bash tools/fbthrift-build/run-server1.sh \
  --stages preflight,run,analyze --suites pool --scale quick --output "$POOL"
```

这一步先做功能检查，再运行 active、churn、churn-pause、prepared 对照。quick 使用 K=1/4 和 5 轮短连接。每个 case 启动新进程，**只有同一个 case 内的 `connection_rounds` 才复用进程内的池和缓存**。

| 结果 | 要读的内容 |
| --- | --- |
| `analysis/v3-active.json`、`v3-active-connections.json` | 活跃连接增加时的 RSS、TX/RX 占用与连接成功数 |
| `analysis/v3-churn-connections.json`、`v3-churn-pause-connections.json` | 首次/后续建链、import 命中、关闭与回收失败 |
| `analysis/v3-prepared-connections.json` | prepared checkout 命中、miss、refill error 和建链时延 |

后续轮变快需结合 SDK import/缓存命中计数解释。建链、请求时延和关闭时延是三个不同区间；TCP 本地 close 返回与 URMA 协议关闭回调也不是相同的设备退役时点。指标和内存预算见[第 15 章](15-process-pool-and-short-connections.md)。

扩大到 `--scale full` 会使用更多连接点和 20 轮短连接。`--duration-ms` 不改变短连接每轮 100 ms 的专用窗口；`--warmup-ms/--duration-ms` 作用于基线及 active，具体值查看本次索引。

## 16.10 根据基线现象选择一项采集

例如先采应用内部阶段：

```bash
DIAG=/home/bty/fbthrift_diag/app-$(date +%Y%m%d-%H%M%S)
bash tools/fbthrift-build/run-server1.sh \
  --stages preflight,run,analyze --suites app --scale quick --output "$DIAG"
```

这一步重新启动诊断负载；`app` 启用 observer、Processor、executor、EventBase 和客户端采样。先看索引中的实际方法、负载、采集覆盖，再定位排队、编解码或线程交接。它的结果不能混入关闭采样的基线。

其他工具每次选一项、使用新目录，替换 `--suites app`：

| 现象/问题 | 套件 | 原始证据与解释 |
| --- | --- | --- |
| CPU 成本、调度与缺页 | `perf-stat` | 两端 PMU/软件事件，检查事件支持和 running 比 |
| 哪些代码消耗 CPU | `perf-record` | 两端 perf.data、符号和 TID 栈，检查丢样及展开失败 |
| read/write/futex 等调用 | `bpf-syscalls` | 按 TID/syscall 的次数与墙钟时间，缺 FD/栈时不能直接认定 eventfd |
| 线程阻塞或 runnable 后等待 | `bpf-offcpu` | off-CPU 与 runqueue；后者已包含在前者中，不重复相加 |

诊断使用专用 2 秒预热/15 秒测量设置，外部采集通常 10 秒；以计划为准。profiler 等待从客户端进程启动算起，应用窗口从连接 ready 后算起，慢建链时两者可能错开。`workflow-index.json` 的 `capture.status` 应为 `recorded`，并检查两端各自的状态；它只证明采到原件，仍需检查丢样、复用率及时间覆盖。缺测、权限不足、未知事件不能当成零。

两台机器的单调时钟不能直接相减，服务端 lifetime 分布不等于客户端测量窗。当前也没有逐 WR 的 post→CQE→callback 时间戳。可测边界和统计方法见[采集工具说明](../../tools/fbthrift-lab/README.md)及[测量参考](../../thrift/benchmark/transport_lab/measurement-reference.md)，不用各阶段 P99 相加推导 RPC P99。

## 16.11 回传原件并重新分析

将需要复核的整个结果目录，以及本次 `.build-fbthrift-lab/build-manifest.json`、`completed-build.json` 一起归档。不要只保留最终 QPS 表。结果结构如下：

```text
<run>/
  status.json, workflow-index.json, invocation.json
  preflight.json, peer-preflight.json, verified-build.json
  binaries.json, peer-binaries.json
  v2-plans/, connection-plans/, analysis/
  results/<suite-plan>/<run-id>/
    run.json, server-host.json, client-host.json, proc.jsonl
    server/server.jsonl, client/client.jsonl
    server/*stderr, client/*stderr, perf/BPF 原件
```

在有本仓库工具的机器上，对原目录或搬迁后的目录执行：

```bash
bash tools/fbthrift-build/run-server1.sh \
  --stages analyze --results "$BASE" \
  --output /home/bty/fbthrift_diag/reanalysis-$(date +%Y%m%d-%H%M%S)
```

这一步不连接设备或 SSH、不发 RPC，只从原件重算。输出应为 `analysis_written`；若只有计划没有执行原件，输出 `no_execution_evidence`。分析成功只表示分析文件写出，仍须检查原轮次是否成功、数据覆盖是否足够。

绘图时保留逐轮点、版本与负载。双端 CPU 核时可以分别展示；服务端尚不能用客户端窗口直接归一成严格同窗 CPU/RPC。统计解释见 benchmark 和采集工具说明。

## 16.12 熟悉上述步骤后，合并为一次操作

```bash
RUN=/home/bty/fbthrift_diag/quick-$(date +%Y%m%d-%H%M%S)
bash tools/fbthrift-build/run-server1.sh \
  --stages preflight,build,deploy,run,analyze \
  --suites functional,baseline,pool --scale quick --jobs 2 --output "$RUN"
```

它串联构建、分发、功能、默认短基线和池测试；操作含义与前面一致，但基线使用默认 1 秒预热/3 秒测量/1 次重复，不等于 16.7 的显式时间设置。每次 `--output` 都必须是新目录。失败后保留原目录，修复原因，再创建下一轮；未执行、跳过与通过分别记录。

当前真机验证状态见 [engineering-status.json](engineering-status.json)。2026-10-21 从开发机到这两台机器的 SSH 在连接阶段超时；此前本机 TCP、FakeProvider 和 native shim 记录不能作为双机 URMA 的性能成绩。本章提供执行步骤，真实结果以目标环境运行原件为准。
