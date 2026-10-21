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
from profile_report import main, perf_stat, profile_role


class ProfileReportTests(unittest.TestCase):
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
