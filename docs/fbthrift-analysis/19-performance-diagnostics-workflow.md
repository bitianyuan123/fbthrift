# 性能采集、打印与下一步操作

**首版已按“带已知缺陷”完成定版；本版没有必须继续执行的负载或补印。**
[1325分析62](62-20261027-ab-final-baseline.md)确认恢复成功、15control＋2app及所需打印完整。
最后候选吞吐+16.40%、平均RTT−11.14%，但P99+22.37%超过原定5%上限，按既定规则选择AA。
原严格性能目标仍未通过，已知缺陷保留；不新增候选、不继续扫描预算。

<a id="ab-finalized"></a>
## AB. 定版交付与只读核验

开发者手工构建、双机运行、perf/应用采样和终端打印见[65章](65-developer-performance-manual.md)；
性能解释与模块接入导航见[63章](63-baseline-performance-and-document-map.md)。它们是后续研究参考，不重开本版采集。

交付入口：[最终清单](baselines/fbthrift-urma-rpc-v1-final.json)、[AA不可变性能快照](baselines/fbthrift-urma-rpc-v1-known-defects.json)、
[最终分析](62-20261027-ab-final-baseline.md)、[可复算校验](validation/20261027-ab-delivery/README.md)。

```python
release_status = "complete"
release_quality = "known_defects"
selected_artifact = "AA"       # 1235原制品和原性能值
strict_performance_accepted = False
remaining_candidates = 0
required_new_capture_pairs = 0
```

可在工程目录运行下面的**可选只读核验**，只读取仓库中的日志、快照和交付清单，不连接设备、不执行RPC：

```bash
python3 -B docs/fbthrift-analysis/validation/20261027-ab-delivery/check.py --check
```

选定AA制品server SHA为`353e45756a82359474f6a63867733a6d53562c3da79bb249b3ba46b8b3331b96`，
client为`05486757b6d4f3f3cc49d8ee3c20b73cd7448bf33b0f5a2936dffd681360e45f`。
已校验备份分别位于两端机器：

```text
server1: /home/bty/fbthrift_diag/urma-aa-final-A45TJUZ4/fallback/server/fbthrift_transport_lab_server
agent1:  /home/bty/fbthrift_diag/urma-aa-final-A45TJUZ4/fallback/client/fbthrift_transport_lab_client
```

最后判定没有替换安装目录。最新观测安装的是新候选server `a81ac922…`、client `47bfa860…`，
不是已选AA的SHA。清单记录两者，不能把“选择AA”写成“已回滚AA”。当前源码包含显式预算1实验选项，
默认16保持；重新构建当前源码也不自动产生AA原二进制，构建身份与保存制品分别记录。

1325第59行的stdout预算省略已由60–69行续页补全；末尾control/app/补充摘要与最终判定均完整。
不要因历史第一页`complete=false`再启动采集。全量perf/BPF、TCP EVB单次低值原因、其他负载和剩余CPU细分
均不再作为本版交付前置；相关限制已经登记。后续若开展新性能研究，需使用新的实验目标和独立结果目录。

以下AA.R及更早脚本仅保留为历史；当前结果已经完成，不需要再执行这些采集入口。

<a id="aa-analysis-recovery"></a>
## AA.R 历史恢复步骤（已完成，不再执行）

最新附件根目录`/home/bty/fbthrift_diag/urma-aa-final-A45TJUZ4`。停止原因是离线分析器没有展开嵌套的按端预算要求，
不是实测性能失败。详见[61.7](61-20261027-aa-baseline-closeout.md#aa-analysis-repair)。
本次只更新Python工具，不构建或部署二进制，不重跑31标准功能和5字节。

恢复工具先确认只有已知的模板分析错误，再从保存的原件重算五组字节结果，核对31功能身份、旧参考合同和原件哈希。
原始失败索引/分析及修后副本保存在`dispatch-limit/recovery-nested-requirements/`；原始run/JSONL不修改。
仅在五组全部有效、15control没有任何启动痕迹时继续。真实错误、身份变化、部分执行或原件缺失均停止并打印原因。
已完成时再次执行只核验/打印，不重跑；失败的control/app不会自动重试。

在server1更新工程后，可直接运行仓库脚本（与下面展开内容相同）：

```bash
cd /home/bty/dev_fbthrift
git pull --ff-only
bash tools/fbthrift-lab/recover-aa-final.sh
```

[恢复入口源码](../../tools/fbthrift-lab/recover-aa-final.sh)。以下是完整执行内容，便于审阅，不需要再复制执行一遍：

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  python3 -B - <<'PY_AAR_IDLE'
from pathlib import Path
import sys, fcntl
sys.path.insert(0, 'tools/fbthrift-lab')
if __import__('next_step').active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('本工程采集仍在执行；结束后继续，不能重复启动')
with open('.fbthrift-lab-results/sdk-baseline.lock', 'a') as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('SDK实验仍在执行；结束后继续')
PY_AAR_IDLE
  git pull --ff-only
  export LAB_AA_ROOT=/home/bty/fbthrift_diag/urma-aa-final-A45TJUZ4
  if python3 -B tools/fbthrift-lab/dispatch_recovery.py \
      "$LAB_AA_ROOT/dispatch-limit" --execute-pending --max-pages 4; then
    printf '%s\n' '原15control已完成并核验；下面仅接续同一候选的2组app或打印已有app。'
  else
    printf '%s\n' '恢复或对照证据不完整：保留AA已知缺陷基线；不自动回滚安装文件，不重采。按上方具体原因或只读打印命令处理。' >&2
    exit 2
  fi
  python3 -B - <<'PY_AAR_FINISH'
from pathlib import Path
import json, os, sys
sys.path.insert(0, 'tools/fbthrift-lab')
import convergence_workflow as w
import convergence_supplement as supplement
import closeout_decision
from report_guidance import emit_guidance, diagnostic_action
root = Path(os.environ['LAB_AA_ROOT']).resolve()
control, app = root / 'dispatch-limit', root / 'app-dispatch'
def stop(reason):
    print(json.dumps({'event':'aa_closeout_stopped','status':'incomplete',
        'error':str(reason)[:500], 'decision':'freeze_AA_known_defects',
        'strict_performance_accepted':False,'additional_candidates':0},ensure_ascii=False),flush=True)
    emit_guidance('同一次候选尚未形成完整结论；保留AA，不重采', 'unknown',
        [{'section':'closeout','summary_complete':False,'evidence_errors':1}],
        [diagnostic_action(control, '只读核查最后对照。'),
         diagnostic_action(app, '只读核查app；若尚未创建，文件不存在是预期。')])
    return 2
try:
    _, control_index = w.validated_reference(control)
    if app.exists():
        saved = w.load(app / 'workflow-index.json')
        if (saved.get('convergence_phase') != 'app' or saved.get('capture_status') != 'completed'
                or saved.get('functional_gate', {}).get('binary_requirements') !=
                   control_index['functional_gate']['binary_requirements']):
            raise ValueError('已有app未完成或身份不同；保留原件，不重跑')
        code = w.main(['--print-existing', str(app), '--max-pages', '4'])
    else:
        code = w.main(['--phase', 'app', '--point', 'capacity-c64', '--output', str(app),
            '--reference-control', str(control), '--arm', 'gather8-spin8us-turn1-evb',
            '--arm', 'gather8-spin8us-turn1-evb-dispatch1', '--execute', '--max-pages', '4'])
    if code:
        raise RuntimeError('app采集或打印返回' + str(code) + '；按工具只读提示处理')
    code = supplement.main([str(root), '--app-directory', str(app), '--section', 'app',
        '--section', 'app-cpu', '--thread-limit', '4', '--max-pages', '4'])
    if code:
        raise RuntimeError('app摘要返回' + str(code) + '；只读续印，不重采')
    code = closeout_decision.main([str(control), '--app-reference', str(app)])
except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as error:
    code = stop(error)
raise SystemExit(code)
PY_AAR_FINISH
)
```

剩余17对的预热＋业务时长合计289秒，另加进程启停/读取原件等时间；每个阶段runner＋分析上限7200秒。
输出含恢复前后逐run状态、保留原件信息、control性能/CPU及app阶段，最后仍执行AA.1的固定选优规则。
有缺页执行工具给出的只读续印；无游标且证据错误不能靠重跑掩盖。原严格性能验收仍不通过。

只想重分析而暂不运行剩余负载，可用同工具的`--repair-only`；这是默认行为。
工具不会自动回滚二进制：当前安装的是新制品，旧AA副本仍分别在两端`fallback/server`、`fallback/client`。

以下AA初始脚本保留为执行历史；当前根目录不要再从这里构建或创建新一轮。

<a id="aa-final-dispatch"></a>
## AA. 一次执行：保存回退制品、增量构建、定点对照、打印结论

已存在的AA参考：`/home/bty/fbthrift_diag/urma-y-descriptors-KhMDXjbJ/reply-retest`。
新代码默认派发预算仍16，候选仅server显式1、client16；Core CQ预算、spin、SG和线协议均不改。
本轮不采record/BPF，不扫描其他参数。新制品标准功能31＋字节5＋control15＋app2，共53对。
其中20对control/字节与2对app的预热/业务合计292.5秒；另有建链/退出、标准功能、增量构建和部署时间。
每个convergence阶段runner＋分析上限7200秒，清理另30秒；构建入口上限2小时并保留日志，不无限等待。

以下脚本可整体执行。首次生成的根目录记录在`latest-urma-aa-root.txt`；再次执行使用同一目录，
已完成步骤只读校验/打印，失败或中断停止，不删除原件或启动下一候选。构建前按SHA备份两端已测AA二进制。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  python3 -B - <<'PY_AA_IDLE'
from pathlib import Path
import sys, fcntl
sys.path.insert(0, 'tools/fbthrift-lab')
if __import__('next_step').active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('本工程采集仍在执行；结束后继续，不能重复启动')
with open('.fbthrift-lab-results/sdk-baseline.lock', 'a') as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('SDK实验仍在执行；结束后继续')
PY_AA_IDLE
  git pull --ff-only
  timeout 120s scp -q tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  if test -f .fbthrift-lab-results/latest-urma-aa-root.txt; then
    LAB_AA_ROOT=$(cat .fbthrift-lab-results/latest-urma-aa-root.txt)
  else
    LAB_AA_ROOT=$(mktemp -d /home/bty/fbthrift_diag/urma-aa-final-XXXXXXXX)
    printf '%s\n' "$LAB_AA_ROOT" > .fbthrift-lab-results/latest-urma-aa-root.txt
  fi
  export LAB_AA_ROOT LAB_PEER
  printf 'URMA_AA_ROOT=%s\n' "$LAB_AA_ROOT"
  python3 -B - <<'PY_AA_BACKUP'
from pathlib import Path
import hashlib, json, os, shlex, subprocess, sys
sys.path.insert(0, 'tools/fbthrift-lab')
import convergence_workflow as w
root = Path(os.environ['LAB_AA_ROOT']).resolve()
reference = Path('/home/bty/fbthrift_diag/urma-y-descriptors-KhMDXjbJ/reply-retest')
_, index = w.validated_reference(reference)
requirements = index['functional_gate']['binary_requirements']
code = '''from pathlib import Path
import hashlib,json,os,shutil,sys
source,dest,expected=map(str,sys.argv[1:])
source,dest=Path(source),Path(dest)
def sha(p):
    h=hashlib.sha256()
    with p.open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''): h.update(b)
    return h.hexdigest()
if dest.exists():
    if sha(dest)!=expected: raise SystemExit('已有回退副本SHA错误，停止')
else:
    if sha(source)!=expected: raise SystemExit('安装制品已改变且无匹配AA备份，停止；不要覆盖原件')
    dest.parent.mkdir(parents=True,exist_ok=True)
    temporary=dest.with_suffix('.copying')
    with temporary.open('xb') as out, source.open('rb') as inp: shutil.copyfileobj(inp,out)
    shutil.copystat(source,temporary)
    if sha(temporary)!=expected: raise SystemExit('回退复制校验失败，保留文件诊断')
    os.replace(temporary,dest)
print(json.dumps({'event':'aa_fallback_binary','path':str(dest),'sha256':expected,'status':'verified'}),flush=True)
'''
for role in ('server', 'client'):
    for source, expected in requirements[role].items():
        dest = root / 'fallback' / role / Path(source).name
        argv = ['python3', '-B', '-c', code, source, str(dest), expected]
        if role == 'client':
            argv = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', os.environ['LAB_PEER'], shlex.join(argv)]
        subprocess.run(argv, check=True, timeout=120)
PY_AA_BACKUP
  if ! test -e "$LAB_AA_ROOT/functional"; then
    if test -e "$LAB_AA_ROOT/build-functional.log"; then
      tail -n 60 "$LAB_AA_ROOT/build-functional.log"
      printf '%s\n' '已有构建失败日志，停止并保留AA基线；不自动再次构建。' >&2
      exit 2
    fi
    if timeout --signal=TERM --kill-after=30s 7200s \
        bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
        --stages preflight,build,deploy,run,analyze \
        --compiler clang++-17 --c-compiler clang-17 --linker default --jobs 8 \
        --suites functional --scale quick --repeats 1 --urma-memory-mode prefer_hugetlb \
        --urma-shared-poll-timer 1 --output "$LAB_AA_ROOT/functional" \
        >"$LAB_AA_ROOT/build-functional.log" 2>&1; then
      printf '%s\n' '增量构建、部署和31标准功能入口完成；下面校验原件并打印身份。'
    else
      tail -n 80 "$LAB_AA_ROOT/build-functional.log"
      printf '%s\n' '构建或功能未完成，停止并保留AA回退；先确认进程退出，不覆盖目录重跑。' >&2
      exit 2
    fi
  fi
  python3 -B - <<'PY_AA_CAPTURE'
from pathlib import Path
import json, os, sys
sys.path.insert(0, 'tools/fbthrift-lab')
import convergence_workflow as w
import convergence_supplement as supplement
import closeout_decision
from report_guidance import emit_guidance, diagnostic_action
root = Path(os.environ['LAB_AA_ROOT']).resolve()
fallback = Path('/home/bty/fbthrift_diag/urma-y-descriptors-KhMDXjbJ/reply-retest')
try:
    gate = w.functional_gate(root / 'functional')
    w.assert_gate_unchanged(gate)
    print(json.dumps({'event':'aa_functional_identity','runs':gate['runs'],
        'binary_requirements':gate['binary_requirements']},ensure_ascii=False),flush=True)
    for phase, output, arguments in [
        ('dispatch-limit', root / 'dispatch-limit', ['--reference-control', str(fallback),
            '--gate-workflow', str(root / 'functional')]),
        ('app', root / 'app-dispatch', ['--reference-control', str(root / 'dispatch-limit'),
            '--arm', 'gather8-spin8us-turn1-evb', '--arm', 'gather8-spin8us-turn1-evb-dispatch1'])]:
        if output.exists():
            saved = w.load(output / 'workflow-index.json')
            if (saved.get('convergence_phase') != phase or saved.get('capture_status') != 'completed'
                    or saved.get('functional_gate', {}).get('binary_requirements') != gate['binary_requirements']):
                raise ValueError(str(output) + ': 已有结果未完成或身份不同；保留原件，冻结AA回退，不重复执行')
            code = w.main(['--print-existing', str(output), '--max-pages', '4'])
        else:
            code = w.main(['--phase', phase, '--point', 'capacity-c64', '--output', str(output),
                           '--max-pages', '4', '--execute', *arguments])
        if code:
            raise SystemExit(code)  # 先执行工具输出的只读续印/诊断；重进本脚本不会重跑completed阶段。
    code = supplement.main([str(root), '--app-directory', str(root / 'app-dispatch'),
        '--section', 'app', '--section', 'app-cpu', '--thread-limit', '4', '--max-pages', '4'])
    if code:
        raise SystemExit(code)
    raise SystemExit(closeout_decision.main([str(root / 'dispatch-limit'),
        '--app-reference', str(root / 'app-dispatch')]))
except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as error:
    print(json.dumps({'event':'aa_closeout_stopped','status':'incomplete','error':str(error)[:500],
        'decision':'freeze_AA_known_defects','next_capture':'none'},ensure_ascii=False),flush=True)
    emit_guidance('最后候选未完成；保留AA，不新增实验', 'unknown',
        [{'section':'closeout','summary_complete':False,'evidence_errors':1}],
        [diagnostic_action(root / 'functional', '核查功能原件。'),
         diagnostic_action(root / 'dispatch-limit', '核查最后对照，只有打印缺页可以续印。')])
    raise SystemExit(2)
PY_AA_CAPTURE
)
```

### AA.1 运行结束即作一次选择

`closeout_decision`只读验证原件，最多打印32KiB JSON及中文解释，不会再次启动负载。
提升条件预先固定：EVB候选相对同制品16的三重复中位QPS至少+5%、平均RTT至少−5%，
client CPU/RPC不回退超过3%、P99不回退超过5%；三次配对QPS均增且RTT均降，
不能有两次及以上maxRTT达到对照2倍。另须功能/实际配置/资源合同有效，server候选有非零派发且
`poll_timer_dispatches == poll_timer_dispatch_clock_reuses`，client保持16。
app两组须完整且同制品，用于解释提交前变化；app好看不能覆盖control回退。

这些是**本次候选选优规则**，不是“已无URMA瓶颈”的验收豁免，也不是统计显著性保证。
通过只推荐C64/K4/64B短EVB这个实测范围；CPU方法、其他包长/连接数不自动改为1。
未命中、结果冲突、提升不足、失败或环境不可用：保留AA固定版本并登记缺陷，本版停止优化。
后续基础研究、SDK波动、短连接/mesh及大包扩展不再作为本次带缺陷基线的新增前置条件。

### AA.2 输出不足时如何操作

metrics/CPU/app摘要在各自预算内连续打印，末尾分别给`summary_complete`、省略和错误。
有下一游标时直接执行打印出来的完整只读命令，再重新进入本节脚本；已完成阶段不会重采。
缺原件、质量错误、失败采集会明确标为不完整并给诊断命令；不要用重跑成功任务掩盖缺项。
保留stdout和stderr。无结束状态行不能判断完整。本轮不要求原始record、完整线程树或全量旧日志。

下面Z及更早章节仅保留历史，不再作为当前执行入口。

<a id="z-retest-and-printing"></a>
## Z. 当前下一步：仅执行尚未运行的16对，或打印已有结果

1156中的现有根目录是`/home/bty/fbthrift_diag/urma-y-descriptors-KhMDXjbJ`。
以下脚本只更新Python工具；先从31功能原件验证并打印两端SHA，再接续`reply-retest`。
若目录已存在，只核对状态并打印，绝不覆盖结果或重新运行RPC；若曾失败/中断，停止并输出只读诊断。
不再次执行Y.0创建根目录，也不执行Y.2构建。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  python3 -B - <<'PY_Z_IDLE'
from pathlib import Path
import sys, fcntl
sys.path.insert(0, 'tools/fbthrift-lab')
if __import__('next_step').active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('本工程采集仍在执行；结束后再更新工具，不能重复启动')
with open('.fbthrift-lab-results/sdk-baseline.lock', 'a') as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('SDK实验仍在执行；结束后继续')
PY_Z_IDLE
  git pull --ff-only
  timeout 120s scp -q tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  python3 -B - <<'PY_Z_CONTINUE'
from pathlib import Path
import json, sys
sys.path.insert(0, 'tools/fbthrift-lab')
import convergence_workflow as w
from report_guidance import emit_guidance, diagnostic_action
root = Path('/home/bty/fbthrift_diag/urma-y-descriptors-KhMDXjbJ')
reference = Path('/home/bty/fbthrift_diag/urma-x-causal-6BJDK7ra/reply-c64')
gate_root, output = root / 'functional', root / 'reply-retest'
try:
    gate = w.functional_gate(gate_root)
    w.assert_gate_unchanged(gate)
    print(json.dumps({'event': 'z_functional_identity', 'status': gate['status'],
        'runs': gate['runs'], 'root': str(gate_root),
        'binary_requirements': gate['binary_requirements'],
        'scope': '从31功能原件核验；本步骤不重跑功能、不把旧SHA当新SHA'}, ensure_ascii=False), flush=True)
    _, old = w.validated_reference(reference)
    if any(gate['binary_requirements'][role] == old['functional_gate']['binary_requirements'][role]
           for role in ('server', 'client')):
        raise ValueError('至少一端仍是旧a8cb二进制；不能作为描述符修改候选。先核查构建/部署身份，不自动重建')
    if output.exists():
        index = w.load(output / 'workflow-index.json')
        if index.get('convergence_phase') != 'reply-retest' or index.get('capture_status') != 'completed':
            emit_guidance('候选对照尚未完成，保留已有目录', index.get('capture_status', 'unknown'),
                [{'section': 'reply-retest', 'summary_complete': False, 'evidence_errors': 1}],
                [diagnostic_action(output, '检查已有任务和原件；不删除目录或重复运行负载。')])
            raise SystemExit(2)
        _, saved = w.validated_reference(output)
        if (saved['functional_gate']['root'] != str(gate_root)
                or saved['functional_gate']['binary_requirements'] != gate['binary_requirements']
                or saved['retest_reference']['root'] != str(reference)):
            raise ValueError('已有reply-retest不属于本次门禁/旧参考，停止')
        print('# 已有16对完成；只读打印已有业务、CPU和内存摘要。', flush=True)
        raise SystemExit(w.print_results(output, max_bytes=65536, max_pages=4))
    raise SystemExit(w.main(['--phase', 'reply-retest', '--reference-control', str(reference),
        '--gate-workflow', str(gate_root), '--point', 'capacity-c64',
        '--output', str(output), '--max-pages', '4', '--execute']))
except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as error:
    print(json.dumps({'event': 'z_continue_error', 'status': 'incomplete',
        'error': str(error)[:500]}, ensure_ascii=False), flush=True)
    emit_guidance('门禁或候选原件无法验证', 'unknown',
        [{'section': 'identity_or_retest', 'summary_complete': False, 'evidence_errors': 1}],
        [diagnostic_action(gate_root, '只读检查31功能原件；不重建或重跑已通过任务。'),
         diagnostic_action(output, '只读检查候选对照是否已创建、执行或失败。')])
    raise SystemExit(2)
PY_Z_CONTINUE
)
```

新采集为4对字节校验＋12次control，名义预热/业务206.8秒；runner＋分析上限7200秒，超时清理另30秒。
默认15秒打印进度。业务最多4×64KiB，CPU/内存最多4×32KiB；原始逐RPC、所有符号/线程表不自动倾倒。
末尾完整性说明单独限32KiB，另打印中文说明和完整命令；不计入上述数据页预算。
如摘要未能在上限内打完，终端同时输出明确的`summary_complete=false`、实际游标和**完整可复制的只读命令**；
执行输出的命令即可，不再手工替换X/Y根目录或猜offset。每条命令独立执行，返回2后先读提示。

### Z.1 怎样判断打印完整

- `capture_status`：任务是否实际执行完成。打印完成不能覆盖采集失败。
- `summary_complete`：本次选定的业务/CPU/profile摘要是否打印完；缺页给出续印命令。
- `detail_omissions`：Top限制省略的线程/符号/调用边数量，不能写成“全部明细完整”。
- `evidence_errors`：缺原件、解析问题、空调用栈等证据问题；与分页分开。能只读恢复的给出诊断命令；
  无法从现有原件恢复的明确说明，不伪造补采成功或自动重跑成功负载。

输出保留JSON供分析，中文说明与可复制脚本也打印到前台。不要加`2>/dev/null`，不要只保存stdout而丢弃说明。
没有末尾状态行表示本次终端回传没有证明结束；不能凭看到部分数据判断完整。

1156的旧C256 caller补印已有4191/4191样本头，perf解码成功，但476样本为空栈。
它是栈证据不完整，不是打印缺页；同一文件重复打印不能补回缺失的链。本轮不要求重录此旧场景。
本次EVB record的self/children摘要已完整，Top之外的细节保持显式省略，需要具体函数再定点读取。

### Z.2 已完成目录不能用作新的构建输出

1156第二次构建使用同一`functional`目录，入口在创建目录时拒绝；原31功能原件仍在。
但shell的`> build-functional.log`发生在入口启动前，已可能覆盖第一次外层构建日志。
后续新构建必须先检查目录/日志不存在，再重定向；本次直接执行Z，不再次构建。
旧31概要未打印新二进制SHA，Z脚本会补充验证/打印身份，并用该身份约束16对新运行。

<a id="y-evb-and-descriptors"></a>
## Y. 历史步骤：1156已完成4对EVB和31功能，当前执行Z

执行顺序：Y.0更新工具并只读打印一端caller → Y.1保持a8cb二进制采EVB的2app＋2record →
Y.2环境空闲时重建描述符池候选，31标准功能＋4字节校验＋12control＝47对。
两阶段各自保存制品身份：Y.1旧制品不含内存优化，Y.2新制品不能沿用旧功能门禁。
实际内存、CPU、吞吐和尾部各自报告，不从描述符减少推导CPU必然改善。

### Y.0 只读补一端现有record，更新工具不构建

1055已保存旧应用ELF，不再复制一次。以下在server1执行；确认其他人的测试也已停止，
本脚本只能识别本工程runner和SDK锁。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  python3 -B - <<'PY_Y_IDLE'
from pathlib import Path
import sys, fcntl
sys.path.insert(0, 'tools/fbthrift-lab')
if __import__('next_step').active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('采集仍在执行；结束且环境空闲后更新')
with open('.fbthrift-lab-results/sdk-baseline.lock', 'a') as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('SDK实验仍在执行；结束后更新')
PY_Y_IDLE
  git pull --ff-only
  timeout 120s scp -q tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  LAB_Y_ROOT=$(mktemp -d /home/bty/fbthrift_diag/urma-y-descriptors-XXXXXXXX)
  printf '%s\n' "$LAB_Y_ROOT" > .fbthrift-lab-results/latest-urma-y-root.txt
  printf 'URMA_Y_ROOT=%s\n' "$LAB_Y_ROOT"
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  LAB_Y_OLD=/home/bty/fbthrift_diag/urma-x-causal-6BJDK7ra
  python3 -B tools/fbthrift-lab/profile_focus.py "$LAB_Y_OLD/record-c256" \
    --run-id 0001-fa88f14d3b --role client --timeout-seconds 45 \
    --buildid-cache "$LAB_Y_OLD/elf/debug" \
    --symbol-contains urmalab --symbol-contains SharedPollTimer \
    --symbol-contains clock_gettime --symbol-contains timerfd \
    --symbol-contains malloc --top-addresses 8 --top-callers 12 --max-bytes 32768
)
```

只解码该URMA client原件，45秒共用预算、最多32KiB；初始读取和收尾可略超预算。
返回2先看坏栈分类和身份，保留partial；它不表示1055采集失败，也不要求重录。
专用缓存保存了应用ELF，未证明包含vDSO；未知地址可能仍保留，不反复执行直到强行complete。
Y.0与Y.1独立，准备和路径保存成功后，即使focus为partial也可继续Y.1。

### Y.1 旧制品C64 EVB：2app＋2record

先app，不构建。参考为1055完成的`reply-c64`，每对按旧SHA核验已安装文件。
如果已经部署新制品，身份校验会停止；不要跳过它或把新结果加入旧对照。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  LAB_Y_ROOT=$(cat .fbthrift-lab-results/latest-urma-y-root.txt)
  python3 -B tools/fbthrift-lab/convergence_workflow.py \
    --phase app --reference-control /home/bty/fbthrift_diag/urma-x-causal-6BJDK7ra/reply-c64 \
    --point capacity-c64 --arm tcp-evb --arm gather8-spin8us-turn1-evb \
    --output "$LAB_Y_ROOT/app-evb" --execute
)
```

采集完成后只读补应用/线程/CPU。若仅分页返回2，续印缺页，不重跑app。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  LAB_Y_ROOT=$(cat .fbthrift-lab-results/latest-urma-y-root.txt)
  python3 -B tools/fbthrift-lab/convergence_supplement.py "$LAB_Y_ROOT" \
    --app-directory "$LAB_Y_ROOT/app-evb" \
    --section app --section app-threads --section app-cpu --thread-limit 4
)
```

确认app `capture_status=completed`且环境空闲后，单独执行record。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  LAB_Y_ROOT=$(cat .fbthrift-lab-results/latest-urma-y-root.txt)
  python3 -B tools/fbthrift-lab/convergence_workflow.py \
    --phase perf-record --reference-control /home/bty/fbthrift_diag/urma-x-causal-6BJDK7ra/reply-c64 \
    --point capacity-c64 --arm tcp-evb --arm gather8-spin8us-turn1-evb \
    --record-frequency 499 --output "$LAB_Y_ROOT/record-evb" --execute
)
```

两对app、两对record各名义34秒预热＋业务；每对record请求10秒采样，每端解码预算60秒。
每phase runner/分析预算7200秒、15秒进度、超时清理另30秒；不是预计要运行两小时。
打印每类最多两页，应用补印每节2×32KiB，record默认紧凑Top与全self汇总；不追加BPF。
需要回答：EVB后回复交接是否消失、写入队/flush与完成等待是否成为主要项，
以及URMA client的timer/poll/时钟/分配成本是否仍明显。CPU方法C256的热点不能替代这些结果。

### Y.2 新制品：总Part/lease池的功能、内存与CPU复验

只在Y.1采集完成、资源空闲后执行。Core对象布局改变，独立SDK升为0.3.0/ABI3，C++消费者须重建。
旧record和ELF原件保留；增量构建复用Folly/URMA依赖，
不在线重下载依赖。构建RPC库、Core/adapter、生成代码与benchmark，并双端部署。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  python3 -B - <<'PY_Y_BUILD_IDLE'
from pathlib import Path
import sys, fcntl
sys.path.insert(0, 'tools/fbthrift-lab')
if __import__('next_step').active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('采集仍在执行；结束后再构建部署')
with open('.fbthrift-lab-results/sdk-baseline.lock', 'a') as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('SDK实验仍在执行；结束后再构建部署')
PY_Y_BUILD_IDLE
  LAB_Y_ROOT=$(cat .fbthrift-lab-results/latest-urma-y-root.txt)
  if test -e "$LAB_Y_ROOT/functional" || test -e "$LAB_Y_ROOT/build-functional.log"; then
    printf '%s\n' '已有功能目录或构建日志；停止，不能覆盖或重跑。当前请执行19.Z。' >&2
    exit 2
  fi
  if bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
      --stages preflight,build,deploy,run,analyze \
      --compiler clang++-17 --c-compiler clang-17 --linker default --jobs 8 \
      --suites functional --scale quick --repeats 1 --urma-memory-mode prefer_hugetlb \
      --urma-shared-poll-timer 1 \
      --output "$LAB_Y_ROOT/functional" >"$LAB_Y_ROOT/build-functional.log" 2>&1; then
    python3 -B tools/fbthrift-lab/overview_report.py "$LAB_Y_ROOT/functional"
  else
    tail -n 80 "$LAB_Y_ROOT/build-functional.log"
    exit 2
  fi
)
```

31标准功能完成后执行同资源CPU/EVB四条件。`reply-retest`读取旧参考时按旧SHA校验原件，
新运行按新31门禁SHA启动；不把旧功能证据借给新二进制。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  LAB_Y_ROOT=$(cat .fbthrift-lab-results/latest-urma-y-root.txt)
  python3 -B tools/fbthrift-lab/convergence_workflow.py \
    --phase reply-retest \
    --reference-control /home/bty/fbthrift_diag/urma-x-causal-6BJDK7ra/reply-c64 \
    --gate-workflow "$LAB_Y_ROOT/functional" --point capacity-c64 \
    --output "$LAB_Y_ROOT/reply-retest" --execute
)
```

前置4对字节正确性验证成功后12control，名义206.8秒，phase预算7200秒；31标准功能和构建不在此预算。
复用旧参数：C64/K4、TX/RX1040、maxParts1040/maxWrites512、相同绑核和轮询策略，
只改变制品；记录TCP自身变化，不能将跨版小差额全部归为内存优化。
业务最多2×64KiB、CPU/内存最多2×32KiB。检查两端RSS、实际HugeTLB另账、错误、pool miss、copy、
吞吐/CPU/尾部。总描述符改变应显著减少普通堆预留，不改变56MiB/端的注册arena预算。
没有热路扩容/临时注册才符合设计；RSS下降不能代替寿命和性能检查。

### Y.3 分页、失败和停止条件

打印返回2不自动表示负载失败：先读`capture_status/reporting_status`及游标。
仅缺页时，复用[X.4](#x-causal-attribution)中的只读命令，**同时把根目录读取改为
`LAB_Y_ROOT=$(cat .fbthrift-lab-results/latest-urma-y-root.txt)`，所有`LAB_X_ROOT`替换成`LAB_Y_ROOT`**，
包括supplement的首个根目录参数；子目录改为`app-evb`、`record-evb`或`reply-retest`。
使用本次真实的`next_condition/next_offset/next_cpu_offset`。已有output目录不整段重跑，不删除失败原件。
若`possibly_active`或功能失败，先停止后续步骤并回传错误摘要。

回传Y.0单条focus、Y.1摘要及有限页面、Y.2标准功能摘要与CPU/EVB页面即可。
已知描述符开销完成目标复验后单独关闭；CPU/EVB差距仍大时按新EVB阶段选择poll/timer或队列边界实验，
不自动重跑全矩阵，不将只减少内存称为性能基线已达成。

<a id="x-causal-attribution"></a>
## X. 历史步骤：1055已完成20对；当前执行Y

本轮保持已安装的a8cb制品。更新Python工具，不重建、不部署新benchmark、不重复31功能或55对容量。
先保留匹配ELF，避免后续覆盖导致历史应用符号无法恢复；然后C256做2app＋2record，
C64做TCP/URMA × CPU/EVB的4对字节正确性验证＋12control，共20对。
新工作流复用已完成的capacity原件，逐对校验双端可执行文件SHA；身份改变就停止，不用旧门禁验证新制品。

### X.1 一次准备：保留当前ELF并更新工具

以下在server1执行，所有备份留在测试环境，无需回传文件。确认环境没有其他人在跑性能测试。
它仅检查本工程runner/SDK锁，不能自动发现其他人的所有负载。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  python3 -B - <<'PY_X_IDLE'
from pathlib import Path
import sys, fcntl
sys.path.insert(0, 'tools/fbthrift-lab')
if __import__('next_step').active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('采集仍在执行；结束且环境空闲后更新')
with open('.fbthrift-lab-results/sdk-baseline.lock', 'a') as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('SDK实验仍在执行；结束后更新')
PY_X_IDLE
  LAB_X_REFERENCE=/home/bty/fbthrift_diag/urma-w-capacity-FlUEo8Tz/capacity
  test -d "$LAB_X_REFERENCE"
  LAB_X_ROOT=$(mktemp -d /home/bty/fbthrift_diag/urma-x-causal-XXXXXXXX)
  mkdir "$LAB_X_ROOT/elf"
  cp --reflink=auto --dereference install/bin/fbthrift_transport_lab_server "$LAB_X_ROOT/elf/server"
  cp --reflink=auto --dereference install/bin/fbthrift_transport_lab_client "$LAB_X_ROOT/elf/client"
  python3 -B - "$LAB_X_ROOT/elf" <<'PY_X_ELF'
import hashlib, json, pathlib, subprocess, sys
p = pathlib.Path(sys.argv[1])
expected = {
    'server': '68037ade8026fbb16af971ba73ce701fcbb90851ea192b47fbed0035d9b3ea1e',
    'client': '40dfffbbd18d21c3aa0b3edad3cb09998b82efd2e04467096d5c69cf39854af2',
}
for role, wanted in expected.items():
    h = hashlib.sha256()
    with (p / role).open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''): h.update(block)
    if h.hexdigest() != wanted:
        raise SystemExit(f'{role}与1009制品不同，停止；不能重建后复用旧reference')
    (p / role).chmod(0o444)
    subprocess.run(['perf', '--buildid-dir', str(p / 'debug'),
                    'buildid-cache', '--add', str(p / role)], check=True, timeout=60)
    print(json.dumps({'event': 'x_elf_saved', 'role': role,
                      'sha256': h.hexdigest(), 'path': str(p / role)}))
PY_X_ELF
  printf '%s\n' "$LAB_X_ROOT" > .fbthrift-lab-results/latest-urma-x-root.txt
  git pull --ff-only
  timeout 120s scp -q tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  printf 'URMA_X_ROOT=%s\n' "$LAB_X_ROOT"
)
```

`cp`独立复制或文件系统COW，不能改成硬链接。专用build-ID缓存指向只读副本，不修改原全局缓存。
若server1本地client副本不是已运行client的SHA，停止并从已部署位置在测试环境内保存正确副本；
不要因此重建或跳过身份检查。SDK/系统库本轮保持版本不变，后续若升级也先保存匹配文件。
新目录保留路径文件后，X.2/X.3均从它读取，操作中断可单独续下一段，不重复已经成功的负载。

### X.2 C256：2app＋2record，回答吞吐优势为何消失

先执行app。若返回2，检查`capture_status`：只有`completed`且仅有未打印游标时，
按下文X.4续印，再继续补印和record；失败或`possibly_active`先处理，不启动下一负载。
各段独立执行，已经生成过的output目录不能整段重跑。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  LAB_X_ROOT=$(cat .fbthrift-lab-results/latest-urma-x-root.txt)
  LAB_X_REFERENCE=/home/bty/fbthrift_diag/urma-w-capacity-FlUEo8Tz/capacity
  python3 -B tools/fbthrift-lab/convergence_workflow.py \
    --phase app --reference-control "$LAB_X_REFERENCE" \
    --point capacity-c256 --arm tcp --arm gather8-spin8us-turn1 \
    --output "$LAB_X_ROOT/app-c256" --execute
)
```

app执行完成后只读补印；分页返回2只需续印该section，不重新启动app。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  LAB_X_ROOT=$(cat .fbthrift-lab-results/latest-urma-x-root.txt)
  python3 -B tools/fbthrift-lab/convergence_supplement.py "$LAB_X_ROOT" \
    --app-directory "$LAB_X_ROOT/app-c256" \
    --section app --section app-threads --section app-cpu --thread-limit 4
)
```

上述采集确认完成、资源空闲后，单独执行record；只读打印是否尚有页面不改变已完成的app负载状态。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  LAB_X_ROOT=$(cat .fbthrift-lab-results/latest-urma-x-root.txt)
  LAB_X_REFERENCE=/home/bty/fbthrift_diag/urma-w-capacity-FlUEo8Tz/capacity
  python3 -B tools/fbthrift-lab/convergence_workflow.py \
    --phase perf-record --reference-control "$LAB_X_REFERENCE" \
    --point capacity-c256 --arm tcp --arm gather8-spin8us-turn1 \
    --record-frequency 499 --output "$LAB_X_ROOT/record-c256" --execute
)
```

app和record各两对的名义业务＋预热均为34秒（每对15秒业务＋2秒预热）；
record每对请求10秒perf采样，另有建链/排空及每端60秒解码预算。
每个phase runner/分析总预算7200秒、15秒进度、超时清理另30秒；这是上限，不是预计耗时。
不自动追加BPF。采样单独解释，不把record权重直接乘control CPU/RPC。
app/线程/CPU每节最多2页×32KiB；正常record仅紧凑Top/覆盖。返回2先查看capture和游标：
若只是分页，按真实next值打印，不重新启动负载；若失败则保留失败并回传摘要。

### X.3 C64：4条件、3次配对，验证跨线程回复路径

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  LAB_X_ROOT=$(cat .fbthrift-lab-results/latest-urma-x-root.txt)
  python3 -B tools/fbthrift-lab/convergence_workflow.py \
    --phase reply-dispatch \
    --reference-control /home/bty/fbthrift_diag/urma-w-capacity-FlUEo8Tz/capacity \
    --point capacity-c64 --output "$LAB_X_ROOT/reply-c64" --execute
)
```

每轮顺序为TCP CPU、URMA CPU、TCP EVB、URMA EVB；除方法和标签外负载、资源、线程数、绑核保持一致。
两方法都调用`fillSerialized`；64B/work=0适合做执行位置实验，不推荐将重计算普遍放进IO线程。
前置4次字节校验失败即停止，成功后12control；名义总负载206.8秒，phase上限7200秒。
输出业务最多2页×64KiB、CPU最多2页×32KiB；回传终端文本即可。
比较整个执行位置的净效果，包含IO竞争和batch变化，不把CPU/EVB差额命名为纯queue时延。

### X.4 根据结果只选择下一项

仅缺页时，将N替换为实际非空游标；下列命令只读。业务页使用`next_condition`，
补印section和profile使用各自`next_offset`，CPU使用`next_cpu_offset`。
不需要的命令不执行；不得用其他section的游标，也不要将N原样输入。

```bash
cd /home/bty/dev_fbthrift
LAB_X_ROOT=$(cat .fbthrift-lab-results/latest-urma-x-root.txt)
python3 -B tools/fbthrift-lab/convergence_workflow.py \
  --print-existing "$LAB_X_ROOT/app-c256" --start-condition N
# 某个补印section缺页时只保留该section，例如app-threads：
python3 -B tools/fbthrift-lab/convergence_supplement.py "$LAB_X_ROOT" \
  --app-directory "$LAB_X_ROOT/app-c256" --section app-threads --offset N --thread-limit 4
# record的profile缺页：
python3 -B tools/fbthrift-lab/profile_terminal.py "$LAB_X_ROOT/record-c256" \
  --mode perf-record --offset N --compact --max-bytes 32768
# reply-c64的CPU缺页；业务缺页使用上面print-existing并替换目录：
python3 -B tools/fbthrift-lab/system_terminal.py "$LAB_X_ROOT/reply-c64" \
  --section cpu --offset N --max-bytes 32768
```

| 结果 | 下一步；不自动全量采集 |
|---|---|
| EVB使RTT/QPS明显改善，且两传输均改善 | 只选CPU/EVB一个传输补app，或同EVB两传输；核对回复阶段与IO负荷，随后针对reply消费和flush预算 |
| EVB不改善或使URMA更差 | 保留反证，检查IO执行/轮询竞争，不能直接推广EVB执行 |
| C256具名self/caller确认timer/poll/重复推进占主要成本 | 实施对应单变量候选；同时测吞吐、CPU与尾部，不只看计数下降 |
| 仍有大比例未知栈/符号 | 对已录原件用新focus工具打印分类，传`--buildid-cache "$LAB_X_ROOT/elf/debug"`；只重解需要的端点 |
| 缺失边界导致无法归因 | 加reply入出队、批次flush或post/CQE边界的有界仪表；不继续无依据微改 |

后续app/record可引用`--reference-control "$LAB_X_ROOT/reply-c64"`，
选择`tcp`/`tcp-evb`、`gather8-spin8us-turn1`/`gather8-spin8us-turn1-evb`，或两种EVB传输。
一次仍只选两个已有条件。旧V缺少匹配ELF的应用帧不再反复重解。
描述符总Part池是已确认的工程待办，完成后独立验证预测内存下降、无热路申请、寿命正确和吞吐/CPU，
不能用本次同旧制品的20对实验将它关闭。最终全负载验收只在主要问题收敛后执行。

<a id="w-capacity-cost"></a>
## W. 历史步骤：1009已完成容量与C64 app；当前执行X

不再重复small/multi两点的49对循环。此次仅在没有已交付且尚未由Core collect的RX lease时省去无用通知原子操作，需要新制品功能验证；
主线为31标准功能→6容量条件字节验证→18交错control，共55对。
容量实验固定K4、线程、CPU/NUMA和轮询策略，只改变总在途C16/64/256；每个条件各三次。
它寻找当前资源下的吞吐平台和排队变化，不能直接称为设备极限或性能验收。

### W.0 修复旧record补印，不运行RPC、不重建

工具先有界检查本机perf支持的选项；旧版没有`--addr2line`时省去该选项，仍禁用inline/源码行解析，
并通过临时PATH阻止外部addr2line慢路径。错误同时保留头和尾，避免usage把真正原因挤掉。
若缺少地址偏移能力，会明确标记缺失，不将运行时虚拟地址猜成ELF偏移。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  python3 -B - <<'PY_W_IDLE'
from pathlib import Path
import sys, fcntl
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('采集仍在执行；结束且资源空闲后更新')
with open('.fbthrift-lab-results/sdk-baseline.lock', 'a') as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('SDK实验仍在执行；结束后更新')
PY_W_IDLE
  git pull --ff-only
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  LAB_W_RECORD=/home/bty/fbthrift_diag/urma-u-owner-060u568q/record-multi-tcp-turn1
  LAB_W_FOCUS_STATUS=0
  for LAB_W_RUN in 0000-6fa8ccdb72 0001-23de0b0442; do
    for LAB_W_ROLE in server client; do
      if python3 -B tools/fbthrift-lab/profile_focus.py "$LAB_W_RECORD" \
          --run-id "$LAB_W_RUN" --role "$LAB_W_ROLE" --timeout-seconds 45 \
          --symbol-contains urmalab --symbol-contains SharedPollTimer \
          --symbol-contains clock_gettime --symbol-contains timerfd; then
        :
      else
        LAB_W_FOCUS_STATUS=2
      fi
    done
  done
  exit "$LAB_W_FOCUS_STATUS"
)
```

四端每端选项探针、流分析与ELF解析共用45秒deadline；初始metadata读取、一次有界读取及退出清理可能使实际总时长稍超预算。每端输出最多32KiB。
某端返回2仍继续其余端，最后统一返回2。不删除缓存或原件，不重录record。
该数据属于V/fa3152，不拿它证明新补丁收益；成功解码也不等于未知符号全部解决。
旧路径的可执行文件可能已被新部署替换：必须检查DSO/build-ID身份；只相信匹配旧build-ID的缓存解析，
身份不符的具名帧保持unverified。`urmalab`字面也覆盖部分未demangle的C++名字，字面命中仍可能重叠。
W.0与W.1是独立命令，W.0失败可保留诊断继续新功能/容量测试，不用反复跑旧RPC。

### W.1 新制品功能和容量：55对

资源空闲后执行。增量复用Folly/URMA依赖和构建树，编译RPC库、IDL生成代码、adapter和benchmark，
双端部署；不重新在线下载依赖。W.0已更新checkout且任务仍空闲时可以直接执行本段。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  python3 -B - <<'PY_W_BUILD_IDLE'
from pathlib import Path
import sys, fcntl
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('采集仍在执行；结束后再构建部署')
with open('.fbthrift-lab-results/sdk-baseline.lock', 'a') as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('SDK实验仍在执行；结束后更新')
PY_W_BUILD_IDLE
  git pull --ff-only
  LAB_W_ROOT=$(mktemp -d /home/bty/fbthrift_diag/urma-w-capacity-XXXXXXXX)
  printf '%s\n' "$LAB_W_ROOT" > .fbthrift-lab-results/latest-urma-w-root.txt
  printf 'URMA_W_ROOT=%s\n' "$LAB_W_ROOT"
  LAB_W_SOURCE=/home/bty/fbthrift_diag/urma-baseline-pEtrrjlW/rpc/plans/focus-diagnostic-control.json
  test -f "$LAB_W_SOURCE"
  scp -q tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  if bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
      --stages preflight,build,deploy,run,analyze \
      --compiler clang++-17 --c-compiler clang-17 --linker default --jobs 8 \
      --suites functional --scale quick --repeats 1 --urma-memory-mode prefer_hugetlb \
      --urma-shared-poll-timer 1 \
      --output "$LAB_W_ROOT/functional" >"$LAB_W_ROOT/build-functional.log" 2>&1; then
    python3 -B tools/fbthrift-lab/overview_report.py "$LAB_W_ROOT/functional"
  else
    tail -n 80 "$LAB_W_ROOT/build-functional.log"
    exit 2
  fi
  python3 -B tools/fbthrift-lab/convergence_workflow.py "$LAB_W_SOURCE" \
    --phase capacity --gate-workflow "$LAB_W_ROOT/functional" \
    --output "$LAB_W_ROOT/capacity" --execute
)
```

容量负载为64B `serialize_cpu`、闭环异步，C是跨连接的总在途上限；不是每连接并发。
URMA使用SEND/SG8、shared固定10µs、active/min8µs、turn1/25µs、CQ budget64、post/signal16、yield0、callback合批0。
client1个IO、server1个IO+3个CPU worker及原绑核不变；server准入至少256，省略时显式固定当前默认4096。

容量三点统一按C256预留：每连接TX/RX各1040槽、maxParts1040、maxWrites512，TX slot8192B；
HugeTLB候选每连接14MiB注册arena（含数据、固定控制区和页对齐），K4每端56MiB；堆描述符和provider资源另计。
这是一次启动前固定预算，运行中不按C扩池。它比W旧C64的每连接4MiB大；
新C64必须与新C16/256互比，不能把新旧C64差额全归于原子操作优化。TCP不分配这些URMA arena。
actual页型、pool miss、credit stall、copy与错误仍须核验；资源耗尽与CPU/队列瓶颈分开记账。

6字节验证+18control名义负载310.2秒，另加31标准功能、构建部署、建链与排空。
容量runner/分析预算7200秒，15秒进度，超时退出清理另30秒；前置构建/标准功能和打印不在该预算。
每条件2秒预热+15秒业务，3次按TCP/URMA交错；业务最多2页×64KiB、CPU最多2页×32KiB。
失败先看错误和capture状态，不能为得到完整曲线跳过失败或自动放大资源。

仅更新Python、保持W原二进制时，工具也支持`--phase capacity --reference-control /home/bty/fbthrift_diag/urma-v-timer-QCM8IHhz/control`：
只运行6+18对，复用原标准功能并在每对启动前核对双端SHA。该方式测的是旧制品，不能验证此次Core修改；
与上述新制品主线二选一，不能把两者混作同制品实验。

### W.2 如何决定下一项，不默认增加全量日志

先回传W.0四条JSON和W.1的功能摘要、`convergence_end`以及业务/CPU页面。
完整性以cursor和错误为准，不以终端最后出现“完成”为准。

| 容量结果 | 判读与下一项 |
|---|---|
| C增加、QPS基本不增而RTT增长 | 有平台候选；检查最忙线程核数、CPU/RPC、队列/写等待和资源计数，不能立即称硬件饱和 |
| C256仍显著增吞吐 | 尚未找到容量边界；下一次单独扩C并重新固定资源预算，不能宣布极限 |
| pool/credit/准入出错或明显停顿 | 先定位资源/回压限制；不把失败吞吐用于正常容量对比，不自动扩池掩盖问题 |
| URMA CPU/RPC差距依旧大 | 结合W.0 caller/地址定位路径；新制品只对平台附近一个点补app及必要record，不重跑全景/BPF |
| 两端CPU开销仍无法同窗比较 | server需本机CPU+本机回复计数的有界仪表；不能将client单调时钟套到server或用生命周期均值替代 |

确需补app时，下面默认取C64以衔接既有六段；若容量证据明确C256才出现瓶颈，仅将
`LAB_W_POINT=capacity-c256`，保留其对应reference。两对名义34秒；三节打印每节最多2页×32KiB。
capacity app的server observer预留200000条（旧两点为4096），避免高QPS时提前截断；仍检查cap/drop，不能假设必完整。
这是诊断缓冲区，计入app内存，control不启用；这是按结果选取的补充步骤，不是W.1自动追加的全量采集。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  LAB_W_ROOT=$(cat .fbthrift-lab-results/latest-urma-w-root.txt)
  LAB_W_POINT=capacity-c64
  python3 -B tools/fbthrift-lab/convergence_workflow.py \
    --phase app --reference-control "$LAB_W_ROOT/capacity" \
    --point "$LAB_W_POINT" --arm tcp --arm gather8-spin8us-turn1 \
    --output "$LAB_W_ROOT/app-$LAB_W_POINT" --execute
  python3 -B tools/fbthrift-lab/convergence_supplement.py "$LAB_W_ROOT" \
    --app-directory "$LAB_W_ROOT/app-$LAB_W_POINT" \
    --section app --section app-threads --section app-cpu --thread-limit 4
)
```

若需要该点当前制品栈，使用同一reference/point/arms，将phase改为`perf-record`、output改为独立`record-$LAB_W_POINT`，
显式`--record-frequency 499`；只两对，10秒DWARF8192、no-inline、解码每端60秒，phase预算7200秒。
采样结果与control分开解释，不把样本权重直接乘以无仪表CPU/RPC。

### W.3 仅打印未完页面

W.1退出2先区分capture失败/possibly_active与report分页。前者检查原日志；后者仅按真实游标续印。
下面N必须换成输出中的`next_condition`或`next_cpu_offset`，不能把N原样执行。

```bash
LAB_W_ROOT=$(cat /home/bty/dev_fbthrift/.fbthrift-lab-results/latest-urma-w-root.txt)
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/convergence_workflow.py \
  --print-existing "$LAB_W_ROOT/capacity" --start-condition N
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/system_terminal.py \
  "$LAB_W_ROOT/capacity" --section cpu --offset N --max-bytes 32768
```

首版性能基线剩余条件：CPU显著差距归因与收敛、回复交接/写等待因果验证、容量及SDK波动、
双端可信系统成本，最后用同一最终制品复验小包、中大包READ/WRITE及连接规模。
不会因为55对功能/采集成功就自动将`accepted`设为true。

<a id="v-timer-arm"></a>
## V. 历史步骤：0845已完成；当前执行W

2230的51对没有缺页，也没有失败负载需要重跑。现制品`fa3152d808`的multi client CPU/RPC为3.186947µs，
TCP2.064700µs；timerfd字面self5.63%，生命周期settime1333638次。新改动位于共享timer自身after-loop回调：
合并此前的deadline更新；已到期且无旧物理arm时排下一轮，不新增内核timer往返。
已有物理arm、绝对deadline、16-owner派发上限、active/idle参数、CQ与DMA寿命均保持。

### V.0 只读补当前record的地址及直接caller，不运行RPC

目标任务结束后更新checkout并使用新Python工具，保持已安装二进制。这里不重新构建或部署benchmark，也不修改既有perf数据和报告。
工具按匹配build-ID、ELF可执行段和有效符号区间核对地址；无匹配时保留missing，不把vDSO匿名地址自动命名clock。
它仅从既有调用栈汇总选定符号的直接caller，按事件保留样本数、period权重和完整/部分状态。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  python3 -B - <<'PY_V_READ_IDLE'
from pathlib import Path
import sys, fcntl
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('本项目采集仍在执行；结束后更新工具')
with open('.fbthrift-lab-results/sdk-baseline.lock', 'a') as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('SDK实验仍在执行；结束后更新')
PY_V_READ_IDLE
  git pull --ff-only
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  LAB_V_OLD_RECORD=/home/bty/fbthrift_diag/urma-u-owner-060u568q/record-multi-tcp-turn1
  LAB_V_FOCUS_STATUS=0
  for LAB_V_RUN in 0000-6fa8ccdb72 0001-23de0b0442; do
    for LAB_V_ROLE in server client; do
      if python3 -B tools/fbthrift-lab/profile_focus.py "$LAB_V_OLD_RECORD" \
          --run-id "$LAB_V_RUN" --role "$LAB_V_ROLE" --timeout-seconds 45; then
        :
      else
        LAB_V_FOCUS_STATUS=2
      fi
    done
  done
  exit "$LAB_V_FOCUS_STATUS"
)
```

四端串行，流式分析超时预算每端45秒；总分析预算180秒，启动、有限ELF检查、临时目录清理和打印另计，
不是整个命令的硬实时截止。
每端最多32KiB，保留省略数；不用传出perf.data、不安装在线依赖。
超时/未知符号意味着本次归因不完整，不意味着原RPC失败，不删除或重录已有数据。
某端返回2仍继续打印其余三端，最后统一退出2；按该端next_action只读重试或保留缺失，不能重启全部负载。
该输出属于fa3152，后续新制品的性能仍由V.1/V.2判断。

### V.1 新制品功能和control：47对

复用既有Folly/SDK/构建树，增量编译RPC库、IDL生成代码、adapter和benchmark，不重新下载依赖。
共享timer调度变化需双端新制品功能验证；标准31对包含SEND/WRITE/READ及池/建链检查，
随后4候选字节验证、small/multi各TCP与URMA三次交错control，共47对。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  python3 -B - <<'PY_V_IDLE'
from pathlib import Path
import sys, fcntl
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('本项目采集仍在执行；结束且资源空闲后更新')
with open('.fbthrift-lab-results/sdk-baseline.lock', 'a') as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('SDK实验仍在执行；结束后更新')
PY_V_IDLE
  git pull --ff-only
  LAB_V_ROOT=$(mktemp -d /home/bty/fbthrift_diag/urma-v-timer-XXXXXXXX)
  printf '%s\n' "$LAB_V_ROOT" > .fbthrift-lab-results/latest-urma-v-root.txt
  printf 'URMA_V_ROOT=%s\n' "$LAB_V_ROOT"
  LAB_V_SOURCE=/home/bty/fbthrift_diag/urma-baseline-pEtrrjlW/rpc/plans/focus-diagnostic-control.json
  test -f "$LAB_V_SOURCE"
  scp -q tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  if bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
      --stages preflight,build,deploy,run,analyze \
      --compiler clang++-17 --c-compiler clang-17 --linker default --jobs 8 \
      --suites functional --scale quick --repeats 1 --urma-memory-mode prefer_hugetlb \
      --urma-shared-poll-timer 1 \
      --output "$LAB_V_ROOT/functional" >"$LAB_V_ROOT/build-functional.log" 2>&1; then
    python3 -B tools/fbthrift-lab/overview_report.py "$LAB_V_ROOT/functional"
  else
    tail -n 80 "$LAB_V_ROOT/build-functional.log"
    exit 2
  fi
  python3 -B tools/fbthrift-lab/convergence_workflow.py "$LAB_V_SOURCE" \
    --phase selected-turn --gate-workflow "$LAB_V_ROOT/functional" \
    --output "$LAB_V_ROOT/control" --execute
)
```

负载继续为64B `serialize_cpu`、闭环异步；small=C1/K1、active max/min50/8µs；multi=C64/K4、8/8µs。
URMA SG8、turn1、25µs turn预算、shared timer固定10µs、yield0、callback合批0；同制品TCP保持相同业务和线程。
候选功能/control名义负载206.8秒，另加31标准功能、构建/部署、建链和收尾。
convergence阶段runner/分析预算7200秒，15秒进度，退出清理另30秒；
前置31项标准功能、构建/部署和最后打印不在该预算中，标准功能使用各计划的单对超时。
业务最多2页×64KiB，CPU最多2页×32KiB。完成之后再运行V.2。

核验顺序：业务零错误→实际参数/二进制一致→timer settime/read/due continuation变化→CPU/RPC、QPS及尾部。
计数含预热和排空，不能除以业务15秒当精确系统调用速率；新旧版本变化也不自动归因到单一修改。
若settime下降但总CPU或时延恶化，不能宣称优化成功；需要结合批量、空poll和app交接解释。
本轮不把永久busy、扩大预算或拆散Rocket批量混入同一实验。

### V.2 两对app：核对等待是否转移，共49对

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  LAB_V_ROOT=$(cat .fbthrift-lab-results/latest-urma-v-root.txt)
  python3 -B tools/fbthrift-lab/convergence_workflow.py \
    --phase app --reference-control "$LAB_V_ROOT/control" \
    --point multi --arm tcp --arm gather8-spin8us-turn1 \
    --output "$LAB_V_ROOT/app-multi-tcp-turn1" --execute
  python3 -B tools/fbthrift-lab/convergence_supplement.py "$LAB_V_ROOT" \
    --app-directory "$LAB_V_ROOT/app-multi-tcp-turn1" \
    --section app --section app-threads --section app-cpu --thread-limit 4
)
```

名义负载34秒，启动、排空和采集另计；phase预算仍7200秒。三项app补印每节最多2页×32KiB。
2230的URMA写前42.304、写后14.036µs，但回复交接107.826µs；不能只挑一个缩短的区间宣布RTT改善。
检查六段coverage、同请求均值之和、hash sample_policy/cap/drop及全量cohort；客户端与服务端时钟不能相减。
V.1+V.2共49对，默认不新增record/BPF；本次已保存当前版本完整record，先用V.0补具体成本。
如果新实现的CPU差距仍未收敛，下一次根据实际计数和caller决定定点实验，不能以功能通过验收性能。
容量、SDK稳定性、双端同业务窗CPU和最终全负载复验仍保持未关闭。

### V.3 失败与续印

V.1/V.2各用独立目录。退出2时先区分capture失败/possibly_active与report分页；前者检查原日志，
后者仅按真实游标续印。不要把下面的N当字面参数运行，换成输出中的next_condition/next_offset。

```bash
LAB_V_ROOT=$(cat /home/bty/dev_fbthrift/.fbthrift-lab-results/latest-urma-v-root.txt)
# control业务使用next_condition
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/convergence_workflow.py \
  --print-existing "$LAB_V_ROOT/control" --start-condition N
# control CPU使用next_cpu_offset
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/system_terminal.py \
  "$LAB_V_ROOT/control" --section cpu --offset N --max-bytes 32768
# app某节使用supplement_section_end.next_offset；示例为app
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/convergence_supplement.py "$LAB_V_ROOT" \
  --app-directory "$LAB_V_ROOT/app-multi-tcp-turn1" --section app --offset N
```

<a id="u-owner-cost"></a>
## U. 历史步骤：2230已完成51对；当前执行V

[2058分析55](55-20261026-u-selected-turn-and-cost-attribution.md)：新49对及旧record两页已完整，无缺页需要补采。
multi同制品URMA QPS181795.5、mean309.730µs、client CPU/RPC3.189642µs；相对TCP CPU仍高54.28%。
上一补丁跨版CPU/RPC仅下降约0.21%，不能据此宣称成本收敛。首版性能基线仍未验收。

本轮保留同样small/multi两点、turn1与TCP三次交错对照；改动位于owner RX状态和共享timer第一位到期派发。
RX跨线程归还仍通过releaseHead/Armed同步，timer后续owner和afterPoll仍读fresh时钟；没有改变轮询或传输参数。
另修复client周期采样固定选择同一连接的问题，control关闭采样时issue热路不执行hash。
先完成U.1功能/control，再U.2 app，最后U.3两对当前制品record；总计51对，不重跑全景或BPF。

### U.1 新制品功能与两臂control

资源空闲后在server1执行。复用已安装Folly、SDK和既有构建树，增量编译RPC库、IDL生成代码及测试；
不重新在线下载依赖。依赖/离线准备见[构建说明](../../tools/fbthrift-build/README.md)，
连接、线程、闭环异步负载见[benchmark说明](../../thrift/benchmark/transport_lab/README.md)。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  python3 -B - <<'PY_U_IDLE'
from pathlib import Path
import sys, fcntl
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('本项目采集仍在执行；结束且资源空闲后更新')
with open('.fbthrift-lab-results/sdk-baseline.lock', 'a') as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('SDK实验仍在执行；结束后更新')
PY_U_IDLE
  git pull --ff-only
  LAB_U_ROOT=$(mktemp -d /home/bty/fbthrift_diag/urma-u-owner-XXXXXXXX)
  printf '%s\n' "$LAB_U_ROOT" > .fbthrift-lab-results/latest-urma-u-root.txt
  printf 'URMA_U_ROOT=%s\n' "$LAB_U_ROOT"
  LAB_U_SOURCE=/home/bty/fbthrift_diag/urma-baseline-pEtrrjlW/rpc/plans/focus-diagnostic-control.json
  test -f "$LAB_U_SOURCE"
  scp -q tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  if bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
      --stages preflight,build,deploy,run,analyze \
      --compiler clang++-17 --c-compiler clang-17 --linker default --jobs 8 \
      --suites functional --scale quick --repeats 1 --urma-memory-mode prefer_hugetlb \
      --urma-shared-poll-timer 1 \
      --output "$LAB_U_ROOT/functional" >"$LAB_U_ROOT/build-functional.log" 2>&1; then
    python3 -B tools/fbthrift-lab/overview_report.py "$LAB_U_ROOT/functional"
  else
    tail -n 80 "$LAB_U_ROOT/build-functional.log"
    exit 2
  fi
  python3 -B tools/fbthrift-lab/convergence_workflow.py "$LAB_U_SOURCE" \
    --phase selected-turn --gate-workflow "$LAB_U_ROOT/functional" \
    --output "$LAB_U_ROOT/control" --execute
)
```

64B `serialize_cpu`，small=C1/K1、active max/min50/8µs；multi=C64/K4、active max/min8/8µs。
每个点仅TCP与URMA SG8-turn1两臂，yield0、callback合批0、shared timer固定10µs，turn25µs，单次Core上限64CQE。
双端实际参数及制品SHA均校验。31标准功能→4候选字节验证→12次交错control（三重复），共47对；
候选名义负载`4*(0.2+0.5)+12*(2+15)=206.8秒`，另加31功能、编译、建链、排空与采集。
runner/分析默认7200秒，15秒进度，退出清理另给30秒；编译、末尾打印不在该预算内。
业务最多2页×64KiB、CPU最多2页×32KiB。退出2不只意味着分页：只有`capture_status=completed`且给出游标才续印，
采集失败/possibly_active先停止检查，不重跑整个矩阵。

2058已完成上一制品的49对，不重跑旧目录；这里验证的是新的RX状态与timer读钟改动。
检查新计数`poll_timer_dispatch_clock_reuses`及贡献记录数：它计实际复用cutoff的派发，不是全程序读钟减少数。
旧版本缺项保持unknown；不能把零计数当作已命中优化。

### U.2 两对app，验证turn1下的交接与提交后区间

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  LAB_U_ROOT=$(cat .fbthrift-lab-results/latest-urma-u-root.txt)
  python3 -B tools/fbthrift-lab/convergence_workflow.py \
    --phase app --reference-control "$LAB_U_ROOT/control" \
    --point multi --arm tcp --arm gather8-spin8us-turn1 \
    --output "$LAB_U_ROOT/app-multi-tcp-turn1" --execute
  python3 -B tools/fbthrift-lab/convergence_supplement.py "$LAB_U_ROOT" \
    --app-directory "$LAB_U_ROOT/app-multi-tcp-turn1" \
    --section app --section app-threads --section app-cpu --thread-limit 4
)
```

名义负载34秒，另有启动、排空、采集及打印；phase仍7200秒。U.1+U.2共49对。
先看`application_stages.server_local`覆盖、process_split和write_split，再解释同请求均值；P99不能相加。
2058的turn1 app写前52.202µs、写后20.072µs，仍含软件及回调安排。
新client采用`splitmix64_threshold_v1`按issue选择约1/1000样本，避免周期1000与四连接轮转共振；
`sample_policy`必须随有限打印返回。检查retained、selected_in_cohort和dropped；cap导致的缺样不可忽略。
旧client采样固定落在一条连接，不能把新旧sample均值差直接记为传输收益；全量cohort指标继续作为锚点。
补印独立app上下文每节最多2页×32KiB，与同请求拆分分开。

### U.3 仅两对当前turn1 record，补齐本制品成本归因

2058的完整self来自旧bb29/turn8，不能用于估算新制品消除了多少CPU。
这里独立采TCP与URMA multi，每端10秒、请求499Hz、DWARF8192；默认解码不展开inline。
事件以`perf_table.metadata.event`实际值为准（旧环境为`cycles:P`），频率是请求值，不保证每端有4990个样本。
频率高于旧99Hz，旨在增加样本数；记录有仪表扰动，不能以record QPS替代control。
不追加旧record补印，不打印完整调用树。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  LAB_U_ROOT=$(cat .fbthrift-lab-results/latest-urma-u-root.txt)
  python3 -B tools/fbthrift-lab/convergence_workflow.py \
    --phase perf-record --reference-control "$LAB_U_ROOT/control" \
    --point multi --arm tcp --arm gather8-spin8us-turn1 \
    --record-frequency 499 \
    --output "$LAB_U_ROOT/record-multi-tcp-turn1" --execute
)
```

两对名义业务34秒，采样与业务重叠；phase7200秒，四端各解码预算60秒，不是全流程60秒。
输出最多业务2页×64KiB、record2页×64KiB。新默认`perf_self_totals`自动给出全TID的URMA、clock、timer、
分配、线程池等字面组及去重union，不筛掉原Top符号；保留前12个DSO及其余省略权重、匿名地址、lost和截断状态。
各组可能重叠，不能相加；仍不按另一轮CPU时间换算本轮perf百分比。完整self不等于调用链已分摊。

若新制品CPU仍明显高于TCP，下一次应围绕当前record确认的路径做因果实验；不再扩大默认参数扫描。
server同业务窗CPU、容量曲线、SDK波动和最终全负载复验仍是验收项，这51对不能单独关闭它们。

### U.4 失败与只读续页

U.1–U.3使用独立目录。退出2时先看capture_status：失败或possibly_active应检查原日志，不能重启全矩阵；
仅当capture_status=completed且给出游标时续印。每项成功后执行下一项，环境被占用时停在当前已完成阶段。

```bash
LAB_U_ROOT=$(cat /home/bty/dev_fbthrift/.fbthrift-lab-results/latest-urma-u-root.txt)
# control业务：使用实际next_condition替换N
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/convergence_workflow.py \
  --print-existing "$LAB_U_ROOT/control" --start-condition N
# control CPU：使用实际next_cpu_offset
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/system_terminal.py \
  "$LAB_U_ROOT/control" --section cpu --offset N --max-bytes 32768
# app某节：使用supplement_section_end.next_offset；示例为app
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/convergence_supplement.py "$LAB_U_ROOT" \
  --app-directory "$LAB_U_ROOT/app-multi-tcp-turn1" --section app --offset N
# record：使用convergence_print_end.next_offset；已完成页不重新采样
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/convergence_workflow.py \
  --print-existing "$LAB_U_ROOT/record-multi-tcp-turn1" --profile-offset N
```

<a id="t-selected-turn"></a>
## T. 历史步骤：2058已完成49对及旧record补印；当前执行U

[2020分析54](54-20261026-t-turn-budget-and-write-stages.md)确认59对及所有要求的有限打印完成。
turn1在small同时改善吞吐/时延/CPU每请求；multi则以约1.65%吞吐换取约3.69%CPU/RPC和5.66%P99改善。
本轮选turn1继续降低CPU成本，保留其吞吐代价；不把它作为所有负载的最终默认。
本轮共享timer仅移除成功schedule路径的临时shared_ptr保活，把保活放到可能调用用户错误回调的失败路径，
不改变deadline、CQ重查、计时预算、批量、wire或注册内存。

### T.0 只读补印已有record的具体成本，不重新采样

2020已经提供Top8；当前需要看到全self权重和具体Core/provider/clock/timer路径，而不是再次打印同一批祖先函数。
任务结束后更新Python工具再执行；本步不构建、不调用perf、不运行RPC、不改旧原件，也不要求回传文件。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  python3 -B - <<'PY_T_READ_IDLE'
from pathlib import Path
import sys
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('本项目任务仍在执行；结束后更新工具')
PY_T_READ_IDLE
  git pull --ff-only
  LAB_T_RECORD=/home/bty/fbthrift_diag/urma-s-io-IDtVBSLA/record-multi-tcp-spin8
  for LAB_T_OFFSET in 0 1; do
    python3 -B tools/fbthrift-lab/profile_terminal.py "$LAB_T_RECORD" \
      --mode perf-record --offset "$LAB_T_OFFSET" --limit 1 \
      --top 16 --thread-limit 1 --symbol-chars 240 --compact --max-bytes 65536 \
      --symbol-contains 'urmalab::' --symbol-contains 'clock_gettime' \
      --symbol-contains 'timerfd' --symbol-contains 'pthread_spin' \
      --symbol-contains 'malloc' --symbol-contains 'free' \
      --symbol-contains 'WriteBatcher' --symbol-contains 'writeChain' \
      --symbol-contains 'epoll' --symbol-contains 'event_base_loop' \
      --symbol-contains 'ThrottledLifoSem'
  done
)
```

最多2页×64KiB，每页一对RPC的双端已存报告。`perf_self_totals`在Top/TID筛选之前汇总全部已解析self行：
给出前12个DSO、未解析地址权重、每个字面筛选词的权重及去重union。各筛选组可能重叠，不能相加；
Children也不能相加；这是该perf事件的原百分比，不是CPU利用率，不能乘另一轮CPU/RPC估算耗时。
`source_complete=false`保留读取上限或格式缺失，缺项不补零；DSO名称截断时不合并，单列未分组权重。
具名函数仅展开每端最忙1线程，其他线程仍进入self汇总，原2020线程Top4已保留。
`page_complete`表示该页打印成功；第一项正常留下`next_offset=1`，循环读取第二项，最后应为null。
退出2或`budget_blocked_run_offset`时先按实际游标处理，不能用本步骤启动新采样。只读无任务截止，Ctrl-C不影响原件。

### T.1 新制品功能与两臂control

资源空闲后在server1执行。复用已安装Folly、SDK和既有构建树，增量编译RPC库、IDL生成代码及测试；
不重新在线下载依赖。依赖/离线准备见[构建说明](../../tools/fbthrift-build/README.md)，
连接、线程、闭环异步负载见[benchmark说明](../../thrift/benchmark/transport_lab/README.md)。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  python3 -B - <<'PY_T_IDLE'
from pathlib import Path
import sys, fcntl
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('本项目采集仍在执行；结束且资源空闲后更新')
with open('.fbthrift-lab-results/sdk-baseline.lock', 'a') as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('SDK实验仍在执行；结束后更新')
PY_T_IDLE
  git pull --ff-only
  LAB_T_ROOT=$(mktemp -d /home/bty/fbthrift_diag/urma-t-selected-XXXXXXXX)
  printf '%s\n' "$LAB_T_ROOT" > .fbthrift-lab-results/latest-urma-t-root.txt
  printf 'URMA_T_ROOT=%s\n' "$LAB_T_ROOT"
  LAB_T_SOURCE=/home/bty/fbthrift_diag/urma-baseline-pEtrrjlW/rpc/plans/focus-diagnostic-control.json
  test -f "$LAB_T_SOURCE"
  scp -q tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  if bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
      --stages preflight,build,deploy,run,analyze \
      --compiler clang++-17 --c-compiler clang-17 --linker default --jobs 8 \
      --suites functional --scale quick --repeats 1 --urma-memory-mode prefer_hugetlb \
      --urma-shared-poll-timer 1 \
      --output "$LAB_T_ROOT/functional" >"$LAB_T_ROOT/build-functional.log" 2>&1; then
    python3 -B tools/fbthrift-lab/overview_report.py "$LAB_T_ROOT/functional"
  else
    tail -n 80 "$LAB_T_ROOT/build-functional.log"
    exit 2
  fi
  python3 -B tools/fbthrift-lab/convergence_workflow.py "$LAB_T_SOURCE" \
    --phase selected-turn --gate-workflow "$LAB_T_ROOT/functional" \
    --output "$LAB_T_ROOT/control" --execute
)
```

64B `serialize_cpu`，small=C1/K1、active max/min50/8µs；multi=C64/K4、active max/min8/8µs。
每个点仅TCP与URMA SG8-turn1两臂，yield0、callback合批0、shared timer固定10µs，turn25µs，单次Core上限64CQE。
双端实际参数及制品SHA均校验。31标准功能→4候选字节验证→12次交错control（三重复），共47对；
候选名义负载`4*(0.2+0.5)+12*(2+15)=206.8秒`，另加31功能、编译、建链、排空与采集。
runner/分析默认7200秒，15秒进度，退出清理另给30秒；编译、末尾打印不在该预算内。
业务最多2页×64KiB、CPU最多2页×32KiB。退出2不只意味着分页：只有`capture_status=completed`且给出游标才续印，
采集失败/possibly_active先停止检查，不重跑整个矩阵。

T.0旧record仅解释旧bb29b00的热点；新改动收益只能看新制品结果，跨版变化不能仅凭一项源码修改归因。
不重做turn8参数扫描；turn1已测吞吐代价仍列入基线判断，不能因选择它就删除历史回退。

### T.2 两对app，验证turn1下的交接与提交后区间

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  LAB_T_ROOT=$(cat .fbthrift-lab-results/latest-urma-t-root.txt)
  python3 -B tools/fbthrift-lab/convergence_workflow.py \
    --phase app --reference-control "$LAB_T_ROOT/control" \
    --point multi --arm tcp --arm gather8-spin8us-turn1 \
    --output "$LAB_T_ROOT/app-multi-tcp-turn1" --execute
  python3 -B tools/fbthrift-lab/convergence_supplement.py "$LAB_T_ROOT" \
    --app-directory "$LAB_T_ROOT/app-multi-tcp-turn1" \
    --section app --section app-threads --section app-cpu --thread-limit 4
)
```

名义负载34秒，另有启动、排空、采集及打印；phase仍7200秒。T.1+T.2共49对，不自动追加record/PMU/BPF。
先看`application_stages.server_local`覆盖、process_split和write_split，再解释同请求均值；P99不能相加。
2020的app是turn8，不能借它证明turn1已改善写前59.14µs或写后24.91µs。新写后段仍含软件、完成队列和回调安排。
补印独立app上下文每节最多2页×32KiB，与同请求拆分分开。

### T.3 只续缺页，不重跑

用实际输出的`N`替换游标，只执行缺页命令。T.0 record按其`profile_end.next_offset`处理；T.1/T.2如下：

```bash
LAB_T_ROOT=$(cat /home/bty/dev_fbthrift/.fbthrift-lab-results/latest-urma-t-root.txt)
# control业务：next_condition
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/convergence_workflow.py \
  --print-existing "$LAB_T_ROOT/control" --start-condition N
# control CPU：next_cpu_offset
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/system_terminal.py \
  "$LAB_T_ROOT/control" --section cpu --offset N --max-bytes 32768
# app业务/同请求阶段：app的next_condition
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/convergence_workflow.py \
  --print-existing "$LAB_T_ROOT/app-multi-tcp-turn1" --start-condition N
# app独立某节：supplement_section_end.next_offset；示例为app
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/convergence_supplement.py "$LAB_T_ROOT" \
  --app-directory "$LAB_T_ROOT/app-multi-tcp-turn1" --section app --offset N
```

全负载READ/WRITE、大包、容量曲线与双端同窗成本仍属于最终验收范围；这49对是当前问题收敛步骤。

<a id="s-io-turn"></a>
## S. 已完成：减少一轮连续推进，分开排队和发送完成

本节59对已由2020完整回传，当前执行上方T；本节保留历史复现。

[1915分析53](53-20261026-s-spin-window-and-write-handoff.md)已确认R的65对及有限打印完成；旧app补印也完成。
SG12在multi仅降低client CPU/RPC约0.70%，吞吐范围重叠；本轮不再扩大SGE矩阵。
active max从50降到8µs在multi降低CPU/RPC约15.01%，C1却降低吞吐39.40%。因此small保留50µs，multi选8µs，
分别只比较每次owner回调允许的`Core::progress(64)`调用次数8→1。每次progress内部CQE上限64、provider单次poll批量16不改；
25µs时间预算仍在一次progress返回后检查，不是可抢占的硬截止。减少连续推进可能改善IO回复消费，也可能增加回调/唤醒，需实测。

### S.1 一次构建、功能验证和三臂control

资源空闲后在server1执行。复用现有Folly/依赖、SDK和构建树，增量编译RPC库、IDL生成代码与测试；
不在线重新下载依赖，`git pull`和peer部署需要既有网络。新增回调虚函数与时间戳改变C++布局，必须重建RPC消费者。
依赖、在线/离线准备和独立构建步骤见[构建说明](../../tools/fbthrift-build/README.md)。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  python3 -B - <<'PY_S_IDLE'
from pathlib import Path
import sys, fcntl
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('本项目采集仍在执行；结束且资源空闲后更新')
with open('.fbthrift-lab-results/sdk-baseline.lock', 'a') as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('SDK实验仍在执行；结束后更新')
PY_S_IDLE
  git pull --ff-only
  LAB_S_ROOT=$(mktemp -d /home/bty/fbthrift_diag/urma-s-io-XXXXXXXX)
  printf '%s\n' "$LAB_S_ROOT" > .fbthrift-lab-results/latest-urma-s-root.txt
  printf 'URMA_S_ROOT=%s\n' "$LAB_S_ROOT"
  LAB_S_SOURCE=/home/bty/fbthrift_diag/urma-baseline-pEtrrjlW/rpc/plans/focus-diagnostic-control.json
  test -f "$LAB_S_SOURCE"
  scp -q tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  if bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
      --stages preflight,build,deploy,run,analyze \
      --compiler clang++-17 --c-compiler clang-17 --linker default --jobs 8 \
      --suites functional --scale quick --repeats 1 --urma-memory-mode prefer_hugetlb \
      --urma-shared-poll-timer 1 \
      --output "$LAB_S_ROOT/functional" >"$LAB_S_ROOT/build-functional.log" 2>&1; then
    python3 -B tools/fbthrift-lab/overview_report.py "$LAB_S_ROOT/functional"
  else
    tail -n 80 "$LAB_S_ROOT/build-functional.log"
    exit 2
  fi
  python3 -B tools/fbthrift-lab/convergence_workflow.py "$LAB_S_SOURCE" \
    --phase io-turn --gate-workflow "$LAB_S_ROOT/functional" \
    --output "$LAB_S_ROOT/control" --execute
)
```

负载仍是64B `serialize_cpu`、闭环异步；small=C1/K1，multi=C64/K4；client1IO、server1IO+3CPU。
连接、在途与线程含义见[benchmark说明](../../thrift/benchmark/transport_lab/README.md)。两工作点分别三臂：

| 工作点 | TCP参考 | URMA参考 | 单变量候选 |
|---|---|---|---|
| small | tcp | gather8：active max/min50/8µs、turn8 | gather8-turn1：仅turn1 |
| multi | tcp | gather8-spin8us：active max/min8/8µs、turn8 | gather8-spin8us-turn1：仅turn1 |

所有URMA为SEND、adaptive/timer、shared fixed10µs、SG8、yield0、callback合批0，turn时间预算25µs。
参数`--urma_polls_per_turn`、`--urma_poll_turn_ns`及active/min均校验两端实际输出。
31标准功能后先6次字节验证，再18次交错control，共55对。候选负载名义时间为
`6*(0.2+0.5)+18*(2+15)=310.2秒`，另有31功能、编译、建链、排空和采集。
`io-turn`的runner/分析阶段默认总预算7200秒、每15秒打印进度，清理最多另加30秒；编译和末尾有限打印不在该预算内。
`possibly_active`必须确认退出后再启动下一步。业务/机制最多2页×64KiB，CPU最多2页×32KiB。
退出2既可能是采集失败，也可能只是打印不全：仅当`capture_status=completed`且输出给出未完成页游标时按S.4续读，不能重跑负载。
若采集失败，先读`convergence_failure`及保留日志，不按分页缺口继续执行app/record。

判断按每RPC CPU、QPS、RTT/P99及实际poll/post/timer共同进行；降低计数本身不算性能验收。
默认策略不自动改变；新Native SGE初始化及私有TX原子写优化的整体效果看同版对照，不把跨版变化归给某一条指令。

### S.2 两对app：同请求拆开提交前与提交后时长

S.1采集完成后执行；先固定已测multi8µs参考，和同版TCP比较。新写段与旧四段、replyReady拆分同时输出。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  LAB_S_ROOT=$(cat .fbthrift-lab-results/latest-urma-s-root.txt)
  python3 -B tools/fbthrift-lab/convergence_workflow.py \
    --phase app --reference-control "$LAB_S_ROOT/control" \
    --point multi --arm tcp --arm gather8-spin8us \
    --output "$LAB_S_ROOT/app-multi-tcp-spin8" --execute
  python3 -B tools/fbthrift-lab/convergence_supplement.py "$LAB_S_ROOT" \
    --app-directory "$LAB_S_ROOT/app-multi-tcp-spin8" \
    --section app --section app-threads --section app-cpu --thread-limit 4
)
```

终端在`run.application_stages.server_local.write_split`打印`counts`、`coverage_check`和`partition_sum_check`；
其覆盖校验来自原件的`stage_samples.write_submitted`，无需另打印全部原始样本。先核对覆盖，再看同一有效子集的三项：
`write_begin_to_write_submitted`（进入WriteBatcher至调用transport前）、
`write_submitted_to_write_end`（提交、传输进展和完成回调）、两者总和。
`writeSubmitted`不是设备post或首字节上网时间；回调观测本身也在后半段。普通无FD Rocket路径有观测，FD拆写缺失会单独报告。
保留replyReady的准备/IO交接拆分；不得用两个总体的均值相减，或将wall等待说成CPU执行/OS调度。
app名义负载34秒，另有启动与采集；runner/分析phase预算7200秒，末尾打印另计。补打印每节最多2页×32KiB，线程每端最多4条。
若app业务分页退出2，按S.4先补业务/新阶段，再运行上面的独立上下文补印；不重跑app。

### S.3 两对record：定位剩余每RPC CPU差距

本轮同版multi TCP与8µs候选仍需热点依据；不追加全矩阵PMU/BPF。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  LAB_S_ROOT=$(cat .fbthrift-lab-results/latest-urma-s-root.txt)
  python3 -B tools/fbthrift-lab/convergence_workflow.py \
    --phase perf-record --reference-control "$LAB_S_ROOT/control" \
    --point multi --arm tcp --arm gather8-spin8us \
    --output "$LAB_S_ROOT/record-multi-tcp-spin8" --execute
)
```

每端99Hz、10秒、DWARF8192；summary/no-inline解码预算60秒/端，保留原件和解码状态。
两对业务名义34秒；实际另有采样收尾、解码和有限打印，runner/分析phase预算7200秒，末尾打印另计。
四端点只打印Top8/线程Top4与省略数，最多2页×64KiB，后续只针对未解释的符号/栈展开。
S.1–S.3合计59对。旧1915阶段数据属于50µs SG8，不能替代本轮8µs app；旧Q热点也不能当新制品热点。
如果turn1在S.1出现明确收益，先保留这组既定参考；仅按需要另选turn1和新输出目录追加两臂诊断，不静默改写旧计划。

### S.4 只在输出给出游标时续读

下列`N`必须替换为对应输出实际游标，只执行缺页的命令。只读不启动业务、不修改原件，Ctrl-C不影响保存结果。

```bash
LAB_S_ROOT=$(cat /home/bty/dev_fbthrift/.fbthrift-lab-results/latest-urma-s-root.txt)
# control业务：next_condition
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/convergence_workflow.py \
  --print-existing "$LAB_S_ROOT/control" --start-condition N
# control双端CPU：next_cpu_offset
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/system_terminal.py \
  "$LAB_S_ROOT/control" --section cpu --offset N --max-bytes 32768
# app业务和同请求阶段：app输出的next_condition
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/convergence_workflow.py \
  --print-existing "$LAB_S_ROOT/app-multi-tcp-spin8" --start-condition N
# 独立app上下文某节：supplement_section_end.next_offset；例为app节
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/convergence_supplement.py "$LAB_S_ROOT" \
  --app-directory "$LAB_S_ROOT/app-multi-tcp-spin8" --section app --offset N --thread-limit 4
# record热点：convergence_print_end.next_offset（或profile_end.next_offset）；业务若缺页则另用--start-condition
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/convergence_workflow.py \
  --print-existing "$LAB_S_ROOT/record-multi-tcp-spin8" --profile-offset N
```

无需再补1915旧目录打印。最终仍须完成候选大包READ/WRITE、容量曲线和资源成本复验；本节59对是定位步骤，不是提前冻结基线。

<a id="r-cpu-candidates"></a>
## R. 已完成：空轮询、发送成本和回复交接对照

本节65对及旧app补印已由1915完整回传，结果见[53章](53-20261026-s-spin-window-and-write-handoff.md)。当前只执行上方S；以下保留历史复现。

[1750结果52](52-20261026-r-candidate-costs-and-reply-handoff.md)确认Q的57对已完成，三臂业务和CPU完整。
多连接SG8吞吐高于TCP6.51%，client CPU/RPC仍高89.05%；RX让出仅降低CPU/RPC约0.24%。
本轮私有TX位图批量归还、直接Lease移动和同请求replyReady计时需新构建验证。
Q及更早命令仅保留复现，不重复执行；当前不新增全量record、BPF或SDK矩阵。

### R.0 可选：只读打印已有app上下文

1750已打印channel和server局部阶段；当前独立processor/executor/EventBase、线程及app双端CPU保存于原目录。
本步只补打印，没有新负载，不覆盖旧结果。先确保本项目任务结束后更新工具；更新仓库不会自动替换已部署二进制。
不必等待本步分析才能继续R.1；旧数据不含replyReady，本步仅补独立上下文。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  python3 -B - <<'PY_R_READ_IDLE'
from pathlib import Path
import sys
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('本项目任务仍在执行；结束后更新工具')
PY_R_READ_IDLE
  git pull --ff-only
  python3 -B tools/fbthrift-lab/convergence_supplement.py \
    /home/bty/fbthrift_diag/urma-q-candidate-N9OUXzfi \
    --app-directory /home/bty/fbthrift_diag/urma-q-candidate-N9OUXzfi/app-multi-tcp-gather8 \
    --section app --section app-threads --section app-cpu --thread-limit 4
)
```

正文上限3节×2页×32KiB=192KiB，通常远少于上限；线程明细最多每端4条，保留库存和省略数。
本地只读不设置任务截止，Ctrl-C不影响原件。退出2时查看`section_end`；有`next_offset`才按对应节续读，
读取错误则先处理路径/文件，不重跑旧测试。只读不改原workflow的`reporting_status`。

### R.1 一次构建、功能验证、四臂control

测试资源空闲后，在server1执行。复用现有依赖/构建树，增量编译RPC、序列化生成代码及测试；
本轮时间戳布局改变，需要重建所有依赖该头的RPC消费者。
依赖包含已安装Folly、fbthrift构建工具和URMA SDK，详见[构建依赖、在线/离线与产物](../../tools/fbthrift-build/README.md)。
此流程不重新在线下载依赖，`git pull`及部署peer仍需要既有网络访问。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  python3 -B - <<'PY_R_IDLE'
from pathlib import Path
import sys, fcntl
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('本项目采集仍在执行；结束且资源空闲后更新')
with open('.fbthrift-lab-results/sdk-baseline.lock', 'a') as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('SDK实验仍在执行；结束后更新')
PY_R_IDLE
  git pull --ff-only
  LAB_R_ROOT=$(mktemp -d /home/bty/fbthrift_diag/urma-r-cpu-XXXXXXXX)
  printf '%s\n' "$LAB_R_ROOT" > .fbthrift-lab-results/latest-urma-r-root.txt
  printf 'URMA_R_ROOT=%s\n' "$LAB_R_ROOT"
  LAB_R_SOURCE=/home/bty/fbthrift_diag/urma-baseline-pEtrrjlW/rpc/plans/focus-diagnostic-control.json
  test -f "$LAB_R_SOURCE"
  scp -q tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  if bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
      --stages preflight,build,deploy,run,analyze \
      --compiler clang++-17 --c-compiler clang-17 --linker default --jobs 8 \
      --suites functional --scale quick --repeats 1 --urma-memory-mode prefer_hugetlb \
      --urma-shared-poll-timer 1 \
      --output "$LAB_R_ROOT/functional" >"$LAB_R_ROOT/build-functional.log" 2>&1; then
    python3 -B tools/fbthrift-lab/overview_report.py "$LAB_R_ROOT/functional"
  else
    tail -n 80 "$LAB_R_ROOT/build-functional.log"
    exit 2
  fi
  python3 -B tools/fbthrift-lab/convergence_workflow.py "$LAB_R_SOURCE" \
    --phase cpu-candidates --gate-workflow "$LAB_R_ROOT/functional" \
    --output "$LAB_R_ROOT/control" --execute
)
```

同一Native二进制提供TCP和URMA，旧计划仅复用主机、CPU和负载配置；新31项功能门禁与每次启动复核双端二进制SHA。
四臂如下，所有URMA都为SEND、adaptive、shared timer固定10µs、callback合批关闭、yield关闭。

| arm | gather上限 | active窗口max/min | 要验证的问题 |
|---|---:|---|---|
| tcp | 不适用 | 不适用 | 同版同资源参考，TCP池关闭 |
| gather8 | 8 | 50/8µs | 新版回收实现与已有候选表现 |
| gather12 | 12 | 50/8µs | 减少同write已有Part所需WR/CQE/post |
| gather8-spin8us | 8 | 8/8µs | 减少空poll及client近1核占用，观察唤醒代价 |

真实benchmark参数为`--urma_spin_ns`/`--urma_min_spin_ns`；结果字段为`active_spin_ns`/`min_spin_ns`。
两端实际配置参与验收，不能仅凭计划名称判定已启用。SG12需要设备允许header加12个payload SGE；
功能阶段若能力不足会停止，回传具体能力错误，不改成隐式复制或偷偷退回SG8。

负载仍是64B `serialize_cpu`、闭环异步、small C1/K1与multi C64/K4，client1IO/server1IO+3CPU；
[benchmark说明](../../thrift/benchmark/transport_lab/README.md)解释IDL、负载、连接、线程与同步/异步。
31标准功能之后，先8次按字节验证，再24次交错control（每臂每点3次），R.1共63对。
候选8×(0.2+0.5)+24×(2+15)=413.6秒名义负载时间，另有31功能、建链、排空、采集与编译。
不要把这个数字当整条命令执行时长。

`cpu-candidates` phase默认墙钟预算7200秒、每15秒进度；到期停止自己启动的runner，给30秒清理。
编译不在这项预算内，`possibly_active`必须先确认退出再启动下一项。
业务/机制打印最多2页×64KiB，双端CPU最多2页×32KiB；终端保留游标和省略原因。
若`capture_status=completed`但打印未完退出2，按R.3续页，不重新运行R.1。
只准备计划可去掉最后命令的`--execute`并使用新目录，但前面的整段仍会构建和跑31功能；计划目录也不能重复用作正式输出。

SG12要同时检查WR/Part、post/CQE、CPU/RPC、RTT和错误；8µs候选要同时检查空poll、settime、system CPU及尾延迟。
任何一项只改变counter却没有业务收益，都保留结果并继续归因，不能提前宣布基线通过。

### R.2 接着只采两对app，打印新同请求拆分

R.1成功且资源空闲后执行；同一新制品TCP/SG8 multi各一次，先定位现有候选的回复准备/IO交接。
不会自动运行record。若SG12或8µs候选有明确收益，后续只替换选中的`--arm`并用新目录补其app。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  LAB_R_ROOT=$(cat .fbthrift-lab-results/latest-urma-r-root.txt)
  python3 -B tools/fbthrift-lab/convergence_workflow.py \
    --phase app --reference-control "$LAB_R_ROOT/control" \
    --point multi --arm tcp --arm gather8 \
    --output "$LAB_R_ROOT/app-multi-tcp-gather8" --execute
  python3 -B tools/fbthrift-lab/convergence_supplement.py "$LAB_R_ROOT" \
    --app-directory "$LAB_R_ROOT/app-multi-tcp-gather8" \
    --section app --section app-threads --section app-cpu --thread-limit 4
)
```

app名义负载34秒，另外有启动/采集/分析；默认7200秒上限、15秒进度。
R.1+R.2合计65对，远少于全景矩阵；没有重复旧P/Q实验。
`server_local.process_split`在同一有效样本上给出准备、交接和原process三段；先看reply_ready覆盖，缺失/越界不能按0解释。
准备=processBegin→replyReady（普通CPU路径在executeRequest重设起点），交接=replyReady→processEnd；后者含发布、队列、IO消费，不是纯调度或网络时间。
原四段、handler/serializer和executor/线程分别保留，不把不同样本均值相减拼出总RTT。
若app因有限打印退出2且采集完成，先按R.3补app业务页，再执行上面的补打印命令；不重跑app负载。

### R.3 有游标时继续打印，停止重复采样

只有输出提示缺页时才执行，`N`替换为实际游标：

```bash
LAB_R_ROOT=$(cat /home/bty/dev_fbthrift/.fbthrift-lab-results/latest-urma-r-root.txt)
# 业务：next_condition
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/convergence_workflow.py \
  --print-existing "$LAB_R_ROOT/control" --start-condition N
# CPU：next_cpu_offset
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/system_terminal.py \
  "$LAB_R_ROOT/control" --section cpu --offset N --max-bytes 32768
# app业务/同请求阶段：仅在app的next_condition未打印完时，N取该游标
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/convergence_workflow.py \
  --print-existing "$LAB_R_ROOT/app-multi-tcp-gather8" --start-condition N
# app某节：section_end.next_offset；此处以app为例
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/convergence_supplement.py "$LAB_R_ROOT" \
  --app-directory "$LAB_R_ROOT/app-multi-tcp-gather8" --section app --offset N
```

打印完整后回传终端即可。旧Q热点已经筛选；新制品record只在这轮CPU/阶段仍存在明确未解释路径时选两臂定点采，
不自动重复PMU/BPF或全量日志。性能基线还需最终候选覆盖大包READ/WRITE、资源和容量范围，当前两小包点不能代替最终验收。

<a id="q-candidate"></a>
## Q. 已完成：构建新候选，比较TCP、SG8和接收后让出

本节已由1750完成，只保留历史复现；当前执行上方R。

[1700结果51](51-20261026-q-profile-and-candidate.md)确认P.4两步都已完成，四端解码正常。
旧P二进制仍为33bb，仓库417ed不代表新代码已部署。无需再执行P.4，也不补全量record/BPF。
本轮需要新二进制验证Core空推进、空Lease回收和显式RX让出；收益尚未实测。
RX让出默认关闭，在实际交付接收数据且策略仍允许继续poll时，改为现有EventBase下一轮推进。
它不跳过Core当前批次、硬时间预算、arm后重查、FIN或DMA退役条件。

### Q.1 一次构建、功能门禁与三臂对照

在server1、当前任务结束且测试资源空闲时执行。沿用已有构建树、已安装依赖和SDK做增量构建；
只有`git pull`及向已配置peer部署需要网络，不重新下载Folly等依赖。
完整依赖/离线准备见[构建说明](../../tools/fbthrift-build/README.md)。
下面先完成31项标准功能，再执行6次按字节验证和18次交错control，共55个客户端/服务端进程对。
任一步失败停止；不会自动开始app、record、BPF或SDK测试。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  python3 -B - <<'PY_Q_IDLE'
from pathlib import Path
import sys, fcntl
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('本项目采集仍在执行；结束且资源空闲后更新')
with open('.fbthrift-lab-results/sdk-baseline.lock', 'a') as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('SDK实验仍在执行；结束后更新')
PY_Q_IDLE
  git pull --ff-only
  LAB_Q_ROOT=$(mktemp -d /home/bty/fbthrift_diag/urma-q-candidate-XXXXXXXX)
  printf '%s\n' "$LAB_Q_ROOT" > .fbthrift-lab-results/latest-urma-q-root.txt
  printf 'URMA_Q_ROOT=%s\n' "$LAB_Q_ROOT"
  LAB_Q_SOURCE=/home/bty/fbthrift_diag/urma-baseline-pEtrrjlW/rpc/plans/focus-diagnostic-control.json
  test -f "$LAB_Q_SOURCE"
  scp -q tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  if bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
      --stages preflight,build,deploy,run,analyze \
      --compiler clang++-17 --c-compiler clang-17 --linker default --jobs 8 \
      --suites functional --scale quick --repeats 1 --urma-memory-mode prefer_hugetlb \
      --urma-shared-poll-timer 1 \
      --output "$LAB_Q_ROOT/functional" >"$LAB_Q_ROOT/build-functional.log" 2>&1; then
    python3 -B tools/fbthrift-lab/overview_report.py "$LAB_Q_ROOT/functional"
  else
    tail -n 80 "$LAB_Q_ROOT/build-functional.log"
    exit 2
  fi
  python3 -B tools/fbthrift-lab/convergence_workflow.py "$LAB_Q_SOURCE" \
    --phase candidate --gate-workflow "$LAB_Q_ROOT/functional" \
    --output "$LAB_Q_ROOT/candidate" --execute
)
```

旧计划仅提供既有主机/CPU/工作点等配置，新功能门禁和每次启动都核验当前双端SHA。
不要手动修改原计划或换用旧功能门禁绕过身份校验。若只想检查计划，应复用已完成且SHA匹配的功能门禁，单独执行最后一条candidate命令，
去掉`--execute`并使用另一个不存在的output目录。从头执行整段仍会构建、部署并跑31功能。
准备计划也会创建目录，不能随后在同目录直接追加正式执行。

| arm | 参数 | 作用 |
|---|---|---|
| tcp | 原TCP，TX池关闭 | 同版、同资源框架参照 |
| gather8 | SEND，adaptive固定10µs、shared1、gather8、yield0 | 验证前后版本的空推进/回收成本；旧P作历史参考 |
| gather8-rx-yield | 上一行仅改`--urma_yield_after_rx=1` | 同版单变量验证RX让出；双端都开 |

每臂均测试64B `serialize_cpu` 的C1/K1和C64/K4，client1IO/server1IO+3CPU。
先6次字节校验（每次0.2秒预热+0.5秒测量），后每条件3重复、交错执行18次control
（每次2秒预热+15秒业务窗），
6次功能加18次control名义负载时间310.2秒，另有启动/排空/系统采集与分析。
新二进制基础功能31次与构建时间另计，不能承诺整条命令5分钟完成。

candidate默认phase墙钟预算7200秒，15秒打印进度；超时停止其拥有的runner，另给30秒清理。
`possibly_active`需先确认清理结束，不紧接再启动。编译本身没有这项7200秒预算。
结果默认业务/机制最多2页×64KiB，双端CPU最多2页×32KiB；保留游标和省略原因。
若`capture_status=completed`但因打印未完退出2，只按Q.3补游标，不重跑Q.1；
只读续页不改原`reporting_status`，完整有效的已采集candidate仍可作为Q.2参照。
`rx_progress_yields>0`才证明候选命中；启用但为0是未命中，关闭却大于0是配置/证据错误。
同时查看QPS、RTT分位与max、client CPU/RPC、两端CPU、空poll、settime、切换次数、WR/Part，
不能以单项吞吐提高掩盖更高CPU或尾延迟。

### Q.2 再采两对app，核对当前SG8的阶段

Q.1成功且资源空闲后可执行，不需要等待全量日志分析。它使用Q.1相同制品，
只增加TCP/SG8的multi各一次app，补本轮channel计时和server局部阶段；不作为第四次control。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  LAB_Q_ROOT=$(cat .fbthrift-lab-results/latest-urma-q-root.txt)
  python3 -B tools/fbthrift-lab/convergence_workflow.py \
    --phase app --reference-control "$LAB_Q_ROOT/candidate" \
    --point multi --arm tcp --arm gather8 \
    --output "$LAB_Q_ROOT/app-multi-tcp-gather8" --execute
)
```

名义业务时间34秒，另有进程和分析；同样7200秒phase上限和15秒进度。
Q.1+Q.2总计57对：31标准功能+6候选功能+18控制+2app。
原始channel写完成也可能由响应抢先合成，须连同语义标记解释，不能改称纯网络时延。
若需专门判断yield，后续仅选`--arm gather8 --arm gather8-rx-yield`，另用新app目录；
不因此重复Q.1。当前无需追加record，待control和app指向具体未解释路径再定点采样。

### Q.3 有限打印与必要时只读符号筛选

业务打印有`next_condition`时，仅续打印：

```bash
LAB_Q_ROOT=$(cat /home/bty/dev_fbthrift/.fbthrift-lab-results/latest-urma-q-root.txt)
# 把N替换为返回的next_condition；不启动负载。
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/convergence_workflow.py \
  --print-existing "$LAB_Q_ROOT/candidate" --start-condition N
# 只补CPU时，把N换成next_cpu_offset。
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/system_terminal.py \
  "$LAB_Q_ROOT/candidate" --section cpu --offset N --max-bytes 32768
```

以上N是游标占位，不能照抄为参数。若已完整则不执行。原始输出只回传终端，不需要文件出测试区。
若后续需要旧record中具体Core/clock/poll成本，以下只读打印一次；它是可选补证，不阻止Q.1：

```bash
cd /home/bty/dev_fbthrift
python3 -B tools/fbthrift-lab/profile_terminal.py \
  /home/bty/fbthrift_diag/urma-p-convergence-WICiMNIZ/record-multi-tcp-gather8 \
  --mode perf-record --offset 0 --limit 2 --top 20 --thread-limit 1 \
  --symbol-chars 240 --compact --max-bytes 131072 \
  --symbol-contains 'Core::' --symbol-contains 'poll' --symbol-contains 'clock' \
  --symbol-contains 'Lease::' --symbol-contains 'timerfd' \
  --symbol-contains 'UrmaAsyncTransport::' --symbol-contains 'spin' \
  --symbol-contains 'MetadataPool'
```

匹配大小写敏感的字面量，多个条件取并集；从保存的完整函数名匹配后再截断显示。
线程仍按未筛选的self份额排序，百分比仍用原分母；未命中不代表零开销。
默认只展开最忙线程，两份独立self/children表不相加，也不冒充调用栈。
最多128KiB正文，有游标再续读；不重解码、不调用perf、不新增测试。

<a id="p-results-continuation"></a>
## P.4 已完成步骤：补打印与SG8剩余CPU采样

本节已由1700完成，仅供复现。当前执行上方Q，不重做下面两步。

[1621结果50](50-20261026-p-results-and-convergence.md)已确认31功能、P0的30次、P1的4功能+12性能、
P2的2次app完成。SG8多连接吞吐+49.18%、client CPU/RPC−30.41%，但相对同制品TCP仍约1.94倍CPU/RPC。
现在不要重跑P.0–P.2，也不要先构建覆盖33bb部署制品。下面更新Python工具只影响后续执行；
现有二进制不变。已有任务结束再更新工具；开发分支更新不会自动改变目标运行进程。

### 第一步：只读打印已经采集的结果

在server1执行。补打印工具不使用SSH、不启动新负载、不修改历史分析结果，
也不补造旧文件没有的channel仪表；前面的git更新仍使用已配置的远端连接。
先更新仓库工具，随后输出缺失的multi/timer三次指标、已保存的两端CPU、app独立阶段与线程。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  python3 -B - <<'PY_P_READ_IDLE'
from pathlib import Path
import sys
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('采集仍在执行；结束后再更新工具')
PY_P_READ_IDLE
  git pull --ff-only
  LAB_P_ROOT=/home/bty/fbthrift_diag/urma-p-convergence-WICiMNIZ
  python3 -B tools/fbthrift-lab/convergence_supplement.py "$LAB_P_ROOT"
)
```

五节分别为`control-tail`、`control-cpu`、`gather-cpu`、`app`、`app-threads`。
每节最多两页、每页32KiB，全部正文上限320KiB，另有少量控制行；通常远小于上限。
保留覆盖/省略信息，不打印全量样本。退出0表示所选打印完整，退出2表示仍有游标或读取错误，
不代表已完成的负载失败。原workflow的`reporting_status`不被此只读脚本改写。
如`section_end`仍给出`next_offset`，按它续页，例如：

```bash
python3 -B tools/fbthrift-lab/convergence_supplement.py \
  /home/bty/fbthrift_diag/urma-p-convergence-WICiMNIZ \
  --section control-cpu --offset 12
```

`12`仅是示例，必须替换为实际返回游标。该步骤为本地读取，不设进程截止时间；可Ctrl-C后按节重打，
不会中断测试或损坏原件。server CPU来自已采样的生命周期边界，不能除以client业务窗RPC当成精确CPU/RPC。

### 第二步：仅新增TCP与SG8两对record

测试资源空闲后执行，沿用目前已部署的两端33bb制品。先补打印不要求等待分析结论；这项record
已经针对确定的CPU差距，不再采全量矩阵。默认99Hz、10秒、DWARF8192；summary解码关闭inline。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  LAB_P_ROOT=/home/bty/fbthrift_diag/urma-p-convergence-WICiMNIZ
  scp -q tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  python3 -B tools/fbthrift-lab/convergence_workflow.py \
    --phase perf-record --reference-control "$LAB_P_ROOT/gather-shared" \
    --point multi --arm tcp --arm gather8 \
    --output "$LAB_P_ROOT/record-multi-tcp-gather8" --execute
)
```

gather目录没有TCP；工具只从其已核验父control借用TCP，检查两份原计划、实际执行合同、线程/放置、
采集配置和双端二进制SHA。每次新进程启动前复核制品，若被重建替换就拒绝执行；不要改计划绕过。
若希望只审计划，去掉`--execute`并把output改成独立的`record-multi-tcp-gather8-plan`目录；
它仍会创建计划目录。正式执行必须使用另一个不存在的新目录；没有原目录接续执行入口。
已有结果不要覆盖或混写，重复执行须先判断是否已经完成，不能因目录存在就重新启动相同采集。

名义业务时间2×(2+15)=34秒；另有建链、排空、资源采集、最多每端60秒解码及分析。
默认phase墙钟上限7200秒，每15秒进度；超时停止本次拥有的runner并给30秒清理。
`possibly_active`意味着先确认本次清理，不能紧接启动新负载。指标和热点各最多2页×64KiB，
Top8函数/Top4线程，保留游标；无自动BPF、无自动SDK、无其他工作点。

判读同时看业务QPS/RTT、client CPU/RPC、两端self/children热点和覆盖：

```text
provider poll/锁占比 -> SDK与实际空轮询成本
Core pump/repost/Part管理 -> 本轮轻入口及下一层聚集优化
EventBase/timer/调度 -> 是否需要RX进展后让出或进一步通知合并
编码/解码/处理器 -> 北向对象与传输成本分别处理
```

record下的业务性能用于判断采样扰动，不代替三重复control。
取得这些结果后再构建本轮空推进/仪表修复，执行功能与定点对照；新channel仪表需要新二进制，
用当前33bb读不到它是预期行为。下一阶段先针对热点，不重做全部历史日志。

下面P.0–P.3保留已完成实验的复现步骤，**不是当前待执行清单**。

<a id="p-convergence"></a>
## P. 已完成实验复现：新制品功能、小包收敛与SEND gather候选

本轮改变Core/Native的C++接口布局并增加benchmark采样字段，需要重建并部署两端。
默认gather=1、callback合批关闭；显式gather=8才合并同一已就绪链的注册Part，
不等待、不复制、不增加通信往返。单测或本地TCP通过不是目标URMA功能/性能通过。
本节各phase独立，不自动运行SDK、全景或最终全负载验收；最后一个phase成功也不自动标记基线完成。

### P.0 一次构建、31功能与30次小包控制对照

在server1、现有采集结束且资源空闲后执行。依赖沿用既有离线构建树和本机SDK；
`run-server1.sh`完成增量编译、双端部署与功能检查。完整构建输出留在新目录，终端只给功能概要或失败尾部。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  python3 -B - <<'PY_P_IDLE'
from pathlib import Path
import sys, fcntl
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('本项目采集仍在执行，等结束且测试资源空闲后更新')
with open('.fbthrift-lab-results/sdk-baseline.lock', 'a') as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('SDK实验仍在执行，等结束后更新')
PY_P_IDLE
  git pull --ff-only
  LAB_P_ROOT=$(mktemp -d /home/bty/fbthrift_diag/urma-p-convergence-XXXXXXXX)
  printf '%s\n' "$LAB_P_ROOT" > .fbthrift-lab-results/latest-urma-p-root.txt
  printf 'URMA_P_ROOT=%s\n' "$LAB_P_ROOT"
  LAB_P_SOURCE=/home/bty/fbthrift_diag/urma-baseline-pEtrrjlW/rpc/plans/focus-diagnostic-control.json
  test -f "$LAB_P_SOURCE"
  scp -q tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  if bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
      --stages preflight,build,deploy,run,analyze \
      --compiler clang++-17 --c-compiler clang-17 --linker default --jobs 8 \
      --suites functional --scale quick --repeats 1 --urma-memory-mode prefer_hugetlb \
      --urma-shared-poll-timer 1 \
      --output "$LAB_P_ROOT/functional" >"$LAB_P_ROOT/build-functional.log" 2>&1; then
    python3 -B tools/fbthrift-lab/overview_report.py "$LAB_P_ROOT/functional"
  else
    tail -n 80 "$LAB_P_ROOT/build-functional.log"
    exit 2
  fi
  python3 -B tools/fbthrift-lab/convergence_workflow.py "$LAB_P_SOURCE" \
    --gate-workflow "$LAB_P_ROOT/functional" \
    --output "$LAB_P_ROOT/control" --execute
)
```

负载沿用`serialize_cpu`、64B、client1 IO/server1 IO+3 CPU，分别C1/K1和C64/K4。
每个工作点五个策略、各三次，重复间交错比较；均关闭额外app/record。

| arm | 含义 | 单变量比较 |
|---|---|---|
| tcp | TCP，TX池关闭 | 相同负载/CPU预算的框架对照 |
| timer | SEND，默认adaptive，10µs–1ms，shared0 | 保留默认策略的实际代价 |
| fixed | SEND，adaptive，固定10µs，shared0 | timer→fixed仅改变退避上限 |
| shared | SEND，adaptive，固定10µs，shared1 | fixed→shared仅改变共享timer |
| busy | SEND，busy，shared0 | 与fixed比较轮询模式；实际CPU消耗仍须计量 |

工具核对功能原件/analysis及两端二进制SHA，并在每次新进程启动前重新核验SHA；
这证明可执行文件一致，不代替动态库/SDK身份的完整证明。若门禁失败，不开始性能轮。
原始记录保留参数、错误、时延、CPU、实际Part/成功post分布；不把原先混合postCalls比值当纯数据批量。

### P.1 独立验证真实SEND gather优化

P.0完成并回传后，可以按实际结果选取一个策略做同版gather=1/8。
以下明确选择`shared`，它已有历史K对照依据，但仍需本轮验证；不是自动选择最快一次。
两工作点先做4次字节校验功能，全部通过后才做4条件×3次control。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  LAB_P_ROOT=$(cat .fbthrift-lab-results/latest-urma-p-root.txt)
  python3 -B tools/fbthrift-lab/convergence_workflow.py \
    --phase gather --reference-control "$LAB_P_ROOT/control" --arm shared \
    --output "$LAB_P_ROOT/gather-shared" --execute
)
```

检查实际`send_gather_parts`、`gathered_send_wrs/parts/bytes`、成功WR/post、CQE、CPU/RPC和尾部。
C1也必须比较，防止聚集优化增加低并发时延。没有命中不能声称有效；创建能力不足或不确定post
必须失败并保留证据，不临时复制回退。它优化已经注册的输出链，不是任意业务字段零拷贝或免反序列化。

### P.2 只对具体差距补app或record

以下是C64/K4的TCP与shared单次app示例；只有决定分析该差距时才执行。
旧app客户端三个区间保留算术可加性，但requestSent由响应兼容层补调，不是真实发送边界；
服务端同一CallTimestamps四段可用于本机分析。两端均不能拼成纯网络时延。processor和executor独立采样，不能假设同采样率就能一一关联。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  LAB_P_ROOT=$(cat .fbthrift-lab-results/latest-urma-p-root.txt)
  python3 -B tools/fbthrift-lab/convergence_workflow.py \
    --phase app --reference-control "$LAB_P_ROOT/control" \
    --point multi --arm tcp --arm shared \
    --output "$LAB_P_ROOT/app-multi-tcp-shared" --execute
)
```

需要CPU热点时，把phase改为`perf-record`并使用新output目录；两端99Hz、10秒、DWARF8192，
summary解码、不展开inline，单端解码期限60秒。若分析gather候选，reference改为P.1目录，
arm改为`gather1`与`gather8`。每次只选一个工作点、两个已有策略，不自动追加BPF或其他工作点。

### P.3 寿命、回传与中断

每phase前台串行运行，默认runner+analysis墙钟预算7200秒，可显式设置30–14400秒；
超时仅停止本次拥有的runner并给30秒清理时间，若仍活动会报告`possibly_active`，不要启动下一项。
每对仍沿用计划的就绪、执行及停止期限；identity/分析计入phase墙钟预算，打印另计，不能把名义业务时间当整脚本时限。
本指南源计划为2秒预热+15秒测量：P.0控制轮510秒，P.1约206.8秒，P.2约34秒，
均不含构建、31功能、建链、排空、元数据、解码或打印；构建阶段不受phase7200秒预算约束。

终端每15秒输出一条进度，runner长日志留机。默认指标最多两页，每页64KiB；record再最多两页热点，
每页64KiB，Top8/Top4线程并保留省略量。这是上限，不是承诺每次用满；不输出全部原始时延样本。
`capture_status`与`reporting_status`分开：负载完成而打印未全时不要重跑。
读取结束记录中的`next_condition`或`next_offset`，只读续页，例如已打印前4条件而提示next_condition=4：

```bash
cd /home/bty/dev_fbthrift
LAB_P_ROOT=$(cat .fbthrift-lab-results/latest-urma-p-root.txt)
python3 -B tools/fbthrift-lab/convergence_workflow.py \
  --print-existing "$LAB_P_ROOT/control" --start-condition 4
```

实际游标以本次输出为准；热点续页用`--profile-offset`。输出目录已存在时拒绝重跑，不自动覆盖/续跑未知半成品。
所有phase的`performance_acceptance`保持待审阅；阶段完成、局部收益或本地测试通过均不直接改成首版验收通过。

<a id="o-baseline-v1"></a>
## O. 独立SDK调查：三次SEND定点诊断

[RPC v1](baselines/fbthrift-urma-rpc-v1.json)已包含L完整48次、合同、制品、窗口、范围与同批TCP比较，
K调优与SDK N参考独立保存。它是6dec制品的已测参考，不是最新源码的性能验收。
三次SDK诊断只解释小包原语波动；该步骤自身无需RPC重建。首版性能收敛仍须执行上面的P流程，
不能把历史归档校验或O完成当作整个目标完成。

以下在server1执行；仅准备阶段更新工具，采集阶段使用已有SDK和相同参数。
如果当前不安排SDK诊断，只执行`python3 -B tools/fbthrift-lab/baseline_v1.py --check`即可离线校验。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  python3 -B - <<'PY_O_IDLE'
from pathlib import Path
import sys, fcntl
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('RPC采集仍在执行，等结束且资源空闲后再测试')
with open('.fbthrift-lab-results/sdk-baseline.lock', 'a') as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('SDK测试仍在执行，等结束后再测试')
PY_O_IDLE
  git pull --ff-only
  python3 -B tools/fbthrift-lab/baseline_v1.py --check
  scp -q tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  LAB_O_ROOT=$(mktemp -d /home/bty/fbthrift_diag/urma-o-send-XXXXXXXX)
  printf '%s\n' "$LAB_O_ROOT" > .fbthrift-lab-results/latest-urma-o-send.txt
  printf 'URMA_O_SEND=%s\n' "$LAB_O_ROOT"
  LAB_O_PROBE=/home/bty/fbthrift_diag/urma-baseline-pEtrrjlW/readout-Y3d4WCcr
  python3 -B tools/fbthrift-lab/urma_perftest_workflow.py \
    --server-probe "$LAB_O_PROBE/server-probe.json" \
    --client-probe "$LAB_O_PROBE/client-probe.json" \
    --peer "$LAB_PEER" --server-address 76.53.151.39 \
    --case send_bw --sample-resources --order-policy tool-default \
    --output "$LAB_O_ROOT/run" --execute
)
```

**测什么：** 只取原18项中的SEND64三次，保留原case index、端口、CPU集合、NUMA、inline0、队列、
post16/signal16与默认order。没有固定单核或新批量参数，也不启动perf/BPF。
每端最多12次、约1秒间隔读取本次拥有的进程；输出CPU时间/近似用核、缺页、主线程调度等待/切换、
采样时CPU、允许CPU集合和NUMA映射页数。原始资源记录留在本次目录，终端只回传有界汇总。
调度字段来自主线程，不能冒充所有线程；采样点CPU不能证明两次读取之间没有迁移。

**寿命与退出：** 最多3对SDK进程，`-D 10`仍沿用工具原来的阶段划分；约30秒名义测试参数，
不是整个脚本的硬时限。每对启动/监听/执行90秒预算，采样RPC共享此预算，每次最多5秒；
身份采集、停止和结果读取另有期限。首个执行失败即停；采样不支持或不可用时停止继续采样实验，
保留负载退出与资源覆盖的独立状态，不隐式退化成新的完整18项。缺失字段打印null，不补零。
`resource_status=valid`只说明核心CPU观察窗可计算；可选调度、频率、NUMA字段可能仍缺失，
须同时检查`unsupported_or_partial_files`，不据此认定全部系统字段齐全。

资源读取的端内单调窗口跨越进程运行阶段，未与工具内部有效测量窗精确对齐；
不能拿CPU秒除以工具iterations当CPU/operation。采样也可能扰动结果，本轮只用于定位稳定性线索。
直接回传这段终端，不再重印N/L/M旧结果。成功也不自动扩展参数矩阵或修改全局设置。

后续按结果分流：CPU调度等待或实际落核明显不同，则只验证该因素；字段缺失则修复该字段；
CPU证据不能解释差异时，再选一个低/高吞吐条件补设备侧或post/CQ证据，不连续盲跑完整矩阵。
原始参考可以复算；当前优先完成主要性能差距的收敛，不能以进入前沿研究代替首版验收。

<a id="n-next"></a>
<a id="n-readout"></a>
## N.2 历史只读补打印：1421已完成，无需再次执行

`1403-007`的SDK18/18和TCP2/2均完成。业务摘要错误地只选control，单个完整run展开后的热点记录超过64KiB余量，
因此`baseline_end.complete=false`、`profile_end.next_offset=0`；不是负载或解码失败。
本段只更新server1上的Python打印工具并读取保存文件，不需构建、部署、同步agent或重新解码。
更新前等本checkout正在运行的采集结束；读取路径固定为1403的两个目录，不用可能已变化的latest指针。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  python3 -B - <<'PY_N_READ_IDLE'
from pathlib import Path
import sys, fcntl
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('本checkout采集仍在执行，等结束后更新工具')
with open('.fbthrift-lab-results/sdk-baseline.lock', 'a') as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('SDK测试仍在执行，等结束后更新工具')
PY_N_READ_IDLE
  git pull --ff-only
  LAB_N_SDK=/home/bty/fbthrift_diag/urma-n-sdk-pPc5Zcdj/run
  LAB_N_RECORD=/home/bty/fbthrift_diag/urma-n-profile-4eUf7ZnQ/record
  test -f "$LAB_N_SDK/plan.json"
  test -f "$LAB_N_RECORD/workflow-index.json"
  LAB_N_PRINT_RC=0
  python3 -B tools/fbthrift-lab/urma_perftest_terminal.py "$LAB_N_SDK" \
    --case send_bw --max-bytes 32768 || LAB_N_PRINT_RC=2
  python3 -B tools/fbthrift-lab/baseline_terminal.py "$LAB_N_RECORD" \
    --suite perf-record --max-bytes 65536 || LAB_N_PRINT_RC=2
  for LAB_N_OFFSET in 0 1; do
    python3 -B tools/fbthrift-lab/profile_terminal.py \
      "$LAB_N_RECORD/results/tuning-tcp-tx-pool-perf-record" \
      --mode perf-record --offset "$LAB_N_OFFSET" --limit 1 \
      --top 8 --thread-limit 4 --symbol-chars 160 --compact \
      --max-bytes 65536 || LAB_N_PRINT_RC=2
  done
  printf 'N_READOUT_EXIT=%s\n' "$LAB_N_PRINT_RC"
  exit "$LAB_N_PRINT_RC"
)
```

**寿命与输出：** 启动负载0次、采样0次、解码0次，无等待测试的计时窗口；耗时为git更新和本地读取。
SDK只选三个SEND_BW的argv、原stdout及哈希校验，正文上限32KiB；业务摘要一页64KiB；
热点固定两页各64KiB、每页一个已有run。各节上限包含各自结束记录，不是承诺输出长度；git输出和shell标记另计。
保留两端self/children的Top8与Top4线程、全局分母、截断及省略数量；compact只改变表示，不重算perf比例。
热点较小的线程和低于Top8的符号仍有省略，此步骤用于主要成本归因，不宣称所有热点已输出。

回传整段终端。检查以下结束记录，不只看shell最后一行：

- `sdk_context_end`应覆盖3次、无读取/校验错误，remaining_runs=0；后两轮配置与第一轮分别核对。
- `baseline_end`应选择perf-record，覆盖2次且complete=true；这里的QPS/CPU明确来自采样运行，不混作无采样基线。
- 两个`profile_end`分别覆盖offset0/1；最后一页remaining_runs=0，无read_errors。
  `page_complete`只说明当前页，第一页remaining_runs=1是正常分页。

若业务摘要需要续页，使用同一目录和`--suite perf-record --start-condition <next_condition>`；
若某个热点run仍因预算放不下，保留其offset，仅将该条只读命令的`--max-bytes`改为131072。
SDK同理按其next_offset续读。任何打印缺口都不要通过重跑N.0/N.1解决。

1421已完成本节：目前不追加TCP BPF，SDK三次实际配置已核对一致。后续按O只做SEND定点资源诊断，
不重复整套18项；SDK READ/WRITE的大块参考保留。

## N.0 / N.1 历史执行步骤：1403已完成

### N.0 已完成SDK：tool-default，原队列和inline0不变

1250已证明默认order、inline128可以双机通信；只加order3即bind ioctl失败。
本次只移除原18项的order3，保留inline0及所有队列/批量参数。首项验证这个尚未测过的组合，
成功才继续；失败即停，无重试，不自动改成inline128。结果明确标`order_policy=tool-default`，
实际默认order仍unknown，不和explicit-ol或RPC OL当作相同合同。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  python3 -B - <<'PY_N_SDK_IDLE'
from pathlib import Path
import sys, fcntl
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('RPC采集仍在执行，等待结束')
with open('.fbthrift-lab-results/sdk-baseline.lock', 'a') as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('SDK测试仍在执行，等待结束')
PY_N_SDK_IDLE
  git pull --ff-only
  scp -q tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  LAB_N_SDK=$(mktemp -d /home/bty/fbthrift_diag/urma-n-sdk-XXXXXXXX)
  printf '%s\n' "$LAB_N_SDK" > .fbthrift-lab-results/latest-urma-n-sdk.txt
  printf 'URMA_N_SDK=%s\n' "$LAB_N_SDK"
  LAB_N_PROBE=/home/bty/fbthrift_diag/urma-baseline-pEtrrjlW/readout-Y3d4WCcr
  python3 -B tools/fbthrift-lab/urma_perftest_workflow.py \
    --server-probe "$LAB_N_PROBE/server-probe.json" \
    --client-probe "$LAB_N_PROBE/client-probe.json" \
    --peer "$LAB_PEER" --server-address 76.53.151.39 \
    --order-policy tool-default --output "$LAB_N_SDK/run" --execute
)
```

**寿命与输出：** 最多18对、首失败停止，逐次保存双方状态、工具哈希和原始单位。
每对执行90秒预算，其中监听最多15秒；初始化、停止、取日志另计，不能称总计27分钟硬上限。
只回传此终端。不会升级SDK、改驱动、修改RPC order、构建或部署RPC二进制。
失败时停止双端后自动附PID/时间窗筛出的最近40条journal，5秒查询/10秒RPC预算，最多8KiB正文与1KiB诊断/端。
保留`URMA_N_SDK`目录；不要重新执行旧explicit-ol矩阵。

### N.1 已完成TCP定点record：池关/开各一次，沿用84c制品

N.0成功与否都不阻挡本段；必须等其结束、资源空闲后执行。
本段不重建RPC。server/client二进制哈希与1200一致才开始；源码更新后checkout身份会变化，
不能将新checkout误当运行时代码版本。原control计划继续固定C4/K1/64KiB、线程和绑核。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  python3 -B - <<'PY_N_PROFILE_IDLE'
from pathlib import Path
import sys, fcntl
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('RPC采集仍在执行，等待结束')
with open('.fbthrift-lab-results/sdk-baseline.lock', 'a') as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('SDK测试仍在执行，等待结束')
PY_N_PROFILE_IDLE
  git pull --ff-only
  scp -q tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  test "$(sha256sum install/bin/fbthrift_transport_lab_server | awk '{print $1}')" = \
    99d196e7c26d57d1d1520e985224a0083fba2b8947d06ba98c6e1a3dc65dba95 || {
      echo 'server二进制与1200不同，停止；先核对制品来源'
      exit 2
    }
  test "$(ssh -o BatchMode=yes -o ConnectTimeout=15 "$LAB_PEER" sha256sum /home/bty/dev_fbthrift/install/bin/fbthrift_transport_lab_client | awk '{print $1}')" = \
    2e8fe1b2bac1f262939ba39a6b060920ea963e0cc5e2c0c77381666cb841b7e2 || {
      echo 'client二进制读取失败或与1200不同，停止；先核对制品来源'
      exit 2
    }
  LAB_N_PROFILE=$(mktemp -d /home/bty/fbthrift_diag/urma-n-profile-XXXXXXXX)
  printf '%s\n' "$LAB_N_PROFILE" > .fbthrift-lab-results/latest-urma-n-profile.txt
  printf 'URMA_N_PROFILE=%s\n' "$LAB_N_PROFILE"
  LAB_N_CONTROL=/home/bty/fbthrift_diag/urma-baseline-pEtrrjlW/rpc/plans/focus-diagnostic-control.json
  python3 -B tools/fbthrift-lab/tuning_plans.py "$LAB_N_CONTROL" \
    --kind tcp-tx-pool --repeats 1 --profile-mode perf-record \
    --max-bytes 65536 --output "$LAB_N_PROFILE/record" --execute
)
```

**寿命与输出：** 仅2对RPC。各预热2秒、业务15秒，名义负载下界34秒；启动/排空/采集/解码另计。
每端record10秒、99Hz、DWARF8192；summary解码关闭inline，每端每次60秒上限，共4个解码预算。
保留每次QPS/CPU观察采样扰动，不把record样本权重乘旧control CPU。
每个两对workflow打印baseline与profile各一页、各最多64KiB正文预算，另有进度和结束记录；并非总输出64KiB。
热点先看前12项、前4线程，省略量明确报告；不自动扩容或全量打印。

`tuning_end=completed`不是所有热点均已打印的证明。检查`baseline_end`与`profile_end`：
profile只有`remaining_runs=0`且无读取错误才表示已覆盖所有运行，否则按`profile_end.next_offset`只读续页。
baseline使用独立的`baseline_end.next_condition`，不要将两个游标混用。profile续页示例：

```bash
cd /home/bty/dev_fbthrift
LAB_N_PROFILE=$(cat .fbthrift-lab-results/latest-urma-n-profile.txt)
# 把1替换为终端profile_end给出的next_offset；不要重跑负载。
python3 -B tools/fbthrift-lab/profile_terminal.py \
  "$LAB_N_PROFILE/record/results/tuning-tcp-tx-pool-perf-record" \
  --mode perf-record --offset 1 --limit 2 --top 12 --thread-limit 4 --max-bytes 65536
```

若首个完整run放不下而`next_offset=0`，同一只读命令改`--offset 0 --max-bytes 131072`。
若baseline有省略，按其`next_condition`调用`baseline_terminal.py`续页；不重复执行采样。
目前先回传N.0与N.1。若record仍无法区分TCP、调度和映射系统调用，再用相同工具
`--profile-mode bpf-syscalls --repeats 1`另开新目录，追加2对；本脚本不会自动执行BPF。

<a id="m-next"></a>
## M. 历史步骤：绑定诊断与RPC优化对照已完成

以下保存旧执行步骤与失败现场，当前执行N。M.1的31功能+12control已在1200回传，
M.0R已在1250定位到order路径差异；不要重新执行本节恢复或构建脚本。

[1106-004](../../tmp_log/20261026/1106-004)的两端子命令帮助完整，六个命令、19个必需选项已声明；
`send_lat --version`明确不支持，版本保持unknown。旧probe的退出2来自版本分类，不是通信失败。
本次runner可直接读取这两份旧JSON并复核；不再运行帮助查询。两端工具同SHA，仍不能证明
与本地UMDK源码同版。当前43章命令没有使用未声明的bond选项，不需要因为缺少这些选项改SDK。

<a id="m-bind-recovery"></a>
### 历史 M.0R：最多三对建链诊断，不重跑18项

[本次终端](evidence/20261026-m-sdk-bind-terminal.txt)已到两端`Failed to bind jetty: 0!`，
首对255退出，0/18完成、17项未启动；runner记录的执行区间约0.265秒，没有性能表。runner正确停止，
不是超时或打印预算问题。`0`是参考perftest打印的jetty数组下标，不能读作SDK返回成功；
实际错误码/errno没有打印。旧目录`/home/bty/fbthrift_diag/urma-m-hpWEAiw7/sdk`保留。

同一perftest SHA在Redis历史上也有复杂配置bind失败、简化配置成功，但成功是**localhost**。
成功组同样有priority7、share_jfr和自动jetty ID提示，不能根据这些warning改驱动、强制ID或认定网络故障。
当前默认order如何映射到实际库尚未核对。诊断按以下三步执行，每步成功才继续：

| 步骤 | 参数变化 | 可以判断什么 |
|---|---|---|
| 0 minimal-default | 固定64B/10000次、RC/CTP、inline128；order/队列/bond使用工具默认 | 接近历史成功配置能否在当前双机通信；不是原基线，也不证明实际OL |
| 1 minimal-ol | 相对0仅增加`--order_type 3` | 同工具、相同负载对显式order参数是否敏感；失败仍不等于已知底层errno |
| 2 configured-ol | 恢复原18项首条件的inline0、显式队列与提交配置 | 整个原配置能否恢复；若仅此步失败，队列/inline组合仍需继续隔离，不能单独归因-I0 |

端口每对不同仅用于隔离，CPU/NUMA、设备/EID、双端哈希保持校验。最多3对、首失败停止；
不自动启动18项，不把这三组配置合并成性能重复，不静默修改正式基线。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  python3 -B - <<'PY_M_BIND_IDLE'
from pathlib import Path
import sys, fcntl
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('本项目RPC runner仍在执行；先等待结束')
with open('.fbthrift-lab-results/sdk-baseline.lock', 'a') as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('本项目SDK runner仍在执行；先等待结束')
PY_M_BIND_IDLE
  git pull --ff-only
  scp -q tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  LAB_M_ROOT=$(cat .fbthrift-lab-results/latest-urma-m-root.txt)
  test -d "$LAB_M_ROOT"
  LAB_M_BIND_ROOT=$(mktemp -d "$LAB_M_ROOT/bind-check-XXXXXXXX")
  printf 'SDK_BIND_CHECK_ROOT=%s\n' "$LAB_M_BIND_ROOT"
  LAB_M_PROBE=/home/bty/fbthrift_diag/urma-baseline-pEtrrjlW/readout-Y3d4WCcr
  python3 -B tools/fbthrift-lab/urma_perftest_workflow.py \
    --server-probe "$LAB_M_PROBE/server-probe.json" \
    --client-probe "$LAB_M_PROBE/client-probe.json" \
    --peer "$LAB_PEER" --server-address 76.53.151.39 \
    --output "$LAB_M_BIND_ROOT/run" --bind-check --execute
)
```

回传这段终端即可，无需重新打印帮助或旧L表。每对仍有90秒执行预算、其中15秒监听就绪预算，
初始化/SSH/清理另计；三步都成功也不会自动运行其他负载。失败时先停止双端，再尽力读取
本次子进程PID、当前boot、当地启动到首次观察退出时间范围内的最近40条journal，每端查询最多5秒，
终端最多8KiB正文和1KiB诊断。`no_entries/unavailable/timeout`均显式保留，不代表provider没有错误；
这些是PID与时间窗筛出的候选日志，不能独立证明进程代次或实际errno，也不是全机kernel日志。
工具缺失不安装，权限不足不提权，原件留机，省略字节数显式打印。
输出的`ldd`仅说明链接器解析结果，不证明所有实际dlopen provider库或ABI相同。

M.1可以独立推进；perftest参数诊断不是RPC优化测试的先决条件。仍须串行使用测试资源、
通过新制品31项功能后才跑12项control。两条路径分别记录成功与失败，不借用彼此的验收结果。


### M.0 原18对SDK基线入口（当前暂停，保留复现）

测试资源空闲且原采集结束后，在server1执行。只更新脚本，不构建或替换RPC二进制。
复用已安装perftest，不改变驱动、库、设备配置。18对为六条件×3，首项SEND_LAT/64B先验证
资源创建与通信；失败停止，不继续批量失败。逐次核对perftest哈希，保留两端退出和表头单位。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  python3 -B - <<'PY_M_IDLE'
from pathlib import Path
import sys
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('本项目runner仍在执行；先等待结束')
PY_M_IDLE
  git pull --ff-only
  scp -q tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  LAB_M_ROOT=$(mktemp -d /home/bty/fbthrift_diag/urma-m-XXXXXXXX)
  printf '%s\n' "$LAB_M_ROOT" > .fbthrift-lab-results/latest-urma-m-root.txt
  printf 'URMA_M_ROOT=%s\n' "$LAB_M_ROOT"
  git rev-parse HEAD
  LAB_M_PROBE=/home/bty/fbthrift_diag/urma-baseline-pEtrrjlW/readout-Y3d4WCcr
  python3 -B tools/fbthrift-lab/urma_perftest_workflow.py \
    --server-probe "$LAB_M_PROBE/server-probe.json" \
    --client-probe "$LAB_M_PROBE/client-probe.json" \
    --peer "$LAB_PEER" --server-address 76.53.151.39 \
    --output "$LAB_M_ROOT/sdk" --execute
)
```

工具将预览计划、每次开始/结束、表格、警告与六项汇总打印为JSONL。原件留在`URMA_M_ROOT/sdk`；
只回传终端，不需传文件。不加`--execute`只生成计划；再次运行须换新output，防止覆盖或误续跑。
`numactl`缺失、哈希改变、资源/通信失败、任一端非零、输出文件缺失或结果表不完整都会停止。
监听检查只读本次子进程的socket，不额外连接perftest控制端口。执行锁阻止本checkout的SDK重复启动；
它不能证明其他用户或其他checkout没有占设备，仍沿用人工确认的环境空闲前提。

**执行寿命：** 前台一次性串行，无自动重试。每对从server启动开始最多90秒执行预算；
其中server监听就绪最多15秒。超时先尝试停止两端本次拥有的进程，再读取日志。
初始化、SSH、停止与日志读取各有独立期限，不计入90秒，不承诺整个脚本27分钟硬结束。
9对带宽使用`-D 10`，另9对latency使用10000次；其统计窗口与RPC不同，见[43.3](43-urma-performance-baseline.md#3-原语测试有哪些容易误读的地方)。
每端完整stdout捕获上限1MiB；终端仅表格、有限诊断、首重复配置摘录，省略量显式打印。
这是原语latency/BW基线，不包含同窗CPU/PMU采样，也不能把SDK latency从RPC RTT中相减得软件开销。

### M.1 新运行时：构建、31功能、两组各6次control

本段与SDK诊断独立，测试环境空闲后可执行。SDK bind失败不证明RPC路径失效；
新代码改变Core默认回调内提交策略，并新增可选TCP TX池；
必须重建双端，旧L/K二进制及其成绩不改写。31功能采用默认callback合批开启，shared=1；
随后对照在同一新制品内切换callback0/1，以及TCP TX池0/16槽。无需再跑旧48条件或全量record/BPF。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  LAB_M_ROOT=$(cat .fbthrift-lab-results/latest-urma-m-root.txt)
  test -d "$LAB_M_ROOT"
  LAB_M_CONTROL=/home/bty/fbthrift_diag/urma-baseline-pEtrrjlW/rpc/plans/focus-diagnostic-control.json
  test -f "$LAB_M_CONTROL"
  python3 -B - <<'PY_M_BUILD_IDLE'
from pathlib import Path
import sys, fcntl
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('本项目runner仍在执行；先等待结束')
with open('.fbthrift-lab-results/sdk-baseline.lock', 'a') as lock:
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('本项目SDK runner仍在执行；先等待结束')
PY_M_BUILD_IDLE
  git pull --ff-only
  scp -q tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  if bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
      --stages preflight,build,deploy,run,analyze \
      --compiler clang++-17 --c-compiler clang-17 --linker default --jobs 8 \
      --suites functional --scale quick --repeats 1 --urma-memory-mode prefer_hugetlb \
      --urma-shared-poll-timer 1 \
      --output "$LAB_M_ROOT/functional" >"$LAB_M_ROOT/build-functional.log" 2>&1; then
    python3 -B tools/fbthrift-lab/overview_report.py "$LAB_M_ROOT/functional"
  else
    tail -n 80 "$LAB_M_ROOT/build-functional.log"
    exit 2
  fi
  python3 -B tools/fbthrift-lab/tuning_plans.py "$LAB_M_CONTROL" \
    --kind callback-batch --repeats 3 --max-bytes 65536 \
    --output "$LAB_M_ROOT/callback" --execute
  python3 -B tools/fbthrift-lab/tuning_plans.py "$LAB_M_CONTROL" \
    --kind tcp-tx-pool --repeats 3 --max-bytes 65536 \
    --output "$LAB_M_ROOT/tcp-pool" --execute
  printf 'URMA_M_CONTROL_COMPLETE=%s\n' "$LAB_M_ROOT"
)
```

**执行寿命：** 31项功能+12对control，一次性串行，不自动重试。12轮预热2秒+业务15秒的合计
下界204秒；构建、功能、启动、排空、分析另计，实际子步骤期限继承源计划。
每组6次仅打印一份有限baseline，不再自动追加CPU/app/transport/threads/OS多份重复正文。
各组终端预算64KiB包含身份、实际合同、六次窗口、CPU、缺页、延迟及传输/内存池计数；
若出现省略，按`baseline_end`续打同目录，不重跑负载。整个终端还含runner进度、功能摘要及SDK结果，
64KiB不是整个脚本的总输出硬上限。两段均不应与其他测量同时启动。

| 对照 | 固定合同 | 验证字段与判断 |
|---|---|---|
| callback0/1，各3次 | SEND64B/C64/K4，adaptive/timer，固定10µs，shared1，batch/signal16 | 两端实际`callback_batch_writes`匹配；`callback_batched_writes`、WR/post、WR/CQE与QPS、CPU/RPC、P99/max一起看。计数0表示该路径未命中，不能把差值归因此机制；首响应可能等待同批后续回调，需查时延代价 |
| TCP池关/开，各3次 | serialize_cpu64KiB/C4/K1；每client IO线程16×128KiB，2MiB数据池 | `tcp_tx_pool.enabled/status`、初始化worker数、miss/oversized/metadata failure、live slots、保留字节；miss/error为0、结束live为0。对比minor fault、system/total CPU/RPC、QPS和尾延迟。只改请求编码TX；RX分配和对象物化仍在 |

两组都必须同制品、相同线程/绑核/NUMA、无错误，不能拿旧K/L作为第三实验臂计算补丁增量。
transport和pool计数含预热/排空；`peak_live_slots_sum`是各worker峰值之和，不是同时峰值；
旧制品缺字段为unknown，不补零。池默认关闭、固定容量、耗尽即失败，不允许热路径扩容掩盖。
若收益/退化明确，再只对对应两臂各补一次app或record；TCP故障候选必要时补minor-fault调用栈与映射汇总。
若结果相近且区间重叠，先看命中与有效样本，再决定重复次数，不立即恢复全景采集。


<a id="l-baseline"></a>
## L. 历史步骤：RPC及帮助核对均已完成

<a id="l-print-recovery"></a>
### 已完成：两端帮助探针（1106已回传，不重复执行）

1030-002中的`capture_status=completed`说明负载完成。`print_returncode=2`来自100KiB
打印预算，不能据此重跑RPC。其两次全表输出完全重复；缺失的WRITE_IMM/64B/C64/K4三次
已在[1040-003](../../tmp_log/20261026/1040-003)用204800预算补齐，48条全部返回，无须再打印。
原语工具也已找到；此前顶层`--help/--version`只返回命令列表，不能据此判设备不可用。

测试资源空闲、原runner结束后，在server1执行以下一次性脚本。它更新Python工具、读取
结果目录，并只查询工具帮助/版本和sysfs；不构建、替换运行二进制或启动原语/RPC负载。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  python3 -B - <<'PY_L_RECOVERY_IDLE'
from pathlib import Path
import sys
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('本项目runner仍在执行；先等待结束，不更新采集中的工具')
PY_L_RECOVERY_IDLE
  git pull --ff-only
  scp -q tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  LAB_L_ROOT=/home/bty/fbthrift_diag/urma-baseline-pEtrrjlW
  test -d "$LAB_L_ROOT/rpc"
  LAB_L_REVIEW=$(mktemp -d "$LAB_L_ROOT/readout-XXXXXXXX")
  printf 'BASELINE_READOUT_ROOT=%s\n' "$LAB_L_REVIEW"
  git rev-parse HEAD
  LAB_SERVER_PROBE_RC=0
  python3 -B tools/fbthrift-lab/urma_baseline_probe.py --device bonding_dev_0 --eid-index 0 \
    >"$LAB_L_REVIEW/server-probe.json" || LAB_SERVER_PROBE_RC=$?
  cat "$LAB_L_REVIEW/server-probe.json"
  LAB_CLIENT_PROBE_RC=0
  ssh -T -o BatchMode=yes -o ConnectTimeout=10 "$LAB_PEER" \
    'cd /home/bty/dev_fbthrift && python3 -B tools/fbthrift-lab/urma_baseline_probe.py --device bonding_dev_0 --eid-index 0' \
    >"$LAB_L_REVIEW/client-probe.json" || LAB_CLIENT_PROBE_RC=$?
  cat "$LAB_L_REVIEW/client-probe.json"
  printf 'BASELINE_READOUT_EXIT server_probe=%s client_probe=%s\n' \
    "$LAB_SERVER_PROBE_RC" "$LAB_CLIENT_PROBE_RC"
  if [ "$LAB_SERVER_PROBE_RC" -ne 0 ] || [ "$LAB_CLIENT_PROBE_RC" -ne 0 ]; then exit 2; fi
)
```

**寿命与输出：** 前台执行一次，不循环、不自动重试。只打印两条probe及状态；每端最多4个
帮助/版本子命令，每个5秒，故两端子命令合计超时预算最多40秒，另计SSH、文件读取及
工具更新耗时，不承诺整个脚本40秒结束。原件和旧probe不覆盖，新输出放在readout子目录。
回传这段终端即可。probe非零仍会继续收集另一端；版本未知与设备通信未测试分别打印，
不能将`inventory_incomplete`解释为通信失败。

已完成的1040打印显示`printed_conditions=16,printed_runs=48,complete=true`且省略为0。
新工具的按条件选择和续打仍保留，供以后报告超预算时使用；当前不需要调用。

下面L.0/L.1保留原基线的复现入口，**1030这批已完成，不接着执行**。

L不修改运行时、不构建、不部署二进制。K的两端制品先固定；共享timer已调优工作点
另按K保存，不把其10µs配置推广到其他负载。下面RPC表沿用原保存计划的默认
adaptive/timer配置；计划参数、CPU/NUMA、池大小、profile开关都由工具校验并保留。
旧F.2目录仅提供配置，不提供本次成绩。不要改用K目录作来源，它有shared0/1重复条件。

### L.0 历史入口：更新工具，打印两端原语能力（不运行负载）

在测试资源空闲、现有采集结束后，在server1执行一次：

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  python3 -B - <<'PY_L_IDLE'
from pathlib import Path
import sys
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('本项目runner仍在执行；先等待结束，不更新采集中的工具')
PY_L_IDLE
  git pull --ff-only
  scp -q tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  LAB_L_ROOT=$(mktemp -d /home/bty/fbthrift_diag/urma-baseline-XXXXXXXX)
  printf '%s\n' "$LAB_L_ROOT" > .fbthrift-lab-results/latest-urma-baseline-root.txt
  printf 'URMA_BASELINE_ROOT=%s\n' "$LAB_L_ROOT"
  git rev-parse HEAD
  LAB_SERVER_PROBE_RC=0
  python3 -B tools/fbthrift-lab/urma_baseline_probe.py \
    --device bonding_dev_0 --eid-index 0 >"$LAB_L_ROOT/server-probe.json" || LAB_SERVER_PROBE_RC=$?
  cat "$LAB_L_ROOT/server-probe.json"
  LAB_CLIENT_PROBE_RC=0
  ssh -T -o BatchMode=yes -o ConnectTimeout=10 "$LAB_PEER" \
    'cd /home/bty/dev_fbthrift && python3 -B tools/fbthrift-lab/urma_baseline_probe.py --device bonding_dev_0 --eid-index 0' \
    >"$LAB_L_ROOT/client-probe.json" || LAB_CLIENT_PROBE_RC=$?
  cat "$LAB_L_ROOT/client-probe.json"
  printf 'BASELINE_PROBE_EXIT server=%s client=%s\n' "$LAB_SERVER_PROBE_RC" "$LAB_CLIENT_PROBE_RC"
  if [ "$LAB_SERVER_PROBE_RC" -ne 0 ] || [ "$LAB_CLIENT_PROBE_RC" -ne 0 ]; then exit 2; fi
)
```

这是一次性只读操作：每端最多4个固定help/version查询，每个最多5秒，只打印有限身份、选项和sysfs。
探针非零通常表示工具缺失/帮助不完整，不等于URMA通信失败；把结果回传即可，不要
因此升级驱动或重新安装SDK。原语负载尚未启动。若目标二进制有其他路径，按43章
用`--binary`明确指定已安装工具。实际SDK库身份与perftest程序身份分别保留。

### L.1 已完成：16条件×3次RPC control（历史复现）

L.0缺少perftest不会阻止这个已支持的RPC基线；前提是K制品仍在、环境空闲。
本段先核对K的两端二进制hash，任一变化即停止，避免把未验收制品混进基线。
若需要换制品，应另建实验版本并先功能验收，不删除这个检查凑过关。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  LAB_L_ROOT=$(cat .fbthrift-lab-results/latest-urma-baseline-root.txt)
  test -d "$LAB_L_ROOT"
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  LAB_L_SERVER_SHA=$(sha256sum install/bin/fbthrift_transport_lab_server)
  LAB_L_CLIENT_SHA=$(ssh -T -o BatchMode=yes -o ConnectTimeout=10 "$LAB_PEER" \
    'sha256sum /home/bty/dev_fbthrift/install/bin/fbthrift_transport_lab_client')
  printf 'BASELINE_SERVER_BINARY=%s\nBASELINE_CLIENT_BINARY=%s\n' "$LAB_L_SERVER_SHA" "$LAB_L_CLIENT_SHA"
  test "${LAB_L_SERVER_SHA%% *}" = 354ef35236910143432c350b33374f7ee7cd27d195f465d410818d846ef4368d
  test "${LAB_L_CLIENT_SHA%% *}" = a1ad5cdb5cf864e3b3dda55d9cbdd02ce6b04f908bb666efde9055febea3b04e
  python3 -B tools/fbthrift-lab/focused_workflow.py \
    /home/bty/fbthrift_diag/owner-rx-retire-RVaAs3uZ/after \
    --group hotpath --group large --layers diagnostic-control --repeats 3 \
    --print-section baseline --output "$LAB_L_ROOT/rpc" --execute
  printf 'RPC_BASELINE_COMPLETE=%s\n' "$LAB_L_ROOT/rpc"
)
```

四种传输TCP/SEND/WRITE_IMM/READ，每种四负载：64B/C1/K1、64B/C64/K4、
64KiB/C4/K1、2MiB/C1/K1。总48对进程；每次2秒预热+15秒业务窗的合计下界为
**816秒（13分36秒）**，另有启动、排空和汇总。不是13分36秒硬超时；各子步骤仍受
原计划期限控制。前台串行、失败即停、不自动重试，不运行app/stat/record/BPF。
不要求重复K功能或I退役。生成计划默认不执行；若只需预览，去掉`--execute`并换新输出目录。

最后的`baseline`节使用[baseline_terminal.py](../../tools/fbthrift-lab/baseline_terminal.py)，
默认输出预算100KiB：身份/执行合同去重，保留各条件三次读数、hash、运行ID、窗口/缺项、实测内存
与传输效率摘要。合同包含实际线程/绑核/环境参数，终端只打印安全白名单及hash，不展开环境。
失败项同时保留原件与分析复校的有界原因。缺失为null；不同制品/合同/实际内存模式不合成一组。缺项或超预算保留状态，
不补零、不把“打印完成”当性能验收。只回传终端摘要和`URMA_BASELINE_ROOT`，原件留机。

### L.2 后续报告的补打印方法、原语基线和穿刺

当前1030缺口已由1040补齐，不再执行本段。以后新打印器按完整条件块控制预算，并给出
`next_condition`；按该编号续打原目录。例如报告下一编号是15时：

```bash
(
  cd /home/bty/dev_fbthrift || exit
  LAB_L_ROOT=$(cat .fbthrift-lab-results/latest-urma-baseline-root.txt) || exit
  python3 -B tools/fbthrift-lab/baseline_terminal.py "$LAB_L_ROOT/rpc" --start-condition 15 --max-bytes 32768
)
```

`--condition N`可重复以选择多个缺项，不能与`--start-condition`并用；编号来自原完整
总体，不因选择重新编号。若单个完整条件块超预算，只增大该补打印预算，不从头打印。
只有明确缺失/异常的条件，才用[诊断参考](20-performance-diagnostics-reference.md)展开
对应run。K已有结果不再补全量线程/OS。现有L control会保留低频进程快照，需归因时再读取。

L.0确认目标选项和资源能力后，按[43.4原语表](43-urma-performance-baseline.md#4-最小-sdk-基线六个条件各三次)
执行6条件各3次，共18对原语测试；原语不会由上面脚本自动启动。SDK测试命令已给出，
规范双机Core benchmark尚未交付，不能用功能例子替代其成绩。之后优先比较实际批量、
同owner多源SG、CPU/EVB交接；只对出现差异的条件补采。同窗CPU与尾延迟必须与QPS一起看，
不以原语半RTT或连续SGE结果替代完整RPC收益。

TCP64KiB/C4/K1有约77万—82万client minor faults和较高system CPU，是后续定向候选。
现有`tuning_plans.py --kind allocator`支持glibc默认与进程局部mmap8MiB/trim16MiB对照；
若开展，只从L选择这一TCP条件，2策略×3次共6次，预热/业务下界102秒，不运行全量allocator矩阵。
该开关同时作用双端，不能只据结果归因client；RSS/CPU/尾部一起比较。其后只对该条件追加
低频minor-fault栈与mmap/munmap/madvise/brk汇总，并保存未采样control。当前探针脚本
不自动启动此实验，也不改全局allocator；源码候选与已实现优化见44章。

<a id="k-待执行到期续跑功能与六轮对照"></a>
## K. 已完成：到期续跑功能与六轮对照（历史复现）

K已由0939-001完成，结果见42章；以下保留原复现命令，不作为下一步重复执行。原实验因 `SharedPollTimer` 调度与取消路径修改，使用新制品验收。
条件仍是 SEND64B/C64/K4、fixed10µs、shared=0/1 各三次；两组使用同一新二进制。
新实现只影响 shared=1，默认仍关闭。先跑 31 功能，再跑 6 control；本脚本不自动追加
record、BPF、旧退役实验或 SG 测试。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  python3 -B - <<'PY_K_IDLE'
from pathlib import Path
import sys
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('本项目runner仍在执行；先等待结束，不更新采集中的工具')
PY_K_IDLE
  git pull --ff-only
  scp -q tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  LAB_K_ROOT=$(mktemp -d /home/bty/fbthrift_diag/timer-continuation-XXXXXXXX)
  printf 'TIMER_CONTINUATION_ROOT=%s\n' "$LAB_K_ROOT"
  git rev-parse HEAD
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  if bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
      --stages preflight,build,deploy,run,analyze \
      --compiler clang++-17 --c-compiler clang-17 --linker default --jobs 8 \
      --suites functional --scale quick --repeats 1 --urma-memory-mode prefer_hugetlb \
      --urma-shared-poll-timer 1 \
      --output "$LAB_K_ROOT/functional" >"$LAB_K_ROOT/build-functional.log" 2>&1; then
    python3 -B tools/fbthrift-lab/overview_report.py "$LAB_K_ROOT/functional"
  else
    tail -n 80 "$LAB_K_ROOT/build-functional.log"
    exit 2
  fi
  python3 -B tools/fbthrift-lab/focused_workflow.py \
    /home/bty/fbthrift_diag/owner-rx-retire-RVaAs3uZ/after \
    --group multi --variant send --shared-poll-timer --fixed-idle-poll-ns 10000 \
    --layers diagnostic-control --repeats 3 \
    --print-section identity --print-section cpu --print-section transport --print-section threads \
    --output "$LAB_K_ROOT/control" --execute
  printf 'TIMER_CONTINUATION_COMPLETE=%s\n' "$LAB_K_ROOT"
)
```

**执行次数与寿命：** 前台一次性执行，31 功能+6 control，失败即停、不自动重试。
六轮预热与业务窗的合计下界 102 秒；构建、启动、排空、功能与打印另计。输出目录
独立，历史 F.2 路径仅提供计划参数和环境，不借用它的性能成绩。脚本会在更新前检查
本工程 runner；不要在占用中的测试机另起同端口负载。开发机推送不会更新正在运行的目标进程。

**回传范围：** 只需终端摘要及 `TIMER_CONTINUATION_ROOT`。保存目录内原件，首次
仅打印 identity/CPU/transport/threads；不要整包外传，不用全量 cat JSONL/perf。
若出现分页提示，只按提示续打同目录的剩余页；补打印不会重新运行负载。

**验收：** 先看 31 功能、6 control 全部完成、错误/超时/取消为 0、两端实际 shared
设置匹配、相同二进制身份。然后比较 QPS/RTT/P99/max、client CPU/RPC、thread
runqueue/voluntary 及下面三类计数：

```text
poll_timer_due_continuations : 实际执行的用户态续跑批次，允许一次派发0节点
poll_timer_dispatches        : FD read 与用户态续跑合计的逻辑派发
poll_timer_settime/read_*    : 物理操作；不是前两者的同义词
```

新 shared=0 应报告 continuation=0；新 shared=1 是否命中由实际负载决定，不预设必须
大于 0。旧制品缺字段输出 null，不算有效零。若 shared=1 全为 0，就不能把性能差值归
到该优化；若 CPU 或尾延迟退化，保留结果、默认仍 0。生命周期 timer 计数不除以
15 秒当业务窗 syscall 速率，`dispatches/read_events` 现在包含用户态续跑的贡献。

K 内是同制品 shared0/1 对照；J 与 K 制品不同，不能把 J 当第三实验臂计算该补丁
的独立收益。若要严格区分补丁增量，需要在相同环境、交错次序重建旧/新制品并固定
shared=1；只有 K 确有候选收益时才追加，不默认把采集翻倍。

只有 K 中仍有解释不清的 CPU/尾延迟变化，才对一组 shared0/1 追加 owner TID 的
短时 epoll/阻塞采样：次数、累计/分位阻塞时间、ready 数、时间窗和丢事件数必须一起
输出，并留未采样 control 判断扰动。现有聚合切换数不够确认具体锁；本轮先不为它
运行全景 BPF。SG 离线 probe 可独立在开发机运行，命令见40章，不占双机环境。

## J. 已完成实验的复现入口：共享timer功能验收与六轮同制品对照

新开关`--urma_shared_poll_timer=1`让同EventBase连接共用timerfd；默认0仍走原路径。先31功能直接验共享模式，再固定min=max10µs，shared=0/1各三轮control。两端、同一制品、同负载，只有共享开关不同。保持batch/signal16、turn8次/25µs及spin50/8µs；不叠加驱动参数或JFCE改动。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  python3 -B - <<'PY_J_IDLE'
from pathlib import Path
import sys
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('本项目runner仍在执行；先等待结束，不更新采集中的工具')
PY_J_IDLE
  git pull --ff-only
  scp -q tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  LAB_J_ROOT=$(mktemp -d /home/bty/fbthrift_diag/shared-timer-XXXXXXXX)
  printf 'SHARED_TIMER_ROOT=%s\n' "$LAB_J_ROOT"
  git rev-parse HEAD
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  if bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
      --stages preflight,build,deploy,run,analyze \
      --compiler clang++-17 --c-compiler clang-17 --linker default --jobs 8 \
      --suites functional --scale quick --repeats 1 --urma-memory-mode prefer_hugetlb \
      --urma-shared-poll-timer 1 \
      --output "$LAB_J_ROOT/functional" >"$LAB_J_ROOT/build-functional.log" 2>&1; then
    python3 -B tools/fbthrift-lab/overview_report.py "$LAB_J_ROOT/functional"
  else
    tail -n 80 "$LAB_J_ROOT/build-functional.log"
    exit 2
  fi
  python3 -B tools/fbthrift-lab/focused_workflow.py \
    /home/bty/fbthrift_diag/owner-rx-retire-RVaAs3uZ/after \
    --group multi --variant send --shared-poll-timer --fixed-idle-poll-ns 10000 \
    --layers diagnostic-control --repeats 3 \
    --print-section identity --print-section cpu --print-section transport --print-section threads \
    --output "$LAB_J_ROOT/control" --execute
  printf 'SHARED_TIMER_COMPLETE=%s\n' "$LAB_J_ROOT"
)
```

前台一次执行，共37次（31功能+6control），失败即停、不自动重试。六轮control的warmup+measure下界合计102秒；功能、构建、启动、退出与汇总另计，不承诺固定总时长。共享timer改变回调取消/寿命，因此需要功能及大包/池场景验收；I已通过的六项退役不为本次重复执行，后台provider退役算法没有修改。

只回传上述终端和`SHARED_TIMER_ROOT`。成功不打印构建日志、全OS、record或BPF。四个节保留身份、QPS/RTT/P99/max、CPU、timer操作、线程；本轮无需追索I省略的3808条符号明细。若终端截断，保留原目录，只补缺失节，不重跑负载。

验收顺序：先功能、错误/超时及strict条件的零staging验收，确认双方实际`shared_poll_timer`与plan一致；再比较CPU/RPC及吞吐/时延。`poll_timer_settime_calls`包含disarm子集，`read_calls`含重试，`read_events`为成功读到expiration，`dispatches`是逻辑连接派发；共享owner的每次物理操作只记到一个选定的存活连接，可在同端连接间求和；read归属最早待处理或首个仍注册连接，仅为不重复记账，不代表该连接独自造成了此操作。计数为transport快照前的寿命累计，关闭后的最终清理可能不在内，不能当成业务窗口精确syscall速率，也不把两个端点相加为RTT。

物理调用减少仍不自动证明性能收益；若树操作/派发使CPU或尾延迟退化，保留结果并保持默认0。多连接越多不保证收益越大，deadline分布和EventBase交接决定可合并数量。本轮不修改SDK锁、JFCE或`jfc_arm_mode`，也不继续扫描timer参数。

## I. 已完成：新退役调度验收与两项timer record

本次源码减少一次重复时钟读取，并使后台退役在有进展时有界快重试、无进展时退避。默认轮询配置不变，DMA/最后引用条件不放宽。先31功能及六项退役检查，再运行SEND64B/C64/K4的1ms/10µs各一次record。两组均使用新制品，只比较采样CPU构成；吞吐取舍继续以H control为准。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  python3 -B - <<'PY_I_IDLE'
from pathlib import Path
import sys
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('本项目runner仍在执行；先等待结束，不更新采集中的工具')
PY_I_IDLE
  git pull --ff-only
  scp -q tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  LAB_I_ROOT=$(mktemp -d /home/bty/fbthrift_diag/retire-progress-profile-XXXXXXXX)
  printf 'RETIRE_PROGRESS_PROFILE_ROOT=%s\n' "$LAB_I_ROOT"
  git rev-parse HEAD
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  if bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
      --stages preflight,build,deploy,run,analyze \
      --compiler clang++-17 --c-compiler clang-17 --linker default --jobs 8 \
      --suites functional --scale quick --repeats 1 --urma-memory-mode prefer_hugetlb \
      --output "$LAB_I_ROOT/functional" >"$LAB_I_ROOT/build-functional.log" 2>&1; then
    python3 -B tools/fbthrift-lab/overview_report.py "$LAB_I_ROOT/functional"
  else
    tail -n 80 "$LAB_I_ROOT/build-functional.log"
    exit 2
  fi
  python3 -B tools/fbthrift-lab/urma_notification_probe.py
  ssh -o BatchMode=yes -o ConnectTimeout=15 "$LAB_PEER" \
    'python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/urma_notification_probe.py'
  python3 -B tools/fbthrift-lab/retirement_workflow.py \
    /home/bty/fbthrift_diag/panorama-MKmv3gTz/run \
    --retirement-wait-ms 5000 --summary-only \
    --output "$LAB_I_ROOT/retirement" --execute
  python3 -B tools/fbthrift-lab/focused_workflow.py \
    /home/bty/fbthrift_diag/owner-rx-retire-RVaAs3uZ/after \
    --group multi --variant send --idle-poll-max-ns 10000 \
    --layers perf-record --print-section identity \
    --output "$LAB_I_ROOT/profile" --execute
  python3 -B - "$LAB_I_ROOT/profile/results/focus-perf-record" <<'PY_I_PRINT'
import json, sys
from pathlib import Path
sys.path.insert(0, 'tools/fbthrift-lab')
import profile_terminal
terminal = {}
def emit(line):
    print(line, flush=True)
    row = json.loads(line)
    if row.get('event') == 'profile_end':
        terminal.update(row)
rc = profile_terminal.print_report(Path(sys.argv[1]), 'perf-record', 0, 2,
    max_bytes=524288, top=8, thread_limit=4, symbol_chars=1024, output=emit)
if rc or terminal.get('completed_run_records') != 2 or terminal.get('remaining_runs') != 0:
    raise SystemExit('定向record打印未完整；保留目录并回传profile_end，不重跑负载')
PY_I_PRINT
  printf 'RETIRE_PROGRESS_PROFILE_COMPLETE=%s\n' "$LAB_I_ROOT"
)
```

前台执行一次，31功能+6退役+2 record；新负载仅39次。功能重测是为了本轮C++改动，不代表H失败。退役业务窗下界合计3秒，client额外观察预算各5秒；两项record业务窗下界34秒（每项2秒warmup+15秒measure，perf采样窗口继承原计划）。构建、启动、退出、解码另计，不承诺固定总耗时。

只回传上述终端及`RETIRE_PROGRESS_PROFILE_ROOT`。通知探针每端一条JSON，参数缺失明确unknown；它不修改驱动。退役只有身份/终态/关键计数，必须`resource_acceptance=passed`。record只打印两个run的双端Top8符号×Top4线程，输出预算512KiB，名称截断与线程/符号省略数保留；这不是全调用链导出。

重点核对：所有在用/隔离/待退役资源归零；通知总数仍如实保存，末等待是否减少；新两组profile中timerfd、read/epoll、时钟、provider poll与交接队列的CPU权重。源码改动尚未实测，不预设短链耗时或吞吐收益。若参数为0，只能结合匹配模块源码解释，不能直接修改为1、卸载模块或重置设备。

H已证明10µs配置适用于已测SEND64B/C64/K4；其他负载、真正空闲连接及长时间连接抖动尚未完成同样验收，不将其改成全局默认。无需再打印旧G七项record、旧OS或重跑H六轮control。若record仍缺等待归因，再针对一项调用路径补off-CPU，不自动追加所有层。

## H. 已完成：双端退役终态通过，六轮idle cap对照

本次编译增加客户端**所有round/worker结束后**的退役观察，默认0；只在六项共享池专项启用5000ms。它不进入RPC测量窗，不放宽DMA/lease回收条件。工具分别报告capture与resource验收；未知、超时、故障都返回非零，自动停止后续性能步骤。

同时减少MetadataPool回收已空lease的重复调用；功能验收包含大包，目标收益尚未声明。idle cap对照在同一新制品上保留adaptive原值与候选各3轮，只改变两端`urma_idle_poll_max_ns=1000000→10000`。min=10000、spin50/8µs、turn8次/25µs及业务资源不变。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  python3 -B - <<'PY_H_IDLE'
from pathlib import Path
import sys
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('本项目runner仍在执行；先等待结束，不更新采集中的工具')
PY_H_IDLE
  git pull --ff-only
  scp -q tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  LAB_H_ROOT=$(mktemp -d /home/bty/fbthrift_diag/retire-final-cap-XXXXXXXX)
  printf 'RETIRE_FINAL_CAP_ROOT=%s\n' "$LAB_H_ROOT"
  git rev-parse HEAD
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  if bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
      --stages preflight,build,deploy,run,analyze \
      --compiler clang++-17 --c-compiler clang-17 --linker default --jobs 8 \
      --suites functional --scale quick --repeats 1 --urma-memory-mode prefer_hugetlb \
      --output "$LAB_H_ROOT/functional" >"$LAB_H_ROOT/build-functional.log" 2>&1; then
    python3 -B tools/fbthrift-lab/overview_report.py "$LAB_H_ROOT/functional"
  else
    tail -n 80 "$LAB_H_ROOT/build-functional.log"
    exit 2
  fi
  python3 -B tools/fbthrift-lab/retirement_workflow.py \
    /home/bty/fbthrift_diag/panorama-MKmv3gTz/run \
    --retirement-wait-ms 5000 --summary-only \
    --output "$LAB_H_ROOT/retirement" --execute
  python3 -B tools/fbthrift-lab/focused_workflow.py \
    /home/bty/fbthrift_diag/send-k4-timer-XUivjzSA/run \
    --group multi --variant send --idle-poll-max-ns 10000 \
    --layers diagnostic-control --repeats 3 \
    --print-section identity --print-section cpu --print-section transport --print-section threads \
    --output "$LAB_H_ROOT/timer" --execute
  printf 'RETIRE_FINAL_CAP_COMPLETE=%s\n' "$LAB_H_ROOT"
)
```

前台一次执行；31功能+6退役+6control。任一构建、执行、身份、终态或打印检查失败就停止，不自动重试。六项退役业务窗口合计下界3秒，每项额外等待预算最多5000ms（合计30秒预算）；六项control窗口合计下界102秒。启动/关闭、构建和采集另计，OS调度或SDK同步调用不是硬实时，不给固定总耗时承诺。

只回传上述终端及`RETIRE_FINAL_CAP_ROOT`。成功时无需build日志、完整OS表或七项旧record。每项退役仅输出两端终态/计数和身份，原始完整pool/连接记录留目标；性能仅六轮四个打印节。新增`idle_poll_min_ns/idle_poll_max_ns`应在condition中明确区分两组。

`retirement_end.resource_acceptance=passed`和`resource_returncode=0`才允许进入timer对照。server需`after_serve`，client需`after_retirement_wait`及`retirement_wait.status=complete`；不能用capture_returncode0替代。`imported_entries`允许缓存驻留，`imported_active_refs`、在用窗口/TX与隔离资源必须归零。client超时后不放大池、不强制free、不继续批量测试；回传该失败项终态，保留其raw文件即可。

如果终端中断而保存原件完整，只读补**同一次**退役摘要（将路径替换为上面实际ROOT）：

```bash
python3 -B tools/fbthrift-lab/retirement_workflow.py \
  /home/bty/fbthrift_diag/retire-final-cap-实际目录/retirement \
  --print-existing --summary-only
```

这条只读命令不构建、不运行RPC、不修改旧证据；旧G.1客户端缺终态会返回`not_observed`及非零，这是预期。无需为了产生此结果重印旧六项。

参数判读：同时比较QPS/RTT/P99、每轮max、client CPU/RPC、server/线程生命周期CPU、runqueue、timer请求和实际迟到、WR/post。若10µs上限改善且CPU代价可接受，再决定采用范围；若不改善，不继续扩大扫描，按已有record中的timer/交接路径补一项调用证据。正常性能默认值保持原配置。

## G. 已完成：六项退役、七项旧record、六次timer对照

### G.1 更新、构建功能并只验退役

此轮不做48个旧control和80个新定向的完整F.2。新改动仅影响冷退役，先构建/功能验收，再运行原6个短链条件。
复用已安装依赖、Folly、IDL及构建缓存；详细构建日志保留在新目录，成功只打印功能概览，失败打印最后80行。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  python3 -B - <<'PY_G_IDLE'
from pathlib import Path
import sys
sys.path.insert(0, 'tools/fbthrift-lab')
from next_step import active_runners
if active_runners(Path('tools/fbthrift-lab').resolve()):
    raise SystemExit('本项目runner仍在执行；先等待结束，不更新采集中的工具')
PY_G_IDLE
  git pull --ff-only
  scp tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  LAB_G_ROOT=$(mktemp -d /home/bty/fbthrift_diag/retire-notify-XXXXXXXX)
  printf 'RETIRE_NOTIFY_ROOT=%s\n' "$LAB_G_ROOT"
  git rev-parse HEAD
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  if bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
      --stages preflight,build,deploy,run,analyze \
      --compiler clang++-17 --c-compiler clang-17 --linker default --jobs 8 \
      --suites functional --scale quick --repeats 1 --urma-memory-mode prefer_hugetlb \
      --output "$LAB_G_ROOT/functional" >"$LAB_G_ROOT/build-functional.log" 2>&1; then
    python3 -B tools/fbthrift-lab/overview_report.py "$LAB_G_ROOT/functional"
  else
    tail -n 80 "$LAB_G_ROOT/build-functional.log"
    exit 2
  fi
  python3 -B tools/fbthrift-lab/retirement_workflow.py \
    /home/bty/fbthrift_diag/panorama-MKmv3gTz/run \
    --output "$LAB_G_ROOT/retirement" --execute
)
```

前台一次执行，错误立即停止，不自动重试或覆盖目录；寿命由增量构建、31功能、启动/关闭与六个退役决定。
六条件业务窗口下界合计3秒，不代表总耗时3秒。F.2同一退役打印约340KiB，保留必要阶段/计数/窗口，不再夹带数MiB的OS表与构建命令。
只回传上述终端和`RETIRE_NOTIFY_ROOT`；构建成功无需再打印build-functional.log。

退出0仍只表示执行/打印成功。必须另查server停止阶段的`retire_completions`、receive windows、active/quarantine和import refs是否回落；client最后4连接按快照stage解释。
新实现允许`retire_wait_calls > retire_attempts`，这是每轮多批ACK的预期，不是重复记账；看实际events/call和最终FD empty。
若仍全completion0或持续pending，不继续G.3；保留6项输出，只追失败退出阶段，不增池掩盖、不取消DMA安全条件。

### G.2 只展开七个已有record，不新采样

此步骤读取F.2已有self/children解码文本，不重新执行perf或用新二进制重解旧samples。
所选为K4四传输、SEND64KiB、SEND2MiB和TCP2MiB，共7个run、14端点；用于热点符号与累计调用归属，不包含完整调用链，也不替代control成绩。
G.1已更新工具；不需重新构建。每run输出预算128KiB，七项主体上限896KiB，另有少量结束标记。

```bash
(
  cd /home/bty/dev_fbthrift || exit
  LAB_F2_AFTER=/home/bty/fbthrift_diag/owner-rx-retire-RVaAs3uZ/after
  LAB_G_PRINT_RC=0
  for LAB_VARIANT in tcp send write_imm read; do
    python3 -B tools/fbthrift-lab/focused_workflow.py "$LAB_F2_AFTER" \
      --group multi --variant "$LAB_VARIANT" --layers perf-record --print-existing \
      --top 8 --thread-limit 4 --max-bytes 131072 || LAB_G_PRINT_RC=2
  done
  python3 -B tools/fbthrift-lab/focused_workflow.py "$LAB_F2_AFTER" \
    --group medium --group large --variant send --layers perf-record --print-existing \
    --top 8 --thread-limit 4 --max-bytes 131072 || LAB_G_PRINT_RC=2
  python3 -B tools/fbthrift-lab/focused_workflow.py "$LAB_F2_AFTER" \
    --group large --variant tcp --layers perf-record --print-existing \
    --top 8 --thread-limit 4 --max-bytes 131072 || LAB_G_PRINT_RC=2
  printf 'FOCUSED_RECORD_PRINT_EXIT=%s\n' "$LAB_G_PRINT_RC"
  exit "$LAB_G_PRINT_RC"
)
```

只读、前台、读完退出；无RPC/perf/BPF进程。预算不足仍返回非零，保留具体run/offset后只补该项；不要重印全16个record或整个workflow。
Top8/4TID只是符号排行，没有完整调用链：若关键路径仍省略，只按对应TID/符号扩展。未解析libc保持unknown，不能猜作memcpy/allocator。

### G.3 退役验收后，仅验证K4 SEND的timer假设

现有计数已显示K4平均请求timer约89–95µs、实际迟到约14µs，且server IO的runqueue等待很小；还不能证明timer是全部吞吐差距。
固定budget8和全部业务/资源参数，仅比较adaptive/timer与busy各3次control，共6run；不加app、record、stat或BPF。
busy仍有每EventBase turn预算，不是新增专用CQ核。这个配置覆盖只属于新计划，不修改应用默认。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  LAB_TIMER_PARENT=$(mktemp -d /home/bty/fbthrift_diag/send-k4-timer-XXXXXXXX)
  printf 'SEND_K4_TIMER_ROOT=%s\n' "$LAB_TIMER_PARENT"
  python3 -B tools/fbthrift-lab/focused_workflow.py \
    /home/bty/fbthrift_diag/owner-rx-retire-RVaAs3uZ/after \
    --group multi --variant send --poll-modes adaptive,busy \
    --layers diagnostic-control --repeats 3 \
    --print-section identity --print-section cpu --print-section transport --print-section threads \
    --output "$LAB_TIMER_PARENT/run" --execute
)
```

前台串行、一次、错误即停，业务窗口下界102秒（6×17秒），另有启动/排空和proc收集。
原件继续留目标，终端只打印六轮身份、业务/CPU、传输策略与线程；不输出完整OS/IRQ/网络表。
比较QPS/RTT/P99、错误、CPU/RPC及CPU bounds、线程CPU/runqueue、timer请求/实际迟到、WR/post；先核对实际安装制品身份。
若busy改善但CPU明显增加，下一步只做一个adaptive折中候选；若busy无改善，则转向Rocket批次与handler→IO交接，不继续放大poll预算。

这三步总计新31功能+6退役+6control，七项record复用原件。只有发现新的故障或稳定候选进入长稳/混合负载阶段，才扩大矩阵；当前不重采553全景，不重跑D90或F.2。

## F. 已完成的有限验收与补打印，保留历史参数

### F.1 只读补旧OS与异常meminfo（1405已完成，不重复）

1256已经完整遍历D90和before12，但102个OS记录与原日志逐字段相同；仍有35个partial run。
旧块复用了`report-args.sh`，实际输出仍是旧工具特征，但没有打印工具路径/提交。本轮改成**从当前已提交源码导出独立工具目录并核验模块和SHA256**，不再依赖旧变量文件。
网络预算修复在`89bd640bf3`中；F.2若已从该提交或后续提交开始，结束后可直接导出，不用联网、不更新checkout、不构建。
导出的版本缺少修复时，检查会在打印前停止；不要为了通过检查在F.2中途更新代码。

只补原来缺项的D索引67–89（23轮）和before索引0–11（12轮）。已有完整的前67轮不再重复打印。
每轮最多1MiB；读取失败、预算截断和指标省略仍返回非零，不能以扩大stdout预算修复旧512指标预算。
`not_found`、`insufficient_samples`或`counter_decreased`仍可能退出0，必须检查字段的`availability/status`，不能把退出0当作全部有效。
这个块只读取保存原件，写新的临时工具目录，不启动RPC/perf/BPF、不改原件。前台运行，读完退出；耗时取决于原件和终端速度。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  LAB_REPORT_REV=$(git rev-parse HEAD)
  LAB_REPORT_PARENT=$(mktemp -d /home/bty/fbthrift_diag/os-reprint-XXXXXXXX)
  git archive "$LAB_REPORT_REV" tools/fbthrift-lab | tar -x -C "$LAB_REPORT_PARENT"
  LAB_REPORT_TOOLS="$LAB_REPORT_PARENT/tools/fbthrift-lab"
  python3 -B - "$LAB_REPORT_TOOLS" "$LAB_REPORT_REV" <<'PY_REPORT_VERSION'
import hashlib, json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import os_terminal as report
expected = {'MAX_SERIES': 512, 'MAX_NET_INTERFACES': 1024, 'NET_INTERFACE_LIMIT': 16}
actual = {key: getattr(report, key, None) for key in expected}
if actual != expected:
    raise SystemExit('stale/unsupported OS reporter: ' + repr(actual))
path = Path(report.__file__).resolve()
print(json.dumps({'event': 'reporter_identity', 'source_commit': sys.argv[2],
                  'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                  'budgets': actual}))
for name, expected_runs in (('poll-budget-joWHMO8o', 90), ('wire-before-4rShLkrr', 12)):
    root = Path('/home/bty/fbthrift_diag') / name / 'run/results/focus-diagnostic-control'
    if len(report.discover(root)) != expected_runs:
        raise SystemExit('saved run count changed; review index selection: ' + str(root))
PY_REPORT_VERSION
  LAB_OS_RC=0
  for LAB_OFFSET in $(seq 67 89); do
    python3 -B "$LAB_REPORT_TOOLS/os_terminal.py" \
      /home/bty/fbthrift_diag/poll-budget-joWHMO8o/run/results/focus-diagnostic-control \
      --offset "$LAB_OFFSET" --limit 1 --compact --max-bytes 1048576 || LAB_OS_RC=2
  done
  for LAB_OFFSET in $(seq 0 11); do
    python3 -B "$LAB_REPORT_TOOLS/os_terminal.py" \
      /home/bty/fbthrift_diag/wire-before-4rShLkrr/run/results/focus-diagnostic-control \
      --offset "$LAB_OFFSET" --limit 1 --compact --max-bytes 1048576 || LAB_OS_RC=2
  done
  printf 'OS_REPRINT_EXIT=%s\n' "$LAB_OS_RC"
  exit "$LAB_OS_RC"
)
```

应看到`os_scope.limits`包含`core_metrics_per_segment=512`、`network_tracked_interfaces_per_segment=1024`和`network_printed_interfaces_per_segment=16`。
本步骤只补缺字段，PSI原始`not_found`、UB计数缺失等仍不能恢复为有效数据。35轮打印结束不代表整个系统画像没有缺口。

**下列8条meminfo已在1256行512–519返回，不再重复执行。** 保留此块作为读取方法参考；零值已确认存在于保存原文。后续核对水位/内存上下线见F.3，不重新采当前状态冒充旧窗口。
以下最多8条摘要，每条保留原始字段行、host/role、本地时间、状态与截断标记；缺失明确失败。

```bash
python3 - <<'PY_MEMINFO'
import json
from pathlib import Path
for name in ('wire-before-4rShLkrr', 'wire-after-IMxSl0k9'):
    root = Path('/home/bty/fbthrift_diag') / name / 'run/results/focus-diagnostic-control'
    files = sorted(root.glob('*/proc.jsonl'))
    if not files:
        raise SystemExit('missing saved proc.jsonl: ' + str(root))
    first, last = {}, {}
    with files[0].open() as stream:
        for line in stream:
            record = json.loads(line)
            host = record.get('host') or {}
            saved = (host.get('files') or {}).get('/proc/meminfo')
            if saved is None:
                continue
            key = (record.get('host_id'), record.get('role'))
            value = {'source': str(files[0]), 'host_id': key[0], 'role': key[1],
                     'begin_ns': host.get('monotonic_begin_ns'),
                     'status': saved.get('status'), 'truncated': saved.get('truncated'),
                     'raw_lines': [x for x in saved.get('text', '').splitlines()
                                   if x.startswith(('MemTotal:', 'MemFree:', 'MemAvailable:', 'Cached:', 'SReclaimable:', 'SwapFree:'))]}
            first.setdefault(key, value)
            last[key] = value
    if not first:
        raise SystemExit('no saved host meminfo: ' + str(files[0]))
    for key in first:
        for label, value in (('first', first[key]), ('last', last[key])):
            print(json.dumps({'event': 'saved_meminfo', 'sample': label, **value}, ensure_ascii=False))
PY_MEMINFO
```

D调度离群已有TID证据；上述补打印不能消除当时的调度干扰。待新基线时记录CPU占用/亲和性，不删除旧低值。

### F.2 一键保留对照、构建功能、新退役与定向性能

**本块已由1400确认完成，不重复运行。** 原顺序为：更新代码/工具但先保留当前安装制品的16条件×3=48 control；再构建部署与31功能；
之后六项退役专项；最后hotpath+large共80项（48 control+16 app+16 record）。不修改poll预算/SDK锁/IRQ/allocator。
此轮评价的是组合补丁；若需归因owner-turn与RX各自收益，再做两个同源单项构建对照，不能用组合结果给单项记功。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  git pull --ff-only
  scp tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  LAB_NATIVE_PARENT=$(mktemp -d /home/bty/fbthrift_diag/owner-rx-retire-XXXXXXXX)
  printf 'OPTIMIZATION_ROOT=%s\n' "$LAB_NATIVE_PARENT"
  git rev-parse HEAD
  sha256sum install/bin/fbthrift_transport_lab_server
  ssh -T -o BatchMode=yes -o ConnectTimeout=10 "$LAB_PEER" \
    'sha256sum /home/bty/dev_fbthrift/install/bin/fbthrift_transport_lab_client'
  python3 -B tools/fbthrift-lab/focused_workflow.py \
    /home/bty/fbthrift_diag/panorama-MKmv3gTz/run \
    --group hotpath --group large --layers diagnostic-control --repeats 3 \
    --output "$LAB_NATIVE_PARENT/before" --execute
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
    --stages preflight,build,deploy,run,analyze \
    --compiler clang++-17 --c-compiler clang-17 --linker default --jobs 8 \
    --suites functional --scale quick --repeats 1 --urma-memory-mode prefer_hugetlb \
    --output "$LAB_NATIVE_PARENT/functional"
  python3 -B tools/fbthrift-lab/overview_report.py "$LAB_NATIVE_PARENT/functional"
  python3 -B tools/fbthrift-lab/retirement_workflow.py \
    /home/bty/fbthrift_diag/panorama-MKmv3gTz/run \
    --output "$LAB_NATIVE_PARENT/retirement" --execute
  python3 -B tools/fbthrift-lab/focused_workflow.py \
    /home/bty/fbthrift_diag/panorama-MKmv3gTz/run \
    --group hotpath --group large --layers diagnostic-control,app,perf-record --repeats 3 \
    --output "$LAB_NATIVE_PARENT/after" --execute
)
```

寿命：前台串行，采集/工具错误立即停止，不自动重跑，不覆盖结果。control/定向业务窗口下界36分16秒（128×17秒），
另有构建、31功能、退役、启动/排空、OS和record解码/打印。六项短链业务窗口仅3秒但退役重试可能占主要时间，不能据此承诺总时长。
目标构建复用原Folly/依赖/IDL缓存；不清缓存。源HEAD与实际二进制身份分别保存，已被替换的制品不能再称旧基线。
runner检查只能识别同路径任务，不能替代安排测试资源；若终端中断先核对已有PID/结束状态再继续。

**退役工具退出0目前表示RPC、传输及证据打印通过，不自动验收资源全部归还。** 上面不会因`retire_completions=0`自动停掉后面的独立吞吐实验；
读结果必须检查新9个wait/FD字段、attempt/completion、pending/blocked、active/window/quarantine/import refs。
server最终停止后应有completion且资源回落；client快照可能含最后4条连接，按stage/时点解释。旧字段缺失保持unknown。
未回落时先看失败阶段，禁止加池容量或放松DMA释放条件来“通过”。

热点验收同时看C1小包/事件等待和大包：外层合并降低重复原子操作，但单次Core API有额外分支成本；RX合链只减少回调，不减少516个WR或编码字节。
只统计同源、同负载、同窗的QPS/RTT/P99、CPU/RPC和错误；record Self不能当CPU利用率，app总体阶段不能相加为RTT。
当前不追加全量perf-stat/BPF；后续需要的专项为CEQ/JFC归属、sendto栈/FD、unknown libc和TCP allocator，分别按D/E参考单变量执行。

只补已保存的打印：

```bash
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/next_step.py print-workflow \
  --workflow /填写OPTIMIZATION_ROOT/after \
  --capture-tools /home/bty/dev_fbthrift/tools/fbthrift-lab
```

### F.3 F.2结束后怎样判断环境与收益

先收齐现有脚本输出的before、functional、retirement、after目录及结束标记；1256没有这些新结果，不能据它宣称F.2健康或失败。
只读比较新before/after的host/boot、MemTotal、MemAvailable、HugeTLB、NUMA和TID runqueue；若同一组内部仍变化，则按环境变化分开解释，不能只看二进制SHA判成单变量。
不因为旧wire两组内存状态不同就作废全部结果，也不把两端少4GiB直接归因于进程池或wire补丁；完整解释见31.7。

内存排查先读取已有原件中完整meminfo、`host.memory_pages`和vmstat，保留采样时间；只在F.2结束后再补一次每端当前只读状态：

- `/proc/zoneinfo`中的zone、free、managed/present、min/low/high、boost和protection。
- `/proc/sys/vm/min_free_kbytes`、`watermark_scale_factor`、`watermark_boost_factor`、`lowmem_reserve_ratio`；页大小、内核版本和boot ID。
- 如上述仍解释不闭合，再看memory block online/offline与对应时窗内核日志。

这些是后续取证项，不是修改sysctl、重配大页、重载驱动或离线内存的操作。当前值不能恢复旧wire运行时未保存的参数。
F.2性能结果先评价组合补丁；server退役completion/窗口回收需单独判定，不能因RPC退出0就自动通过。

以下A–E保留历史操作与参数解释，**本次不按顺序再执行一次**。

## A. 补打印已有证据，不重跑负载

本节已在 0906 执行完成。以下解释和命令保留作参考，不作为当前待办。补打印内容是 BPF 制品身份、54 项池实验的数值、IRQ partial 原因，以及重点条件更多符号。
旧打印的 identity 只覆盖前四层；新入口覆盖全部六层，完整时应读到 936 个端点元数据。
池输出保留 setup/close 分布、每池注册/import/缓存/预备连接计数与窗口、进程 RSS/PSS/HugeTLB。
原始 snapshot 不重复打印；每池逐轮增量最多保留第一轮与最后三轮，省略量明确给出。
IRQ 只读首个 control 的两端保存状态，不能把旧 partial 文件修复成有效差分。

下面准备独立工具目录，不修改活动工作树。clone 需要访问 bty；离线时将同一提交的整个 `tools/fbthrift-lab`
目录送入独立路径，再把 `LAB_REPORT_TOOLS` 指向它。无需构建 Folly/fbthrift、IDL 或 benchmark。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  mkdir -p /home/bty/fbthrift_diag .fbthrift-lab-results
  LAB_REPORT_PARENT=$(mktemp -d /home/bty/fbthrift_diag/report-20261023-XXXXXXXX)
  git clone --depth 1 --single-branch --branch dev/urma-two-host-perf-20261021 \
    git@gitcode.com:m0_55516326/fbthrift.git "$LAB_REPORT_PARENT/repo"
  LAB_REPORT_TOOLS="$LAB_REPORT_PARENT/repo/tools/fbthrift-lab"
  printf 'export LAB_REPORT_TOOLS=%q\n' "$LAB_REPORT_TOOLS" > .fbthrift-lab-results/report-args.sh
  git -C "$LAB_REPORT_PARENT/repo" rev-parse HEAD
)
```

一键补打印；任一节失败仍继续打印其他节，末尾保留退出码。使用终端文本日志功能保存完整输出。

```bash
(
  cd /home/bty/dev_fbthrift || exit
  source .fbthrift-lab-results/report-args.sh || exit
  LAB_SAVED=/home/bty/fbthrift_diag/panorama-MKmv3gTz/run
  LAB_PRINT_RC=0
  python3 -B "$LAB_REPORT_TOOLS/next_step.py" print-workflow \
    --workflow "$LAB_SAVED" --capture-tools /home/bty/dev_fbthrift/tools/fbthrift-lab \
    --section identity || LAB_PRINT_RC=2
  python3 -B "$LAB_REPORT_TOOLS/saved_supplement.py" "$LAB_SAVED" \
    --capture-tools /home/bty/dev_fbthrift/tools/fbthrift-lab || LAB_PRINT_RC=2
  python3 -B "$LAB_REPORT_TOOLS/focused_workflow.py" "$LAB_SAVED" \
    --group hotpath --group large --layers perf-record --print-existing \
    --top 20 --thread-limit 8 \
    --capture-tools /home/bty/dev_fbthrift/tools/fbthrift-lab || LAB_PRINT_RC=2
  printf 'SUPPLEMENT_EXIT=%s\n' "$LAB_PRINT_RC"
  exit "$LAB_PRINT_RC"
)
```

寿命：前台运行，读完退出，不启动 RPC/perf/BPF，不改写原件。不设虚假的固定“几秒完成”；耗时取决于保存数据与终端速度。
重点 record 为 16 个条件，每端的self/children每张表最多 8 TID×20 符号；保留省略计数，仍不是完整调用链。单轮输出预算 1 MiB，超限报错，
不静默删除整轮。只补一类时使用 `saved_supplement.py --section pool` / `--section irq`；
展开 IOBuf/TCP 方法热点将 `--group hotpath --group large` 换为 `--group iobuf`。

## B. 新代码验收：先保留同内核对照，再构建和部署

本节的 Core 完成数组复用和 IOBuf 元数据合槽已在 0925/0949 完成功能和性能验收；本地软件验证见
[验证记录](validation/20261023-targeted-optimization.json)。10 月 22/23 日之间内核也变化，历史跨日涨幅不能直接算补丁收益。
这次在**相同内核、CPU/NUMA、SDK、采集工具**下保存旧二进制 control，再部署新二进制，才能评价新增优化。

先确认原采集结束。更新源码和 Python 工具本身不重建已安装的 RPC 二进制，下面可先取得旧二进制三重复对照。
这一步的源码 HEAD 会比二进制新，必须以打印的二进制 SHA256 区分；若已替换安装制品，则这轮只能称当前版本基线。
不要把新基线冒充旧版本。A 的原件/符号展开应在覆盖旧制品之前完成。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  git pull --ff-only
  scp tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  sha256sum install/bin/fbthrift_transport_lab_server
  ssh -T -o BatchMode=yes -o ConnectTimeout=10 "$LAB_PEER" \
    'sha256sum /home/bty/dev_fbthrift/install/bin/fbthrift_transport_lab_client'
  LAB_BASE_PARENT=$(mktemp -d /home/bty/fbthrift_diag/focus-before-XXXXXXXX)
  printf 'BEFORE_PATH=%s\n' "$LAB_BASE_PARENT/run"
  python3 -B tools/fbthrift-lab/focused_workflow.py \
    /home/bty/fbthrift_diag/panorama-MKmv3gTz/run \
    --group hotpath --layers diagnostic-control --repeats 3 \
    --output "$LAB_BASE_PARENT/run" --execute
)
```

本次 before 默认 12 条件×3=36 轮，2 秒预热+15 秒测量的下界 **10 分 12 秒**。
不加载应用采样或 perf/BPF；OS 采样保持原计划。工具不会主动构建或部署，也不会恢复失败实验。
同用户已知路径 runner 活动时会拒绝执行，但不能发现其他账户、其他 checkout 或手动负载，测试资源仍须独占安排。

然后仅构建、部署并跑功能套件。复用已安装依赖/构建缓存，不清缓存；`--jobs` 按原机资源设置。
本命令不启动 78 条件全景，quick 功能预计 31 项，实际数量以 overview 为准。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  unset LD_PRELOAD LD_AUDIT PYTHONOPTIMIZE
  source .fbthrift-lab-results/host-args.sh
  LAB_FUNCTIONAL_PARENT=$(mktemp -d /home/bty/fbthrift_diag/focus-functional-XXXXXXXX)
  printf 'FUNCTIONAL_PATH=%s\n' "$LAB_FUNCTIONAL_PARENT/run"
  bash tools/fbthrift-build/run-server1.sh "${LAB_HOST_ARGS[@]}" \
    --stages preflight,build,deploy,run,analyze \
    --compiler clang++-17 --c-compiler clang-17 --linker default --jobs 8 \
    --suites functional --scale quick --repeats 1 --urma-memory-mode prefer_hugetlb \
    --output "$LAB_FUNCTIONAL_PARENT/run"
  python3 -B tools/fbthrift-lab/overview_report.py "$LAB_FUNCTIONAL_PARENT/run"
)
```

功能失败先处理失败，不继续性能验收。构建耗时取决于依赖和缓存，没有固定分钟承诺。
保留本步源码/制品/SDK身份、输出目录及退出码；不重启或重配内核、IRQ、大页、SDK日志等级。

## C. 一键定向采集、分析和打印

默认选 `serialize_cpu` 的三个点：64 B/C1/K1、64 B/C64/K4、64 KiB/C4/K1；每点 TCP、SEND、WRITE_IMM、READ，共 12 条件。
C 为客户端总在途上限，K 为连接数，闭环异步补充请求；线程数、核绑定、池容量、batch16/signal16、adaptive/timer、
`serialize_copy`、预热/测量窗口、实际端点命令都继承已保存计划。源层业务配置不一致、条件缺失或重复会拒绝生成。
`large` 增加 2 MiB/C1 的四传输；`iobuf` 增加 64 KiB/C4 的 echo_cpu/echo_evb 四传输。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  LAB_FOCUS_PARENT=$(mktemp -d /home/bty/fbthrift_diag/focus-after-XXXXXXXX)
  printf 'FOCUS_PATH=%s\n' "$LAB_FOCUS_PARENT/run"
  python3 -B tools/fbthrift-lab/focused_workflow.py \
    /home/bty/fbthrift_diag/panorama-MKmv3gTz/run \
    --group hotpath --layers diagnostic-control,app,perf-record --repeats 3 \
    --output "$LAB_FOCUS_PARENT/run" --execute
)
```

默认 36 control +12 app +12 record=**60 轮，业务窗口下界 17 分钟**；另加启动、建链、排空、采样回收/解码和打印。
增加 `--group large` 为80轮/22分40秒下界。去掉 `--execute` 只生成可检查的计划；输出目录必须全新且在原workflow之外。
这不是恢复旧实验：新轮次使用当前安装二进制，原结果不改写。

生命周期：生成 → control → app → record → 按实际保存内容分析/九节打印 → 退出。
第一层控制实验三次重复，采样层各一次；任一采集/分析失败停止后续层，仍尝试打印已保存证据，不自动重跑。
前台运行，保持终端；中断时向本工具启动的 runner 发 SIGINT 并限时等待，清理不明确时先核对进程/状态再继续。
原计划的每轮超时、排空和解码预算原样保留，不用扩大超时掩盖退化。

回传完整终端输出，至少保留 source SHA、两端二进制/内核、各轮状态、QPS/mean/P99、CPU时间/每请求近似值、阶段、
传输计数、线程、OS与record Top。`workflow-index.json` 记录源计划 SHA、选中条件和状态。
打印中断后只执行以下块，不重启采集：

```bash
python3 -B /home/bty/dev_fbthrift/tools/fbthrift-lab/next_step.py print-workflow \
  --workflow /上一步打印的FOCUS_PATH \
  --capture-tools /home/bty/dev_fbthrift/tools/fbthrift-lab
```

判定优化要求：错误/超时/取消、资源关闭和严格传输验证不退化；比较三次 control 的分布及波动，同时读 CPU、P99、内存。
record 的 Self 是采样份额，不是CPU利用率；函数退出Top不代表成本为0。app阶段总体均值/P99不能逐项相加，
也不从 control RTT 减去另一次 app 阶段推导“网络延迟”。10秒profiler不能除以15秒RPC数。

## D. 根据瓶颈再做单变量实验

8/32/64已完成，结果见31章；以下启动块仅历史参考，不重复运行。短链修复按F验收，CEQ/2MiB对象/TCP触页仍按单变量专项。
BPF syscall层本轮相对control的QPS变化中位约−6.6%，不把带BPF的吞吐作为性能验收。

| 问题 | 操作 | 判定/停止条件 |
|---|---|---|
| 空poll成本、每turn频繁进入epoll | 下方8/32/64预算实验；保留25µs时间预算 | 同时看C1孤立请求与K4公平性、P99、CPU；不先统一改busy默认 |
| sendto/getpid/gettid三联 | 对明确PID采10秒用户栈、fd/socket和日志级别；见后续定向说明 | 确认SDK日志、通知或其他来源后改；若是错误告警先修原因，不能关日志隐藏 |
| TCP malloc/chain与未知libc | A的iobuf扩展；必要时沿下方历史0.2使用原perf.data、匹配原DSO离线解码 | libc未知地址不能先写成memcpy；长度校验仍属于实际负载 |
| TCP大包缺页 | 第4节allocator对照，先独立做allocator，不同时增加I/O线程 | 比较fault/system CPU/RSS/PSS/RTT，阈值收益未证实前不改全局环境 |
| K4伸缩 | 第4节I/O线程1/2对照 | 增加线程不能扩大总C或减少业务工作，检查每owner负载与NUMA |
| IRQ/PSI/UB端口 | 新 control 两端 IRQ 已有效；定位 `ubase2-ceq-0` 的设备/驱动/CPU、空闲增量与负载增量；PSI 缺失保持缺失 | 未归属到本进程/JFC前不关闭或搬迁 IRQ；无 UB 端口计数不声明链路饱和 |

显式轮询预算实验，一次只变 `urma_polls_per_turn`，不改其他策略。每个业务点保留一组TCP，URMA三个传输各8/32/64：
30条件，control三重复90轮，业务窗口下界 **25分30秒**。若需要阶段再加 `,app`，共120轮/34分钟下界。
新参数纳入终端条件身份，不能混在一起求平均。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  LAB_POLL_PARENT=$(mktemp -d /home/bty/fbthrift_diag/poll-budget-XXXXXXXX)
  python3 -B tools/fbthrift-lab/focused_workflow.py \
    /home/bty/fbthrift_diag/panorama-MKmv3gTz/run \
    --group hotpath --layers diagnostic-control --repeats 3 --polls-per-turn 8,32,64 \
    --output "$LAB_POLL_PARENT/run" --execute
)
```

### D.1 按需定位sendto来源，不叠加到正式对照上

工具及完整边界见[定向sendto说明](../../tools/fbthrift-lab/syscall_focus.md)。单独启动能复现64B/C64/K4现象的诊断负载，
保留两端原业务参数、CPU/NUMA，为进程留约90秒寿命；记录这次明确启动产生的PID。不要在正式control/app/stat/record/BPF队列上叠加此工具。
以下工具不自动找进程、也不启动/停止RPC；仅显式`--capture`附加BPF。

```bash
cd /home/bty/dev_fbthrift
# 填本次独立诊断负载产生的真实PID；先核对inspect输出的exe/start_ticks。
LAB_DIAG_PID=123456
python3 -B tools/fbthrift-lab/syscall_focus.py "$LAB_DIAG_PID"
python3 -B tools/fbthrift-lab/syscall_focus.py "$LAB_DIAG_PID" --capture
```

采10秒sendto的TID/comm/fd/字节/errno及每TID前4个用户栈，配合socket表和两个SDK日志变量白名单。
启动/采集监督上限45秒，各工具预检查最多10秒；目标退出/PID变化即拒绝结果，即使bpftrace返回0。
状态`captured_review_required`表示工具完成，仍须检查helper警告、裸地址、map/终端截断；它不自动判定syslog来源。
AF_UNIX本地socket路径不等于目的路径。若证实正确性告警高频，应修告警原因；不能通过关闭错误日志换取表面吞吐。
该工具本地x86/bpftrace0.23.2已验证，目标0.19.1仍需其实际字段/能力检查。此负载的QPS不得混入control。

**何时才再做全量：** 定向结果确认改善且功能通过后，进行一次版本级全矩阵回归；或者传输协议、内核/SDK、
注册池/拓扑/负载合同发生影响广泛的变化时重建画像。不在每个局部补丁之后重采553项。

## E. wire补丁历史验收（1113/1115/1130已完成）

本轮传输修改是网络序整数的固定宽度读写；其目标是 SEND 大包逐片解析成本。
退役原因计数只增加冷路径观测，不声称已经解决旧短链隔离积压。[30 章](30-20261023-focused-performance-analysis.md)列出依据及不能直接开启 SDK lock-free 的原因。
以下各块已在1113/1115/1130完成，当前不重复；默认预算保持8。固定宽wire目标功能通过但大包吞吐无明确收益，新退役修复按F执行。

### E.1 保留当前二进制的大包三重复基线

当前 C 大包三重复可以作为历史参照；以下在部署前再测同一安装制品，缩短时间间隔。
先更新源码/工具，不构建，保留当前二进制。不能在已部署本轮新制品后把它称为“旧版本”。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  git pull --ff-only
  scp tools/fbthrift-lab/*.py "$LAB_PEER:/home/bty/dev_fbthrift/tools/fbthrift-lab/"
  LAB_WIRE_BEFORE=$(mktemp -d /home/bty/fbthrift_diag/wire-before-XXXXXXXX)
  python3 -B tools/fbthrift-lab/focused_workflow.py \
    /home/bty/fbthrift_diag/panorama-MKmv3gTz/run \
    --group large --layers diagnostic-control --repeats 3 \
    --output "$LAB_WIRE_BEFORE/run" --execute
)
```

4 传输×3=12 轮，2 秒预热+15 秒业务窗口下界 **3 分 24 秒**；还有建链、排空、OS 采集与打印时间。
命令前台串行，失败停止，不覆盖旧结果。之后执行 **B 中“仅构建、部署并跑功能套件”的块一次**，
31 功能必须通过；无需重跑 B 的旧 36 control 或 C 的 80 轮。

### E.2 新制品的大包与退役专项

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  LAB_WIRE_AFTER=$(mktemp -d /home/bty/fbthrift_diag/wire-after-XXXXXXXX)
  python3 -B tools/fbthrift-lab/focused_workflow.py \
    /home/bty/fbthrift_diag/panorama-MKmv3gTz/run \
    --group large --layers diagnostic-control,app,perf-record --repeats 3 \
    --output "$LAB_WIRE_AFTER/run" --execute
  LAB_RETIRE=$(mktemp -d /home/bty/fbthrift_diag/retirement-XXXXXXXX)
  python3 -B tools/fbthrift-lab/retirement_workflow.py \
    /home/bty/fbthrift_diag/panorama-MKmv3gTz/run \
    --output "$LAB_RETIRE/run" --execute
)
```

前半段 12 control+4 app+4 record=20 轮，业务窗口下界 **5 分 40 秒**，另有解码/退出/打印时间。
后半段只选原 `v3-churn` / `v3-churn-pause` 中 K4、process pool、prepared0 的 SEND/WRITE/READ，**6 个进程对实验**。
每项沿用原 5 次 connect/load/drain/close、每轮 100ms 业务、0/20ms pause 和超时；不改为长稳或 connect-only 测试。
业务窗口之和仅 3 秒，不能把它当成完整执行时长：建链、关闭和退役等待可能占主要时间，超时仍按原计划执行。
工具默认只生成计划；`--execute` 才执行，串行且首个 runner 失败后停止后续计划，不自动重跑。
保留 `retirement_plan`、`retirement_end`、完整 identity/pool 输出和退出码；检测到同路径 runner 活动会拒绝。
该检查不能替代核对其他账户/checkout 上的负载。

读结果时先检查两端 `retire_attempts`、`retire_completions`、`retire_pending_*`（当前数量）与
`retire_blocked_*`（累计重试事件），再看 `receive_windows_in_use`、`quarantined_receive_windows` 与 import active refs。
一次连接可能多次失败重试，blocked 累计数不能当作失败连接数；quarantine 不归零也可能是设备已退役但外部引用仍未释放。
不能靠增加池容量、误认 SDK 等待错误为空队列、或提前释放 DMA 内存来消除告警。

新报告使用 Linux `/proc/PID/status` 的 `HugetlbPages`，修复原 `VmHugetlb` 字段名。
旧 0906 的 `Private_Hugetlb` 仍有效；没有必要因此重跑 54 个池条件。
仅当需要复核旧总额时，用更新后的独立报告工具执行 A 的 `saved_supplement.py --section pool` 只读重印。
`HugetlbPages` 与 smaps HugeTLB 是同类内存的不同视图，不能相加；缺失不记为零。

### E.3 IRQ 与 SDK 锁：先确认归属再调参数

现有 B/C control 已有有效主机 IRQ 增量，暂不重新采全量 perf-stat/BPF。
先用 D 的同机同窗数据检查预算改变是否同时改变 CEQ 次数、host IRQ CPU 与进程 CPU；主机计数包含其他进程和设备活动。
下一次专项需保留该 IRQ 的设备/驱动、亲和性、每 CPU 增量和相邻无 RPC 窗口，结合驱动处理函数及 CQ/JFC 身份。
只有明确为本实验可控的通知来源，才做通知合并/IRQ 亲和性单变量对照。不能仅因 `cq_event=0` 就关闭中断。
SDK `pthread_spin_lock` 还用于后台恢复/清理 CQ；当前不启用 lock-free。若要删除这部分成本，须先证明恢复线程与 owner
访问互斥，或引入有明确寿命和故障合同的 owner 调度，随后验证异常恢复，不能只测稳态吞吐。

以下第0—4节是历史恢复与扩展操作参考；其中第1节的553项启动块已在0837完成，当前不要重复执行。

## 0. 历史证据读取和恢复参考（当前不重复整批执行）

### 0.1 更新边界与终端报告准备（1356 已完成）

如果另外启动的采集还在运行，先让它结束，不在活动目录执行 `git pull`、同步全部 Python、构建或替换二进制。`run.py` 的已载入模块不会热重载，但每个新 case 都重新启动两端 `host_agent.py`；后续 suite 也会启动新的 runner，更新这些文件会混用版本。报告还会消耗 CPU、内存及文件 I/O，完整原件扫描安排在采集间隙。

上一提交 `5af4716a1e` 仅改 `system_report.py`、测试和文档，没有改 runner、agent、采集器或 RPC 二进制。因此不能说它会改变正在执行的传输；但也不应据此推广为“采集中更新工程都无影响”。开发端推送本身不更新测试机。已经更新报告文件无需停止或重跑已完成的采集。

**下面只准备独立的报告目录，活动采集目录及 agent1 都不更新。** 本轮完整日志已返回提示符；若还有另起的负载，等它退出再执行。报告工具使用现有 Python 3 和标准库，无需构建 fbthrift/Folly、IDL 或 benchmark。clone 需要可达 bty；离线环境也可将同版 `tools/fbthrift-lab` 整个目录送入独立位置，不能只拷贝入口而漏掉其导入模块。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  mkdir -p /home/bty/fbthrift_diag .fbthrift-lab-results
  LAB_REPORT_PARENT=$(mktemp -d /home/bty/fbthrift_diag/report-tools-XXXXXXXX)
  git clone --depth 1 --single-branch --branch dev/urma-two-host-perf-20261021 \
    git@gitcode.com:m0_55516326/fbthrift.git "$LAB_REPORT_PARENT/repo"
  LAB_REPORT_TOOLS="$LAB_REPORT_PARENT/repo/tools/fbthrift-lab"
  printf 'export LAB_REPORT_TOOLS=%q\n' "$LAB_REPORT_TOOLS" \
    > .fbthrift-lab-results/report-args.sh
  printf 'REPORT_TOOLS=%s\n' "$LAB_REPORT_TOOLS"
  git -C "$LAB_REPORT_PARENT/repo" rev-parse HEAD
)
```

现有三个目录分别承担不同用途：

| 名称 | 路径 | 内容 |
|---|---|---|
| `LAB_ORIGINAL` | `/home/bty/fbthrift_diag/panorama-uh0KtPd9/run` | 旧 control/app/stat、五组旧 record 原件、原计划 |
| `LAB_REVIEW` | `/home/bty/fbthrift_diag/review-fTNhvKCJ/report` | 已生成的 control/app/stat 分析；不用再次分析 |
| `LAB_RECORD` | `/home/bty/fbthrift_diag/record-missing-r4Wd9RXz/results` | 新 73 项 record 的 run、两端采样和解码结果 |

此前按 **补打印 OS/新 record → 更新构建并复测 → 独立配置对照** 执行，第一步已在 1356 完成。已经返回的 CPU/app/transport/线程及服务端 BPF 不重复整批打印。完整打印安排在负载停止后；采集中只用下方 `status`。

以下是 1356 已执行的一键打印块，保留供恢复参考，不是当前待办。先执行上面的独立报告工具准备块，保证它包含本轮新增 `record-new` 分节；每节失败仍打印下一节，最终分别回显退出码。默认全量遍历 78 个 control OS、73 个新 record，每条条件完整输出，保留省略与缺失状态。仅文件读取和终端打印，无 RPC、无 perf 重新采样、无原件改写。

```bash
(
  cd /home/bty/dev_fbthrift || exit
  source .fbthrift-lab-results/report-args.sh || exit
  LAB_PRINT_RC=0
  for LAB_SECTION in os record-new; do
    python3 -B "$LAB_REPORT_TOOLS/next_step.py" print-existing --section "$LAB_SECTION"
    LAB_SECTION_RC=$?
    printf 'SECTION=%s EXIT=%s\n' "$LAB_SECTION" "$LAB_SECTION_RC"
    if [ "$LAB_SECTION_RC" -ne 0 ]; then LAB_PRINT_RC=$LAB_SECTION_RC; fi
  done
  exit "$LAB_PRINT_RC"
)
```

保存并回传完整终端文本。每页子进程最多 300 秒；总时长取决于保存文件和终端速度，不固定承诺几秒。若某页因预算不足，入口自动增大到最多 1 MiB；真实读取错误保留，不通过截掉条件换取退出 0。

**完整打印参考（当前已返回的节均无需重复）。** 下面入口默认指向表中的三个实际目录，自动翻页，不需要手工执行 78 次。回传终端文本，不发送文件。

```bash
cd /home/bty/dev_fbthrift
source .fbthrift-lab-results/report-args.sh
python3 -B "$LAB_REPORT_TOOLS/next_step.py" print-existing
printf 'PRINT_EXISTING_EXIT=%s\n' "$?"
```

打印顺序为 `identity → cpu → app → transport → threads → os → record-new → record-old`；OS 与新 record 优先于旧失败解码。旧五组 record 与新 73 项分开打印，旧失败不会被隐藏。每页带 `scope/end` 或等价记录，条件、端点、单位、观察窗、缺项和省略计数随值打印。默认每页 32 KiB；若一个完整条件或轮次放不下，仅在明确预算不足时自动加倍，最多 1 MiB。解析错误不通过加预算掩盖，游标不前进会停止该节，继续其他节，最后返回非零。

| 节 | 默认打印范围 | 取舍与展开 |
|---|---|---|
| identity | 两端采集时的机器、kernel、制品 SHA256、仓库 HEAD/diff hash、工具版本分组 | 最多 16 组；HEAD 不证明编译 commit，库路径不证明库内容一致 |
| cpu | 全部已有条件的 QPS、时延、CPU 和 perf 事件原值/单位/可用性 | 仅合法窗口计算 CPU/RPC，不拿 10 秒计数除以 15 秒请求数 |
| app | 阶段均值、P99、数量及覆盖 | 总体阶段 P99 不相加，不伪造逐请求关联 |
| transport | 实际 WR/CQE/批量、轮询、拷贝、内存与寿命计数 | 保留计数窗口与缺项，不当作硬件 IRQ 或同窗每 RPC 成本 |
| threads | 逐 TID 生命周期，默认 CPU 排名前 16，保留总数和省略量 | 第 2 节按重点条件增加明细；不同线程观察窗可不同 |
| record | 全部轮次、TID self 样本权重简表；默认前 4 TID、每 TID 前 3 符号 | self 权重选线程，不能按小 TID 优先；children 不相加。函数名默认最多 320 字符，截断可展开 |
| os | 无采样 control 的 CPU、RSS/PSS/HugeTLB、NUMA、缺页/回收、I/O、网络、IRQ、PSI | 主机背景与进程分开；IRQ/磁盘前 16，原件缺失/截断与不合法差分明确保留 |

一键 OS 输出使用字典和列式行压缩重复字段，保留全部数值、窗口、单位和状态；可用底层工具的详细模式按需查看。

一次完整输出可能达到数 MB，超过终端回滚长度。可打开终端的文本日志功能，或依次执行下列**分节自动翻页**，每节结束后复制终端文本；这是相同证据的分段打印，不重新采集。不要只复制最后几行。已经完成的节无需重复打印。

```bash
cd /home/bty/dev_fbthrift
source .fbthrift-lab-results/report-args.sh
# 可选 cpu、app、transport、threads、os、record-new、record-old；record 兼容入口依次打印新/旧。
python3 -B "$LAB_REPORT_TOOLS/next_step.py" print-existing --section identity
printf 'PRINT_SECTION_EXIT=%s\n' "$?"
```

默认输出用于覆盖全部条件并筛选重点；热点明细按上限截取，不表示其他线程或函数没有成本。对重点条件使用第 2 节提高 `--top`、`--thread-limit`、`--symbol-chars`。完整调用链仍在 perf.data 中，必要时按 0.2 离线展开，无需重跑 RPC。

| 要解释的差异 | 先读哪些数值 | 后续核对 |
|---|---|---|
| SEND 大包与 WRITE/READ | 两端 CPU、字节、WR/CQE、编解码、拷贝及批量 | 具体 TID 的 Core/IOBuf/post/poll 热点 |
| K1→K4、高并发 | 线程 CPU/待调度、executor wait/run、EVB busy/idle | off-CPU/runqueue 与 syscall，而非只猜 futex |
| busy/adaptive/event | CPU 成本、空 poll、唤醒、QPS/尾延迟 | on-CPU 路径、事件等待及调度 |
| 内存与系统压力 | RSS/PSS/HugeTLB、缺页、进程 I/O、NUMA 页分布 | 主机 CPU/网络/PSI 作为背景，不全部归因 RPC |

10 秒 perf 不能直接除以 15 秒 RPC 成功数；阶段总体 P99 不相加，跨机 monotonic 时间不相减。此轮采样能支持分层定位，但冷路径分项、设备端口/拥塞计数、严格同窗传输增量和逐 WR 时延仍有明确缺口。

### 0.2 旧五组失败的按需离线恢复（不重跑 RPC）

本次 `0000-b9d4354ffb` 的 218,644 次测量请求全部成功，两端退出 0，传输与特性验收有效。服务端 `children` 解码耗尽共用的 300 秒预算，`script` 未执行；这是采样后的报告失败。旧实现虽已减少为五条命令，self/children 仍输出零阈值、不限行调用树，随后 script 再展开栈，未解决重复解析的问题。[原始回显摘录与解码清单](validation/20261022-perf-record-decode-failure.json)

下面是单端恢复示例；该首项 server 已有成功记录，无需默认再跑。其余旧失败端点需要时按相同方式换实际路径，无需再次运行 benchmark。保留采样时的二进制、DSO 和 build-ID 缓存，先完成解码再替换被测二进制。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/report-args.sh
  LAB_CASE=/home/bty/fbthrift_diag/panorama-uh0KtPd9/run/results/v2-perf-record/0000-b9d4354ffb
  LAB_DECODE_PARENT=$(mktemp -d /home/bty/fbthrift_diag/redecode-XXXXXXXX)
  printf 'DECODE_PATH=%s\n' "$LAB_DECODE_PARENT/server"
  python3 -B "$LAB_REPORT_TOOLS/decode_profile.py" \
    "$LAB_CASE/server/server.perf-record.data" \
    --role server --output "$LAB_DECODE_PARENT/server"
)
```

输出包括逐步骤状态、用时和覆盖检查；`decode-source.json` 保存输入 SHA256、解码器 SHA256、工具版本及原件是否保持不变。原来的 `run.json`、失败记录和 `.data` 不会被改写。返回 0 表示本次报告与采样线程覆盖完成；返回 2 表示仍不完整，按输出中的失败步骤及 stderr 定位，不增加 RPC 超时。符号缺失、unknown 和栈截断仍需单独检查。

默认 `summary` 先读无栈线程清单，再生成平面 self/children 报告，关闭内联函数展开；采样频率、DWARF 栈和原始 `.data` 保持原样。需要调用链文本时，在同一命令中增加 `--detail full` 并换一个新输出目录；需要内联函数展开时再显式加 `--inline`。完整调用链可能更慢，按实际需求选择，不在每一条件默认重复导出。详细语义见[分析参考第 11 节](20-performance-diagnostics-reference.md#11-perf-record-解码与故障恢复)。

客户端原件应在 **agent1** 使用该机采样时的二进制和 DSO 解码：将同版 Python 工具送入独立目录，使用该目录的 decode_profile.py，把输入换为本轮 agent 目录下 `client.perf-record.data`、角色换为 `client`，输出也使用新目录。其原始目录保存在该轮 `client-host.json` 的 `artifact_dir` 字段。不要在 server1 缺少客户端符号库的环境中把“命令退出 0”当作符号正确。

### 0.3 历史补 record 操作参考（本轮已完成，不执行）

**本节是已完成的 73 项补采所用机制，保留供将来恢复使用。当前让正在运行的任务完成后按第 1.1 节打印，不执行本节启动块。** 下面的第一块只读原结果并生成筛选计划，不启动负载。必须使用本轮保存的原计划，保留端点、线程、连接、并发、负载时长、采样频率和设备参数。已生成 plan.json 的结果目录优先使用该文件；尚未启动的层可用 `--plan` 指定本轮 `v2-plans/<layer>.json`。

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

下面是**尚未启动补采时**的启动块；本次完整日志已有 73 项成功，不重复执行。新开补采前确认 0.2 两端解码可用，二进制/SDK/设备配置仍与原轮次一致，再同步两端 Python 工具。此处不复制或重建 RPC 二进制，使用原计划的 matrix index 和 repeat，不追加功能、control、app 或 stat。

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

间隔 15–30 秒重新查看，比较最新 run、阶段、耗时和日志是否推进。进程存在只证明仍在运行；保存文件中的 `running` 不证明进程活着。读取恰逢文件更新时可出现 `unreadable_run_files`，稍后复读，不直接判定文件损坏。没有活进程且有 `exit-status.txt` 时按实际退出码判断；旧启动方式没有该文件时结合原终端退出结果，不能只凭最后一个保存状态补判完成。本次完整日志显示 73 项已结束；这段检查仅适用于将来的活动补采，不能将旧状态当作当前仍在运行。

### 0.4 已完成的 BPF 队列与缺项（历史启动块，不再执行）

1123 日志原先仅启动 record；随后 1310 日志已通过外层队列执行两个 BPF 计划，均返回 0，状态 `queue_finished`。但每轮客户端 bpftrace 缺失，旧 runner 错将业务成功当成整体完成。服务端 156 个聚合保留有效；客户端为缺项。本轮 runner 保留工具启动原因并验收实际正值聚合，缺失/空聚合记 `profile_capture`，业务是否成功另存 `workload_status`。

下面旧启动块已经执行过，**不要再次启动或删除其状态文件**。旧数据不会被新工具追认成通过；新版本双端 BPF 在第 1 节先检查依赖后重测。只补旧客户端需要保持旧二进制，另建 `profile.roles=["client"]` 计划并以新实验标识执行，不能将不同版本拼成一对；当前优先做本轮修改后的双端验证。

```bash
cd /home/bty/dev_fbthrift
source .fbthrift-lab-results/report-args.sh
python3 -B "$LAB_REPORT_TOOLS/next_step.py" collect-bpf
printf 'COLLECT_BPF_EXIT=%s\n' "$?"
```

顺序是 `bpf-syscalls → bpf-offcpu`，本轮各 78 项。输出进入新建的 `terminal-bpf-*/`；状态保存在 `/home/bty/dev_fbthrift/.fbthrift-lab-results/terminal-next-step.json`，包含原计划/筛选哈希、目录和退出码。已有状态文件时拒绝再次启动；**不要删除状态或换一个状态路径重跑同一队列**。任一层返回非零就停止后续层，已完成项和原件保留，不自动重试。排查后根据已有新结果生成剩余项的新清单；不能只看仍为空的旧 BPF 目录重跑 78 项。

**已有 BPF 的只读打印参考（1310 已完整返回，无需默认重打）。** 即使上一条失败也执行此条读取已有结果；未启动、部分完成和失败会显示。打印不会启动负载。

```bash
cd /home/bty/dev_fbthrift
source .fbthrift-lab-results/report-args.sh
python3 -B "$LAB_REPORT_TOOLS/next_step.py" print-bpf
printf 'PRINT_BPF_EXIT=%s\n' "$?"
```

### 0.5 执行周期、状态和退出

| 命令 | 启动与生命周期 | 时长与退出 |
|---|---|---|
| `print-existing` | 在负载停止后读旧 control/app/stat、旧五组和新 73 项 record、control OS 原件；自动分页至末项 | 文件读取和终端输出决定时长，无固定总超时；每页子命令最多 300 秒。只打印，不创建导出文件或启动 RPC |
| `collect-bpf` | 新状态 → syscall 筛选/采集 → offcpu 筛选/采集 → `queue_finished`；同一时间一个 case | 156 × (2 秒预热 + 15 秒测量) = **44 分 12 秒下限**，另加建链、BPF 启动/收尾/回收。采集器窗口为 10 秒，不能替代业务时长 |
| `print-bpf` | 读取状态定位两层原目录/补采目录，打印真实聚合及缺项 | 无新负载，输出完即退出；失败队列也可读取。等 runner 退出再打印 |
| `status` | 读取状态及本机同用户、指定工具路径下的 runner 进程 | 可在另一个终端随时执行；进程存在不是采集成功，保存的 running 不是活性证明 |

```bash
cd /home/bty/dev_fbthrift
source .fbthrift-lab-results/report-args.sh
python3 -B "$LAB_REPORT_TOOLS/next_step.py" status
```

这些是前台命令，保持终端连接；不会安装定时任务。中断时入口向本次创建的 runner 发 SIGINT，并最多等待 30 秒；若保存 `possibly_active` 或 `runner_cleanup_timeout`，返回提示符仍不证明 runner 已退出，应按 `status` 继续核对。`collect-bpf` 不自动跨中断恢复：中断后先用 `status` 核对进程及状态，再读已有证据，不能马上重启。完整打印/补采会拒绝本机同用户、已知工具路径下的活动 `run.py`；它不能发现所有其他账户、其他 checkout 或独立启动的负载，操作者仍需保证测试资源空闲。

报告最终 0 只表示读取/遍历完成，2 表示缺项或读取失败。历史采集队列 0 未验证客户端 BPF；新 runner 将缺失/空聚合记为诊断失败，即使 `--continue-diagnostics` 继续执行，最终仍非零。逐轮业务、传输、丢失事件和观察窗仍须核对。任意工具错误、空 BPF 聚合、丢失事件和内部 map 都不等于“没有等待”。本轮打印重点是解释已有差异，后续参数优化另立实验，关键结论至少三次重复并保留无采样对照。

## 1. 环境恢复后：构建、功能验收和新版本采集

前提：两机 UB 环境恢复；仓库内 `.fbthrift-lab-results/host-args.sh` 已按[环境配置步骤](16-two-host-workflow.md#1-保存环境配置只做一次)保存。以下完整块可在新终端执行。首次使用新版本包含增量构建和部署，不需清空缓存。第 0.1 节数值已经返回；保留旧目录及采样时 ELF/DSO/build-ID 后再替换二进制。

验收优先读以下条件：64 B/C16、C64/K1、K4 看 `retainedWriteBytes` 与 EVB 热点是否消退；64 KiB/C4 看 READ/WRITE 和方法差异；2 MiB/C1 看 TCP 缺页/内核复制及 URMA 注册内存占用。不能只看热点百分比下降：同时比较无采样 QPS/均值/P99、CPU、错误、严格传输校验和内存。主矩阵保持旧条件，配置变化放到第 4 节独立对照，详见 25 章验收表。

新版 IRQ 采集读取完整有界矩阵并稀疏保存逐 CPU 计数，修复旧 1 MiB 截断；旧原件无法恢复被截去部分。PSI 缺失依旧明示，不为了采集而擅改内核启动配置。无符号的 libc 地址需要匹配该次采样的 Build ID 和调试符号后再归因；未知地址不能先写成 memcpy/memset。需要展开时使用第 2 节重点条件打印和第 0.2 节离线解码，禁止覆盖旧原件。

**先修复两端采集能力。** 在 server1 检查本机和 agent1；这一步只读，不启动 benchmark。客户端缺少 bpftrace 时停止完整采集，不能再跑 156 次后才发现缺数据。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  source .fbthrift-lab-results/host-args.sh
  command -v bpftrace
  bpftrace --version
  test -r /sys/kernel/btf/vmlinux
  ssh -T -o BatchMode=yes -o ConnectTimeout=10 "$LAB_PEER" \
    'command -v bpftrace && bpftrace --version && test -r /sys/kernel/btf/vmlinux'
)
```

若缺失，在相应机器按系统仓库安装 bpftrace（openEuler 通常为 `dnf install bpftrace`），再重做检查；离线时将匹配该系统的 RPM 及依赖送入安装，不传出文件。版本存在/BTF 可读不保证 tracepoint、权限和运行有效；本轮 runner 会继续验证每端启动/退出和聚合。暂时无法安装时，只运行 `app,perf-stat,perf-record`，明确保留客户端 BPF 缺口，不把空数据解释为零等待。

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

### 1.1 新工作流结束后一键打印完整数值

第 1 节已把新目录保存到 `latest-profile-run-path.txt`。无论采集全部成功还是部分失败，都执行下面只读块；运行中不扫描全量原件。这个入口读取**新目录自身的** `workflow-index.json`，不使用第 0 节的旧路径或旧 BPF 状态，因此不会把旧实验重复打印为新结果。

```bash
(
  cd /home/bty/dev_fbthrift || exit
  LAB_NEW_RUN=$(cat .fbthrift-lab-results/latest-profile-run-path.txt) || exit
  printf 'PRINT_WORKFLOW=%s\n' "$LAB_NEW_RUN"
  python3 -B tools/fbthrift-lab/next_step.py print-workflow --workflow "$LAB_NEW_RUN"
  LAB_PRINT_RC=$?
  printf 'PRINT_WORKFLOW_EXIT=%s\n' "$LAB_PRINT_RC"
  exit "$LAB_PRINT_RC"
)
```

输出包括选中计划的身份/覆盖、control/app/stat 的逐条件数值、control OS、record 热点和 BPF 聚合，自动分页至末项。未选层明确打印 `not_selected`；选中但没有结果、分析失败或读取错误保留缺项并返回非零，仍尝试其他节。0 只证明打印完整，不代替功能/采集验收。默认 top4 TID、每 TID top3 符号并保留省略量；重点条件再按第 2 节展开，不把缺符号或截取外内容当作零成本。

输出可能有数 MB。终端应开启文本日志，回传各节完整内容，不能只贴 `completed` 或最后几行。可使用同一命令的 `--section` 分节打印，依次为 `identity`、`cpu`、`app`、`transport`、`threads`、`os`、`record`、`bpf-syscalls`、`bpf-offcpu`；已返回的节无需重复。每页子命令最多 300 秒，预算不足时自动扩至 1 MiB，原件错误不会以截断隐藏。若某节仍不足以定位热点，可加 `--top 20 --thread-limit 32 --symbol-chars 4096` 展开保存的 profiler 结果，无需重跑负载。

## 2. 通过终端读取热点、等待和 OS 原件

第 0.1 的 `print-existing` 和 0.4 的 `print-bpf` 已自动遍历各节；本节用于重点条件展开或按游标恢复终端打印。分析按业务条件、采集层和端点关联，原目录、新 record 与 BPF 各用实际路径，不能把新目录误认为包含旧 stat，也不能用旧 workflow 的 `running` 判定新补采活性。

### 2.1 record：实际函数与 TID

```bash
cd /home/bty/dev_fbthrift
source .fbthrift-lab-results/report-args.sh
python3 -B "$LAB_REPORT_TOOLS/profile_terminal.py" \
  /home/bty/fbthrift_diag/record-missing-r4Wd9RXz/results \
  --mode perf-record --offset 0 --limit 2 --top 5 --thread-limit 4 --max-bytes 32768
```

该工具打印 self/children 的实际函数行、任务 TID、原百分比和样本列，同时保留 decode/coverage/缺符号状态。原 `profile_report.py` 主要打印状态及路径，完整日志中其 24 KiB 预算只容纳 1 项、遗漏 72 项，不能用这个计数判断采集只完成一项。底层命令按末行 `next_offset` 翻页；一键入口已自动遍历全部轮次。需要展开具体轮次时，目录改为对应 `<run_id>`，例如 `--top 20 --thread-limit 32 --symbol-chars 4096 --max-bytes 1048576`。top 截取有省略量，热点百分比不是线程占用 CPU 的百分比，self 与 children 不能相加；默认 summary 没有导出完整调用链。

原五组失败按 0.2 分别重解码，结果另记；已证实的旧首项 server 输出位于 `/home/bty/fbthrift_diag/redecode-9vu1slhI/server`。不能把新 73 项完成等同原 78 项解码全部验收。

### 2.2 OS：内存、I/O、主机背景

```bash
cd /home/bty/dev_fbthrift
source .fbthrift-lab-results/report-args.sh
python3 -B "$LAB_REPORT_TOOLS/os_terminal.py" \
  /home/bty/fbthrift_diag/panorama-uh0KtPd9/run/results/v2-diagnostic-control \
  --offset 0 --limit 2 --max-bytes 32768
```

先打印无采样对照层，按游标遍历；需要排查某个采样器扰动时，再把目录换成对应 app/stat/record 单轮目录。报告读取既有 `proc.jsonl`，不读取当前机器 `/proc` 作为历史测量。CPU tick、进程 I/O 增量、RSS/PSS/HugeTLB、NUMA 页数、网络和 PSI 等以实际可用字段为准；进程身份、主机身份、时钟或计数回退会阻止不合法差分。各端时间窗分别保存，主机共享计数不能全部分摊给 RPC；未实现或缺测项明确列出。

### 2.3 BPF：先执行缺层，再打印真实聚合

按第 0.4 节 `print-bpf` 读取状态中的目录并自动打印。需要展开某轮时，将下列目录替换为 `status` 打印的 `results_directory/<run_id>`；syscall 层使用 `--mode bpf-syscalls`。

```bash
cd /home/bty/dev_fbthrift
source .fbthrift-lab-results/report-args.sh
# BPF_CASE 必须指向实际已采集的某一轮目录。
python3 -B "$LAB_REPORT_TOOLS/profile_terminal.py" "$BPF_CASE" \
  --mode bpf-offcpu --top 20 --thread-limit 32 --max-bytes 1048576
```

报告输出 TID/syscall ID/次数/耗时或等待直方图的实际聚合；AArch64 syscall ID 不套用 x86 名称。直方图桶是微秒，不能据桶宽伪造精确总耗时，runqueue 与 off-CPU 不相加。BPF 线程选择按次数而非占用时长，报告保留选择依据；需要确定特定工作线程时再展开。空聚合、工具错误、格式不支持或读取截断均保留，不能解释为没有等待。外部工具没有采到的调用路径不能由应用总时延反推。

### 2.4 完成分析需要的终端内容

| 顺序 | 应回传的终端内容 | 覆盖检查 |
|---|---|---|
| 1 | `print-existing` 的 identity/cpu/app/transport/threads 各页 | 每节遍历全部已有条件；保留 end、缺项和省略 |
| 2 | `print-existing` 的 record 各页，必要时按 2.1 展开 | 73 新轮与五组旧原件恢复分别记账；符号及样本质量 |
| 3 | `print-existing` 的 OS 对照页 | 进程/主机、各自观察窗、计数回退和缺测 |
| 4 | `print-bpf` 各页，必要时按 2.3 展开 | 非空聚合、真实单位、覆盖/丢失/错误 |

每页的 scope 和 end 一起复制。先取得全条件简表，再对 SEND 大包、高并发多连接、轮询差异等条件展开函数/线程，不把少数样例写成全局结论。工具打印的是保存证据，退出码 0 不代表符号、测量或硬件验收全部通过。

| 要看什么 | 位置（analysis 在 `LAB_REVIEW`，旧 results 在 `LAB_ORIGINAL`，新采集用各自目录） | 判读要点 |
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

## 4. 本轮优化后的线程与分配器对照

先完成当前B节的新版本构建、部署和功能验收，不执行历史第1节全景。以下按需选一种实验，复用已完成MKmv3gTz的 **无采样control完整计划**，保持双机、NUMA/CPU 集、全局 C/K、方法、报文、轮询、batch/signal 和预热/测量时长；只改表中变量。每条件三次，随机顺序，结果进入独立目录。TCP/URMA 都使用同一版本 benchmark；不把采样层的 QPS 混入成绩。

| 实验 | 条件与变量 | 运行次数；17 秒/轮的业务时间下限 |
|---|---|---|
| `io-threads` | K4，64 B/C16、64 B/C64、64 KiB/C16；四传输；`(client_io_threads,server_io_threads)=(1,1),(2,1),(1,2),(2,2)` | 48 条件 × 3 = 144；40 分 48 秒 |
| `allocator` | K1，64 KiB/C4、2 MiB/C1；四传输；glibc 默认 vs mmap 阈值 8 MiB/trim 阈值 16 MiB | 16 条件 × 3 = 48；13 分 36 秒 |

线程数调整分两端做消融，仍在原 CPU 集内，不新增核预算。增加线程可能引入交接和缓存成本，必须看 K4 吞吐、P99 和 CPU/RPC；K1 连接不能自动拆分到多个 EventBase。

分配实验通过每个业务进程的 `GLIBC_TUNABLES` 设置 `glibc.malloc.mmap_threshold` 与 `glibc.malloc.trim_threshold`；默认组为整个 tunable 字符串为空，不把两个 `MALLOC_*` 的空值误当默认。显式阈值会关闭相应动态调整，阈值不是 RSS 上限，也不保证阈值以下绝不 mmap。测量系统态 CPU、minor fault、RSS/PSS 与吞吐后决定是否采用，不能用“减少缺页”单独判优。[glibc 分配参数语义](https://sourceware.org/glibc/manual/latest/html_node/Memory-Allocation-Tunables.html)

**一键生成、执行、分析并自动分页打印一种实验。** 每个实验自动打印 CPU、app（未采样则明确为空）、transport、threads、OS 五节；OS 包含已保存的 PSS/NUMA/主机背景及可用性，不能只看 RSS 判定 allocator 代价。 保持前台终端连接；先记录 `TUNING_PATH`，所有文本可由终端日志保存。只读报告和原件留在测试环境。`--execute` 明确启动负载，去掉它则仅生成计划，不访问双机、不执行 workload。输出目录必须不存在；生成后的目录不能原地追加 `--execute`，执行时另用新目录。源计划的每个选中条件必须明确关闭应用和外部采样，否则在创建结果前拒绝。

```bash
(
  set -euo pipefail
  cd /home/bty/dev_fbthrift
  LAB_CONTROL_PLAN=/home/bty/fbthrift_diag/panorama-MKmv3gTz/run/results/v2-diagnostic-control/plan.json
  LAB_KIND=allocator  # 另开实验时可改为io-threads，不同时执行两类
  test -r "$LAB_CONTROL_PLAN"
  LAB_TUNING_PARENT=$(mktemp -d /home/bty/fbthrift_diag/tuning-XXXXXXXX)
  printf 'TUNING_PATH=%s\nCONTROL_PLAN=%s\n' "$LAB_TUNING_PARENT" "$LAB_CONTROL_PLAN"
  printf '%s\n' "$LAB_TUNING_PARENT" > .fbthrift-lab-results/latest-tuning-path.txt
  python3 -B tools/fbthrift-lab/tuning_plans.py "$LAB_CONTROL_PLAN" \
    --kind "$LAB_KIND" --repeats 3 --output "$LAB_TUNING_PARENT/$LAB_KIND" --execute
)
```

复用源计划不代表复用旧制品；确认其端点路径仍指向B节新安装的二进制，以实际SHA256验收。不要把历史带采样层或缩小到12点的focused计划作为完整IO/allocator矩阵的源。默认allocator为 **13分36秒** 业务下界；另选io-threads为40分48秒。另加建链、退出、分析与打印。工具不执行构建、部署、全局 malloc 配置或 profiler；需补热点时按第 2 节针对条件另开采样，保持无采样成绩独立。

执行前会拒绝已知工具路径下的活动 runner；它无法发现所有其他账户或独立启动的负载，仍须保证两机空闲。allocator 另做双端只读检查：需 glibc、动态依赖可检查、无继承的 `MALLOC_*`/非空 `GLIBC_TUNABLES`、无 preload/audit 或检测到的替代分配器；失败保存 `allocator-preflight.json` 并在负载前停止。它不能证明未知静态 allocator 未被链接，构建时自定义 malloc 的制品不得用于该 glibc 对照。

`workflow-index.json` 记录执行/分析/打印状态；`results/tuning-*/` 和 `analysis/tuning-*.json` 保留每次轮次，条件含两端线程数或分配策略，不会合并成同一成绩。业务失败立即停止后续轮次，仍尝试分析已经保存的结果并保留非零退出码；本块只选一种实验，失败不会自动追加第二类。中断只通知本次自有子进程，需确认清理完成后再重启新目录，不覆盖旧结果。

验收同时满足：功能/传输/关闭成功、同配置重复无回归、QPS/P99/两端 CPU 有可重复改善、注册/复制/池耗尽计数未恶化。此次把可以验证的配置优化落实为可执行实验；未取得目标收益之前不静默修改所有应用的线程数或 allocator 默认值。
