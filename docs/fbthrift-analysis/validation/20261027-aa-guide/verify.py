#!/usr/bin/env python3
"""Exercise actual AA guide fragments locally. No SSH, build or target RPC."""
import ast
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / 'tools/fbthrift-lab'))
import convergence_workflow as w
import convergence_supplement as supplement
import closeout_decision

GUIDE = ROOT / 'docs/fbthrift-analysis/19-performance-diagnostics-workflow.md'
TEXT = GUIDE.read_text()
AA = TEXT.split('<a id="aa-final-dispatch"></a>', 1)[1].split('<a id="z-retest-and-printing"></a>', 1)[0]
BLOCK = re.findall(r'```bash\n(.*?)\n```', AA, re.S)[0]
CODES = {marker: re.search("<<'" + marker + "'\\n(.*?)\\n" + marker, AA, re.S).group(1)
         for marker in ('PY_AA_IDLE', 'PY_AA_BACKUP', 'PY_AA_CAPTURE')}
BACKUP = next(ast.literal_eval(node.value) for node in ast.parse(CODES['PY_AA_BACKUP']).body
              if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == 'code' for target in node.targets))


class GuideTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='aa-guide-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'root with spaces'
        self.root.mkdir()
        self.gate = {'root': str(self.root / 'functional'), 'runs': 31,
                     'binary_requirements': {'server': {'/bin/server': 's' * 64}, 'client': {'/bin/client': 'c' * 64}}}

    def capture(self, *, main_results=None, gate_error=None):
        calls = []
        results = iter(main_results or [0, 0])
        def main(argv):
            calls.append(('workflow', argv))
            return next(results)
        def supl(argv):
            calls.append(('supplement', argv)); return 0
        def decide(argv):
            calls.append(('decision', argv)); return 0
        with mock.patch.dict(os.environ, LAB_AA_ROOT=str(self.root)), \
                mock.patch.object(w, 'functional_gate', return_value=self.gate, side_effect=gate_error), \
                mock.patch.object(w, 'assert_gate_unchanged'), \
                mock.patch.object(w, 'main', side_effect=main), \
                mock.patch.object(supplement, 'main', side_effect=supl), \
                mock.patch.object(closeout_decision, 'main', side_effect=decide), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(SystemExit) as stopped:
                exec(compile(CODES['PY_AA_CAPTURE'], str(GUIDE), 'exec'), {})
        return stopped.exception.code, calls, out.getvalue(), err.getvalue()

    def existing(self, name, phase, status='completed', gate=None):
        directory = self.root / name
        directory.mkdir()
        (directory / 'workflow-index.json').write_text(json.dumps({
            'convergence_phase': phase, 'capture_status': status, 'functional_gate': gate or self.gate}))
        (directory / 'preserve').write_text('original result')
        return directory

    def test_actual_bash_and_all_python_fragments_parse(self):
        self.assertEqual(len(re.findall(r'```bash\n(.*?)\n```', AA, re.S)), 1)
        subprocess.run(['bash', '-n'], input=BLOCK, text=True, check=True)
        for code in CODES.values(): ast.parse(code)
        ast.parse(BACKUP)

    def test_new_stages_have_fixed_order_and_no_other_capture(self):
        code, calls, out, _ = self.capture()
        self.assertEqual(code, 0)
        self.assertEqual([kind for kind, _ in calls], ['workflow', 'workflow', 'supplement', 'decision'])
        self.assertEqual([args[args.index('--phase') + 1] for kind, args in calls if kind == 'workflow'],
                         ['dispatch-limit', 'app'])
        for _, args in calls[:2]:
            self.assertEqual(args.count('--execute'), 1)
            self.assertIn('capacity-c64', args)
        self.assertIn('aa_functional_identity', out)
        self.assertIn('gather8-spin8us-turn1-evb-dispatch1', calls[1][1])
        self.assertNotIn('perf-record', str(calls)); self.assertNotIn('bpf', str(calls))
        self.assertIn('31＋字节5＋control15＋app2，共53对', AA)

    def test_completed_stages_only_print_and_preserve(self):
        dirs = [self.existing('dispatch-limit', 'dispatch-limit'), self.existing('app-dispatch', 'app')]
        code, calls, _, _ = self.capture()
        self.assertEqual(code, 0)
        for _, args in calls[:2]:
            self.assertIn('--print-existing', args); self.assertNotIn('--execute', args)
        for directory in dirs:
            self.assertEqual((directory / 'preserve').read_text(), 'original result')

    def test_completed_control_missing_app_only_executes_app(self):
        self.existing('dispatch-limit', 'dispatch-limit')
        code, calls, _, _ = self.capture()
        self.assertEqual(code, 0)
        self.assertIn('--print-existing', calls[0][1])
        self.assertNotIn('--execute', calls[0][1])
        self.assertIn('--execute', calls[1][1]); self.assertIn('app', calls[1][1])

    def test_incomplete_control_preserved_and_no_execution(self):
        directory = self.existing('dispatch-limit', 'dispatch-limit', 'interrupted_or_failed')
        code, calls, out, err = self.capture()
        self.assertEqual(code, 2); self.assertEqual(calls, [])
        self.assertEqual((directory / 'preserve').read_text(), 'original result')
        self.assertIn('freeze_AA_known_defects', out); self.assertIn('--inspect', err)
        self.assertFalse((self.root / 'app-dispatch').exists())

    def test_incomplete_app_stops_after_read_only_control(self):
        self.existing('dispatch-limit', 'dispatch-limit')
        self.existing('app-dispatch', 'app', 'not_executed')
        code, calls, _, _ = self.capture()
        self.assertEqual(code, 2); self.assertEqual(len(calls), 1)
        self.assertIn('--print-existing', calls[0][1]); self.assertNotIn('--execute', str(calls))

    def test_wrong_identity_or_phase_cannot_execute(self):
        directory = self.existing('dispatch-limit', 'dispatch-limit', gate={'binary_requirements': {}})
        code, calls, _, _ = self.capture()
        self.assertEqual(code, 2); self.assertEqual(calls, [])
        saved = json.loads((directory / 'workflow-index.json').read_text())
        saved['functional_gate'] = self.gate; saved['convergence_phase'] = 'reply-retest'
        (directory / 'workflow-index.json').write_text(json.dumps(saved))
        code, calls, _, _ = self.capture()
        self.assertEqual(code, 2); self.assertEqual(calls, [])

    def test_partial_print_cannot_start_app_or_decide(self):
        self.existing('dispatch-limit', 'dispatch-limit')
        code, calls, _, _ = self.capture(main_results=[2])
        self.assertEqual(code, 2); self.assertEqual(len(calls), 1)
        self.assertIn('--print-existing', calls[0][1]); self.assertNotIn('--execute', str(calls))

    def test_bad_functional_gate_stops_everything(self):
        code, calls, out, err = self.capture(gate_error=ValueError('gate hash changed'))
        self.assertEqual(code, 2); self.assertEqual(calls, [])
        self.assertIn('gate hash changed', out); self.assertIn('--inspect', err)

    def backup(self, source, destination, expected):
        return subprocess.run([sys.executable, '-B', '-c', BACKUP, str(source), str(destination), expected],
                              capture_output=True, text=True, timeout=5)

    def test_backup_checks_sha_and_preserves_executable_mode(self):
        source = self.root / 'server'; source.write_bytes(b'known-good executable')
        source.chmod(0o751)
        dest = self.root / 'fallback/server/server'
        sha = hashlib.sha256(source.read_bytes()).hexdigest()
        result = self.backup(source, dest, sha)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(dest.read_bytes(), source.read_bytes())
        self.assertEqual(stat.S_IMODE(dest.stat().st_mode), 0o751)
        self.assertEqual(json.loads(result.stdout)['sha256'], sha)
        self.assertFalse(dest.with_suffix('.copying').exists())

    def test_verified_backup_allows_resume_after_installed_binary_changed(self):
        source = self.root / 'server'; source.write_bytes(b'old')
        dest = self.root / 'fallback/server/server'
        sha = hashlib.sha256(b'old').hexdigest()
        self.assertEqual(self.backup(source, dest, sha).returncode, 0)
        source.write_bytes(b'new')
        self.assertEqual(self.backup(source, dest, sha).returncode, 0)
        self.assertEqual(dest.read_bytes(), b'old'); self.assertEqual(source.read_bytes(), b'new')

    def test_bad_source_or_existing_backup_never_overwritten(self):
        source = self.root / 'server'; source.write_bytes(b'new')
        dest = self.root / 'fallback/server/server'
        expected = hashlib.sha256(b'old').hexdigest()
        self.assertNotEqual(self.backup(source, dest, expected).returncode, 0)
        self.assertFalse(dest.exists())
        dest.parent.mkdir(parents=True); dest.write_bytes(b'preserve bad backup')
        self.assertNotEqual(self.backup(source, dest, expected).returncode, 0)
        self.assertEqual(dest.read_bytes(), b'preserve bad backup')

    def test_interrupted_copy_preserved_and_no_silent_retry(self):
        source = self.root / 'server'; source.write_bytes(b'old')
        dest = self.root / 'fallback/server/server'; dest.parent.mkdir(parents=True)
        temp = dest.with_suffix('.copying'); temp.write_bytes(b'partial')
        result = self.backup(source, dest, hashlib.sha256(b'old').hexdigest())
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(dest.exists()); self.assertEqual(temp.read_bytes(), b'partial')

    def test_outer_backup_addresses_each_role_without_executing_ssh(self):
        requirements = {'server': {'/install/server bin': 's' * 64}, 'client': {'/install/client bin': 'c' * 64}}
        index = {'functional_gate': {'binary_requirements': requirements}}
        with mock.patch.dict(os.environ, LAB_AA_ROOT=str(self.root), LAB_PEER='peer-host'), \
                mock.patch.object(w, 'validated_reference', return_value=({}, index)), \
                mock.patch.object(subprocess, 'run') as runner:
            exec(compile(CODES['PY_AA_BACKUP'], str(GUIDE), 'exec'), {})
        self.assertEqual(runner.call_count, 2)
        local, remote = (c.args[0] for c in runner.call_args_list)
        self.assertEqual(local[-3:], ['/install/server bin', str(self.root / 'fallback/server/server bin'), 's' * 64])
        self.assertEqual(remote[:6], ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', 'peer-host'])
        self.assertEqual(shlex.split(remote[-1])[-3:], ['/install/client bin', str(self.root / 'fallback/client/client bin'), 'c' * 64])
        self.assertTrue(all(c.kwargs == {'check': True, 'timeout': 120} for c in runner.call_args_list))

    def test_existing_build_log_prevents_redirection_or_execution(self):
        start = BLOCK.index('  if ! test -e "$LAB_AA_ROOT/functional"; then')
        finish = BLOCK.index("  python3 -B - <<'PY_AA_CAPTURE'", start)
        guard = BLOCK[start:finish]
        log = self.root / 'build-functional.log'; log.write_text('previous failure retained\n')
        result = subprocess.run(['bash', '-c', 'LAB_AA_ROOT=$1\n' + guard, 'bash', str(self.root)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(log.read_text(), 'previous failure retained\n')
        self.assertNotIn('timeout:', result.stderr)
        (self.root / 'functional').mkdir()
        result = subprocess.run(['bash', '-c', 'LAB_AA_ROOT=$1\n' + guard, 'bash', str(self.root)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(log.read_text(), 'previous failure retained\n')


if __name__ == '__main__':
    unittest.main()
