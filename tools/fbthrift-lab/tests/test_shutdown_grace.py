#!/usr/bin/env python3
"""Endpoint shutdown grace is explicit and never makes abnormal exits pass."""
import contextlib
import io
from pathlib import Path
import signal
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run import execute, validate_plan


class ShutdownGraceTests(unittest.TestCase):
    def test_plan_accepts_only_finite_positive_numeric_grace(self):
        for role in ("server", "client"):
            for value in (0, -1, float("inf"), float("-inf"), float("nan"),
                          "30", True, False, None, [], {}, 10 ** 1000):
                plan = {"schema_version": 1,
                        "server": {"argv": ["unused"]}, "client": {"argv": ["unused"]}}
                plan[role]["shutdown_grace_seconds"] = value
                with self.subTest(role=role, value=value):
                    with self.assertRaisesRegex(ValueError, role + r"\.shutdown_grace_seconds"):
                        validate_plan(plan)
            for value in (0.05, 1, 30):
                plan = {"schema_version": 1,
                        "server": {"argv": ["unused"]}, "client": {"argv": ["unused"]}}
                plan[role]["shutdown_grace_seconds"] = value
                self.assertIs(validate_plan(plan), plan)

    def run_owned_pair(self, grace=None, ignore_term=False):
        with tempfile.TemporaryDirectory(prefix="fbthrift-grace-test-") as temp:
            root = Path(temp)
            script = root / "endpoint.py"
            script.write_text('''
import signal, sys, time
from pathlib import Path
role, directory, ignore_term = sys.argv[1:]
if role == 'server':
    done = False
    def stop(*_):
        global done
        done = True
    signal.signal(signal.SIGTERM, signal.SIG_IGN if ignore_term == 'true' else stop)
    (Path(directory)/'server.ready').write_text('{}')
    while not done: time.sleep(.01)
''')
            plan = {"schema_version": 1, "timeout_seconds": 3,
                    "collector": {"enabled": False}}
            for role in ("server", "client"):
                plan[role] = {"argv": [sys.executable, str(script), role,
                                       "{artifact_dir}", str(ignore_term).lower()]}
            if grace is not None:
                plan["server"]["shutdown_grace_seconds"] = grace
            validate_plan(plan)
            with contextlib.redirect_stdout(io.StringIO()):
                result = execute(plan, root, 0, {}, 0)
            self.assertEqual(result["effective_plan"]["timeout_seconds"], 3)
            return result

    def test_configured_server_grace_reaches_owned_agent_stop(self):
        result = self.run_owned_pair(grace=30)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["server_exit"]["returncode"], 0)
        self.assertEqual(result["server_exit"]["termination"]["grace_seconds"], 30)
        self.assertTrue(result["server_exit"]["termination"]["term_sent"])
        self.assertFalse(result["server_exit"]["termination"]["forced_kill"])
        self.assertEqual(result["client_exit"]["termination"]["grace_seconds"], 3)

    def test_legacy_plan_keeps_three_second_default(self):
        result = self.run_owned_pair()
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["server_exit"]["termination"]["grace_seconds"], 3)

    def test_configured_grace_expiry_remains_a_failure(self):
        result = self.run_owned_pair(grace=0.05, ignore_term=True)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["failure_stage"], "endpoint_exit")
        self.assertEqual(result["server_exit"]["returncode"], -signal.SIGKILL)
        self.assertTrue(result["server_exit"]["termination"]["forced_kill"])
        self.assertEqual(result["server_exit"]["termination"]["grace_seconds"], 0.05)


if __name__ == "__main__":
    unittest.main()
