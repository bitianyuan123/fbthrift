#!/usr/bin/env python3
"""Shutdown failures remain failures even when the client completed its RPCs."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run import check_endpoint_exit, check_run_evidence, console_result, execute


class FailureTests(unittest.TestCase):
    def test_abort_remains_primary_when_server_evidence_missing(self):
        run = {"status": "completed"}
        check_endpoint_exit(run, "server", {"returncode": -6})
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "client").mkdir()
            (root / "server").mkdir()
            (root / "client/client.jsonl").write_text(json.dumps({
                "record_type": "summary", "phase": "measure", "transport": "urma"}) + "\n")
            (root / "server/server.jsonl").write_text("")
            check_run_evidence(run, root, "urma", {"strict_zero_copy": True})
        self.assertEqual(run["status"], "failed")
        self.assertEqual(run["failure_stage"], "endpoint_exit")
        self.assertIn("SIGABRT", run["error"])
        self.assertEqual(run["transport_validation"]["missing_evidence"], ["server summary missing"])
        self.assertEqual(run["urma_feature_validation"]["status"], "unverified")

    def test_forced_shutdown_fails_even_with_zero_exit_race(self):
        run = {"status": "completed"}
        check_endpoint_exit(run, "server", {"returncode": 0, "termination": {"forced_kill": True}})
        self.assertEqual(run["status"], "failed")
        self.assertIn("SIGKILL", run["error"])

    def test_stdout_is_bounded_and_keeps_both_validation_causes(self):
        run = {"status": "failed", "error": "crashed", "server_exit": {"returncode": -6}}
        for key in ("transport_validation", "urma_feature_validation"):
            run[key] = {"status": "unverified", "errors": ["x" * 600] * 100,
                        "missing_evidence": ["summary missing"] * 100}
        result = console_result(run, Path("/test/run"))
        for key in ("transport_validation", "urma_feature_validation"):
            self.assertEqual(result[key]["errors_omitted"], 96)
            self.assertEqual(result[key]["missing_evidence_omitted"], 96)
            self.assertLessEqual(max(map(len, result[key]["errors"])), 300)
        self.assertLess(len(json.dumps(result)), 5000)
        self.assertEqual(result["server_exit"]["returncode"], -6)

    def test_server_nonzero_after_valid_output_cannot_pass(self):
        # Real owned child processes, no hardware: emulate a server failing
        # during shutdown after it has already saved valid transport evidence.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            script = root / "endpoint.py"
            script.write_text('''
import json, signal, sys, time
from pathlib import Path
role, directory = sys.argv[1:]
d = Path(directory)
if role == 'server':
    done = False
    def stop(*_):
        global done
        done = True
    signal.signal(signal.SIGTERM, stop)
    (d/'server.ready').write_text('{}')
    while not done: time.sleep(.01)
    record = {'record_type':'server_summary', 'transport':'tcp',
              'observed_transports':{'tcp':1, 'urma':0, 'other':0}}
    (d/'server.jsonl').write_text(json.dumps(record)+'\\n')
    sys.exit(13)
else:
    record = {'record_type':'summary','phase':'measure','transport':'tcp'}
    (d/'client.jsonl').write_text(json.dumps(record)+'\\n')
''')
            plan = {"expected_transport": "tcp", "timeout_seconds": 5,
                    "collector": {"enabled": False}}
            for role in ("server", "client"):
                plan[role] = {"argv": [sys.executable, str(script), role, "{artifact_dir}"]}
            with contextlib.redirect_stdout(io.StringIO()) as output:
                result = execute(plan, root, 0, {}, 0)
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["server_exit"]["returncode"], 13)
            self.assertEqual(result["transport_validation"]["status"], "valid")
            self.assertEqual(result["failure_stage"], "endpoint_exit")
            self.assertEqual(json.loads(output.getvalue())["server_exit"]["returncode"], 13)
            # A secondary validator error must not mask the server exit or
            # prevent the final run.json from being saved.
            with mock.patch("run.check_run_evidence", side_effect=ValueError("malformed evidence")), \
                    contextlib.redirect_stdout(io.StringIO()):
                second = execute(plan, root, 0, {}, 1)
            saved = json.loads((root / second["run_id"] / "run.json").read_text())
            self.assertEqual(saved["failure_stage"], "endpoint_exit")
            self.assertIn("returncode=13", saved["error"])
            self.assertEqual(saved["failures"][-1]["stage"], "evidence_validation")


if __name__ == "__main__":
    unittest.main()
