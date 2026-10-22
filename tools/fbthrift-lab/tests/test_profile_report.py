#!/usr/bin/env python3
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from host_agent import Agent
from profile_report import decode_summary, main, perf_stat, profile_role, read_decode_summary


class ProfileReportTests(unittest.TestCase):
    def test_decode_failure_summary_keeps_cost_reason_and_coverage_without_unbounded_output(self):
        manifest = {"status": "incomplete", "elapsed_seconds": 300.1,
                    "detail": "summary", "inline": False,
                    "children": {"status": "timeout", "returncode": None,
                                 "elapsed_seconds": 299.8, "reason_code": "timeout",
                                 "stderr_tail": "x" * 9000, "stdout_bytes": 99},
                    "script": {"status": "valid", "returncode": 0, "elapsed_seconds": .2},
                    "thread_coverage": {"status": "incomplete", "inventory_complete": True,
                        "sampled_tids": list(range(100)), "reported_tids": [1],
                        "reason_codes": ["missing_report_tids"],
                        "report_inventory": {"children": {"missing_sampled_tids": list(range(100))}}}}
        result = decode_summary(manifest)
        self.assertEqual(result["failed_steps"], ["children"])
        self.assertEqual(result["elapsed_seconds"], 300.1)
        self.assertEqual(result["steps"]["children"]["elapsed_seconds"], 299.8)
        self.assertEqual(result["steps"]["children"]["stderr_tail_omitted_chars"], 7976)
        self.assertEqual(result["thread_coverage"]["sampled_tids_count"], 100)
        self.assertEqual(result["thread_coverage"]["sampled_tids_omitted"], 68)
        self.assertEqual(result["representation"], "pid_tid_inventory_without_callchains")
        self.assertLess(len(json.dumps(result)), 4096)
        self.assertEqual(decode_summary({"status": "valid"})["representation"], "unknown")

    def test_decode_manifest_read_distinguishes_absent_invalid_oversized_and_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "decode.json"
            self.assertEqual(read_decode_summary(path)["artifact_status"], "missing")
            for contents in ("{broken", "[]", b"\xff"):
                path.write_bytes(contents.encode() if isinstance(contents, str) else contents)
                self.assertEqual(read_decode_summary(path)["artifact_status"], "invalid")
            path.write_text("x" * 20)
            with mock.patch("profile_decode_summary.DECODE_MANIFEST_LIMIT_BYTES", 10):
                self.assertEqual(read_decode_summary(path)["artifact_status"], "oversized")
            path.write_text(json.dumps({"status": "incomplete", "detail": "full",
                                        "self": {"status": "failed", "returncode": 1}}))
            result = read_decode_summary(path)
            self.assertEqual(result["artifact_status"], "recorded")
            self.assertEqual(result["status"], "incomplete")
            self.assertEqual(result["representation"], "script_with_callchains")

    def test_zero_exit_symbol_warning_is_visible_and_not_a_quality_pass(self):
        warning = {"status": "warning", "checked_scope": "last4096stderrbytes",
                   "stderr_truncated": True, "warning_lines_in_checked_tail": 1,
                   "examples": ["addr2line could not read first record " + "x" * 1000] * 8}
        result = decode_summary({"status": "valid", "children": {
            "status": "valid", "returncode": 0, "symbolization_warnings": warning},
            "symbol_quality": {"status": "warning", "warning_steps": {"children": warning}}})
        self.assertEqual(result["status"], "valid")
        self.assertEqual(result["symbol_quality"]["status"], "warning")
        self.assertTrue(result["steps"]["children"]["symbolization_warnings"]["stderr_truncated"])
        self.assertEqual(len(result["symbol_quality"]["warning_steps"]["children"]["examples"]), 2)
        self.assertEqual(result["symbol_quality"]["warning_steps"]["children"]["omitted_examples"], 6)
        self.assertEqual(decode_summary({"status": "valid"})["symbol_quality"]["status"], "not_recorded")
        represented = decode_summary({"status": "valid", "detail": "summary", "representation": {
            "script": "pid/tid sample inventory", "callchains": "raw_only", "inline_expansion": False}})
        self.assertEqual(represented["representation"]["callchains"], "raw_only")

    def test_profile_report_reads_decode_artifact_and_preserves_independent_runner_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "server").mkdir()
            execution = {"effective_plan": {"profile": {"decode": False}},
                         "profiles": {"server": {"status": "valid_tool_exit",
                            "decode": {"status": "error", "error": "RPC timeout"}}}}
            result = profile_role(root, "server", "perf-record", execution)
            self.assertEqual(result["decode"]["artifact_status"], "missing")
            self.assertFalse(result["decode_requested"])
            self.assertEqual(result["runner_decode"]["error"], "RPC timeout")
            (root / "server/server.perf-record.decode.json").write_text(
                json.dumps({"status": "incomplete", "children": {"status": "timeout"}}))
            result = profile_role(root, "server", "perf-record", execution)
            self.assertEqual(result["decode"]["artifact_status"], "recorded")
            self.assertEqual(result["decode"]["failed_steps"], ["children"])

    def test_counts_running_fraction_and_missing_are_distinct(self):
        value = perf_stat("# comment\n100.50;msec;task-clock;100500000;100.00;;\n"
                          "12000;;cycles;90000000;75.00;;\n"
                          "<not supported>;;cache-misses;0;0.00;;\n"
                          "<not counted>;;instructions;0;0.00;;\n")
        self.assertEqual(value["status"], "incomplete")
        rows = value["events"]
        self.assertEqual(rows[0]["count_as_reported"], 100.5)
        self.assertFalse(rows[0]["multiplexed"])
        self.assertTrue(rows[1]["multiplexed"])
        self.assertEqual(rows[2]["status"], "not_supported")
        self.assertIsNone(rows[3]["count_as_reported"])
        self.assertNotIn("cpu_seconds_per_rpc", value)

    def test_bad_layout_locale_and_percent_do_not_manufacture_measurements(self):
        value = perf_stat("unsupported layout\n1,2;;cycles;100;100.00;;\n"
                          "NaN;;instructions;10;101.00;;\n3;;cache-misses;1;;;\n")
        self.assertEqual(value["unrecognized_lines"], 1)
        self.assertEqual(value["status"], "incomplete")
        self.assertIsNone(value["events"][0]["count_as_reported"])
        self.assertIsNone(value["events"][1]["running_percent"])
        self.assertIsNone(value["events"][2]["multiplexed"])

    def test_parser_bounds_events_and_unrecognized_examples(self):
        value = perf_stat("1;;cycles;1;100;;\n" * 100 + "unknown\n" * 10)
        self.assertEqual(len(value["events"]), 32)
        self.assertEqual(value["omitted_events"], 68)
        self.assertEqual(len(value["unrecognized_examples"]), 2)

    def test_profile_output_is_locale_stable_without_changing_target_env(self):
        agent = Agent()
        child = mock.Mock(pid=123)
        child.poll.return_value = None
        agent.children["client"] = {"process": child, "start_ticks": 99}
        with tempfile.TemporaryDirectory() as tmp:
            agent.root = Path(tmp)
            with mock.patch("host_agent.process_start", return_value=99), \
                    mock.patch.object(agent, "request", return_value={"pid": 456}) as start:
                agent.profile({"role": "client", "mode": "perf-stat", "duration_seconds": 1})
            request = start.call_args.args[0]
            self.assertEqual(request["env"], {"LC_ALL": "C"})
            self.assertIn("--no-big-num", request["argv"])
            self.assertIn("-p", request["argv"])
            self.assertEqual(request["role"], "client_profiler")

    def test_report_preserves_missing_artifacts_and_invalid_app_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "server").mkdir()
            missing = profile_role(directory, "server", "perf-stat", {})
            self.assertEqual(missing["perf_stat"]["status"], "missing")
            (directory / "server/server.jsonl").write_text(
                '{"record_type":"processor_sample"}\nnot json\n[]\n')
            app = profile_role(directory, "server", "none", {})
            self.assertEqual(app["application_records"]["invalid_lines"], 2)
            self.assertEqual(app["application_records"]["counts"], {"processor_sample": 1})

    def test_cli_skips_baseline_and_reports_output_omissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i in range(4):
                directory = root / "results" / "v2-perf-stat" / str(i)
                directory.mkdir(parents=True)
                (directory / "run.json").write_text(json.dumps({
                    "run_id": str(i), "status": "completed", "parameters": {},
                    "effective_plan": {"profile": {"mode": "perf-stat"}}}))
            directory = root / "results" / "v2-comparison" / "00"
            directory.mkdir(parents=True)
            (directory / "run.json").write_text(json.dumps({"run_id": "baseline"}))
            output = io.StringIO()
            signature = lambda run: {"layer": "perf-stat" if run.get("effective_plan") else "baseline"}
            with mock.patch("sys.argv", ["report", str(root), "--limit", "2"]), \
                    mock.patch("profile_report.measurement_signature", side_effect=signature), \
                    contextlib.redirect_stdout(output):
                self.assertEqual(main(), 0)
            rows = [json.loads(line) for line in output.getvalue().splitlines()]
            self.assertEqual(rows[-1]["diagnostic_runs"], 4)
            self.assertEqual(rows[-1]["printed_runs"], 2)
            self.assertEqual(rows[-1]["omitted_runs"], 2)
            self.assertLessEqual(len(output.getvalue().encode()), 24576)

    def test_empty_input_not_successful_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("sys.argv", ["report", tmp]), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(), 2)


if __name__ == "__main__":
    unittest.main()
