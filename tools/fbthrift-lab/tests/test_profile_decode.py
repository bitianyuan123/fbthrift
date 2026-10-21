#!/usr/bin/env python3
"""Decode deadlines, raw evidence retention and JSONL correlation without perf privileges."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from host_agent import Agent
from run import Host, diagnostic_failure_only, execute, main, validate_plan


def fake_perf(root, *, slow=False, tids=300, report_tids=None):
    report_tids = tids if report_tids is None else report_tids
    executable = root / "perf"
    executable.write_text(f'''#!{sys.executable}
import sys, time
from pathlib import Path
a = sys.argv[1:]
with Path({str(root / 'invocations')!r}).open('a') as log: log.write(' '.join(a)+'\\n')
if a[0] == 'record':
    Path(a[a.index('-o')+1]).write_bytes(b'raw perf evidence')
elif a[0] == 'report':
    if {slow!r}: time.sleep(2)
    print('# Overhead\\tSamples\\tPid:Command\\tShared Object\\tSymbol')
    for tid in range(1000, {1000 + report_tids}): print('1.00%\\t1\\t'+str(tid)+':worker\\tlib.so\\tsymbol')
elif a[0] == 'script' and '--header-only' not in a:
    for tid in range(1000, {1000 + tids}): print('worker 99/'+str(tid)+' [000] 1.0: cycles:')
else:
    print('# metadata')
''')
    executable.chmod(0o755)
    return {**os.environ, "PATH": str(root) + os.pathsep + os.environ.get("PATH", "")}


class DecodeTests(unittest.TestCase):
    def test_decode_retains_more_than_256_threads_with_constant_perf_passes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            agent = Agent()
            agent.root = root
            (root / "server.perf-record.data").write_bytes(b"raw")
            with mock.patch.dict(os.environ, fake_perf(root)):
                result = agent.decode_profile({"role": "server", "timeout_seconds": 5})
            self.assertEqual(result["status"], "valid")
            coverage = result["thread_coverage"]
            self.assertTrue(coverage["inventory_complete"])
            self.assertEqual(coverage["sampled_tids"], list(range(1000, 1300)))
            self.assertEqual(coverage["reported_tids"], coverage["sampled_tids"])
            self.assertEqual(coverage["omitted_due_to_limit"], 0)
            invocations = (root / "invocations").read_text().splitlines()
            self.assertEqual(len(invocations), 5)
            self.assertFalse(any("--tid" in line for line in invocations))
            self.assertTrue(all("--sort pid,dso,symbol" in line for line in invocations if line.startswith("report")))
            self.assertEqual(json.loads((root / "server.perf-record.decode.json").read_text()), result)

    def test_total_deadline_records_partial_results_without_false_thread_coverage(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            agent = Agent()
            agent.root = root
            (root / "server.perf-record.data").write_bytes(b"raw")
            with mock.patch.dict(os.environ, fake_perf(root, slow=True)):
                started = time.monotonic()
                result = agent.decode_profile({"role": "server", "timeout_seconds": .2})
            self.assertLess(time.monotonic() - started, 1.5)
            self.assertEqual(result["status"], "incomplete")
            self.assertIn(result["self"]["status"], ("timeout", "budget_exhausted"))
            self.assertEqual(result["script"]["status"], "budget_exhausted")
            self.assertEqual(result["thread_coverage"]["reported_tids"], [])
            self.assertFalse(result["thread_coverage"]["inventory_complete"])
            self.assertEqual((root / "server.perf-record.data").read_bytes(), b"raw")
            self.assertEqual(json.loads((root / "server.perf-record.decode.json").read_text())["status"], "incomplete")

    def test_reported_thread_inventory_is_observed_not_assumed_from_script(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            agent = Agent()
            agent.root = root
            (root / "server.perf-record.data").write_bytes(b"raw")
            with mock.patch.dict(os.environ, fake_perf(root, tids=3, report_tids=2)):
                result = agent.decode_profile({"role": "server", "timeout_seconds": 5})
            self.assertEqual(result["status"], "incomplete")
            coverage = result["thread_coverage"]
            self.assertEqual(coverage["sampled_tids"], [1000, 1001, 1002])
            self.assertEqual(coverage["reported_tids"], [1000, 1001])
            self.assertEqual(coverage["report_inventory"]["self"]["missing_sampled_tids"], [1002])

    def test_raw_evidence_and_both_endpoint_exits_survive_decode_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            endpoint = root / "endpoint.py"
            endpoint.write_text('''
import json, signal, sys, time
from pathlib import Path
role, artifact = sys.argv[1:]
d = Path(artifact)
if role == 'server':
    done = False
    def stop(*_):
        global done
        done = True
    signal.signal(signal.SIGTERM, stop)
    (d/'server.ready').write_text('{}')
    while not done: time.sleep(.01)
    record = {'record_type':'server_summary', 'transport':'tcp',
              'observed_transports':{'tcp':1,'urma':0,'other':0}}
else:
    time.sleep(.2)
    record = {'record_type':'summary','phase':'measure','transport':'tcp',
              'success':1,'attempt':1,'error':0,'timeout':0,'cancelled':0}
(d/(role+'.jsonl')).write_text(json.dumps(record)+'\\n')
print(role+' endpoint evidence', file=sys.stderr)
''')
            plan = {"expected_transport": "tcp", "warmup_ms": 0, "timeout_seconds": 5,
                    "collector": {"enabled": False}, "profile": {
                        "mode": "perf-record", "duration_seconds": .1, "decode_timeout_seconds": .2}}
            for role in ("server", "client"):
                plan[role] = {"argv": [sys.executable, str(endpoint), role, "{artifact_dir}"]}
            original_rpc = Host.rpc
            harvested = []
            def inspected_rpc(host, op, **kwargs):
                if op == "decode_profile":
                    run_directory = next(root.glob("0000-*"))
                    saved = json.loads((run_directory / "run.json").read_text())
                    for role in ("server", "client"):
                        self.assertEqual(saved[role + "_exit"]["returncode"], 0)
                        self.assertTrue((run_directory / role / (role + ".jsonl")).is_file())
                        self.assertTrue((run_directory / role / (role + ".perf-record.data")).is_file())
                    self.assertEqual(kwargs["rpc_timeout"], kwargs["timeout_seconds"] + 60)
                    harvested.append(kwargs["role"])
                return original_rpc(host, op, **kwargs)
            with mock.patch.dict(os.environ, fake_perf(root, slow=True)), \
                    mock.patch.object(Host, "rpc", inspected_rpc), contextlib.redirect_stdout(io.StringIO()):
                result = execute(plan, root, 0, {}, 0)
            self.assertEqual(harvested, ["server", "client"])
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["failure_stage"], "profile_decode")
            self.assertEqual(result["workload_status"], "completed")
            self.assertTrue(diagnostic_failure_only(result))
            self.assertNotIn("cleanup_errors", result)
            self.assertEqual(result["transport_validation"]["status"], "valid")
            self.assertEqual(result["client_workload_summary"]["summary_count"], 1)
            for role in ("server", "client"):
                self.assertEqual(result["profiles"][role]["status"], "valid_tool_exit")
                self.assertEqual(result["profiles"][role]["decode"]["status"], "incomplete")
                saved = root / result["run_id"] / role
                self.assertIn("endpoint evidence", (saved / (role + ".stderr")).read_text())
                self.assertEqual(json.loads((saved / (role + ".perf-record.decode.json")).read_text())["status"], "incomplete")

    def test_rpc_timeout_and_mismatched_response_poison_channel(self):
        for response, readable in ((None, False), ({"request_id": 0, "ok": True, "result": {}}, True)):
            with self.subTest(response=response):
                host = Host.__new__(Host)
                host.process = mock.Mock()
                host.process.stdout.readline.return_value = json.dumps(response) + "\n"
                host.request_id = 0
                host.protocol_error = None
                with mock.patch("run.select.select", return_value=([host.process.stdout] if readable else [], [], [])), \
                        mock.patch("run.os.read", return_value=(json.dumps(response) + "\n").encode()):
                    with self.assertRaises((TimeoutError, RuntimeError)):
                        host.rpc("decode_profile", rpc_timeout=.01)
                writes = host.process.stdin.write.call_count
                with self.assertRaisesRegex(RuntimeError, "channel unavailable"):
                    host.rpc("read", name="server.jsonl")
                host.close()
                self.assertEqual(host.process.stdin.write.call_count, writes)

    def test_partial_json_response_is_still_subject_to_rpc_deadline(self):
        host = Host.__new__(Host)
        host.request_id = 0
        host.protocol_error = None
        host.process = subprocess.Popen([sys.executable, "-u", "-c",
            "import sys,time; sys.stdin.readline(); sys.stdout.write('{'); sys.stdout.flush(); time.sleep(2)"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        started = time.monotonic()
        try:
            with self.assertRaises(TimeoutError):
                host.rpc("poll", rpc_timeout=.05)
            self.assertLess(time.monotonic() - started, .5)
            with self.assertRaisesRegex(RuntimeError, "channel unavailable"):
                host.rpc("read", name="server.stderr")
        finally:
            host.process.terminate()
            host.process.communicate(timeout=5)

    def test_oversize_json_frame_is_rejected_and_channel_poisoned(self):
        host = Host.__new__(Host)
        host.process = mock.Mock()
        host.request_id, host.protocol_error = 0, None
        with mock.patch("run.MAX_AGENT_RESPONSE_BYTES", 128), \
                mock.patch("run.select.select", return_value=([host.process.stdout], [], [])), \
                mock.patch("run.os.read", return_value=b"x" * 64):
            with self.assertRaisesRegex(RuntimeError, "exceeds size limit"):
                host.rpc("read", name="evidence")
        self.assertIn("size limit", host.protocol_error)
        host.close()

    def test_runner_continues_only_explicit_diagnostic_failures_and_exits_nonzero(self):
        for keep_going, failure_stage in ((False, "profile_decode"), (True, "profile_decode"), (True, "cleanup")):
            with self.subTest(keep_going=keep_going, failure_stage=failure_stage), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                plan = root / "plan.json"
                plan.write_text(json.dumps({"schema_version": 1, "server": {"argv": ["server"]},
                    "client": {"argv": ["client"]}, "cases": [{"n": 1}, {"n": 2}]}))
                failed = {"status": "failed", "workload_status": "completed",
                    "failures": [{"stage": failure_stage}],
                    "artifact_retrieval": {role: {"status": "recorded"} for role in ("server", "client")},
                    "server_exit": {"returncode": 0}, "client_exit": {"returncode": 0}}
                arguments = ["run.py", str(plan), "--output", str(root / "result")]
                if keep_going:
                    arguments.append("--continue-diagnostics")
                with mock.patch("sys.argv", arguments), mock.patch("run.analyze_matrix", return_value={}), \
                        mock.patch("run.execute", side_effect=[failed, {"status": "completed"}]) as runner:
                    self.assertEqual(main(), 1)
                self.assertEqual(runner.call_count, 2 if keep_going and failure_stage == "profile_decode" else 1)

    def test_diagnostic_continuation_rejects_missing_raw_or_endpoint_validation(self):
        baseline = {"status": "failed", "workload_status": "completed",
            "failures": [{"stage": "profile_decode"}], "effective_plan": {"expected_transport": "tcp"},
            "artifact_retrieval": {role: {"status": "recorded"} for role in ("server", "client")},
            "server_exit": {"returncode": 0}, "client_exit": {"returncode": 0},
            "transport_validation": {"status": "valid"}, "urma_feature_validation": {"status": "not_requested"}}
        self.assertTrue(diagnostic_failure_only(baseline))
        changes = [
            ("artifact_retrieval", {}),
            ("artifact_retrieval", {"server": {"status": "recorded"}, "client": {"status": "failed"}}),
            ("server_exit", {"returncode": 1}),
            ("server_exit", {"returncode": 0, "termination": {"forced_kill": True}}),
            ("transport_validation", {"status": "unverified"}),
            ("urma_feature_validation", {}),
            ("workload_status", "failed"),
        ]
        for key, value in changes:
            with self.subTest(key=key, value=value):
                self.assertFalse(diagnostic_failure_only({**baseline, key: value}))

    def test_decode_budget_validation(self):
        for value in (0, -1, float("inf"), float("nan"), 3601, True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_plan({"schema_version": 1, "server": {"argv": ["a"]},
                               "client": {"argv": ["b"]}, "profile": {"decode_timeout_seconds": value}})


if __name__ == "__main__":
    unittest.main()
