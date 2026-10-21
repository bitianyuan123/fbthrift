# 16. 双机操作指南

本章从已完成的 TCP 入门构建，过渡到 server1 控制 agent1 的双机 TCP/URMA 对照。先完成同一份 Native 构建的功能检查和短基线，再按问题选择正式重复测量、连接池或诊断采集。除特别注明外，命令都在 **server1 的 `/home/bty/dev_fbthrift` 仓库根目录、同一个 Bash 会话**执行；不要在开发机生成包含开发机绝对路径的计划后直接拿到 server1 运行。

截至 2026-10-21 的用户回传，ARM64 / Clang 17 下组合入口的 Native 十目标构建、八个软件测试程序、15 项本机 TCP smoke 和六项不使用硬件的握手检查均已通过。随后读取 agent1 检查报告时，旧脚本把 SSH 提示混入 JSON，阻塞部署验收；双机业务 RPC 尚未开始。恢复操作见 16.11.2。当前仍没有新增真实 URMA 功能或双机性能验收结果。

需要理解参数或手动定位问题时，查下面两份说明；本章不重复依赖清单和负载模型：

| 要解决的问题 | 文档 |
| --- | --- |
| Folly 等依赖从哪里来，是否联网，如何分步构建 RPC 库、IDL 和测试 | [构建说明](../../tools/fbthrift-build/README.md) |
| 客户端怎样发请求，连接/线程/并发是什么关系，哪些调用同步或异步 | [benchmark 说明](../../thrift/benchmark/transport_lab/README.md) |
| JSON 计划格式、采集文件、CPU 与时延统计细节 | [采集工具说明](../../tools/fbthrift-lab/README.md) |

只有普通 TCP 环境时，继续使用构建说明中的 TCP 路径。本章的组合入口要求两端 URMA 环境，即使部分 case 使用 TCP。`tcp-intro` 成果和日志继续保留；正式对照重新使用同一份启用 Native URMA 的可执行文件切换 `--transport=tcp/urma`，不把旧 TCP-only 结果直接拼进新对照。

| 阶段 | 完成标准 | 继续条件 |
| --- | --- | --- |
| 已有 TCP 入门 | 两目标链接、15 项 TCP smoke 通过 | 保存该次版本、编译日志和 smoke 原件 |
| Native 构建与分发（16.2–16.5） | 两端环境检查、十目标制品、八个测试程序和本地 smoke、对端哈希核对 | 已加载 16.2 的 Redis 环境配置 |
| 最小双机检查（16.6–16.7） | 功能计划通过，再跑 quick 的 16 个对照 case | 实际 transport、错误与时延数据有效 |
| 正式测量与扩展（16.7 后半至 16.10） | 相同制品和资源预算下重复采集，按需扩大矩阵 | 不混入 profiler 结果，不将缺测或跳过当成通过 |

## 16.1 取得代码

首次在 server1 的专用目录克隆：

```bash
git clone --branch dev/urma-two-host-perf-20261021 \
  git@gitcode.com:m0_55516326/fbthrift.git /home/bty/dev_fbthrift
cd /home/bty/dev_fbthrift
git rev-parse HEAD
```

结果应是该分支的一份完整 checkout；记下输出的提交。已经完成 `tcp-intro` 的用户直接检查现有目录，不要再次 clone 到非空目录：

```bash
cd /home/bty/dev_fbthrift
git status --short
git branch --show-current
git rev-parse HEAD
```

先确认本地改动已经妥善保留、当前确为下列分支，再同步本轮工程修复；不要自动 stash 或重置工作区：

```bash
test "$(git branch --show-current)" = dev/urma-two-host-perf-20261021 &&
git pull --ff-only &&
git rev-parse HEAD
```

不是该分支、不能 fast-forward 或有待处理改动时，先处理该原因，不继续构建。入口第一次接管目录要求干净的专用 checkout 或验证过的源码包。后续应用、生成代码和实验工具都来自这份源码。

根目录中未跟踪的 `.vscode/` 是个人编辑器配置，工程会忽略并保留它，不纳入源码指纹或离线源码包。旧版本若仅因 `?? .vscode/` 报 `Unowned project directory`，更新代码后即可重试，无需删除配置、重编依赖或手工创建 `.fbthrift-lab-owned`。已跟踪文件的修改，以及其他未知的未跟踪文件，仍需要正常检查。

agent1 不必预先编译。分发步骤会上传同架构的应用和运行工具；目标目录应为空、由本实验管理，或是工具文件与待分发版本一致的干净专用 clone。不能借用 Redis 等其他应用的目录。

## 16.2 直接使用已采集的 Redis 双机环境

以下配置已按前期 Redis 的原始拓扑、URMA inventory 和双机执行记录填好。在 server1 执行配置块即可，**不需要重新手工采集 NUMA、查询 EID 或填写环境占位项**。每次启动仍由入口自动检查配置是否与实际环境一致；只有检查报告变化时，才针对该项调整。

| 项目 | server1：服务端及控制器 | agent1：客户端 |
| --- | --- | --- |
| 地址 / SSH | `76.53.151.39`，当前 root 终端 | `root@76.53.151.40`，已有免密 SSH |
| fbthrift 专用目录 | `/home/bty/dev_fbthrift` | `/home/bty/dev_fbthrift`，由部署步骤准备 |
| 进程 CPU / 内存 NUMA | `48-51` / `1` | `0-3` / `0` |
| 所选 NUMA 节点的 CPU 范围 | node 1：`48-95` | node 0：`0-47` |
| 所选节点的历史内存容量 | `127438 MB` | `127438 MB` |
| 设备 / EID index | `bonding_dev_0` / `0` | `bonding_dev_0` / `0` |
| EID | `4245:4944:0000:0000:0000:0000:0100:0000` | `4245:4944:0000:0000:0000:0000:0200:0000` |
| 传输设置 | CTP、`standalone-iodie` | 同左 |
| SDK 头文件目录 | `/usr/include/ub/umdk/urma` | `/usr/include/ub/umdk/urma` |
| 系统运行库入口 | `/usr/lib64/liburma.so` | `/usr/lib64/liburma.so` |
| 服务端口 | TCP `19390`，URMA 建链 `19391` | 连接左侧端口 |
| 结果父目录 | `/home/bty/fbthrift_diag` | 原件由实验工具管理 |

这套 CPU/内存选择沿用 Redis 双机配置：server1 的 node 0/2 没有内存，agent1 的 node 1/3 没有内存，不能把两端统一写成 NUMA 0。所选 CPU 都属于各自有内存的节点；这不表示 CPU 已独占，也不声称它们一定是 bonding 设备的最近节点。四个 CPU 是每端整个应用进程的预算，包含进程内 URMA 后台线程。入口不会修改系统 IRQ、THP 或 Redis 配置。

配置来源是 Redis 仓库的 `tmp-logs/20261019/0930-001/{server,client}.log`（NUMA、设备和 EID）、`tmp-logs/20261017/1650-007/agent_topo.log`（主机名/IP 和 SSH）、`tmp-logs/20261019/0930-001/log.log` 与 `tmp-logs/20261019/1130-002/two_host_client.log`（两端 SDK 构建路径）及 `tools/urma/plans/two-host-server1-agent1.json`（已执行的 CPU/内存配置）。这里采用 10 月 Redis 环境，不混用 9 月 UBSocket 记录中的 EID 分配。fbthrift 工程目录和 19390/19391 端口是本实验的独立部署选择，不复用 Redis 的工程或监听端口。

运行库按现有系统安装位置指定；server1 历史记录已确认 `/usr/lib64/liburma.so` 指向实际版本库并加载 `/usr/lib64/liburma.so.0`。agent1 的绝对库路径没有在已回传原始日志中单独打印，因此由既有对端 preflight 自动检查该位置并记录解析后的文件、符号和身份；无需为此手工补日志或替换库。

在 server1 的 Bash 终端直接执行：

```bash
cd /home/bty/dev_fbthrift
unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
LAB_PEER=root@76.53.151.40
LAB_HOST_ARGS=(
  --address 76.53.151.39
  --peer "$LAB_PEER"
  --peer-root /home/bty/dev_fbthrift
  --server-cpus 48-51 --server-numa 1
  --peer-cpus 0-3 --peer-numa 0
  --urma-device bonding_dev_0 --urma-eid-index 0
  --expected-eid 4245:4944:0000:0000:0000:0000:0100:0000
  --urma-bonding standalone-iodie
  --peer-urma-device bonding_dev_0 --peer-urma-eid-index 0
  --peer-expected-eid 4245:4944:0000:0000:0000:0000:0200:0000
  --peer-urma-bonding standalone-iodie
  --urma-include /usr/include/ub/umdk/urma
  --urma-library /usr/lib64/liburma.so
  --peer-urma-include /usr/include/ub/umdk/urma
  --peer-urma-library /usr/lib64/liburma.so
)
mkdir -p .fbthrift-lab-results
declare -p LAB_PEER LAB_HOST_ARGS > .fbthrift-lab-results/host-args.sh
```

最后两行保存的是参数，不执行构建或负载。新终端先恢复这份配置，再继续所选步骤：

```bash
cd /home/bty/dev_fbthrift
unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
source .fbthrift-lab-results/host-args.sh
```

后续每次入口命令都带 `"${LAB_HOST_ARGS[@]}"`，让计划、构建、部署、测试和诊断使用同一组环境。`LAB_BASE` 等结果目录变量没有随配置保存；跨终端读结果时，将其设为已经存在的实际目录。只有更换机器、设备或部署路径时，才修改上面的对应参数并重新保存；选项全表见 `bash tools/fbthrift-build/run-server1.sh --help`。

本轮不用 `LD_PRELOAD`/`LD_AUDIT` 接管 TCP，也不启用 Python 的 `-O`/`PYTHONOPTIMIZE`。入口在本机与对端实际 preflight 拒绝这些注入变量或 Python 优化模式，避免传输路径被替换或断言检查跳过；`--plan-only` 和离线分析不运行负载。若 agent1 因此拒绝，为该实验 SSH 会话清除对应变量即可。

可先运行 server1 的自动环境检查；也可以继续 16.3，由 16.5 的构建部署步骤自动执行相同检查：

```bash
LAB_PREFLIGHT=/home/bty/fbthrift_diag/preflight-$(date +%Y%m%d-%H%M%S)
bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
  --stages preflight --output "$LAB_PREFLIGHT"
python3 -m json.tool "$LAB_PREFLIGHT/status.json"
```

成功为 `preflight_passed`。它读取本机环境/设备、检查 CPU/NUMA 绑定和库符号并写出记录，不创建 Native context 或发送 RPC；此独立阶段不检查 agent1。对端完整检查在部署后自动执行。自动检查通过也不代替后续真实数据面测试。

## 16.3 准备构建依赖

先按[构建说明](../../tools/fbthrift-build/README.md)安装工具链和系统开发依赖，并加载上面的已填配置。Native 启用并不改变 Clang 17 的选择：后续入口显式传 `--compiler clang++-17 --c-compiler clang-17 --linker default`，由 `build.py` 执行 C/C++20 编译链接检查，不要求安装或伪装成 Clang 19。

**组合入口固定使用工程根下的 `.build-fbthrift-lab/build` 与 `completed-build.json`，当前没有 `--work` 参数。** `tcp-intro/build` 或分步教学的 `native-intro/build` 不能直接作为它的已完成制品；不要复制这些目录的 CMakeCache 或完成记录来替代。它们的依赖归档可以复用。

从当前已通过的 TCP 入门目录准备组合入口自己的依赖：

```bash
python3 tools/fbthrift-build/build.py --work .build-fbthrift-lab \
  --prepare-only --offline --dependency-cache .build-fbthrift-lab/tcp-intro/deps
```

这一步不编译，保留 `tcp-intro` 原件；把匹配归档准备到 `.build-fbthrift-lab/deps/`。若这里已存在另一编译器的 `.build-fbthrift-lab/build/CMakeCache.txt`，先决定继续那套工具链或使用新的专用工程 checkout，再运行构建；不要在原缓存上强换 Clang 17。入口不支持通过传入 `--work` 绕开这一限制。

如果没有 `tcp-intro` 归档，server1 可以联网时改用：

```bash
python3 tools/fbthrift-build/build.py --prepare-only
```

这一步准备锁定提交的 Folly、Fizz、Wangle、mvfst，保存在 `.build-fbthrift-lab/deps/`；系统开发包不会由这条命令安装。

server1 不能联网时，先按构建说明准备并传入四份匹配的归档，然后在 server1 执行：

```bash
python3 tools/fbthrift-build/build.py --prepare-only --offline \
  --dependency-cache /path/to/pinned-archives
```

以上三种准备方式任选其一。`--offline` 只约束 `build.py` 准备这四份源码；入口没有独立的离线开关，CMake 缺少基础依赖时仍可能尝试下载。离线机器须同时备齐系统开发依赖。`--prepare-only` 会更新准备阶段的 manifest；已经有完整 Native 构建时不要为一次性能重跑再次执行它，以免完成记录与 manifest 不一致。

## 16.4 生成计划，确认即将执行的负载

```bash
LAB_PLAN=/home/bty/fbthrift_diag/plans-$(date +%Y%m%d-%H%M%S)
bash tools/fbthrift-build/run-server1.sh \
  "${LAB_HOST_ARGS[@]}" --plan-only --scale quick \
  --suites functional,baseline --output "$LAB_PLAN"
python3 - "$LAB_PLAN/workflow-index.json" <<'PYTHON'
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

这一步不访问设备或 SSH，不构建，不发送 RPC。应看到 `prepared_not_executed`，被选计划为 `not_executed`。本章首轮仅选 `functional,baseline`：当前 quick 计划列出 v2 功能 22 项、v3 功能 7 项、条件大包 SEND 2 项和短基线 16 项，共 47 个进程对运行项。它不是一个单点 smoke；2 个大包 SEND 项是否执行，要等两端设备检查。池扫描和 profiler 留到功能与基线通过后再选。

这份目录用于预览。后续入口会按自己的命令参数重新生成计划，不会自动读取或沿用你对 `$LAB_PLAN` 的修改。需要定制时，在后续调用中传相同配置，或像 16.8 那样明确指定要执行的 JSON。

实际业务参数在计划文件中。查看短基线的 case 和两端命令：

```bash
python3 - "$LAB_PLAN/v2-plans/comparison.json" <<'PYTHON'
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

当前 quick 基线是 `serialize_cpu`、请求和响应各 64 B/64 KiB、总连接 K=1、总在途 C=1/4；客户端 IO=1，服务端 IO=1/CPU=3，比较 TCP 与 URMA SEND/WRITE_IMM/READ。它使用异步客户端闭环发压，`serialize_cpu` 是服务端 CPU handler。该矩阵共 16 个 case，不包含全部线程数和连接数扫描。分配给每端进程的 CPU 数量、NUMA 和后台线程归属仍由本轮 `LAB_HOST_ARGS` 决定。

## 16.5 构建、运行本地回归并分发

```bash
LAB_BUILD=/home/bty/fbthrift_diag/build-$(date +%Y%m%d-%H%M%S)
bash tools/fbthrift-build/run-server1.sh \
  "${LAB_HOST_ARGS[@]}" --stages preflight,build,deploy \
  --compiler clang++-17 --c-compiler clang-17 --linker default \
  --suites functional,baseline --jobs 2 --output "$LAB_BUILD"
python3 -m json.tool "$LAB_BUILD/status.json"
```

这条命令在 server1 以 `--lab --urma` 编译十个应用/测试目标，核对源码、SDK 和二进制，把程序复制到本机 `install/bin`，执行八个测试程序及 TCP/握手 smoke，再上传到 agent1，检查对端环境、测试程序和二进制哈希。TCP 和 URMA 对照共用这份 Native 构建，使用相同 IDL、RPC 库、编译参数与 server/client 文件；Native 标志不会强迫 TCP case 使用 URMA。该步骤不运行双机性能矩阵。

之前只构建 `tcp-intro` 的两个应用，或手动执行 `cmake --build`，不会自动满足入口的十目标身份记录。首次不要使用 `--skip-build` 或直接跳到 `--stages run`；应由本次完整构建生成默认工作目录中的 `build-manifest.json`、`completed-build.json`。八个程序和握手 smoke 的通过也不代替下一节真实设备上的双机 RPC。

成功时 `status=completed`、`two_host_executed=false`。检查 `$LAB_BUILD/workflow-index.json` 的 preflight/build/deploy 均为 `passed`；两端环境与制品分别保存在 `preflight.json`、`peer-preflight.json`、`binaries.json`、`peer-binaries.json`。失败时先看 `status.json` 的错误，再看相应日志；不要跳过检查继续测试。

本章已在 `LAB_HOST_ARGS` 显式指定 Redis 环境中的两端 SDK/runtime 路径；入口不会安装或替换系统 URMA。十个目标、分步构建产物、额外 native shim 测试见构建说明。`build.log` 保留编译输出；本地 TCP 和握手检查分别见 `tcp-functional.log`、`handshake-functional.log`，对应目录保存逐项原件；对端部署与环境问题见 `peer-deploy.log`、`peer-preflight.log`。失败时先修复首个实质错误，不把未执行的后续阶段算作失败用例或通过。

## 16.6 只运行双机功能检查

```bash
LAB_FUNC=/home/bty/fbthrift_diag/functional-$(date +%Y%m%d-%H%M%S)
bash tools/fbthrift-build/run-server1.sh \
  "${LAB_HOST_ARGS[@]}" --stages preflight,run,analyze \
  --suites functional --scale quick --output "$LAB_FUNC"
python3 -m json.tool "$LAB_FUNC/status.json"
```

这里复用上一步构建和部署的制品；本地完整构建目录仍须存在。入口仍核对源码/SDK/哈希、运行本地及对端回归，但不会替你更新对端二进制。代码或 SDK 变化后应重新执行 16.5。

本轮执行 v2 payload 与 v3 共享池功能计划：两端开启请求/响应逐字节校验，检查实际使用的传输和关闭结果。结果位于 `$LAB_FUNC/results/v2-functional/`、`v3-functional/` 及条件执行的 `v2-functional-send-large/`。

可以复用 16.4 的索引读取命令，把输入改成 `$LAB_FUNC/workflow-index.json`。必需功能应为 `passed`；失败则保留原件并停止。2 MiB SEND 需两端 `max_jfr_depth >= 1024`、`max_jfc_depth >= 1040`，不足时记录 `skipped/device_capacity`。这类跳过不能作为该场景通过；WRITE/READ 仍要通过各自的功能检查。

## 16.7 先运行最小短基线，再做正式重复测量

```bash
LAB_BASE=/home/bty/fbthrift_diag/baseline-$(date +%Y%m%d-%H%M%S)
bash tools/fbthrift-build/run-server1.sh \
  "${LAB_HOST_ARGS[@]}" --stages preflight,run,analyze \
  --suites baseline --scale quick \
  --warmup-ms 1000 --duration-ms 3000 --repeats 1 --output "$LAB_BASE"
```

这一步执行 16.4 展示的 16 个 case，每个预热 1 秒、测量 3 秒、重复 1 次，即 16 个基线进程对；开始前仍自动执行 v2/v3 功能检查。首次目的是检查完整测量链路和配对结果，单轮短窗口不足以支持稳定性能结论。基线关闭请求/响应逐字节校验、应用 observer 和请求采样，保留低频 OS 采集。

只比较相同方法、请求/响应大小、K/C、线程数、CPU/NUMA、窗口和采样设置的组。二进制来自同一 Native build，两端哈希须一致；每端 TCP 与 URMA 的进程 CPU 预算相同，URMA poller 计入预算。输出还必须证明实际 transport 符合计划，不能只看参数中的 `transport` 标签。出现错误、超时、校验失败、传输不符或缺失时延数据时，先定位原因，不把该轮吞吐作为正常成绩。

每轮重启两端进程，测量窗口内复用长连接。QPS 使用窗口内成功完成数；成功时延分布按入选请求统计，包含其中在排空阶段完成的请求。不要用整个进程运行时间重新计算 QPS，具体时间线见 benchmark 说明。

先检查 `$LAB_BASE/workflow-index.json` 中 `v2-comparison` 是否 `passed`，再读 `$LAB_BASE/analysis/v2-comparison.json`；原始两端 JSONL 位于 `$LAB_BASE/results/v2-comparison/<run-id>/server/` 和 `client/`。同时看错误/超时、两端 CPU、时延和 URMA copy/WR/CQE，不能只比较 QPS。

下面仅使用 Python 标准库读取分析结果，先列出每轮状态/参数再看聚合。不要将为历史本机 TCP 结果编写的 `plot_results.py` 用于本轮双机 TCP/URMA 比较；其既有标题与分组方式不代表此处的传输对照：

```bash
python3 - "$LAB_BASE/analysis/v2-comparison.json" <<'PYTHON'
import collections, json, sys
with open(sys.argv[1]) as f:
    data = json.load(f)
print("run status:", dict(collections.Counter(r["status"] for r in data["runs"])))
for run in data["runs"]:
    print("run:", run.get("run_id"), run["status"], run.get("parameters"))
    print("transport:", run.get("transport_validation"),
          "URMA:", run.get("urma_feature_validation"))
    for summary in run.get("roles", {}).get("client", {}).get("summaries", []):
        print("window:", summary.get("window"), "cohort:", summary.get("cohort"))
for group in data["aggregate"]:
    hist = group.get("latency", {})
    quantiles = hist.get("summary", {})
    print(group["parameters"], "QPS=", group["successful_rpc_per_second"],
          "per_run_QPS=", group.get("qps_per_run"), "latency_status=", hist.get("status"),
          "p50_ns=", quantiles.get("p50_ns"), "p99_ns=", quantiles.get("p99_ns"))
PYTHON
```

分位数来自合并后的同布局直方图，不是各轮 P99 的平均值。`None` 或缺失指标表示没有对应可用数据，不能当成零。

最小短基线有效后，用同一批制品和主机配置另开正式结果目录。例如保留同样 16 个 case，预热 2 秒、测量 5 秒、重复 3 次：

```bash
LAB_FORMAL=/home/bty/fbthrift_diag/baseline-repeated-$(date +%Y%m%d-%H%M%S)
bash tools/fbthrift-build/run-server1.sh \
  "${LAB_HOST_ARGS[@]}" --stages preflight,run,analyze \
  --suites baseline --scale quick \
  --warmup-ms 2000 --duration-ms 5000 --repeats 3 --output "$LAB_FORMAL"
python3 -m json.tool "$LAB_FORMAL/status.json"
```

这产生 48 个基线进程对，功能计划仍只执行各自固定次数。它是可复核的重复测量起点，窗口是否足够应看本机结果的稳定性；需要时再延长，保留每轮点和环境记录。读取时把上面的 `$LAB_BASE` 换成 `$LAB_FORMAL`，不要把单轮 bring-up 与正式轮直接混为一份成绩。需要扩大 payload/连接规模时，再以同样参数运行 `--plan-only --scale full` 查看规模；`full` 不会自动扫描全部线程、编解码、轮询和批量设置。

## 16.8 扫描并发和连接数

在同一版本的双机功能已通过后，执行入口额外生成的扫描：

```bash
python3 tools/fbthrift-lab/run.py "$LAB_BASE/v2-plans/concurrency-small.json" \
  --output "$LAB_BASE/concurrency-small-extra"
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
LAB_POOL=/home/bty/fbthrift_diag/pool-$(date +%Y%m%d-%H%M%S)
bash tools/fbthrift-build/run-server1.sh \
  "${LAB_HOST_ARGS[@]}" --stages preflight,run,analyze \
  --suites pool --scale quick --output "$LAB_POOL"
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
LAB_DIAG=/home/bty/fbthrift_diag/app-$(date +%Y%m%d-%H%M%S)
bash tools/fbthrift-build/run-server1.sh \
  "${LAB_HOST_ARGS[@]}" --stages preflight,run,analyze \
  --suites app --scale quick --output "$LAB_DIAG"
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

## 16.11 先回传必要文本，按需复核原件

本机保留完整结果目录与本次 `.build-fbthrift-lab/build-manifest.json`、`completed-build.json`；**保留全量不等于需要整包上传**。首次反馈先给本轮目录、源码提交、阶段/计划状态；成功时附 16.7 的逐组 QPS/时延与实际 transport 检查，失败时附首个错误及对应日志上下文。可在新终端独立执行：

```bash
cd /home/bty/dev_fbthrift
LAB_REVIEW='/填写已经存在的本轮结果目录'
git rev-parse HEAD
python3 - "$LAB_REVIEW" <<'PYTHON'
import json, pathlib, sys
root = pathlib.Path(sys.argv[1])
print("result_directory:", root)
for name in ("status.json", "workflow-index.json"):
    path = root / name
    if not path.is_file():
        print(name, "not_created")
        continue
    data = json.loads(path.read_text())
    print(name, data.get("status"), data.get("error"))
    for stage, detail in data.get("stage_status", {}).items():
        print("stage:", stage, detail)
    for plan in data.get("plans", []):
        if plan.get("selected"):
            print("plan:", plan["id"], plan["status"], plan.get("reason"),
                  "runs:", plan["process_pair_runs"])
PYTHON
```

源码提交须结合该轮 `verified-build.json` 的身份记录解释；运行后更新 checkout 不会改变旧制品所属版本。只有需要复核统计或某项故障而文本不足时，再提供相应 `run.json`、两端 JSONL/stderr 或采集原件；必要时才打包整轮。完整结果结构如下：

```text
<run>/
  status.json, workflow-index.json, invocation.json
  build.log, tcp-functional.log, handshake-functional.log
  peer-deploy.log, peer-preflight.log, <suite-plan>.log
  preflight.json, peer-preflight.json, verified-build.json
  binaries.json, peer-binaries.json, peer-status.json
  peer-report-retrieval.json, peer-*.json.ssh-stderr.log
  peer-*.json.invalid.txt（仅报告格式错误时生成）
  v2-plans/, connection-plans/, analysis/
  results/<suite-plan>/<run-id>/
    run.json, server-host.json, client-host.json, proc.jsonl
    server/server.jsonl, client/client.jsonl
    server/*stderr, client/*stderr, perf/BPF 原件
```

文件按实际执行阶段生成；例如复用构建的运行目录没有本轮 `build.log`。查看失败时，先读 `status.json` 的错误，再读 `workflow-index.json` 的首个 `failed` 计划及其 `reason`；后续 `blocked` 是被前项阻止，不是独立执行结果。对应关系如下：

| 失败位置 | 首先读取 | 下一步 |
| --- | --- | --- |
| `Unowned project directory` | `status.json`、`git status --short` | 这是 URMA 检查之前的目录检查；若旧版仅有 `?? .vscode/`，更新本分支即可。其他源码修改需正常处理，不创建伪造接管标记 |
| 环境/设备检查 | `status.json`、存在时的 `preflight.json`、`urma-devices.txt` | 核对权限、实际 CPU/NUMA、SDK/runtime、设备/EID/CTP 容量 |
| 构建或身份核对 | `build.log`、默认工作目录 `toolchain-check/*.log`、`completed-build.json` | 修复首个编译/链接问题；源码或 SDK 变化后由入口重新构建 |
| 分发或对端检查 | `peer-deploy.log`、`peer-preflight.log`、`peer-status.json`、`peer-report-retrieval.json` | 核对 SSH、专用目录所有权、动态库、两端 SDK 头和二进制哈希 |
| 对端报告 JSON 解析失败 | `peer-report-retrieval.json`、对应的 `peer-*.json.ssh-stderr.log` 和存在时的 `peer-*.json.invalid.txt` | 区分 SSH 命令失败、报告未生成和 stdout 内容无效；旧版本提示污染问题见 16.11.2 |
| 功能/基线运行 | `<suite-plan>.log`、`results/<suite-plan>/<run-id>/run.json`、两端 `*.stderr` 与 JSONL | 核对实际 transport、首个业务/校验错误、关闭结果及设备记录 |
| 分析/诊断采集 | `analysis/<suite-plan>.log`、分析 JSON、原始 profiler stderr | 保留缺测/无效状态，不将零退出码视为完整覆盖 |

如果 server1/agent1 inventory 或 SSH 没通过，就在该阶段停止；不要用 `--local-only` 当作双机验收替代。该模式会走 same-EID loopback，部分 CTP 设备不支持；它既不能证明双机通过，也不能凭其失败认定双机失败。修复后使用新的 `--output`，保留旧目录的状态和首个错误原件。

### 16.11.1 编辑器目录导致入口拒绝

针对上述旧版 `.vscode/` 阻塞，已完成 16.2 配置保存的用户在 server1 直接执行以下重试。外层括号使失败只结束这段命令，不会退出登录终端；`mktemp` 仅创建父目录，入口使用其中尚未存在的 `check` 子目录，避免再次遇到输出目录已存在：

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  git pull --ff-only
  source .fbthrift-lab-results/host-args.sh
  mkdir -p /home/bty/fbthrift_diag
  LAB_RETRY=$(mktemp -d /home/bty/fbthrift_diag/preflight-retry-XXXXXXXX)
  printf 'RESULTS_PATH=%s\n' "$LAB_RETRY/check"
  bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
    --stages preflight --output "$LAB_RETRY/check"
  python3 -m json.tool "$LAB_RETRY/check/status.json"
)
```

看到 `preflight_passed` 后继续 16.3–16.5；如果已经按 16.5 完成构建部署且本次更新了构建工具代码，重新执行 16.5 刷新制品身份。此前 `tcp-intro` 的依赖归档仍可复用。

### 16.11.2 SSH 提示混入 JSON，导致部署后报解析错误

**已确认的现场。** `build-20261021-125133` 完成本机 Native 构建和软件检查后，在读取对端报告时失败；随后 `functional-20261021-125437` 同样在对端检查阶段失败。用户回传的 `peer-preflight.json`、`peer-binaries.json`、`peer-status.json` 均以下列提示开头，JSON 对象在其后：

```text
Warning: Permanently added '76.53.151.40' (ED25519) to the list of known hosts.
Authorized users only. All activities may be monitored and reported.
{
```

旧入口的远端执行函数把 SSH 的 stderr 合入 stdout，随后把合并结果写成报告，再按 JSON 解析，于是报 `Expecting value: line 1 column 1 (char 0)`。当时 `peer-report-retrieval.json` 的 `retrieved` 只表示收到了非空文本，并未验证 JSON，因此不能作为部署验收通过的依据。这次失败发生在双机 RPC 之前，不是应用请求失败，也不是 URMA 数据传输失败。

修复后远端调用禁用伪终端、分开读取 stdout/stderr，报告只接受完整、有效的 JSON 对象；SSH 提示单独保存在 `peer-<报告名>.json.ssh-stderr.log`。stdout 若仍含非 JSON 内容，原文保存在 `peer-<报告名>.json.invalid.txt` 并明确报错，不通过截去提示或寻找第一个 `{` 来掩盖问题。报告缺失、命令非零退出、对端状态异常和二进制哈希不一致仍会阻止测试。不要手改旧 `peer-*.json` 把旧运行变成通过，也无需关闭 SSH 登录提示或修改系统 SSH 配置。

**如何继续。** server1 更新本分支；如果 agent1 的 `/home/bty/dev_fbthrift` 也是 Git checkout，也先在 agent1 更新到相同分支/提交。两台 Git checkout 分别执行：

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  test "$(git branch --show-current)" = dev/urma-two-host-perf-20261021
  git status --short
  git pull --ff-only
  git rev-parse HEAD
)
```

若有未处理源码改动或拉取失败，先保留并处理改动，不强行重置。agent1 若是由部署步骤创建的无 `.git` 目录，不执行此 Git 块，由下面的 deploy 更新工具和制品。两端既有的 SDK、设备和 CPU/NUMA 配置保持使用 16.2 的已保存参数。

在 **server1** 执行下面一段，重新核验、增量构建、分发，然后直接运行双机功能；不需要先重跑单独的 `preflight`，也不需要删除 `.build-fbthrift-lab` 或重新下载四份依赖：

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  source .fbthrift-lab-results/host-args.sh
  mkdir -p /home/bty/fbthrift_diag
  LAB_RETRY=$(mktemp -d /home/bty/fbthrift_diag/ssh-report-retry-XXXXXXXX)
  printf 'RESULTS_PATH=%s\n' "$LAB_RETRY/run"
  bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
    --stages preflight,build,deploy,run,analyze \
    --compiler clang++-17 --c-compiler clang-17 --linker default \
    --suites functional --scale quick --jobs 2 --output "$LAB_RETRY/run"
  python3 -m json.tool "$LAB_RETRY/run/status.json"
)
```

`mktemp` 创建父目录，入口使用尚未存在的 `run` 子目录。组合入口继续使用默认 `.build-fbthrift-lab/build`：构建工具源码已变化，必须由 build 阶段刷新源码/制品身份；不要使用 `--skip-build`，也不要只用 `cmake --build` 代替这一步。未变化的依赖和目标由构建系统增量复用。若 `host-args.sh` 不存在，先执行 16.2 的配置块，无需推测上个终端的变量。

成功时读取 `status.json` 和 `workflow-index.json`：两端检查和分发通过，选中的必需功能计划通过，`two_host_executed=true`；设备容量不足造成的条件场景跳过仍单独记录。随后再按 16.7 跑性能短基线。失败时先回传这次目录及 `status.json` 的 `error`；若仍是报告读取问题，再附 `peer-report-retrieval.json` 和错误指向文件的开头数行即可，无需上传构建目录或日志包。

### 16.11.3 从已有原件重新分析

在有本仓库工具的机器上，对原目录或搬迁后的目录执行：

```bash
bash tools/fbthrift-build/run-server1.sh \
  --stages analyze --results "$LAB_BASE" \
  --output /home/bty/fbthrift_diag/reanalysis-$(date +%Y%m%d-%H%M%S)
```

这一步不连接设备或 SSH、不发 RPC，只从原件重算。输出应为 `analysis_written`；若只有计划没有执行原件，输出 `no_execution_evidence`。分析成功只表示分析文件写出，仍须检查原轮次是否成功、数据覆盖是否足够。

绘图时保留逐轮点、版本与负载。双端 CPU 核时可以分别展示；服务端尚不能用客户端窗口直接归一成严格同窗 CPU/RPC。统计解释见 benchmark 和采集工具说明。

## 16.12 熟悉上述步骤后，合并为一次操作

```bash
LAB_RUN=/home/bty/fbthrift_diag/quick-$(date +%Y%m%d-%H%M%S)
bash tools/fbthrift-build/run-server1.sh \
  "${LAB_HOST_ARGS[@]}" --stages preflight,build,deploy,run,analyze \
  --compiler clang++-17 --c-compiler clang-17 --linker default \
  --suites functional,baseline --scale quick --jobs 2 \
  --warmup-ms 1000 --duration-ms 3000 --repeats 1 --output "$LAB_RUN"
```

它串联同一 Native 构建、分发、双机功能和最小短基线，设置与 16.7 的首轮一致。需要池测试时另加 `pool`，不要在尚未完成最小检查时直接选择 `--suites all`。正式重复测量采用 16.7 后半的参数另开目录。每次 `--output` 都必须是新目录。失败后保留原件，修复原因，再创建下一轮；未执行、跳过与通过分别记录。

历史工程验证记录见 [engineering-status.json](engineering-status.json)。开发机 SSH 超时、FakeProvider 和 native shim 记录不代替目标环境检查；本次用户回传的 ARM64 Native 构建、软件测试及本机 TCP 检查通过，也不代替真实 URMA 数据面验收。本章提供后续可执行步骤，双机 URMA 的功能与性能仍待 server1/agent1 实际执行并回传结果。
