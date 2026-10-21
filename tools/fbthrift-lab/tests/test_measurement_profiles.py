#!/usr/bin/env python3
"""Keep observed collection contracts separate when reading old and new runs."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from analyze import analyze_matrix, measurement_signature


def plan(mode="none", sample=0, duration_ms=3000):
    return {
        "expected_transport": "tcp", "warmup_ms": 1000, "duration_ms": duration_ms,
        "profile": {"mode": mode, **({"roles": ["server", "client"]} if mode != "none" else {})},
        "server": {"argv": ["server", "--enable_observer=" + str(bool(sample)).lower(),
                            "--sample_every=" + str(sample), "--profile_every=" + str(sample),
                            "--scheduler_sample_every=" + str(sample)]},
        "client": {"argv": ["client", "--sample_every=" + str(sample)]},
    }


class MeasurementProfileTests(unittest.TestCase):
    def test_legacy_plan_without_profile_keeps_explicit_sampling_contract(self):
        old = plan()
        del old["profile"]
        self.assertEqual(measurement_signature({"effective_plan": old})["layer"], "baseline")
        old["server"]["argv"].append("--profile_every=1000")
        self.assertEqual(measurement_signature({"effective_plan": old})["layer"], "app")
        for execution in ({}, {"effective_plan": {}}, {"effective_plan": {"profile": {"mode": "none"}}},
                          {"effective_plan": {"server": {"argv": None}, "variables": None}, "parameters": None}):
            self.assertEqual(measurement_signature(execution)["layer"], "unknown")

    def test_sampling_arguments_expand_templates_and_use_last_value(self):
        configured = plan()
        configured["variables"] = {"rate": 100}
        configured["client"]["argv"] = ["client", "--sample_every", "{rate}"]
        configured["server"]["argv"] += ["--enable_observer", "--noenable_observer"]
        signature = measurement_signature({"effective_plan": configured, "parameters": {"rate": 1000}})
        self.assertEqual(signature["layer"], "app")
        self.assertEqual(signature["application"]["client"]["sample_every"], 1000)
        self.assertFalse(signature["application"]["server"]["enable_observer"])
        configured["server"]["argv"].append("--noenable_observer=false")
        self.assertTrue(measurement_signature({"effective_plan": configured})[
            "application"]["server"]["enable_observer"])
        configured["client"]["argv"] = ["client", "--sample_every={unknown}"]
        self.assertIsNone(measurement_signature({"effective_plan": configured})[
            "application"]["client"]["sample_every"])

    def test_full_profile_and_sampling_limits_are_part_of_identity(self):
        configured = plan("perf-record", 1000)
        configured["profile"].update(frequency=99, call_graph="dwarf,8192", duration_seconds=10)
        configured["server"]["argv"] += ["--profile_contexts=4096", "--profile_records=200000"]
        configured["client"]["argv"] += ["--max_samples=200000"]
        before = copy.deepcopy(configured)
        signature = measurement_signature({"effective_plan": configured})
        self.assertEqual(signature["layer"], "perf-record")
        self.assertEqual(signature["profile"], configured["profile"])
        self.assertEqual(signature["application"]["server"]["profile_contexts"], 4096)
        self.assertEqual(signature["application"]["client"]["max_samples"], 200000)
        self.assertEqual(configured, before)

    def test_cross_directory_analysis_never_merges_layers_or_capture_settings(self):
        specifications = [plan(), plan(), plan(duration_ms=15000), plan(sample=1000), plan(sample=100)]
        for events in ("cycles,instructions", "{cycles,instructions}"):
            item = plan("perf-stat")
            item["profile"]["events"] = events
            specifications.append(item)
        for frequency in (99, 199):
            item = plan("perf-record")
            item["profile"]["frequency"] = frequency
            specifications.append(item)
        specifications += [plan("bpf-syscalls"), plan("bpf-offcpu"), {}]
        with tempfile.TemporaryDirectory() as temporary:
            directories = []
            for index, configured in enumerate(specifications):
                root = Path(temporary) / str(index)
                directories.append(root)
                directory = root / "run"
                for role in ("server", "client"):
                    (directory / role).mkdir(parents=True)
                records = {
                    "server": {"record_type": "server_summary", "transport": "tcp",
                               "observed_transports": {"tcp": 1}},
                    "client": {"record_type": "summary", "phase": "measure", "transport": "tcp",
                               "window": {"begin_ns": 0, "end_ns": 1000000000, "success": 1},
                               "latency_ns": {"count": 1, "sum": 100,
                                              "buckets": [{"upper_bound": 100, "count": 1}]}},
                }
                for role, record in records.items():
                    (directory / role / (role + ".jsonl")).write_text(json.dumps(record) + "\n")
                (directory / "proc.jsonl").write_text("")
                execution = {"run_id": str(index), "status": "completed", "effective_plan": configured,
                             "parameters": {"transport": "tcp", "payload_bytes": 65536, "inflight": 4,
                                            "measurement_profile": {"layer": "spoofed-baseline"}}}
                (directory / "run.json").write_text(json.dumps(execution))
            result = analyze_matrix(directories)
        self.assertEqual(len(result["runs"]), 12)
        self.assertTrue(all(run["status"] == "completed" for run in result["runs"]))
        self.assertEqual(len(result["aggregate"]), 11)
        groups = result["aggregate"]
        self.assertEqual(sorted(group["runs"] for group in groups), [1] * 10 + [2])
        self.assertEqual({group["parameters"]["measurement_profile"]["layer"] for group in groups},
                         {"baseline", "app", "perf-stat", "perf-record", "bpf-syscalls", "bpf-offcpu", "unknown"})


if __name__ == "__main__":
    unittest.main()
