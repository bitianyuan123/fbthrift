# TCP / URMA 性能画像：操作指南

本页用于当前 **server1 / agent1**，除明确标注外，所有命令在 **server1** 执行。比较 TCP、URMA SEND、WRITE_IMM、READ 的负载和系统开销；当前已进入读取现有结果、修复 record 解码、补齐缺项的阶段。

本页只给操作。完整矩阵、分析产物和扩展实验见[全景实验设计](21-performance-panorama.md)，字段、时延边界和工具局限见[分析参考](20-performance-diagnostics-reference.md)。环境恢复及功能验收沿用[双机操作指南](16-two-host-workflow.md)。

**当前从第 0 节继续：操作者已确认 perf-stat 全部采完，record 进展慢且解码失败。** 先读取本轮结果和原件，再补没有执行过的条件；不重新跑已经完成的 stat。第 1 节保留给需要重新构建部署、采集新负载的实验。旧目录 `panorama-NKshIoFd/run` 是改前证据；其 319 项完成情况和 78 条件成绩见[结果分析](22-panorama-results-and-optimization.md)，不能当作本轮计数。

## 0. 从已完成 perf-stat 的阶段继续

以下恢复操作在原工作流停止、对应 RPC 和采样器退出后执行，避免新旧实验重叠。若原工作流被中断，中断项按不完整保留。所有新分析、解码和补采都使用新目录，原始 `run.json`、采样文件、失败状态保持原样。本次补丁只改 Python 工具与文档，不要求重新构建 RPC 二进制。

### 0.1 先读取已采完的 stat、应用与系统数据

更新工具后，重新分析已有目录。这个块不连接测试机、不构建、不启动负载；新 review 目录只放分析结果，原始数据仍在 `LAB_RESULT`。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  git pull --ff-only
  LAB_RESULT=/home/bty/fbthrift_diag/panorama-uh0KtPd9/run
  LAB_REVIEW_PARENT=$(mktemp -d /home/bty/fbthrift_diag/review-XXXXXXXX)
  LAB_REVIEW="$LAB_REVIEW_PARENT/report"
  printf '%s\n' "$LAB_REVIEW" > .fbthrift-lab-results/latest-profile-review-path.txt
  bash tools/fbthrift-build/run-server1.sh \
    --stages analyze --results "$LAB_RESULT" --output "$LAB_REVIEW"
  python3 -B tools/fbthrift-lab/overview_report.py "$LAB_REVIEW"
  python3 -B tools/fbthrift-lab/system_report.py "$LAB_REVIEW" \
    --artifact-root "$LAB_RESULT" --section all --offset 0 --limit 2
  python3 -B tools/fbthrift-lab/profile_report.py \
    "$LAB_RESULT/results/v2-perf-stat" --limit 4
)
```

`--artifact-root` 指定 stat 原件所在的旧目录；不传时工具只在 review 下查找，会显示 missing。`system_report` 最后给出 `next_offset`，后续只改变 offset，读完所有条件。`overview` 核对本轮各层的执行数与缺口；不能由“stat 完成”推断 app/BPF、78 个 record 或池实验也完成。分析成功仅表示报告已生成，不把旧失败轮次改成有效成绩。

先用已有数据填写下表，再确定具体函数或等待机制。当前只收到完成状态与解码故障，没有本轮完整 stat/app/proc 数值，尚不能给出新的瓶颈占比。

| 问题 | 先读已有证据 | record / BPF 要补什么 |
|---|---|---|
| 64 KiB、2 MiB SEND 开销是否随分片增大 | 双端 user/system CPU、指令/周期、实际 WR/CQE/批量、业务字节 | 按 TID 查看 post/poll、RX 重投、Core、IOBuf 的 self 与累计成本 |
| K1→K4 或高并发为何吞吐下降 | 各 TID CPU、调度等待、切换、应用 executor/EVB 排队、在途上限 | EventBase 推进路径；必要时 off-CPU/runqueue 与 syscall，区分睡眠和待调度 |
| busy/adaptive/event 的收益是否用 CPU 换来 | 同条件 QPS/尾延迟、task-clock、双端 CPU、poll/空 poll 计数 | 轮询占用的 on-CPU 路径；事件模式的 wait/唤醒时间另用 BPF |
| CPU/EVB、string/IOBuf 方法为何不同 | processor 编解码阶段、executor 等待与运行、分配/缺页及内存 | 编码、解码、IOBuf 链、拷贝、分配与线程交接函数 |

perf 事件的 running percent、not-counted/not-supported 与两端符号覆盖都需保留；10 秒 perf 不除以 15 秒请求数。URMA 的 socket 流量小不证明设备带宽空闲，通用 cache 事件不等于 DRAM 带宽，off-CPU 也不等于网络等待。具体字段和边界见[参考](20-performance-diagnostics-reference.md)。

### 0.2 只修复已有 perf.data 的解码

本次 `0000-b9d4354ffb` 的 218,644 次测量请求全部成功，两端退出 0，传输与特性验收有效。服务端 `children` 解码耗尽共用的 300 秒预算，`script` 未执行；这是采样后的报告失败。旧实现虽已减少为五条命令，self/children 仍输出零阈值、不限行调用树，随后 script 再展开栈，未解决重复解析的问题。[原始回显摘录与解码清单](validation/20261022-perf-record-decode-failure.json)

下面重读已经回收的服务端原件，无需再次运行 benchmark。保留采样时的二进制、DSO 和 build-ID 缓存，先完成解码再替换被测二进制。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  git pull --ff-only
  LAB_CASE=/home/bty/fbthrift_diag/panorama-uh0KtPd9/run/results/v2-perf-record/0000-b9d4354ffb
  LAB_DECODE_PARENT=$(mktemp -d /home/bty/fbthrift_diag/redecode-XXXXXXXX)
  printf 'DECODE_PATH=%s\n' "$LAB_DECODE_PARENT/server"
  python3 -B tools/fbthrift-lab/decode_profile.py \
    "$LAB_CASE/server/server.perf-record.data" \
    --role server --output "$LAB_DECODE_PARENT/server"
)
```

输出包括逐步骤状态、用时和覆盖检查；`decode-source.json` 保存输入 SHA256、解码器 SHA256、工具版本及原件是否保持不变。原来的 `run.json`、失败记录和 `.data` 不会被改写。返回 0 表示本次报告与采样线程覆盖完成；返回 2 表示仍不完整，按输出中的失败步骤及 stderr 定位，不增加 RPC 超时。符号缺失、unknown 和栈截断仍需单独检查。

默认 `summary` 先读无栈线程清单，再生成平面 self/children 报告，关闭内联函数展开；采样频率、DWARF 栈和原始 `.data` 保持原样。需要调用链文本时，在同一命令中增加 `--detail full` 并换一个新输出目录；需要内联函数展开时再显式加 `--inline`。完整调用链可能更慢，按实际需求选择，不在每一条件默认重复导出。详细语义见[分析参考第 11 节](20-performance-diagnostics-reference.md#11-perf-record-解码与故障恢复)。

客户端原件应在 **agent1** 使用该机采样时的二进制和 DSO 解码：更新该机同一分支的 Python 工具，把输入换为本轮 agent 目录下 `client.perf-record.data`、角色换为 `client`，输出也使用新目录。其原始目录保存在该轮 `client-host.json` 的 `artifact_dir` 字段。不要在 server1 缺少客户端符号库的环境中把“命令退出 0”当作符号正确。

### 0.3 生成未执行项清单，再单独补 record

下面的第一块只读原结果并生成筛选计划，不启动负载。必须使用本轮保存的原计划，保留端点、线程、连接、并发、负载时长、采样频率和设备参数。已生成 plan.json 的结果目录优先使用该文件；尚未启动的层可用 `--plan` 指定本轮 `v2-plans/<layer>.json`。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  LAB_RESULT=/home/bty/fbthrift_diag/panorama-uh0KtPd9/run
  LAB_RECOVERY_PARENT=$(mktemp -d /home/bty/fbthrift_diag/record-recovery-XXXXXXXX)
  LAB_RECOVERY="$LAB_RECOVERY_PARENT/selection"
  python3 -B tools/fbthrift-lab/profile_recovery.py \
    "$LAB_RESULT/results/v2-perf-record" --output "$LAB_RECOVERY"
  printf '%s\n' "$LAB_RECOVERY" > .fbthrift-lab-results/latest-record-recovery-path.txt
)
```

`recovery.json` 区分已采集、需要重解码、未执行和需要人工检查。只有**完全没有 run 记录**的原计划项会进入 `retry-indices.json`；采到原件但解码失败的项走 0.2，业务失败、原件缺失、collector 失败不会被悄悄重跑或算成通过。坏 JSON、重复记录、运行中的项和计划不匹配会阻止生成补采清单。返回的实际数量才是本次待办数，不写死“剩余 77 项”。

确认 0.2 两端解码可用、当前安装的二进制/SDK/设备配置仍与本轮一致后执行第二块。同步两端 Python 采集工具；此处不复制或重建 RPC 二进制。补采使用原计划的 matrix index 和 repeat，不追加功能、control、app 或 stat。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  scp tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  LAB_RECOVERY=$(cat .fbthrift-lab-results/latest-record-recovery-path.txt)
  python3 -B tools/fbthrift-lab/run.py "$LAB_RECOVERY/retry-plan.json" \
    --indices-file "$LAB_RECOVERY/retry-indices.json" \
    --validate-only --output "$LAB_RECOVERY/not-created"
  LAB_CAPTURE_PARENT=$(mktemp -d /home/bty/fbthrift_diag/record-missing-XXXXXXXX)
  python3 -B tools/fbthrift-lab/run.py "$LAB_RECOVERY/retry-plan.json" \
    --indices-file "$LAB_RECOVERY/retry-indices.json" \
    --continue-diagnostics --output "$LAB_CAPTURE_PARENT/results"
  python3 -B tools/fbthrift-lab/profile_report.py "$LAB_CAPTURE_PARENT/results" --limit 4
)
```

若 `retry-indices.json` 是空数组，未执行项为 0，跳过第二块；runner 拒绝空数组，避免意外变成全量执行。新目录中 `selection.json` 保存筛选文件哈希和原始 index，`analysis.json` 是补采本身的分析。控制端结果进入新 `--output`；两端 agent 原件仍在原计划配置的 `artifact_root` 下新增带新 UUID 的独立目录，不覆盖旧 case。`recovery.json.artifact_location_scope` 明确记录这个范围。

旧 review 不会自动纳入补采或离线解码结果；工具也拒绝把带 `selection.json` 的补采目录再次当作原始全计划。核对完成度时同时查看原 recovery、补采结果和重解码 manifest，不反复执行同一旧清单。原有失败状态继续保留。

### 0.4 BPF 单独补采，随后收敛到具体瓶颈

先看 0.1 的覆盖，已经完成的 BPF 不重复。对 syscall 或等待仍缺证据的层，复用 0.3 的两个块，把路径 `v2-perf-record` 改为 `v2-bpf-syscalls` 或 `v2-bpf-offcpu`；若该结果目录从未创建，在生成清单时增加 `--plan "$LAB_RESULT/v2-plans/bpf-syscalls.json"` 或相应 offcpu 文件。每层使用独立的 recovery/capture 新目录，分别运行，不与 record 同时采集。

syscall 用于查看 futex/epoll/ioctl/read/write 等调用及其墙钟；off-CPU 用于切出到切入的等待，只有 `runqueue_attribution=enabled` 时再读其 runqueue 分解。内部 map、空聚合、权限失败都不算“没有等待”。先补原计划缺口；进一步改批量、轮询、线程数、NUMA 或 WRITE/READ 参数时另立实验，保留相同无采样对照并重复至少三次。

这个顺序沿用旧 fbthrift 指南及 Redis 的已验证做法：stat/proc 找线程，应用 PROF 找阶段，record 找 on-CPU 调用路径，BPF 找等待；已有原件优先原机解码。Redis 中小 WR 更快但 CPU/CQE 增加的案例说明，不能仅凭 QPS 或热点百分比决定参数；线程总 CPU 和同条件业务完成量也要一起读。[历史依据与本次验证](validation/20261022-perf-record-recovery.json)

## 1. 需要新一轮全景实验时构建和采集

前提：两机 UB 环境恢复；仓库内 `.fbthrift-lab-results/host-args.sh` 已按[环境配置步骤](16-two-host-workflow.md#1-保存环境配置只做一次)保存。以下完整块可在新终端执行。首次使用新版本包含增量构建和部署，不需清空缓存。

这轮依次执行 31 项功能、54 项池实验，以及 78 条件 × 6 个采集层，共计划 553 组。每组诊断预热 2 秒、测量 15 秒；只计诊断业务时间约 2 小时 13 分钟，另需构建、建链、关闭和解码时间。首次 `--repeats 1` 用于建立覆盖，关键性能结论随后至少重复 3 次。具体负载、采样率及工具窗口见[全景设计](21-performance-panorama.md)。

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

perf-record 流程先停止并回收两端业务结果及原始采样，再解析报告。每端解码默认总预算 300 秒，使用第 0 步说明的 `summary`；运行中会显示原件回收、解码、报告回收阶段及耗时。解码失败记录为诊断不完整，满足业务、传输和清理条件时按上述参数继续后续项；无需手动增加应用超时。已有原件优先单独解码，不重跑整套全景。详细字段见[诊断参考](20-performance-diagnostics-reference.md#11-perf-record-解码与故障恢复)。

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

要查看应用阶段、两端 CPU/内存、perf 事件和 URMA 工作计数，分页读取全部条件。每页最多 2 条件，默认输出上限 64 KiB；按末行 `next_offset` 继续，直到为 `null`：

```bash
cd /home/bty/dev_fbthrift
LAB_RESULT=$(cat .fbthrift-lab-results/latest-profile-run-path.txt)
python3 -B tools/fbthrift-lab/system_report.py "$LAB_RESULT" \
  --section all --offset 0 --limit 2
```

下一页只修改 `--offset` 为上一页返回的值。也可将 `--section` 改为 `app`、`cpu`、`process` 或 `transport`，缩短单页输出；超预算时会停在当前条件，不会跳过它。复核旧轮次时，直接把目录参数替换成 `/home/bty/fbthrift_diag/panorama-NKshIoFd/run`，不需重跑。这个报告仅提取已有数值，不传文件、不写原结果；缺失字段不填零，未实现的冷路径分项、设备计数和栈/BPF仍按下表读取或后续补齐。

| 要看什么 | `RESULTS_PATH` 下的位置 | 判读要点 |
|---|---|---|
| 全部计划、业务结果和采集完整性 | `workflow-index.json`、`status.json` | 分清计划数、完成数、业务失败与采集缺口 |
| 无采样全局成绩 | `analysis/v2-diagnostic-control.json` | 每种条件的 QPS、avg/P99、有效性；各传输横向比较 |
| 应用阶段 | `analysis/v2-app.json` | `roles.*.application_profiles`、队列/编解码/处理/回复、覆盖率 |
| 采样扰动和其他运行分析 | `analysis/v2-perf-stat.json`、`v2-perf-record.json` 等 | 同条件对照采样前后的 QPS、时延和 CPU，不能混成一组正式成绩 |
| RPC 和 URMA 计数 | `results/v2-*/<run_id>/client/client.jsonl`、`server/server.jsonl` | 请求和实际传输、WR/CQE/批量、槽位、内存及关闭；注意计数时间窗 |
| CPU 与微架构基础计数 | 每端 `*.perf-stat.txt` | 值、单位、runtime、running percent、是否支持及复用 |
| CPU 热点和调用栈 | 每端 `*.perf-record.self.txt`、`*.children.txt`、`*.script.txt`、`*.decode.json`、`*.data` | summary 的 script 只含无栈线程清单；full 才导出调用链。按端/线程分析，检查符号、丢样、unknown 和工具告警 |
| syscall、阻塞与调度等待 | 每端 `*.bpf-syscalls.txt`、`*.bpf-offcpu.txt`、`*_profiler.stderr` | 实际聚合、错误、off-CPU/runqueue；内部 map 不算完成证据 |
| 进程/线程和整机 | 每组 `proc.jsonl` | RSS/PSS/HugeTLB、NUMA、CPU、调度、缺页、I/O、网络、IRQ、PSI |
| 环境和采集能力 | 每组 `server-host.json`、`client-host.json` | 制品/库、CPU/NUMA；外部 profiler 轮有 PMU 清单，清单不代表事件已可用 |

外部工具尚未与应用稳态起止精确同步；不能拿 10 秒 perf 计数除以 15 秒 RPC 数，也不能将两机 monotonic 时间直接相减求单向时延。perf 的运行比例不足可能涉及 PMU 复用，保留其已输出缩放值，不再重复缩放。[perf stat 字段说明](https://man7.org/linux/man-pages/man1/perf-stat.1.html)

复测先对比 78 条件各自的 QPS、avg/P99 和采集完整性，重点保留小包/高并发多连接、大包 SEND、WRITE/READ、CPU/EVB 两种执行位置。发现提升后，再按第 3 步重复至少 3 次并检查离散程度、CPU 和内存代价；不能只挑改善的条件，也不能将一次相差几个百分点写成稳定收益。

## 3. 补采、重复与连接池实验

全景首轮完成后，先检查四传输和各条件是否有可比数据、采集缺口及扰动，再决定补采。以下选择都复用第 1 步完整块并创建新目录。

| 目的 | 修改参数 |
|---|---|
| 原计划未执行项补采 | 用第 0.3 节生成 index 清单；已采 record 原件按第 0.2 节重解码 |
| 新实验只选择某个工具 | 保持 `--diagnostic-points overview`，`--suites` 只选该层；入口仍会追加功能门禁和 control |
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
