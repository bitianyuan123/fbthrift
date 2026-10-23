# SPDX-License-Identifier: Apache-2.0
"""Process selection and no-capture contract; no BPF privileges required."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'syscall_focus.py'


@unittest.skipUnless(hasattr(os, 'pidfd_open') and Path('/proc/self/stat').exists(),
                     'Linux procfs and pidfd are required')
class SyscallFocusTest(unittest.TestCase):
    def setUp(self):
        env = dict(os.environ, URMA_LOG_LEVEL='warning', UDMA_LOG_LEVEL='info',
                   FOCUS_PRIVATE_VALUE='must-not-appear-in-output-9fb4')
        self.target = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], env=env)
        self.addCleanup(self.stop_target)
        self.output_dirs = []
        self.addCleanup(self.clean_output)

    def stop_target(self):
        if self.target.poll() is None:
            self.target.terminate()
        self.target.wait(timeout=5)

    def clean_output(self):
        for directory in self.output_dirs:
            shutil.rmtree(directory, ignore_errors=True)

    def invoke(self, *options):
        # Default inspection must work with no bpftrace in PATH. The capture
        # failure must also preserve target lifetime rather than stop the RPC.
        result = subprocess.run([sys.executable, str(SCRIPT), str(self.target.pid), *options],
                                env=dict(os.environ, PATH='/nonexistent-focus-path'),
                                capture_output=True, text=True, timeout=10)
        records = [json.loads(line) for line in result.stdout.splitlines() if line.startswith('{')]
        final = next(row for row in reversed(records) if row['event'] == 'result')
        self.output_dirs.append(final['output_directory'])
        self.assertIsNone(self.target.poll())
        self.assertNotIn('must-not-appear-in-output-9fb4', result.stdout + result.stderr)
        return result, records, final

    def test_default_only_inspects_explicit_target_and_whitelisted_environment(self):
        result, records, final = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(final['status'], 'inspected_no_capture')
        self.assertIsNone(final['bpf_returncode'])
        snapshot = next(row for row in records if row['event'] == 'proc_snapshot')
        self.assertEqual(snapshot['identity']['pid'], self.target.pid)
        self.assertEqual(snapshot['environment'], {'URMA_LOG_LEVEL': 'warning', 'UDMA_LOG_LEVEL': 'info'})
        self.assertFalse((Path(final['output_directory'])/'sendto.bt').exists())

    def test_capture_missing_tool_is_reported_and_does_not_signal_target(self):
        result, _, final = self.invoke('--capture')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(final['status'], 'failed')
        self.assertIn('bpftrace', final['failure'])

    def test_reject_pid_zero_before_opening_proc(self):
        result = subprocess.run([sys.executable, str(SCRIPT), '0'],
                                capture_output=True, text=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('pid must be greater than 1', result.stderr)
        self.assertIsNone(self.target.poll())


if __name__ == '__main__':
    unittest.main()
