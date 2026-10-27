#!/usr/bin/env bash
# Continue the existing AA experiment; see guide19.AA.R for evidence boundaries.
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
