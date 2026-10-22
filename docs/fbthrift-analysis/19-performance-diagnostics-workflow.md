# TCP / URMA 性能画像：操作指南

本页用于当前 **server1 / agent1**，除明确标注外，所有命令在 **server1** 执行。比较 TCP、URMA SEND、WRITE_IMM、READ 的负载和系统开销；当前已进入读取现有结果、修复 record 解码、补齐缺项的阶段。

本页只给操作。完整矩阵、分析产物和扩展实验见[全景实验设计](21-performance-panorama.md)，字段、时延边界和工具局限见[分析参考](20-performance-diagnostics-reference.md)。环境恢复及功能验收沿用[双机操作指南](16-two-host-workflow.md)。

**当前从第 0.1 节读取已有数值，正在正常推进的 record 补采继续运行。** [10 月 22 日回显](../../tmp_log/20261022/1123-001)确认本轮 78 项 stat 已完成；5 项旧 record 有原件待重解码，73 项未执行条件已进入补采。日志截至 **11:22:40** 已显示其中 4 项完成、两端解码有效，这只是当时的快照，不能写成 73 项或全景全部完成。不要为修正报告路径而停止、重启这轮健康补采，也不重新跑 stat。第 1 节保留给新的实验。旧目录 `panorama-NKshIoFd/run` 是改前证据，其 319 项完成情况见[结果分析](22-panorama-results-and-optimization.md)，不能当作本轮计数。

## 0. 从已完成 perf-stat 的阶段继续

读取已有 review 和查看补采进度可以立即执行。离线重解码、新建补采或重新分析，等当前采集退出后再执行，避免竞争测量资源。原工作流中断后遗留的 `status=running` 只是保存状态，不证明进程仍在运行；实际活性按第 0.3 节核对。所有新分析、解码和补采使用新目录，原始 `run.json`、采样文件和失败状态保留。本次只更新 Python 工具与文档，无需重建 RPC 二进制。

### 0.1 先读取已采完的 stat、应用与系统数据

当前分析已经写在 `/home/bty/fbthrift_diag/review-fTNhvKCJ/report`，原件在 `/home/bty/fbthrift_diag/panorama-uh0KtPd9/run`，无需再次分析或采样。此前指南有两个操作错误：`overview` 报告缺项返回 2，在 `set -e` 下提前结束，后面的 system/stat 未执行；第 2 节又把读取目录指回没有新分析的原始目录，所以显示 0 conditions。下面明确区分两个目录，并保留、显示 overview 返回码；只有 0/2 继续读取数值，其他异常退出。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  git pull --ff-only
  LAB_RESULT=/home/bty/fbthrift_diag/panorama-uh0KtPd9/run
  LAB_REVIEW=/home/bty/fbthrift_diag/review-fTNhvKCJ/report
  test -f "$LAB_REVIEW/workflow-index.json"
  test -d "$LAB_REVIEW/analysis"
  printf '%s\n' "$LAB_REVIEW" > .fbthrift-lab-results/latest-profile-review-path.txt
  printf '%s\n' "$LAB_RESULT" > .fbthrift-lab-results/latest-profile-artifact-path.txt
  LAB_OVERVIEW_RC=0
  python3 -B tools/fbthrift-lab/overview_report.py "$LAB_REVIEW" || LAB_OVERVIEW_RC=$?
  printf 'OVERVIEW_EXIT=%s\n' "$LAB_OVERVIEW_RC"
  case "$LAB_OVERVIEW_RC" in 0|2) ;; *) exit "$LAB_OVERVIEW_RC" ;; esac
  LAB_EXPORT_PARENT=$(mktemp -d /home/bty/fbthrift_diag/system-review-XXXXXXXX)
  printf 'SYSTEM_REPORT=%s\n' "$LAB_EXPORT_PARENT/system-all.jsonl"
  LAB_EXPORT_RC=0
  python3 -B tools/fbthrift-lab/system_report.py "$LAB_REVIEW" \
    --artifact-root "$LAB_RESULT" --section all \
    --output "$LAB_EXPORT_PARENT/system-all.jsonl" || LAB_EXPORT_RC=$?
  printf 'SYSTEM_EXPORT_EXIT=%s\n' "$LAB_EXPORT_RC"
  LAB_PROFILE_RC=0
  python3 -B tools/fbthrift-lab/profile_report.py \
    "$LAB_RESULT/results/v2-perf-stat" --limit 4 || LAB_PROFILE_RC=$?
  printf 'PROFILE_REPORT_EXIT=%s\n' "$LAB_PROFILE_RC"
  if [ "$LAB_EXPORT_RC" -ne 0 ]; then exit "$LAB_EXPORT_RC"; fi
  exit "$LAB_PROFILE_RC"
)
```

`system-all.jsonl` 一次保存全部已有条件的数值，可回传或直接审阅；终端只打印有界的导出摘要。输出文件必须不存在，`mktemp` 只创建父目录。`--artifact-root` 指定 stat 原件根目录；分析仍从 `LAB_REVIEW/analysis` 读取，不传时会错误地在 review 下寻找原件。需要终端查看 1–2 条件时，去掉 `--output`，加 `--offset 0 --limit 2`。overview 的 2 表示报告仍有缺口，继续导出数值不等于全景通过。

仅当原始结果新增且需要重建分析时，等采集结束后执行下面的可选块，再按第 2 节读取。它只生成新分析，不采样、不复制原件；两个路径一起保存，避免混用。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  LAB_RESULT=/home/bty/fbthrift_diag/panorama-uh0KtPd9/run
  LAB_REVIEW_PARENT=$(mktemp -d /home/bty/fbthrift_diag/review-XXXXXXXX)
  LAB_REVIEW="$LAB_REVIEW_PARENT/report"
  bash tools/fbthrift-build/run-server1.sh \
    --stages analyze --results "$LAB_RESULT" --output "$LAB_REVIEW"
  printf '%s\n' "$LAB_REVIEW" > .fbthrift-lab-results/latest-profile-review-path.txt
  printf '%s\n' "$LAB_RESULT" > .fbthrift-lab-results/latest-profile-artifact-path.txt
  printf 'REVIEW_PATH=%s\nARTIFACT_ROOT=%s\n' "$LAB_REVIEW" "$LAB_RESULT"
)
```

先用完整导出的 stat/app/proc 数值填写下表，再确定具体函数或等待机制。当前回显的 overview 给出了覆盖和部分业务成绩，尚未展示这些完整系统数值，不能据此给出新的瓶颈占比。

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

下面是**尚未启动补采时**的启动块；本次日志已有 4 项成功，当前这一轮继续运行，不重复执行。新开补采前确认 0.2 两端解码可用，二进制/SDK/设备配置仍与原轮次一致，再同步两端 Python 工具。此处不复制或重建 RPC 二进制，使用原计划的 matrix index 和 repeat，不追加功能、control、app 或 stat。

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
  LAB_CAPTURE="$LAB_CAPTURE_PARENT/results"
  printf '%s\n' "$LAB_CAPTURE" > .fbthrift-lab-results/latest-record-capture-path.txt
  printf 'CAPTURE_PATH=%s\nCAPTURE_LOG=%s\n' "$LAB_CAPTURE" "$LAB_CAPTURE_PARENT/console.log"
  set +e
  python3 -B tools/fbthrift-lab/run.py "$LAB_RECOVERY/retry-plan.json" \
    --indices-file "$LAB_RECOVERY/retry-indices.json" \
    --continue-diagnostics --output "$LAB_CAPTURE" 2>&1 | tee "$LAB_CAPTURE_PARENT/console.log"
  LAB_PIPE_STATUS=("${PIPESTATUS[@]}")
  set -e
  LAB_RUNNER_RC=${LAB_PIPE_STATUS[0]}
  LAB_TEE_RC=${LAB_PIPE_STATUS[1]}
  printf 'RUNNER_EXIT=%s\nTEE_EXIT=%s\n' "$LAB_RUNNER_RC" "$LAB_TEE_RC"
  LAB_STATUS_RC=0
  printf 'RUNNER_EXIT=%s\nTEE_EXIT=%s\n' "$LAB_RUNNER_RC" "$LAB_TEE_RC" \
    > "$LAB_CAPTURE_PARENT/exit-status.txt" || LAB_STATUS_RC=$?
  LAB_REPORT_RC=0
  python3 -B tools/fbthrift-lab/profile_report.py "$LAB_CAPTURE" --limit 4 || LAB_REPORT_RC=$?
  printf 'PROFILE_REPORT_EXIT=%s\n' "$LAB_REPORT_RC"
  if [ "$LAB_RUNNER_RC" -ne 0 ]; then exit "$LAB_RUNNER_RC"; fi
  if [ "$LAB_TEE_RC" -ne 0 ]; then exit "$LAB_TEE_RC"; fi
  if [ "$LAB_STATUS_RC" -ne 0 ]; then exit "$LAB_STATUS_RC"; fi
  exit "$LAB_REPORT_RC"
)
```

管道结束后立即保存 `PIPESTATUS`，分别记录 runner 和日志写入状态；即使 runner 返回非零，仍显示已有报告，最后保留其非零退出码。`--continue-diagnostics` 不会将失败变成通过。

若 `retry-indices.json` 是空数组，未执行项为 0，跳过第二块；runner 拒绝空数组，避免意外变成全量执行。新目录中 `selection.json` 保存筛选文件哈希和原始 index，`analysis.json` 是补采本身的分析。控制端结果进入新 `--output`；两端 agent 原件仍在原计划配置的 `artifact_root` 下新增带新 UUID 的独立目录，不覆盖旧 case。`recovery.json.artifact_location_scope` 明确记录这个范围。

旧 review 不会自动纳入补采或离线解码结果；工具也拒绝把带 `selection.json` 的补采目录再次当作原始全计划。核对完成度时同时查看原 recovery、补采结果和重解码 manifest，不反复执行同一旧清单。原有失败状态继续保留。

另开终端只读查看当前补采。路径 marker 存在时核对其 selection 身份；旧启动块没保存 marker 时，扫描 `record-missing-*/results/selection.json`，仅接受 plan 和 indices 原始字节 SHA256 都匹配的唯一目录。因此 runner 已退出也能找到结果；多个匹配会列出路径并停止，不按时间猜测。下面不写 marker，也不启动、停止任何任务。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  LAB_RECOVERY=$(cat .fbthrift-lab-results/latest-record-recovery-path.txt)
  LAB_CAPTURE=$(python3 -B - "$LAB_RECOVERY" <<'PY'
from pathlib import Path
import hashlib, json, sys
recovery = Path(sys.argv[1])
expected = {key: hashlib.sha256((recovery / name).read_bytes()).hexdigest()
            for key, name in [('plan_sha256', 'retry-plan.json'),
                              ('selection_sha256', 'retry-indices.json')]}
marker = Path('.fbthrift-lab-results/latest-record-capture-path.txt')
if marker.exists():
    candidates = [Path(marker.read_text().strip()).resolve()]
else:
    candidates = sorted(path.parent.resolve() for path in
        Path('/home/bty/fbthrift_diag').glob('record-missing-*/results/selection.json'))
matches = set()
for root in candidates:
    try:
        saved = json.loads((root / 'selection.json').read_text())
        if all(saved.get(key) == value for key, value in expected.items()):
            matches.add(str(root))
    except (OSError, ValueError, AttributeError):
        continue
if len(matches) != 1:
    print(json.dumps(dict(matching_captures=sorted(matches), marker_present=marker.exists())), file=sys.stderr)
    raise SystemExit('No unique identity-matched capture; verify original --output. Do not restart it.')
print(matches.pop())
PY
)
  printf 'CAPTURE_PATH=%s\n' "$LAB_CAPTURE"
  python3 -B - "$LAB_CAPTURE" <<'PY'
from collections import Counter
from pathlib import Path
import json, sys
root = Path(sys.argv[1]).resolve()
live = []
for process in Path('/proc').glob('[0-9]*'):
    try:
        args = process.joinpath('cmdline').read_bytes().decode().split('\0')
        if '--output' in args and any(Path(a).name == 'run.py' for a in args):
            if Path(args[args.index('--output') + 1]).resolve() == root:
                live.append(int(process.name))
    except (OSError, UnicodeError, IndexError):
        continue
counts, latest, unreadable = Counter(), None, 0
for path in root.glob('*/run.json'):
    try:
        row = json.loads(path.read_text())
        counts[row.get('status', 'unknown')] += 1
        item = dict(run_id=row.get('run_id'), status=row.get('status'),
                    mtime_ns=path.stat().st_mtime_ns, phases=row.get('diagnostic_phases', {}))
        if latest is None or item['mtime_ns'] > latest['mtime_ns']:
            latest = item
    except (OSError, ValueError):
        unreadable += 1
print(json.dumps(dict(capture=str(root), live_runner_pids=live, saved_run_states=dict(counts),
                      latest=latest, unreadable_run_files=unreadable), ensure_ascii=False))
PY
  if [ -f "$LAB_CAPTURE/../console.log" ]; then tail -n 12 "$LAB_CAPTURE/../console.log"; fi
  if [ -f "$LAB_CAPTURE/../exit-status.txt" ]; then cat "$LAB_CAPTURE/../exit-status.txt"; fi
)
```

间隔 15–30 秒重新查看，比较最新 run、阶段、耗时和日志是否推进。进程存在只证明仍在运行；保存文件中的 `running` 不证明进程活着。读取恰逢文件更新时可出现 `unreadable_run_files`，稍后复读，不直接判定文件损坏。没有活进程且有 `exit-status.txt` 时按实际退出码判断；旧启动方式没有该文件时结合原终端退出结果，不能只凭最后一个保存状态补判完成。当前日志显示解码约 1 秒并连续完成，继续等待即可，不因这次报告修正停掉重跑。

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
  printf '%s\n' "$LAB_RESULT" > .fbthrift-lab-results/latest-profile-review-path.txt
  printf '%s\n' "$LAB_RESULT" > .fbthrift-lab-results/latest-profile-artifact-path.txt
  printf 'RESULTS_PATH=%s\n' "$LAB_RESULT"

  set +e
  bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
    --stages preflight,build,deploy,run,analyze \
    --compiler clang++-17 --c-compiler clang-17 --linker default --jobs 2 \
    --suites pool,app,perf-stat,perf-record,bpf-syscalls,bpf-offcpu \
    --diagnostic-points overview --scale quick --repeats 1 --continue-diagnostics \
    --urma-memory-mode prefer_hugetlb \
    --perf-events 'task-clock,{cycles,instructions},context-switches,cpu-migrations,page-faults' \
    --output "$LAB_RESULT" 2>&1 | tee "$LAB_PARENT/console.log"
  LAB_PIPE_STATUS=("${PIPESTATUS[@]}")
  set -e
  LAB_WORKFLOW_RC=${LAB_PIPE_STATUS[0]}
  LAB_TEE_RC=${LAB_PIPE_STATUS[1]}
  printf 'WORKFLOW_EXIT=%s\nTEE_EXIT=%s\n' "$LAB_WORKFLOW_RC" "$LAB_TEE_RC"
  LAB_OVERVIEW_RC=0
  python3 -B tools/fbthrift-lab/overview_report.py "$LAB_RESULT" || LAB_OVERVIEW_RC=$?
  printf 'OVERVIEW_EXIT=%s\n' "$LAB_OVERVIEW_RC"
  if [ "$LAB_WORKFLOW_RC" -ne 0 ]; then exit "$LAB_WORKFLOW_RC"; fi
  if [ "$LAB_TEE_RC" -ne 0 ]; then exit "$LAB_TEE_RC"; fi
  case "$LAB_OVERVIEW_RC" in 0|2) ;; *) exit "$LAB_OVERVIEW_RC" ;; esac
)
```

预算查看 `workflow-index.json` 的 `campaign_budget`（本次所选套件）；`diagnostic_campaign` 则描述生成的全部六层配方，不能在只选一层时把它的总数当作本次工作量。

若实际设备队列容量不能满足某个大消息条件，入口保留请求条件与跳过原因，跳过不算通过；先完成其他可运行条件，再按报告补测。

`--continue-diagnostics` 只允许在业务和清理正常、诊断采集不完整时继续其他诊断层，保留失败状态，最终不会报告全部通过。业务错误、传输验收失败或清理失败仍停止。这样某个 PMU/BPF 不可用时不会丢掉其他层的全局画像；空结果仍是缺口，不是“零开销”。

perf-record 流程先停止并回收两端业务结果及原始采样，再解析报告。每端解码默认总预算 300 秒，使用第 0 步说明的 `summary`；运行中会显示原件回收、解码、报告回收阶段及耗时。解码失败记录为诊断不完整，满足业务、传输和清理条件时按上述参数继续后续项；无需手动增加应用超时。已有原件优先单独解码，不重跑整套全景。详细字段见[诊断参考](20-performance-diagnostics-reference.md#11-perf-record-解码与故障恢复)。

`{cycles,instructions}` 必须整体加引号。事件支持性由两端实际 PMU 决定；不要把 `not supported`、`not counted` 当成零，也不要先套用其他架构的原始事件码。入口原样保留事件表达式，未支持项不会被悄悄删除。[perf 事件与分组说明](https://man7.org/linux/man-pages/man1/perf-list.1.html)

同版已构建部署、只补采或重复时，使用同一完整块，跳过两处 `git pull`，把阶段改成 `preflight,run,analyze`。每次保留 `mktemp`。实际内存按两端 `memory_mode` 判读；`prefer_hugetlb` 的回退结果单独归类。程序不修改系统权限、IRQ、大页或其他服务配置。

## 2. 先看全景覆盖，再看原始证据

以下命令在完成第 0.1 节后可直接在新终端执行：`LAB_REVIEW` 是分析目录，`LAB_RESULT` 是原件根目录，二者可以不同。新全景实验的第 1 节则把二者保存为同一个目录。不要只读 `latest-profile-run-path.txt` 后把旧原件目录当作新的分析目录。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  LAB_REVIEW=$(cat .fbthrift-lab-results/latest-profile-review-path.txt)
  LAB_RESULT=$(cat .fbthrift-lab-results/latest-profile-artifact-path.txt)
  test -d "$LAB_REVIEW/analysis"
  printf 'REVIEW_PATH=%s\nARTIFACT_ROOT=%s\n' "$LAB_REVIEW" "$LAB_RESULT"
  LAB_OVERVIEW_RC=0
  python3 -B tools/fbthrift-lab/overview_report.py "$LAB_REVIEW" || LAB_OVERVIEW_RC=$?
  printf 'OVERVIEW_EXIT=%s\n' "$LAB_OVERVIEW_RC"
  case "$LAB_OVERVIEW_RC" in 0|2) ;; *) exit "$LAB_OVERVIEW_RC" ;; esac
  LAB_EXPORT_PARENT=$(mktemp -d /home/bty/fbthrift_diag/system-review-XXXXXXXX)
  printf 'SYSTEM_REPORT=%s\n' "$LAB_EXPORT_PARENT/system-all.jsonl"
  LAB_EXPORT_RC=0
  python3 -B tools/fbthrift-lab/system_report.py "$LAB_REVIEW" \
    --artifact-root "$LAB_RESULT" --section all \
    --output "$LAB_EXPORT_PARENT/system-all.jsonl" || LAB_EXPORT_RC=$?
  printf 'SYSTEM_EXPORT_EXIT=%s\n' "$LAB_EXPORT_RC"
  LAB_PROFILE_RC=0
  python3 -B tools/fbthrift-lab/profile_report.py "$LAB_RESULT" --limit 8 || LAB_PROFILE_RC=$?
  printf 'PROFILE_REPORT_EXIT=%s\n' "$LAB_PROFILE_RC"
  if [ "$LAB_EXPORT_RC" -ne 0 ]; then exit "$LAB_EXPORT_RC"; fi
  exit "$LAB_PROFILE_RC"
)
```

`overview_report.py` 查看全局无采样对照和各层完成/缺口，返回 2 保留缺口状态。`system-all.jsonl` 保存当前 review 全部条件的应用阶段、CPU/内存、perf 事件和传输数值，可直接回传审阅；不必手动翻 39 页，也无需上传 perf.data 或原始完整 JSONL。终端 `export_summary.export_complete` 只表示导出读完，并不表示全部采集成功；导出模式不要再加 `--limit`、`--max-bytes` 或非零 offset。`profile_report.py` 仍从原件根目录读取有限诊断样例，默认最多 24 KiB；显示的遗漏量不等于未采集。查看单个条件时，把它的输入改为 `$LAB_RESULT/results/<suite>/<run_id>`。

如果只想在终端核对少量条件，使用分页模式。下面显示前 2 条件，默认最多 64 KiB；下一页使用末行 `next_offset`，直到为 `null`：

```bash
cd /home/bty/dev_fbthrift
LAB_REVIEW=$(cat .fbthrift-lab-results/latest-profile-review-path.txt)
LAB_RESULT=$(cat .fbthrift-lab-results/latest-profile-artifact-path.txt)
python3 -B tools/fbthrift-lab/system_report.py "$LAB_REVIEW" \
  --artifact-root "$LAB_RESULT" --section all --offset 0 --limit 2
```

下一页只改 offset；也可将 `--section` 改为 `app`、`cpu`、`process` 或 `transport`。超预算时保留当前条件，不能把未打印的条件当作完成。复核其他轮次时同时核对其分析根和原件根；若分析与原件在同一目录，二者填同一路径。报告只提取已有数值，不改原始数据；缺失字段不填零。导出也保留线程数量及截断说明，必要时调整 `--thread-limit`。

| 要看什么 | 位置（analysis 在 `LAB_REVIEW`，results 在 `LAB_RESULT`） | 判读要点 |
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
  set +e
  bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
    --stages preflight,run,analyze --suites pool --scale quick \
    --urma-memory-mode prefer_hugetlb \
    --output "$LAB_RESULT" 2>&1 | tee "$LAB_PARENT/console.log"
  LAB_PIPE_STATUS=("${PIPESTATUS[@]}")
  set -e
  LAB_WORKFLOW_RC=${LAB_PIPE_STATUS[0]}
  LAB_TEE_RC=${LAB_PIPE_STATUS[1]}
  printf 'WORKFLOW_EXIT=%s\nTEE_EXIT=%s\n' "$LAB_WORKFLOW_RC" "$LAB_TEE_RC"
  LAB_REPORT_RC=0
  python3 -m json.tool "$LAB_RESULT/status.json" || LAB_REPORT_RC=$?
  if [ "$LAB_WORKFLOW_RC" -ne 0 ]; then exit "$LAB_WORKFLOW_RC"; fi
  if [ "$LAB_TEE_RC" -ne 0 ]; then exit "$LAB_TEE_RC"; fi
  exit "$LAB_REPORT_RC"
)
```

主命令已经执行 pool；上面的独立块仅在补测或更改池配置后使用。pool 现有套件观察私有资源/进程池、首轮/同进程后续轮、prepared/prewarm、注册/导入与缓存复用、关闭和回收；详情见[池实验说明](16-two-host-reference.md#性能判读与扩展测试)。它目前不是六层 profiler 的完整冷路径套件，也尚未输出 alloc/prefault、create、register、import/bind 的完整分项耗时。先获取全景及池生命周期证据，再按[待补工程项](20-performance-diagnostics-reference.md#9-当前缺口与最小工程增补计划)完善这些明确缺口。
