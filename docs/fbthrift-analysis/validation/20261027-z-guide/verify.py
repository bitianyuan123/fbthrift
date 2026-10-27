#!/usr/bin/env python3
"""Exercise the actual guide continuation with saved-evidence/runner interfaces mocked.

No SSH, build or RPC; existing output must never be executed again.
"""
import ast
import contextlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / 'tools/fbthrift-lab'))
import convergence_workflow as w
GUIDE = ROOT / 'docs/fbthrift-analysis/19-performance-diagnostics-workflow.md'
TEXT = GUIDE.read_text()
Z = TEXT.split('<a id="z-retest-and-printing"></a>', 1)[1].split('<a id="y-evb-and-descriptors"></a>', 1)[0]
CODE = re.search(r"<<'PY_Z_CONTINUE'\n(.*?)\nPY_Z_CONTINUE", Z, re.S).group(1)


class GuideTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'new root'
        self.root.mkdir()
        self.reference = Path(self.tmp.name) / 'old reference'
        self.output = self.root / 'reply-retest'
        self.gate_root = self.root / 'functional'
        self.gate = {'root': str(self.gate_root), 'status': 'validated_saved_evidence', 'runs': 31,
                     'binary_requirements': {'server': {'/bin/server': 'new-server'}, 'client': {'/bin/client': 'new-client'}}}
        self.old = {'functional_gate': {'binary_requirements': {'server': {'/bin/server': 'old-server'}, 'client': {'/bin/client': 'old-client'}}}}
        self.index = {'convergence_phase': 'reply-retest', 'capture_status': 'completed'}
        self.saved = {'functional_gate': self.gate, 'retest_reference': {'root': str(self.reference)}}
        self.code = CODE.replace('/home/bty/fbthrift_diag/urma-y-descriptors-KhMDXjbJ', str(self.root)).replace('/home/bty/fbthrift_diag/urma-x-causal-6BJDK7ra/reply-c64', str(self.reference))

    def run_guide(self, *, print_code=0, gate_error=None):
        def reference(path):
            return ({}, self.old if path == self.reference else self.saved)
        with mock.patch.object(w, 'functional_gate', return_value=self.gate, side_effect=gate_error), \
                mock.patch.object(w, 'assert_gate_unchanged'), \
                mock.patch.object(w, 'validated_reference', side_effect=reference), \
                mock.patch.object(w, 'load', return_value=self.index), \
                mock.patch.object(w, 'main', return_value=0) as run, \
                mock.patch.object(w, 'print_results', return_value=print_code) as printer, \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(SystemExit) as stopped:
                exec(compile(self.code, str(GUIDE), 'exec'), {})
        return stopped.exception.code, run, printer, out.getvalue(), err.getvalue()

    def test_missing_candidate_executes_once_after_identity_print(self):
        code, run, printer, out, _ = self.run_guide()
        self.assertEqual(code, 0)
        run.assert_called_once()
        self.assertIn('--execute', run.call_args.args[0])
        self.assertIn(str(self.output), run.call_args.args[0])
        printer.assert_not_called()
        self.assertIn('z_functional_identity', out)

    def test_existing_completed_is_read_only(self):
        self.output.mkdir()
        sentinel = self.output / 'keep'; sentinel.write_text('original')
        code, run, printer, _, _ = self.run_guide()
        self.assertEqual(code, 0)
        run.assert_not_called()
        printer.assert_called_once_with(self.output, max_bytes=65536, max_pages=4)
        self.assertEqual(sentinel.read_text(), 'original')

    def test_existing_failed_stops_and_prints_diagnostic(self):
        self.output.mkdir(); self.index['capture_status'] = 'interrupted_or_failed'
        code, run, printer, out, err = self.run_guide()
        self.assertEqual(code, 2)
        run.assert_not_called(); printer.assert_not_called()
        self.assertIn('read_only_diagnose', out)
        self.assertNotIn('--execute', err)

    def test_existing_unexecuted_is_not_overwritten_or_silently_run(self):
        self.output.mkdir(); self.index['capture_status'] = 'not_executed'
        code, run, printer, _, _ = self.run_guide()
        self.assertEqual(code, 2)
        run.assert_not_called(); printer.assert_not_called()

    def test_unchanged_one_endpoint_rejects_descriptor_candidate(self):
        self.gate['binary_requirements']['server'] = self.old['functional_gate']['binary_requirements']['server']
        code, run, printer, out, _ = self.run_guide()
        self.assertEqual(code, 2)
        run.assert_not_called(); printer.assert_not_called()
        self.assertIn('旧a8cb', out)

    def test_wrong_existing_reference_rejects(self):
        self.output.mkdir(); self.saved['retest_reference']['root'] = '/wrong/reference'
        code, run, printer, _, _ = self.run_guide()
        self.assertEqual(code, 2)
        run.assert_not_called(); printer.assert_not_called()

    def test_partial_print_does_not_rerun_capture(self):
        self.output.mkdir()
        code, run, printer, _, _ = self.run_guide(print_code=2)
        self.assertEqual(code, 2)
        run.assert_not_called(); printer.assert_called_once()

    def test_invalid_functional_gate_gives_no_execute(self):
        code, run, printer, out, err = self.run_guide(gate_error=ValueError('bad hash'))
        self.assertEqual(code, 2)
        run.assert_not_called(); printer.assert_not_called()
        self.assertIn('bad hash', out); self.assertIn('--inspect', err)

    def test_z_bash_and_python_heredocs_parse(self):
        blocks = re.findall(r'```bash\n(.*?)\n```', Z, re.S)
        self.assertEqual(len(blocks), 1)
        for block in blocks:
            subprocess.run(['bash', '-n'], input=block, text=True, check=True)
        for marker in ['PY_Z_IDLE', 'PY_Z_CONTINUE']:
            ast.parse(re.search("<<'" + marker + "'\\n(.*?)\\n" + marker, Z, re.S).group(1))

    def test_historical_build_guard_precedes_redirection_and_preserves_log(self):
        start = TEXT.index('  if test -e "$LAB_Y_ROOT/functional"')
        end = TEXT.index('  if bash tools/fbthrift-build/run-server1.sh', start)
        guard = TEXT[start:end]
        self.gate_root.mkdir()
        log = self.root / 'build-functional.log'; log.write_text('keep original')
        result = subprocess.run(['bash', '-c', 'LAB_Y_ROOT=$1\n' + guard + '\nprintf should-not-run > "$LAB_Y_ROOT/build-functional.log"', 'bash', str(self.root)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(log.read_text(), 'keep original')


if __name__ == '__main__':
    unittest.main()
