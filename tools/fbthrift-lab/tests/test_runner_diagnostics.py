#!/usr/bin/env python3
"""Runner observability and evidence ordering without a workload or device."""
import base64
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run


class RunnerDiagnosticsTests(unittest.TestCase):
    def test_phase_progress_is_throttled_durable_and_stderr_only(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            execution = {"run_id": "test"}
            clock = [100.0]
            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch("run.time.monotonic", side_effect=lambda: clock[0]), \
                    contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                with run.DiagnosticPhase(execution, root, "server", "raw_retrieval") as phase:
                    phase.progress(bytes=10, files=0)
                    clock[0] += 14
                    phase.progress(bytes=20)
                    self.assertEqual(len(stderr.getvalue().splitlines()), 1)
                    clock[0] += 1
                    phase.progress(bytes=30, files=1)
                    saved = json.loads((root / "run.json").read_text())
                    self.assertEqual(saved["diagnostic_phases"]["server"]["raw_retrieval"]["bytes"], 30)
                    clock[0] += 2
            rows = [json.loads(line) for line in stderr.getvalue().splitlines()]
            self.assertEqual([row["transition"] for row in rows], ["start", "progress", "end"])
            self.assertEqual(rows[-1]["elapsed_seconds"], 17)
            self.assertEqual(rows[-1]["status"], "completed")
            self.assertEqual(stdout.getvalue(), "")

    def test_phase_failure_retains_partial_transfer_metrics(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.redirect_stderr(io.StringIO()):
            root = Path(temp)
            execution = {"run_id": "test"}
            with self.assertRaisesRegex(RuntimeError, "broken transfer"):
                with run.DiagnosticPhase(execution, root, "client", "decode_retrieval") as phase:
                    phase.progress(bytes=1024, files=1)
                    raise RuntimeError("broken transfer")
            saved = json.loads((root / "run.json").read_text())
            record = saved["diagnostic_phases"]["client"]["decode_retrieval"]
            self.assertEqual(record["status"], "failed")
            self.assertEqual(record["bytes"], 1024)
            self.assertIn("broken transfer", record["error"])

    def test_rpc_heartbeat_does_not_send_another_request_or_poison_channel(self):
        host = run.Host.__new__(run.Host)
        host.process = mock.Mock()
        host.request_id, host.protocol_error = 0, None
        ticks = iter((0, 0, 15, 15, 16))
        progress = mock.Mock()
        response = b'{"request_id":1,"ok":true,"result":{"status":"valid"}}\n'
        with mock.patch("run.time.monotonic", side_effect=lambda: next(ticks)), \
                mock.patch("run.select.select", side_effect=[([], [], []), ([host.process.stdout], [], [])]) as select, \
                mock.patch("run.os.read", return_value=response):
            result = host.rpc("decode_profile", rpc_timeout=60, progress=progress)
        self.assertEqual(result["status"], "valid")
        self.assertEqual(host.process.stdin.write.call_count, 1)
        self.assertNotIn("progress", json.loads(host.process.stdin.write.call_args.args[0]))
        self.assertEqual(progress.call_count, 2)
        self.assertEqual(select.call_args_list[0].args[-1], 15)
        self.assertIsNone(host.protocol_error)

    def test_retrieve_metrics_count_bytes_and_keep_raw_data_last(self):
        host = run.Host.__new__(run.Host)
        order, metrics = [], []
        files = {"server.perf-record.data": b"profile", "server.jsonl": b"result"}
        def rpc(op, **kwargs):
            if op == "list":
                return list(files)
            name = kwargs["name"]
            order.append(name)
            value = files[name]
            return {"status": "valid", "data_b64": base64.b64encode(value).decode(),
                    "next_offset": len(value), "size": len(value)}
        host.rpc = rpc
        with tempfile.TemporaryDirectory() as temp:
            names = host.retrieve(Path(temp), progress=lambda **values: metrics.append(values))
            self.assertEqual(names, ["server.jsonl", "server.perf-record.data"])
            self.assertEqual(order, names)
            self.assertEqual(metrics[-1]["bytes"], 13)
            self.assertEqual(metrics[-1]["files"], 2)
            self.assertEqual((Path(temp) / names[1]).read_bytes(), b"profile")

    def test_runner_preserves_both_raw_endpoints_and_transmits_summary_policy(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            test = self
            calls = []
            class FakeHost:
                def __init__(self, config):
                    self.role = config["role"]
                    self.polls = 0
                    self.stopped = False
                    self.decoded = None
                def initialize(self, directory, *args):
                    return {"artifact_dir": directory}
                def read(self, *args):
                    return b"{}"
                def rpc(self, op, **kwargs):
                    if op == "poll":
                        self.polls += 1
                        exited = self.stopped or self.role == "client" and self.polls > 1
                        return {self.role: {"returncode": 0 if exited else None}}
                    if op == "stop":
                        self.stopped = True
                        return {"returncode": 0}
                    if op == "decode_profile":
                        directory = next(root.glob("0000-*"))
                        saved = json.loads((directory / "run.json").read_text())
                        for role in ("server", "client"):
                            test.assertEqual(saved[role + "_exit"]["returncode"], 0)
                            test.assertTrue((directory / role / (role + ".jsonl")).is_file())
                            test.assertTrue((directory / role / (role + ".perf-record.data")).is_file())
                        test.assertEqual((kwargs["detail"], kwargs["inline"]), ("summary", False))
                        calls.append(self.role)
                        self.decoded = {"status": "incomplete" if self.role == "server" else "valid",
                                        "detail": kwargs["detail"], "inline": kwargs["inline"],
                                        "elapsed_seconds": .1,
                                        "children": {"status": "timeout" if self.role == "server" else "valid",
                                                     "elapsed_seconds": .1, "stderr_tail": "decoder timeout"}}
                        return self.decoded
                    return {"pid": 123}
                def retrieve(self, directory, *, exclude=(), progress=None):
                    directory.mkdir(exist_ok=True)
                    names = [self.role + ".jsonl", self.role + ".perf-record.data"]
                    if self.decoded is not None:
                        names += [self.role + ".perf-record.decode.json"]
                    selected = [name for name in names if name not in exclude]
                    for name in selected:
                        (directory / name).write_text(json.dumps(self.decoded or {}))
                    if progress:
                        progress(bytes=sum((directory / name).stat().st_size for name in selected),
                                 files=len(selected))
                    return selected
                def close(self):
                    pass
            plan = {"warmup_ms": 0, "expected_transport": "tcp", "collector": {"enabled": False},
                    "hosts": {role: {"role": role} for role in ("server", "client")},
                    "profile": {"mode": "perf-record", "decode_timeout_seconds": 1,
                                "detail": "summary", "inline": False},
                    **{role: {"host": role, "argv": ["fake"]} for role in ("server", "client")}}
            def valid(execution, *args):
                execution["transport_validation"] = {"status": "valid"}
                execution["urma_feature_validation"] = {"status": "not_requested"}
            stdout, stderr = io.StringIO(), io.StringIO()
            with mock.patch("run.Host", FakeHost), mock.patch("run.time.sleep"), \
                    mock.patch("run.profile_results", side_effect=lambda *args: {"status": "valid_tool_exit"}), \
                    mock.patch("run.check_run_evidence", side_effect=valid), \
                    contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                result = run.execute(plan, root, 0, {}, 0)
            self.assertEqual(calls, ["server", "client"])
            self.assertEqual(result["workload_status"], "completed")
            self.assertTrue(run.diagnostic_failure_only(result))
            self.assertEqual(result["failure_stage"], "profile_decode")
            printed = json.loads(stdout.getvalue())
            self.assertEqual(printed["profile_decode"]["server"]["failed_steps"], ["children"])
            self.assertEqual(printed["profile"]["detail"], "summary")
            events = [json.loads(line) for line in stderr.getvalue().splitlines()]
            self.assertEqual(len(events), 12)
            self.assertEqual(result["diagnostic_phases"]["server"]["decode"]["status"], "failed")

    def test_plan_rejects_invalid_decode_policy(self):
        for key, value in (("detail", "tree"), ("detail", None), ("inline", 1), ("inline", "false")):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                run.validate_plan({"schema_version": 1, "server": {"argv": ["a"]},
                                   "client": {"argv": ["b"]}, "profile": {key: value}})


if __name__ == "__main__":
    unittest.main()
