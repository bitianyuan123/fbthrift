#!/usr/bin/env python3
"""Validate current AA.R guide text without SSH, builds or benchmark execution."""
import ast
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
GUIDE = REPO / 'docs/fbthrift-analysis/19-performance-diagnostics-workflow.md'
ROOT = '/home/bty/fbthrift_diag/urma-aa-final-A45TJUZ4'
TEXT = GUIDE.read_text()
SECTION = TEXT.split('<a id="aa-analysis-recovery"></a>', 1)[1].split('<a id="aa-final-dispatch"></a>', 1)[0]
BLOCKS = re.findall(r'```bash\n(.*?)\n```', SECTION, re.S)
EXPANDED = [block for block in BLOCKS if 'PY_AAR_FINISH' in block]
assert len(EXPANDED) == 1, 'expected one expanded AA.R bash block'
BASH = EXPANDED[0]
PYTHON = dict(re.findall(r"python3 -B - <<'(PY_AAR_[A-Z]+)'\n(.*?)\n\1", BASH, re.S))
assert set(PYTHON) == {'PY_AAR_IDLE', 'PY_AAR_FINISH'}, 'expected exact two AA.R Python blocks'
COMPILED = {key: compile(ast.parse(value), str(GUIDE) + ':' + key, 'exec') for key, value in PYTHON.items()}


class GuideVerification(unittest.TestCase):
    def test_bash_and_two_embedded_python_syntax(self):
        for block in BLOCKS:
            parsed = subprocess.run(['bash', '-n'], input=block, text=True, capture_output=True, timeout=10)
            self.assertEqual(parsed.returncode, 0, parsed.stderr)
        self.assertEqual(len(COMPILED), 2)

    def test_executable_entrypoint_equals_expanded_guide(self):
        script = (REPO / 'tools/fbthrift-lab/recover-aa-final.sh').read_text()
        lines = script.splitlines()
        while lines and lines[0].startswith('#'):
            lines.pop(0)
        self.assertEqual('\n'.join(lines).strip(), BASH.strip())

    def test_fixed_existing_root_and_no_initial_build_or_standard_gate_command(self):
        self.assertIn('export LAB_AA_ROOT=' + ROOT, BASH)
        self.assertIn('"$LAB_AA_ROOT/dispatch-limit" --execute-pending --max-pages 4', BASH)
        for forbidden in ('two-host.sh', '--phase functional', '--phase dispatch-limit',
                          'cmake ', 'make ', 'scp ', '--build', '--deploy'):
            self.assertNotIn(forbidden, BASH)

    def shell_flow(self, recovery_code):
        # Execute the actual complete Bash block. Every command that could
        # change a checkout or invoke Python is a shell stub; Python bodies
        # are independently executed below with mocked workflow modules.
        with tempfile.TemporaryDirectory() as temporary:
            trace = Path(temporary) / 'trace'
            setup = r'''
cd() { :; }
source() { :; }
git() { printf '%s\n' 'git' >> "$AA_TEST_TRACE"; }
python3() {
  if [[ "$*" == *dispatch_recovery.py* ]]; then
    printf '%s\n' 'recovery' >> "$AA_TEST_TRACE"
    return "$AA_TEST_RECOVERY_RC"
  fi
  local body='' line
  while IFS= read -r line; do body+="$line"; done
  if [[ "$body" == *aa_closeout_stopped* ]]; then
    printf '%s\n' 'finish' >> "$AA_TEST_TRACE"
  else
    printf '%s\n' 'idle' >> "$AA_TEST_TRACE"
  fi
}
'''
            result = subprocess.run(['bash'], input=setup + BASH, text=True, capture_output=True,
                env={**os.environ, 'AA_TEST_TRACE': str(trace), 'AA_TEST_RECOVERY_RC': str(recovery_code)},
                timeout=10)
            return result, trace.read_text().splitlines()

    def test_recovery_return2_stops_before_finish_app_or_decision(self):
        result, calls = self.shell_flow(2)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(calls, ['idle', 'git', 'recovery'])
        self.assertIn('不重采', result.stderr)

    def test_recovery_success_reaches_finish_once(self):
        result, calls = self.shell_flow(0)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ['idle', 'git', 'recovery', 'finish'])

    def finish(self, app_state=None, *, workflow_code=0, supplement_code=0,
               closeout_code=0, reference_error=None, app_identity='sha-current'):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            control, app = root / 'dispatch-limit', root / 'app-dispatch'
            control.mkdir()
            index = {'functional_gate': {'binary_requirements': {'server': {'/bin/server': 'sha-current'}}}}
            if app_state:
                app.mkdir()
                (app / 'workflow-index.json').write_text(json.dumps({'convergence_phase': 'app',
                    'capture_status': app_state, 'functional_gate': {'binary_requirements': {
                        'server': {'/bin/server': app_identity}}}}))
            events = []
            w = types.ModuleType('convergence_workflow')
            def reference(path):
                events.append(('reference', str(path)))
                self.assertEqual(path, control)
                if reference_error: raise reference_error
                return {}, index
            def workflow_main(argv):
                events.append(('workflow', argv))
                return workflow_code
            w.validated_reference, w.load, w.main = reference, lambda p: json.loads(p.read_text()), workflow_main
            supplement = types.ModuleType('convergence_supplement')
            supplement.main = lambda argv: events.append(('supplement', argv)) or supplement_code
            decision = types.ModuleType('closeout_decision')
            decision.main = lambda argv: events.append(('decision', argv)) or closeout_code
            guidance = types.ModuleType('report_guidance')
            guidance.diagnostic_action = lambda p, reason: {'path': str(p), 'kind': 'read_only_diagnose'}
            guidance.emit_guidance = lambda *args: events.append(('guidance', args))
            modules = {'convergence_workflow': w, 'convergence_supplement': supplement,
                       'closeout_decision': decision, 'report_guidance': guidance}
            stdout, stderr = io.StringIO(), io.StringIO()
            before = {str(p): p.read_bytes() for p in root.rglob('*') if p.is_file()}
            with mock.patch.dict(sys.modules, modules), mock.patch.dict(os.environ, {'LAB_AA_ROOT': str(root)}), \
                    mock.patch.object(sys, 'path', list(sys.path)), contextlib.redirect_stdout(stdout), \
                    contextlib.redirect_stderr(stderr):
                with self.assertRaises(SystemExit) as ended:
                    exec(COMPILED['PY_AAR_FINISH'], {'__name__': '__main__'})
            after = {str(p): p.read_bytes() for p in root.rglob('*') if p.is_file()}
            self.assertEqual(before, after)
            return ended.exception.code, events, stdout.getvalue(), root

    def test_new_app_has_only_two_fixed_arms_and_then_decision(self):
        code, events, _, root = self.finish()
        self.assertEqual(code, 0)
        self.assertEqual([e[0] for e in events], ['reference', 'workflow', 'supplement', 'decision'])
        argv = events[1][1]
        self.assertEqual(argv, ['--phase', 'app', '--point', 'capacity-c64', '--output', str(root / 'app-dispatch'),
            '--reference-control', str(root / 'dispatch-limit'), '--arm', 'gather8-spin8us-turn1-evb',
            '--arm', 'gather8-spin8us-turn1-evb-dispatch1', '--execute', '--max-pages', '4'])
        self.assertEqual(events[-1][1], [str(root / 'dispatch-limit'), '--app-reference', str(root / 'app-dispatch')])

    def test_completed_existing_app_only_prints(self):
        code, events, _, root = self.finish('completed')
        self.assertEqual(code, 0)
        self.assertEqual(events[1], ('workflow', ['--print-existing', str(root / 'app-dispatch'), '--max-pages', '4']))
        self.assertEqual([e[0] for e in events], ['reference', 'workflow', 'supplement', 'decision'])

    def test_partial_failed_or_mismatched_app_never_retries(self):
        for state, identity in (('running', 'sha-current'), ('interrupted_or_failed', 'sha-current'),
                                ('completed', 'different-sha')):
            code, events, output, _ = self.finish(state, app_identity=identity)
            with self.subTest(state=state, identity=identity):
                self.assertEqual(code, 2)
                self.assertEqual([e[0] for e in events], ['reference', 'guidance'])
                self.assertEqual(json.loads(output)['decision'], 'freeze_AA_known_defects')

    def test_app_print_error_prevents_supplement_and_decision(self):
        code, events, output, _ = self.finish('completed', workflow_code=2)
        self.assertEqual(code, 2)
        self.assertEqual([e[0] for e in events], ['reference', 'workflow', 'guidance'])
        self.assertIn('app采集或打印返回2', json.loads(output)['error'])

    def test_app_execution_error_prevents_supplement_and_decision(self):
        code, events, _, _ = self.finish(workflow_code=2)
        self.assertEqual(code, 2)
        self.assertEqual([e[0] for e in events], ['reference', 'workflow', 'guidance'])

    def test_supplement_error_prevents_decision(self):
        code, events, output, _ = self.finish('completed', supplement_code=2)
        self.assertEqual(code, 2)
        self.assertEqual([e[0] for e in events], ['reference', 'workflow', 'supplement', 'guidance'])
        self.assertIn('只读续印', json.loads(output)['error'])

    def test_invalid_control_stops_before_app(self):
        code, events, _, _ = self.finish(reference_error=ValueError('control invalid'))
        self.assertEqual(code, 2)
        self.assertEqual([e[0] for e in events], ['reference', 'guidance'])

    def test_incomplete_closeout_exit_is_preserved(self):
        code, events, _, _ = self.finish('completed', closeout_code=2)
        self.assertEqual(code, 2)
        self.assertEqual([e[0] for e in events], ['reference', 'workflow', 'supplement', 'decision'])


def main():
    stream = io.StringIO()
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(GuideVerification)
    result = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
    (HERE / 'tests.log').write_text(stream.getvalue())
    manifest = {'schema_version': 1, 'status': 'passed' if result.wasSuccessful() else 'failed',
        'tests': result.testsRun, 'failures': len(result.failures), 'errors': len(result.errors),
        'guide': str(GUIDE.relative_to(REPO)),
        'guide_sha256_at_validation': hashlib.sha256(TEXT.encode()).hexdigest(),
        'section_sha256': hashlib.sha256(SECTION.encode()).hexdigest(),
        'shell_entrypoint_sha256': hashlib.sha256((REPO / 'tools/fbthrift-lab/recover-aa-final.sh').read_bytes()).hexdigest(),
        'bash_blocks_checked': len(BLOCKS),
        'bash_sha256': hashlib.sha256(BASH.encode()).hexdigest(),
        'python_sha256': {key: hashlib.sha256(value.encode()).hexdigest() for key, value in PYTHON.items()},
        'expected_target_root': ROOT,
        'scope': 'Actual AA.R guide syntax and control flow with mocked commands/modules. '
                 'No SSH, target RPC, build, deployment or real recovery execution; not hardware validation.'}
    (HERE / 'result.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(manifest, ensure_ascii=False))
    if not result.wasSuccessful(): print(stream.getvalue(), file=sys.stderr)
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    raise SystemExit(main())
