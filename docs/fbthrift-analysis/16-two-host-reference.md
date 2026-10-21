# 双机测试参考：环境、负载与分析

本页按需查询。日常运行只需[操作指南](16-two-host-workflow.md)；问题现象与修复记录见[故障说明](16-two-host-troubleshooting.md)。

## 构建与环境

### 两端配置依据

| 项目 | server1：服务端及控制器 | agent1：客户端 |
| --- | --- | --- |
| 地址 / SSH | `76.53.151.39`，root 终端 | `root@76.53.151.40`，免密 SSH |
| fbthrift 专用目录 | `/home/bty/dev_fbthrift` | `/home/bty/dev_fbthrift` |
| 进程 CPU / 内存 NUMA | `48-51` / `1` | `0-3` / `0` |
| 所选节点的 CPU 范围 | `48-95` | `0-47` |
| 所选节点历史内存容量 | `127438 MB` | `127438 MB` |
| 设备 / EID index | `bonding_dev_0` / `0` | `bonding_dev_0` / `0` |
| EID | `4245:4944:0000:0000:0000:0000:0100:0000` | `4245:4944:0000:0000:0000:0000:0200:0000` |
| 传输设置 | CTP、`standalone-iodie` | 同左 |
| SDK 头文件 | `/usr/include/ub/umdk/urma` | 同左 |
| 运行库入口 | `/usr/lib64/liburma.so` | 同左 |
| 服务端口 | TCP `19390`，URMA 建链 `19391` | 连接左侧端口 |

配置来自 Redis 原始记录：`tmp-logs/20261019/0930-001/{server,client}.log`（NUMA、设备和 EID）、`tmp-logs/20261017/1650-007/agent_topo.log`（地址和 SSH）、`tmp-logs/20261019/0930-001/log.log` 与 `tmp-logs/20261019/1130-002/two_host_client.log`（SDK 路径），以及 `tools/urma/plans/two-host-server1-agent1.json`（CPU/内存配置）。fbthrift 目录和端口是独立选择；不沿用 9 月 UBSocket 的 EID 分配。

server1 的 node 0/2、agent1 的 node 1/3 在历史采集中没有内存，因此没有统一绑定 NUMA 0。每端四个 CPU 是整个进程的预算，包含 URMA 后台线程；这些值不证明 CPU 独占或 bonding 设备最近性。入口不修改 IRQ、THP、系统库或 Redis 配置，每次自动核验实际环境。

server1 历史记录确认 `/usr/lib64/liburma.so` 解析到版本库并加载 `.so.0`。agent1 解析结果由本轮 preflight 记录，不用另一台主机的记录代替。环境重启后设备、EID 和库须仍匹配保存的配置。

### 三种构建目录

| 路径 | 用途 |
| --- | --- |
| `.build-fbthrift-lab/tcp-intro` | TCP 入门教学，保留已有成果 |
| `.build-fbthrift-lab/native-intro` | 可选的 Native 分步教学 |
| `.build-fbthrift-lab/build` | 双机组合入口实际使用的构建目录 |

组合入口没有 `--work` 参数。无需先做 `native-intro` 再运行组合入口；TCP/URMA 对照共用组合入口生成的 Native 二进制，用运行参数选择传输。不要复制其他目录的 CMakeCache 或完成记录来替代构建。

首次仅有 TCP 入门的依赖归档时，可离线复用：

```bash
cd /home/bty/dev_fbthrift
python3 tools/fbthrift-build/build.py --work .build-fbthrift-lab \
  --prepare-only --offline --dependency-cache .build-fbthrift-lab/tcp-intro/deps
```

没有这些归档时，联网机器用 `python3 tools/fbthrift-build/build.py --prepare-only`；离线准备、系统开发包和工具链说明见[构建文档](../../tools/fbthrift-build/README.md)。准备四份归档不代表所有系统依赖已就绪。已有完整 Native 构建时不必再执行 `--prepare-only`，直接让组合入口增量构建。

编译器使用本环境已有的 Clang 17，由脚本检查 C/C++20 编译链接能力。不要在已有 CMake 缓存中强行换编译器。完整构建会生成十二个应用/测试目标、`build-manifest.json` 和 `completed-build.json`；手工编译两个应用不等价于完成组合入口验收。代码或 SDK 变化后，需要 build 阶段刷新制品身份，但不必删除未变化的依赖缓存。

### 目录与注入变量

agent1 可以是同版本干净专用 Git checkout，也可以由 deploy 管理；不能借用其他应用目录。未跟踪的根 `.vscode/` 被忽略并保留；真实源码改动仍需处理，不手写接管标记。

本实验是原生 URMA，不通过 `LD_PRELOAD` 或 `LD_AUDIT` 替换 TCP。preflight 拒绝这些注入变量，也拒绝 `PYTHONOPTIMIZE`，防止跳过 Python 测试断言。只需清理实验会话的变量，不改变其他应用配置。

## 功能与性能测试覆盖

| 套件 | 内容 | 当前 quick 规模 / 结果 |
| --- | --- | --- |
| `functional` | TCP、v2 SEND/WRITE_IMM/READ 数据校验与关闭、v3 池功能 | v2 22 项、v3 7 项，另有条件大包 SEND 2 项 |
| `baseline` | 长连接、关闭逐字节校验和应用采样的公平对照 | 16 个 case/重复；之前先执行功能计划 |
| `pool` | active、churn、churn-pause、prepared | K=1/4，短连接 5 轮；之前先执行功能计划 |
| `app` | observer、Processor、executor、EventBase、客户端采样 | 独立诊断负载，不并入基线 |
| `perf-stat` / `perf-record` | CPU 事件 / CPU 采样栈 | 独立诊断负载 |
| `bpf-syscalls` / `bpf-offcpu` | 系统调用 / 阻塞和 runnable 等待 | 独立诊断负载 |

功能大包 SEND 要求两端 `max_jfr_depth >= 1024`、`max_jfc_depth >= 1040`，不满足时记录 `skipped/device_capacity`，不能算通过。WRITE/READ 有独立功能检查。`--plan-only` 可以预览计划，它不访问设备、SSH 或发送 RPC。

quick 基线使用 `serialize_cpu`：请求与响应各 64 B / 64 KiB，连接 K=1，在途 C=1/4，客户端 IO=1，服务端 IO=1/CPU=3；比较 TCP、URMA SEND、WRITE_IMM、READ。这里的 K 和 C 是进程总数，客户端采用异步闭环发压。每个 case/重复启动新进程，窗口内复用长连接。

### 哪些状态表示什么

| 证据 | 能说明什么 |
| --- | --- |
| `status=preflight_passed` | 本机配置检查通过，还没做真实 URMA RPC |
| 本机软件/TCP/握手测试通过 | 对应软件路径通过，不代替双机设备验证 |
| `completed` 且 `two_host_executed=true` | 已执行所选双机工作流；仍查看各计划是否跳过 |
| 分析 `runs[].status=completed` 且 `transport_validation.status=valid` | 该轮实际传输验证和运行状态满足分析要求 |
| `skipped` / `blocked` | 条件跳过 / 被前项阻止，均不是通过 |

## 性能判读与扩展测试

### 如何解释基线

先检查错误、超时、校验、实际传输和时延数据是否有效，再比较同方法、请求/响应大小、K/C、线程、CPU/NUMA、窗口与采样设置的组。两端二进制哈希及 Native build 必须匹配。URMA poller 消耗计入同一进程 CPU 预算，不能只算应用工作线程。

QPS 的分母是客户端测量窗口，分子是窗口内成功完成数，不用整个进程存活时间重算。成功时延包含测量队列中在排空期间完成的请求。闭环完成后通过下一轮 EventBase 重新提交，完成到重新提交的间隙不属于任一笔 RPC 时延；inflight 是上限，不能用 inflight / avg 替代实测 QPS。聚合 P99 来自兼容直方图合并，不是各轮 P99 的平均值；当前 P99 是桶上界。保留每轮 QPS 和原件观察波动，不能仅凭单个最好成绩宣称收益。

客户端窗口 CPU 的归一化需要检查采集起止偏差。服务端 lifetime CPU/分布不能直接当作与客户端严格同窗的数据。两机单调时钟不能直接相减，各阶段 P99 也不能相加成 RPC P99。

分析 JSON 保存每轮客户端 `window`、`cohort`、资源信息及 URMA copy/WR/CQE 等证据。指标合同见[采集工具](../../tools/fbthrift-lab/README.md)与[测量参考](../../thrift/benchmark/transport_lab/measurement-reference.md)。旧本机 TCP 绘图脚本 `plot_results.py` 不适用于当前双机 TCP/URMA 对照。

### 功能、基线通过后，选择一个扩展方向

在 server1 执行下列完整块运行池实验。应用采样、perf/BPF 改用[性能诊断操作](19-performance-diagnostics-workflow.md)，其中明确选择与基线相同的负载，并自动增加无采样对照。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  source .fbthrift-lab-results/host-args.sh
  mkdir -p /home/bty/fbthrift_diag
  LAB_PARENT=$(mktemp -d /home/bty/fbthrift_diag/extended-XXXXXXXX)
  printf '%s\n' "$LAB_PARENT/run" > .fbthrift-lab-results/latest-run-path.txt
  printf 'RESULTS_PATH=%s\n' "$LAB_PARENT/run"
  bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
    --stages preflight,run,analyze --suites pool --scale quick \
    --urma-memory-mode prefer_hugetlb \
    --output "$LAB_PARENT/run" 2>&1 | tee "$LAB_PARENT/console.log"
)
```

池测试只在同一 case 的 `connection_rounds` 内复用进程资源。读 `analysis/v3-active*.json` 看 RSS、TX/RX 占用和连接成功数；读 `v3-churn*-connections.json` 看首次/后续建链、import 命中、关闭/回收；读 `v3-prepared-connections.json` 看 checkout hit/miss/refill error。建链、RPC、关闭是不同区间；TCP close 返回与 URMA 设备退役时点不同。资源设计见[第 15 章](15-process-pool-and-short-connections.md)。

`--scale full` 扩大 payload/连接点，池短连接轮数从 5 改为 20，不会自动扫描所有线程数。短连接每轮采用专用 100 ms 窗口，`--duration-ms` 不改变它；该参数作用于基线和 active。

生成目录中的 `v2-plans/` 还包含下列独立实验，可先阅读计划再选择：

| 计划 | 要回答的问题 |
| --- | --- |
| `concurrency-small.json` | C=1/4/16/64、K=1/4，增加在途量或连接数何时有效 |
| `codec.json` | binary/IOBuf、CPU/EVB 方法的成本 |
| `polling.json` | busy/adaptive/event 的 CPU、空 poll、通知与尾延迟 |
| `batch-signal.json` | 批量 post、选择性 CQE、WR/CQE 比与排队 |
| `moderation.json` | CQ 通知合并、设备支持和实际生效值 |

手工执行已生成的计划时，在新终端先填入原目录，再给 runner 一个新输出目录：

```bash
cd /home/bty/dev_fbthrift
unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
read -r -p '已生成计划的 RESULTS_PATH: ' LAB_SOURCE
LAB_EXTRA=$(mktemp -d /home/bty/fbthrift_diag/concurrency-XXXXXXXX)
python3 tools/fbthrift-lab/run.py "$LAB_SOURCE/v2-plans/concurrency-small.json" \
  --output "$LAB_EXTRA/run"
python3 tools/fbthrift-lab/analyze.py "$LAB_EXTRA/run" --output "$LAB_EXTRA/analysis.json"
```

修改 payload/C/K 前核对 TX/RX 槽与窗口容量，详见[第 14 章](14-v2-transport-and-validation.md)。开环负载需额外报告未提交到达和超时，见[应用说明](../../thrift/benchmark/transport_lab/README.md)。

诊断套件通常使用 2 秒预热、15 秒测量和 10 秒外部采集，以实际计划为准。外部 profiler 从进程启动计时，应用窗口从连接 ready 后计时，慢建链可能导致错窗。`capture.status=recorded` 只说明采到了文件，还要检查丢样、事件支持、PMU running 比、展开和两端时间覆盖。BPF off-CPU 已包含 runqueue 等待，不重复相加；没有 FD/栈不能把某个 syscall 耗时直接归因 eventfd。当前没有逐 WR 的 post→CQE→callback 时间戳。

## 原件位置与重新分析

```text
<RESULTS_PATH>/
  status.json, workflow-index.json, invocation.json
  preflight.json, peer-preflight.json, verified-build.json
  binaries.json, peer-binaries.json, peer-status.json
  build.log, tcp-functional.log, handshake-functional.log
  peer-deploy.log, peer-preflight.log, peer-report-retrieval.json
  peer-*.json.ssh-stderr.log, peer-*.json.invalid.txt（仅无效报告时）
  v2-plans/, connection-plans/, analysis/
  results/<plan>/<run-id>/
    run.json, server-host.json, client-host.json, proc.jsonl
    server/server.jsonl, client/client.jsonl
    server/*stderr, client/*stderr, perf/BPF 原件
```

只生成实际执行阶段的文件；源码身份以该轮 `verified-build.json`、manifest 和哈希为准，之后的 `git rev-parse HEAD` 不能反推旧制品。保留全量原件，不代表要整包上传。

已有原件可离线重新分析，不访问 SSH 或设备：

```bash
cd /home/bty/dev_fbthrift
read -r -p '已有原件的 RESULTS_PATH: ' LAB_SOURCE
mkdir -p /home/bty/fbthrift_diag
LAB_ANALYSIS=$(mktemp -d /home/bty/fbthrift_diag/reanalysis-XXXXXXXX)
bash tools/fbthrift-build/run-server1.sh --stages analyze \
  --results "$LAB_SOURCE" --output "$LAB_ANALYSIS/run"
```

`analysis_written` 仅表示分析文件写出；只有计划没有执行数据时为 `no_execution_evidence`。分析原件不产生新的硬件验收。历史工程记录见 [engineering-status.json](engineering-status.json)。

## 请求调试缓存与接收槽管理

通过 `makeRoutingHandler` 接入原生 URMA 的应用，应在 `serve()` / Worker 创建前明确请求正文的调试留存策略。普通 TCP 接收数据由堆内存承载，调试 clone 共享该存储；URMA 的 clone 还会同时持有有限的注册 RX 槽。两者的 `clone()` 都不会复制正文。长期保留调试副本、业务输入或 IOBuf，都必须计入可用接收容量。

当前基准服务端对 TCP/URMA 一致采用以下设置，保留最近完成请求的元数据：

```cpp
apache::thrift::ThriftServer server;
server.setMaxDebugPayloadMemoryPerRequest(0);
server.setMaxDebugPayloadMemoryPerWorker(0);
// 然后配置服务接口、URMA routing handler，最后 serve()。
```

这只关闭 RequestsRegistry 的请求正文留存，不等于关闭日志、请求元数据、错误统计或所有观测。`setObserver(nullptr)` / 基准的 `enable_observer=false` 不能替代这两项设置。传输工厂不会静默改写整个应用服务端的配置。

如业务确需保存请求正文供事后诊断，应另行设计有界的独立副本，并记录复制字节和内存成本；或明确核算在途请求、业务持有和调试缓存共同占用的注册槽。前一种会增加复制，后一种可能显著增加注册内存。当前基准没有提供隐藏的正文复制回退，也不会在应用尚有引用时强制归还槽。仅增加槽数不解决无界持有问题。

观察 `server_summary.request_debug_payload` 中的真实配置，以及 transport_summary 的 `rx_held_slots`、`receive_posts`、`receive_cqes`、`app_rx_bytes`。高 held 本身不一定是错误：判断是否在完整请求处理后归还、重投是否持续、后续 RPC 是否成功。控制数据校验、记录策略、线程/负载和内存模式一致后，才比较 TCP/URMA 性能。具体故障证据见[2 MiB SEND 问题记录](16-two-host-troubleshooting.md#2-mib-send请求调试缓存持有全部接收槽)。
