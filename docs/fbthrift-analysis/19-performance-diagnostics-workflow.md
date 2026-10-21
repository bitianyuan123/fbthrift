# TCP / URMA 性能诊断：操作指南

本页用于当前 server1 / agent1，所有命令在 **server1** 执行。已有双机功能通过结果后，用本页定位性能差异；正式 QPS/时延重复测量仍使用[双机操作指南第 3 步](16-two-host-workflow.md#3-运行-tcp--urma-性能对照)。本页不要求先阅读原理；阶段定义、覆盖缺口和优化方法见[诊断设计与分析参考](20-performance-diagnostics-reference.md)。

本次先分析 **请求/响应各 64 KiB、1 条连接、4 个在途请求**：上一轮 SEND 吞吐低于 TCP，而 WRITE_IMM/READ 更高。先采应用阶段和 CPU/系统计数，再决定是否需要热点栈或等待分析。

## 1. 更新后执行第一轮诊断

前提只有两项：两机 UB 环境已经恢复；仓库内 `.fbthrift-lab-results/host-args.sh` 已按[环境配置步骤](16-two-host-workflow.md#1-保存环境配置只做一次)保存。下面是完整块，可直接在新终端运行。本轮更改了 Python 工具和制品输入清单，首次使用新版本执行包含 `build,deploy` 的完整阶段；这是增量构建，不需要清空缓存。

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
  LAB_PARENT=$(mktemp -d /home/bty/fbthrift_diag/profile-XXXXXXXX)
  LAB_RESULT="$LAB_PARENT/run"
  printf '%s\n' "$LAB_RESULT" > .fbthrift-lab-results/latest-profile-run-path.txt
  printf 'RESULTS_PATH=%s\n' "$LAB_RESULT"

  bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
    --stages preflight,build,deploy,run,analyze \
    --compiler clang++-17 --c-compiler clang-17 --linker default --jobs 2 \
    --suites app,perf-stat --diagnostic-points 65536:4 --repeats 1 \
    --urma-memory-mode prefer_hugetlb \
    --perf-events 'task-clock,{cycles,instructions},context-switches,cpu-migrations,page-faults' \
    --output "$LAB_RESULT" 2>&1 | tee "$LAB_PARENT/console.log"
  python3 -m json.tool "$LAB_RESULT/status.json"
)
```

它顺序运行：功能检查 → 无采样对照 → 应用采样 → perf stat。每层均为 TCP、SEND、WRITE_IMM、READ **4 组相同负载**，诊断对照及两层诊断共 12 组，另加功能检查。每组预热 2 秒、测量 15 秒；外部工具请求采集 10 秒，应用抽样默认每 1000 次一次。应用采样和 perf 不同时打开。内存采用与此前一致的 `prefer_hugetlb`，比较时还要检查实际页模式。

这一步只指定两端共用的基础事件。`{cycles,instructions}` 必须整体加引号；支持性由目标 PMU 决定。若出现 `not supported`、`not counted` 或权限错误，先看第 2 步摘要，保留失败原件；不能把缺失事件记为 0，也不需要重跑已经通过的应用采样。确认可用事件后改 `--perf-events`，单独重跑 `--suites perf-stat`。[perf 事件组与可用事件说明](https://man7.org/linux/man-pages/man1/perf-list.1.html)

同版已构建部署、仅换采集方式时，重用此块，将 `--stages` 改成 `preflight,run,analyze`，跳过两处 `git pull`；每次保留 `mktemp`，不要复用旧结果目录。程序不会改系统权限、IRQ、大页或其他服务配置。

## 2. 查看结果，先回传小摘要

```bash
cd /home/bty/dev_fbthrift
LAB_RESULT=$(cat .fbthrift-lab-results/latest-profile-run-path.txt)
python3 -B - "$LAB_RESULT" <<'PY'
from pathlib import Path
import json, sys
b = Path(sys.argv[1])
print('RESULTS_PATH', b)
for name in ('status.json', 'workflow-index.json'):
    p = b / name
    if not p.is_file():
        print(name, 'not_created'); continue
    v = json.loads(p.read_text())
    print(name, v.get('status'), v.get('error'))
    for item in v.get('plans', []):
        if item.get('selected'):
            print('PLAN', item['id'], item['status'], item.get('reason'),
                  'capture=', item.get('capture', {}).get('status'))
PY
python3 -B tools/fbthrift-lab/profile_report.py "$LAB_RESULT" --limit 8
```

先提供上述输出即可，无需上传 `perf.data`、完整 JSONL 或压缩包。脚本只读本地文件，默认最多 24 KiB，结尾说明遗漏量；`missing`、`incomplete`、没有诊断轮次都不能解释为“没有性能成本”。它打印每端的工具退出状态、应用记录数量，以及 perf stat 的事件值、单位、运行时间和运行比例。运行比例不足表示可能有 PMU 复用，报告保留 perf 已输出的缩放值，不再重复缩放，不计算跨窗口的 cycles/RPC。[perf stat 输出字段](https://man7.org/linux/man-pages/man1/perf-stat.1.html)

如果业务轮次 `completed`、传输验收有效，但 `capture=incomplete`，先处理采集权限、格式、缺失样本等问题；这与业务传输失败是不同结论。BPF 只有内部线程 map，或没有实际调用/等待聚合时，不会算采集完成；空结果也不能证明没有等待。

完整文件保留在：

| 内容 | `RESULTS_PATH` 下的位置 | 先看什么 |
|---|---|---|
| 实际计划、通过状态、采集完整性 | `workflow-index.json` | 对照与每种诊断是否分别完成；功能完成不等于 profiler 完整 |
| 对照成绩 | `analysis/v2-diagnostic-control.json` | 同长度、同负载无采样 QPS/时延 |
| 应用阶段、CPU 时间界限 | `analysis/v2-app.json` | `roles.*.application_profiles`、阶段分布、覆盖率；`application_window_cpu_bounds` 可能只有部分界限 |
| 其他采集轮次的运行分析 | `analysis/v2-perf-stat.json` 等 | 传输验收、负载和实际内存；其 QPS 用于检查采集影响 |
| 原始业务/传输计数 | `results/v2-*/<run_id>/client/client.jsonl`、`server/server.jsonl` | 请求、阶段和 transport_summary；后者是连接生命周期 |
| perf stat | 同上各端 `client.perf-stat.txt`、`server.perf-stat.txt` | 指令、周期、task-clock、切换、缺页；保留单位和运行比例 |
| perf record | 各端 `*.perf-record.self.txt`、`*.children.txt`、`*.script.txt`、`*.decode.json`、`*.data` | self 热点、调用者、线程、未知符号、工具告警与丢失样本 |
| BPF | 各端 `*.bpf-syscalls.txt`、`*.bpf-offcpu.txt`、`*_profiler.stderr` | syscall、off-CPU/runqueue 分布，是否实际附着、是否丢失 |
| 进程/线程及整机资源 | 每组 `proc.jsonl` | RSS/PSS/HugeTLB、CPU、调度、缺页、I/O、网络、IRQ、PSI；整机数据不能全部归属本应用 |
| 环境、PMU 清单、库与制品 | 每组 `server-host.json`、`client-host.json` | CPU/NUMA、运行库；PMU 清单在外部 profiler 轮采集，清单存在不代表事件已可计数 |

查看比较值可复用双机指南第 4 步的脚本，把 `analysis/v2-comparison.json` 改成 `analysis/v2-diagnostic-control.json` 或指定诊断层。不要混合两层的平均值。新版分析器根据有效计划中的采集配置、应用开关和测量时长分组，即使输入多个目录也分别保留。

**窗口限制：**外部 profiler 在客户端进程启动后等候预热时长再附加，应用预热却在建链完成后开始，且附着还有开销。所以采集区间尚未精确与 RPC 稳态窗口对齐。应用记录/`/proc` 有各自时间戳；不能拿 10 秒 perf 计数除以 15 秒 RPC 数，也不能把两台机器的单调时钟直接相减。新摘要不将这一限制包装成“稳态完整采集”。

## 3. 根据现象选择下一层

在第 1 步命令块中修改下表两项即可，仍创建新目录。只选择需要的一层；不要首先运行全量 profiler 矩阵。

| 想回答的问题 | `--suites` | `--diagnostic-points` |
|---|---|---|
| 当前 64 KiB/C4 慢在何处 | `app,perf-stat` | `65536:4` |
| 哪个函数/线程消耗 CPU | `perf-record` | `65536:4` |
| futex/epoll 等调用与等待是否突出 | `bpf-syscalls` | `65536:4` |
| CPU 不忙但延迟高，是否被抢占/等待调度 | `bpf-offcpu` | `65536:4` |
| 小包低并发延迟对照 | 相应诊断层 | `64:1` |
| 四个已有基线点的系统比较 | 相应诊断层 | `baseline` |

`baseline` 在这里是 **诊断点集合**：64 B/64 KiB × 在途 1/4，每点仍包含四种传输；不是打开全部套件。也可写 `64:1,65536:4`。本入口目前只接受上述已验证的四种负载点，连接数为 1。更多连接/负载、开环、CPU/EVB、池和轮询扩展使用现有生成计划，具体选择和资源预算见[参考文档](20-performance-diagnostics-reference.md)。

同一个命令可以选择多个 suite，执行时顺序运行独立进程；功能检查和无采样诊断对照在该命令内各执行一次。两个点每层 8 组，四个点每层 16 组；首轮 `--repeats 1` 用于核查采集质量，确认有效后再重复 3 次。每个命令都会再次执行功能检查，避免将失效环境的结果作为性能证据。

## 4. 建链、内存注册和池另做实验

建链占比不能由 15 秒稳态的热点图回答。使用[连接池操作说明](16-two-host-reference.md#性能判读与扩展测试)中的 `--suites pool`，比较 TCP 与三种 URMA 的私有资源/进程池、首轮/后续轮、prepared 开关，保存 setup、close、注册/导入和池命中记录。它的生命周期速率包含业务和停顿，不是纯建链速率。

当前工程已有端到端建链/关闭及池资源计数，**尚未实现** alloc/预触页、context/queue、register、import/bind 的完整分项耗时；外部 profiler 的当前附着时机也不能保证覆盖首建链。若结果确认建链是主要瓶颈，下一步补冷路径分段计时和预热成本，再定位 SDK 或内存分配。逐 WR 软件 post→CQE 计时同样属于待扩展项，应默认关闭、固定容量抽样，不能冒称已有硬件时延数据。详细覆盖表与工程顺序见[参考文档](20-performance-diagnostics-reference.md)。
