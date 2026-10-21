# TCP / URMA 性能画像：操作指南

本页用于当前 **server1 / agent1**，所有命令在 **server1** 执行。目标是先认识整体负载：比较 TCP、URMA SEND、WRITE_IMM、READ 在不同消息大小、在途请求、连接数、方法和轮询方式下的表现，同时收集应用、CPU、内存、调度、网络与 IO 证据。**全景画像是默认第一轮；单点诊断用于后续验证假设。**

本页只给操作。完整矩阵、分析产物和扩展实验见[全景实验设计](21-performance-panorama.md)，字段、时延边界和工具局限见[分析参考](20-performance-diagnostics-reference.md)。环境恢复及功能验收沿用[双机操作指南](16-two-host-workflow.md)。

## 1. 更新后运行全景采集

前提：两机 UB 环境恢复；仓库内 `.fbthrift-lab-results/host-args.sh` 已按[环境配置步骤](16-two-host-workflow.md#1-保存环境配置只做一次)保存。以下完整块可在新终端执行。首次使用新版本包含增量构建和部署，不需清空缓存。

这一轮包括 **78 种条件 × 6 层 = 468 组诊断实验**，另有 31 组功能检查和 54 组池生命周期实验，共计划 553 组端点进程对。六层为无采样对照、应用采样、perf stat、perf record、BPF syscall、BPF off-CPU。它们顺序独立运行，不在一个进程中同时叠加全部工具。每组诊断实验预热 2 秒、业务测量 15 秒，外部工具请求采集 10 秒；overview 应用/调度抽样每 100 次一次，需检查低吞吐条件的实际样本数和采样扰动。仅诊断预热加测量的计划时长合计约 **2 小时 13 分钟**，实际还包括建链、关闭、采集准备、解码、池套件、功能检查和构建。池套件额外观察冷/暖连接、复用和资源回收，尚未在其每个冷路径叠加五层 profiler。首轮 `--repeats 1` 建立覆盖及采集质量，不能据此宣称统计稳定。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  source .fbthrift-lab-results/host-args.sh
  git pull --ff-only
  ssh -T -o BatchMode=yes -o ConnectTimeout=10 "$LAB_PEER" \
    'if [ -e /home/bty/dev_fbthrift/.git ]; then git -C /home/bty/dev_fbthrift pull --ff-only; fi'

  mkdir -p /home/bty/fbthrift_diag
  LAB_PARENT=$(mktemp -d /home/bty/fbthrift_diag/panorama-XXXXXXXX)
  LAB_RESULT="$LAB_PARENT/run"
  printf '%s\n' "$LAB_RESULT" > .fbthrift-lab-results/latest-profile-run-path.txt
  printf 'RESULTS_PATH=%s\n' "$LAB_RESULT"

  LAB_RC=0
  bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
    --stages preflight,build,deploy,run,analyze \
    --compiler clang++-17 --c-compiler clang-17 --linker default --jobs 2 \
    --suites pool,app,perf-stat,perf-record,bpf-syscalls,bpf-offcpu \
    --diagnostic-points overview --scale quick --repeats 1 --continue-diagnostics \
    --urma-memory-mode prefer_hugetlb \
    --perf-events 'task-clock,{cycles,instructions},context-switches,cpu-migrations,page-faults' \
    --output "$LAB_RESULT" 2>&1 | tee "$LAB_PARENT/console.log" || LAB_RC=$?
  printf 'WORKFLOW_EXIT=%s\n' "$LAB_RC"
  python3 -B tools/fbthrift-lab/overview_report.py "$LAB_RESULT"
  exit "$LAB_RC"
)
```

预算查看 `workflow-index.json` 的 `campaign_budget`（本次所选套件）；`diagnostic_campaign` 则描述生成的全部六层配方，不能在只选一层时把它的总数当作本次工作量。

若实际设备队列容量不能满足某个大消息条件，入口保留请求条件与跳过原因，跳过不算通过；先完成其他可运行条件，再按报告补测。

`--continue-diagnostics` 只允许在业务和清理正常、诊断采集不完整时继续其他诊断层，保留失败状态，最终不会报告全部通过。业务错误、传输验收失败或清理失败仍停止。这样某个 PMU/BPF 不可用时不会丢掉其他层的全局画像；空结果仍是缺口，不是“零开销”。

`{cycles,instructions}` 必须整体加引号。事件支持性由两端实际 PMU 决定；不要把 `not supported`、`not counted` 当成零，也不要先套用其他架构的原始事件码。入口原样保留事件表达式，未支持项不会被悄悄删除。[perf 事件与分组说明](https://man7.org/linux/man-pages/man1/perf-list.1.html)

同版已构建部署、只补采或重复时，使用同一完整块，跳过两处 `git pull`，把阶段改成 `preflight,run,analyze`。每次保留 `mktemp`。实际内存按两端 `memory_mode` 判读；`prefer_hugetlb` 的回退结果单独归类。程序不修改系统权限、IRQ、大页或其他服务配置。

## 2. 先看全景覆盖，再看原始证据

以下命令可在新终端执行。先提供报告输出即可，无需上传 `perf.data`、完整 JSONL 或压缩包。

```bash
cd /home/bty/dev_fbthrift
LAB_RESULT=$(cat .fbthrift-lab-results/latest-profile-run-path.txt)
python3 -B tools/fbthrift-lab/overview_report.py "$LAB_RESULT"
python3 -B tools/fbthrift-lab/profile_report.py "$LAB_RESULT" --limit 8
```

`overview_report.py` 用于查看全局无采样对照和各层完成/缺口，默认以紧凑列式 JSONL 输出，列名在 `overview_scope` 中说明；加 `--detail` 可展开。它不生成完整的 RPC 阶段分解或硬件瓶颈结论。`profile_report.py` 打印有限诊断样例和每端采集有效性，默认最多 24 KiB，显示遗漏量。**样例有限不等于只采了这些场景；完整轮次保留在结果目录。** 要看某个条件，将第二条命令的目录替换成对应的 `results/<suite>/<run_id>`。

| 要看什么 | `RESULTS_PATH` 下的位置 | 判读要点 |
|---|---|---|
| 全部计划、业务结果和采集完整性 | `workflow-index.json`、`status.json` | 分清计划数、完成数、业务失败与采集缺口 |
| 无采样全局成绩 | `analysis/v2-diagnostic-control.json` | 每种条件的 QPS、avg/P99、有效性；各传输横向比较 |
| 应用阶段 | `analysis/v2-app.json` | `roles.*.application_profiles`、队列/编解码/处理/回复、覆盖率 |
| 采样扰动和其他运行分析 | `analysis/v2-perf-stat.json`、`v2-perf-record.json` 等 | 同条件对照采样前后的 QPS、时延和 CPU，不能混成一组正式成绩 |
| RPC 和 URMA 计数 | `results/v2-*/<run_id>/client/client.jsonl`、`server/server.jsonl` | 请求和实际传输、WR/CQE/批量、槽位、内存及关闭；注意计数时间窗 |
| CPU 与微架构基础计数 | 每端 `*.perf-stat.txt` | 值、单位、runtime、running percent、是否支持及复用 |
| CPU 热点和调用栈 | 每端 `*.perf-record.self.txt`、`*.children.txt`、`*.script.txt`、`*.decode.json`、`*.data` | 按端/线程分析，检查符号、丢样、unknown 和工具告警 |
| syscall、阻塞与调度等待 | 每端 `*.bpf-syscalls.txt`、`*.bpf-offcpu.txt`、`*_profiler.stderr` | 实际聚合、错误、off-CPU/runqueue；内部 map 不算完成证据 |
| 进程/线程和整机 | 每组 `proc.jsonl` | RSS/PSS/HugeTLB、NUMA、CPU、调度、缺页、I/O、网络、IRQ、PSI |
| 环境和采集能力 | 每组 `server-host.json`、`client-host.json` | 制品/库、CPU/NUMA；外部 profiler 轮有 PMU 清单，清单不代表事件已可用 |

外部工具尚未与应用稳态起止精确同步；不能拿 10 秒 perf 计数除以 15 秒 RPC 数，也不能将两机 monotonic 时间直接相减求单向时延。perf 的运行比例不足可能涉及 PMU 复用，保留其已输出缩放值，不再重复缩放。[perf stat 字段说明](https://man7.org/linux/man-pages/man1/perf-stat.1.html)

## 3. 补采、重复与连接池实验

全景首轮完成后，先检查四传输和各条件是否有可比数据、采集缺口及扰动，再决定补采。以下选择都复用第 1 步完整块并创建新目录。

| 目的 | 修改参数 |
|---|---|
| 同一全景负载补某个工具 | 保持 `--diagnostic-points overview`，`--suites` 只选该层 |
| 建立全景重复和波动范围 | 保持全部套件与 overview，把 `--repeats` 改成 `3`；资源及运行时间约按比例增加 |
| 对某个已有基线点验证假设 | `--diagnostic-points 64:1`、`65536:4` 或 `baseline`，保留需要的层及自动对照 |
| 单独补测冷/暖连接和资源池 | 主命令已经包含 pool；仅补测时用下方命令，生命周期和稳态仍分别分析 |

`C=inflight` 是**整个客户端的在途请求上限**，`K=connections` 是连接数；例如 C16/K4 不是每连接 16、总共 64。`baseline` 诊断集合为 64 B/64 KiB × C1/C4、均 K1。全景条件及后续压力扩展见[矩阵](21-performance-panorama.md#2-本轮已自动生成的全景矩阵)。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  source .fbthrift-lab-results/host-args.sh
  mkdir -p /home/bty/fbthrift_diag
  LAB_PARENT=$(mktemp -d /home/bty/fbthrift_diag/pool-profile-XXXXXXXX)
  LAB_RESULT="$LAB_PARENT/run"
  printf 'RESULTS_PATH=%s\n' "$LAB_RESULT"
  bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
    --stages preflight,run,analyze --suites pool --scale quick \
    --urma-memory-mode prefer_hugetlb \
    --output "$LAB_RESULT" 2>&1 | tee "$LAB_PARENT/console.log"
  python3 -m json.tool "$LAB_RESULT/status.json"
)
```

主命令已经执行 pool；上面的独立块仅在补测或更改池配置后使用。pool 现有套件观察私有资源/进程池、首轮/同进程后续轮、prepared/prewarm、注册/导入与缓存复用、关闭和回收；详情见[池实验说明](16-two-host-reference.md#性能判读与扩展测试)。它目前不是六层 profiler 的完整冷路径套件，也尚未输出 alloc/prefault、create、register、import/bind 的完整分项耗时。先获取全景及池生命周期证据，再按[待补工程项](20-performance-diagnostics-reference.md#9-当前缺口与最小工程增补计划)完善这些明确缺口。
