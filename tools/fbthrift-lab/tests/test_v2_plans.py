#!/usr/bin/env python3
"""Validate generated execution contracts without a remote host or RPC."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run as runner
import v2_plans


def fixture():
    return {
        "schema_version": 1,
        "variables": {"bin_dir": "/test/bin", "address": "192.0.2.1"},
        "hosts": {
            "server": {"artifact_root": "/test/server", "metadata_files": ["/test/build.json"]},
            "client": {"ssh": "root@192.0.2.2", "agent_dir": "/test/lab",
                       "artifact_root": "/test/client", "repositories": ["/test/source"]},
        },
        "cases": [{"transport": t, "port": p} for t, p in (("tcp", 19390), ("urma", 19391))],
        **{
            role: {
                "host": role, "cpu_set": "48-51" if role == "server" else "0-3",
                "numa_node": 1 if role == "server" else 0,
                "env": {"LD_LIBRARY_PATH": "/test/lib"},
                "argv": [
                    "{bin_dir}/fbthrift_transport_lab_" + role,
                    "--transport={transport}", "--port={port}", "--host={address}",
                    "--urma_device=bonding_dev_0", "--urma_bonding=standalone-iodie",
                    "--urma_library=/test/liburma.so", "--urma_tp_type=1",
                    "--output={artifact_dir}/" + role + ".jsonl",
                ],
            } for role in ("server", "client")
        },
    }


def argv_for(plan, role, case):
    variables = {**plan.get("variables", {}), **case, "run_id": "test",
                 "artifact_dir": "/test/artifact", "warmup_ms": plan["warmup_ms"],
                 "duration_ms": plan["duration_ms"], "drain_ms": plan["drain_ms"]}
    return runner.expand(plan[role]["argv"], variables)


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.base = fixture()
        self.before = copy.deepcopy(self.base)
        self.plans = v2_plans.generate(self.base, "unit")

    def test_round_counts(self):
        self.assertEqual(len(self.plans), 15)
        self.assertEqual(len(runner.matrix(self.plans["functional"])), 22)
        self.assertEqual(len(runner.matrix(self.plans["comparison"])), 38)
        self.assertEqual(len(runner.matrix(self.plans["concurrency-small"])), 64)
        self.assertEqual(len(runner.matrix(self.plans["functional-send-large"])), 2)
        for name in ("diagnostic-control", "app", "perf-stat", "perf-record", "bpf-syscalls", "bpf-offcpu"):
            self.assertEqual(len(runner.matrix(self.plans[name])), 8)
            self.assertEqual({(c["payload_bytes"], c["inflight"])
                              for c in self.plans[name]["cases"]}, {(64, 1)})

    def test_perf_record_decode_policy_is_explicit_without_changing_capture(self):
        profile = self.plans["perf-record"]["profile"]
        self.assertEqual((profile["frequency"], profile["call_graph"], profile["duration_seconds"]),
                         (99, "dwarf,8192", 10))
        self.assertEqual((profile["decode_timeout_seconds"], profile["detail"], profile["inline"]),
                         (300, "summary", False))
        schema = json.loads((Path(__file__).resolve().parents[1] / "plan.schema.json").read_text())
        properties = schema["properties"]["profile"]["properties"]
        self.assertEqual(properties["detail"]["enum"], ["summary", "full"])
        self.assertEqual(properties["decode_timeout_seconds"]["maximum"], 3600)

    def test_diagnostic_point_parser_rejects_invalid_or_duplicate_loads(self):
        self.assertEqual(v2_plans.parse_diagnostic_points("baseline"),
                         ((64, 1), (64, 4), (65536, 1), (65536, 4)))
        self.assertEqual(v2_plans.parse_diagnostic_points("65536:4, 64:1"), ((65536, 4), (64, 1)))
        for value in ("", " ", "64", "64:1,", "64:1,64:1", "baseline,64:1",
                      "64:16", "2097152:1", "64:0", "64:-1", "64:1:4", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                v2_plans.parse_diagnostic_points(value)

    def test_selected_points_preserve_all_other_matrices_and_pair_transports(self):
        diagnostics = {"diagnostic-control", "app", "perf-stat", "perf-record", "bpf-syscalls", "bpf-offcpu"}
        selected = v2_plans.generate(self.base, "unit", diagnostic_points="65536:4")
        all_points = v2_plans.generate(self.base, "unit", diagnostic_points="baseline")
        for name, plan in selected.items():
            if name not in diagnostics:
                self.assertEqual(plan, self.plans[name])
                self.assertEqual(all_points[name], self.plans[name])
                continue
            self.assertEqual(len(plan["cases"]), 4)
            self.assertEqual(len(runner.matrix(all_points[name])), 32)
            self.assertEqual({(c["transport"], c["transfer_mode"]) for c in plan["cases"]},
                             {("tcp", "send"), ("urma", "send"),
                              ("urma", "write_imm"), ("urma", "read")})
            baseline = [c for c in self.plans["comparison"]["cases"]
                        if (c["payload_bytes"], c["inflight"]) == (65536, 4)]
            self.assertEqual(plan["cases"], baseline)
            self.assertEqual((plan["warmup_ms"], plan["duration_ms"]), (2000, 15000))
            self.assertIn("--max_request_bytes=65536", plan["server"]["argv"])
        control = selected["diagnostic-control"]
        self.assertEqual(control["profile"], {"mode": "none"})
        self.assertIn("--enable_observer=false", control["server"]["argv"])
        self.assertIn("--sample_every=0", control["client"]["argv"])

    def test_perf_event_expression_is_preserved_only_for_stat(self):
        events = "task-clock,{cycles,instructions},context-switches,page-faults"
        selected = v2_plans.generate(self.base, "unit", perf_events=events)
        self.assertEqual(selected["perf-stat"]["profile"]["events"], events)
        for name in selected.keys() - {"perf-stat"}:
            self.assertEqual(selected[name], self.plans[name])
        for value in ("", " \t", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                v2_plans.generate(self.base, "unit", perf_events=value)

    def test_host_and_library_identity_preserved_and_artifacts_isolated(self):
        self.assertEqual(self.base, self.before)
        roots = set()
        for plan in self.plans.values():
            for role in ("server", "client"):
                expected = self.base[role]
                for field in ("host", "cpu_set", "numa_node", "env"):
                    self.assertEqual(plan[role][field], expected[field])
                self.assertIn("--urma_library=/test/liburma.so", plan[role]["argv"])
                root = plan["hosts"][role]["artifact_root"]
                self.assertNotIn(root, roots)
                roots.add(root)
                for key, value in self.base["hosts"][role].items():
                    if key != "artifact_root":
                        self.assertEqual(plan["hosts"][role][key], value)

    def test_functional_and_baseline_flags(self):
        for name, plan in self.plans.items():
            functional = name.startswith("functional")
            for case in plan["cases"]:
                self.assertIn("--verify_request=" + str(functional).lower(),
                              argv_for(plan, "server", case))
                self.assertIn("--verify_payload=" + str(functional).lower(),
                              argv_for(plan, "client", case))
                for role in ("server", "client"):
                    argv = argv_for(plan, role, case)
                    self.assertIn("--transport=" + case["transport"], argv)
                    self.assertIn("--port=" + str(case["port"]), argv)
                    self.assertEqual(len(argv), len(set(argv)))
            self.assertIsInstance(plan["urma_requirements"]["strict_zero_copy"], bool)
        self.assertFalse(self.plans["legacy-staging"]["urma_requirements"]["strict_zero_copy"])
        for name in ("comparison", "polling", "batch-signal", "moderation"):
            self.assertEqual(self.plans[name]["profile"]["mode"], "none")
            self.assertIn("--sample_every=0", self.plans[name]["client"]["argv"])

    def test_server_shutdown_grace_is_separate_from_workload_limits(self):
        for name, plan in self.plans.items():
            with self.subTest(plan=name):
                self.assertEqual(plan["server"]["shutdown_grace_seconds"], 30)
                self.assertNotIn("shutdown_grace_seconds", plan["client"])
                self.assertEqual(plan["timeout_seconds"], 90)
                self.assertEqual(plan["drain_ms"], 5000)
                runner.validate_plan(plan)

    def test_paired_baseline_workloads(self):
        plan = self.plans["comparison"]
        for case in plan["cases"]:
            if case["transport"] != "urma":
                continue
            peers = [x for x in plan["cases"] if x["transport"] == "tcp"
                     and x["payload_bytes"] == case["payload_bytes"]
                     and x["inflight"] == case["inflight"]
                     and x["connections"] == case["connections"]]
            self.assertEqual(len(peers), 1)
            self.assertEqual(peers[0]["method"], case["method"])
            self.assertEqual(peers[0]["iobuf_mode"], case["iobuf_mode"])

    def test_send_rx_capacity_and_big_arena_limits(self):
        for plan in self.plans.values():
            for case in plan["cases"]:
                if case["transport"] != "urma":
                    continue
                if case["transfer_mode"] == "send":
                    # Leave payload-independent framing room, in addition to
                    # the payload lower bound. This is a sizing guard, not an
                    # assertion of exact serialized bytes or native capability.
                    minimum = ((case["payload_bytes"] + 4071) // 4072 + 2) * case["inflight"]
                    self.assertGreaterEqual(case["rx_slots"], minimum)
                self.assertLess(case["estimated_data_arena_bytes_per_connection"]
                                * case["connections"], 256 * 1024 * 1024)
                if case["payload_bytes"] == 2097152:
                    self.assertEqual(case["slot_bytes"], 4194304)
                    self.assertLessEqual(case["tx_slots"], 16)
                    self.assertEqual(case["inflight"], 1)
                else:
                    self.assertNotEqual(case["slot_bytes"], 4194304)

    def test_write_imm_memory_estimate_includes_registration_padding(self):
        bulk = v2_plans.resource_config(65536, 1, "write_imm")
        read = v2_plans.resource_config(65536, 1, "read")
        self.assertEqual(bulk["slot_bytes"], 262144)
        self.assertEqual(bulk["estimated_data_arena_bytes_per_connection"],
                         read["estimated_data_arena_bytes_per_connection"] + 2048)
        small = v2_plans.resource_config(64, 1, "write_imm")
        self.assertEqual(small["estimated_data_arena_bytes_per_connection"],
                         v2_plans.resource_config(64, 1, "read")[
                             "estimated_data_arena_bytes_per_connection"])

    def test_modes_and_diagnostic_windows(self):
        modes = {(c["poll_mode"], c["idle_fallback"])
                 for c in self.plans["polling"]["cases"] if c["transport"] == "urma"}
        self.assertEqual(modes, {("busy", "timer"), ("adaptive", "timer"),
                                 ("adaptive", "event"), ("event", "event")})
        for name in ("app", "perf-stat", "perf-record", "bpf-syscalls", "bpf-offcpu"):
            plan = self.plans[name]
            self.assertEqual((plan["warmup_ms"], plan["duration_ms"]), (2000, 15000))
            if name != "app":
                self.assertEqual(plan["profile"]["roles"], ["server", "client"])
                self.assertEqual(plan["profile"]["duration_seconds"], 10)
            self.assertEqual({c["transport"] for c in plan["cases"]}, {"tcp", "urma"})

    def test_every_flag_exists_in_current_source(self):
        repo = Path(__file__).resolve().parents[3]
        if not (repo / "thrift").is_dir():
            repo = repo / "fbthrift"
        lab = repo / "thrift/benchmark/transport_lab"
        common = (lab / "TransportConfig.h").read_text()
        for role in ("server", "client"):
            source = common + (lab / (role + ".cpp")).read_text()
            flags = set(re.findall(r"DEFINE_\w+\(\s*(\w+)\s*,", source))
            for plan in self.plans.values():
                for arg in plan[role]["argv"][1:]:
                    if arg.startswith("--"):
                        self.assertIn(arg[2:].split("=", 1)[0], flags)

    def test_bad_base_is_rejected(self):
        bad = copy.deepcopy(self.base)
        bad["cases"] = [{"transport": "tcp", "port": 19390}]
        with self.assertRaises(ValueError):
            v2_plans.generate(bad, "unit")
        bad = copy.deepcopy(self.base)
        bad["hosts"]["client"]["artifact_root"] = "relative"
        with self.assertRaises(ValueError):
            v2_plans.generate(bad, "unit")
        bad = copy.deepcopy(self.base)
        bad["cases"].append({"transport": "tcp", "port": 20000})
        with self.assertRaises(ValueError):
            v2_plans.generate(bad, "unit")


class OverviewPlanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = fixture()
        cls.plans = v2_plans.generate(cls.base, "overview-unit", diagnostic_points="overview")

    def test_selector_canonicalization_preserves_legacy_contract(self):
        for value, expected in ((" overview ", "overview"), ("baseline", "baseline"),
                                ("65536:4, 64:1", "65536:4,64:1")):
            self.assertEqual(v2_plans.canonical_diagnostic_points(value), expected)
        for value in ("overview,64:1", "all", "64:16", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                v2_plans.canonical_diagnostic_points(value)

    def test_identical_survey_conditions_across_layers_and_explicit_dimensions(self):
        control = self.plans["diagnostic-control"]
        cases = control["cases"]
        self.assertEqual(len(cases), 78)
        identity = ("transport", "transfer_mode", "payload_bytes", "inflight", "connections",
                    "method", "poll_mode", "idle_fallback")
        self.assertEqual(len({tuple(case[key] for key in identity) for case in cases}), 78)
        for name in v2_plans.DIAGNOSTIC_LAYERS:
            plan = self.plans[name]
            self.assertEqual(plan["cases"], cases)
            self.assertEqual((plan["warmup_ms"], plan["duration_ms"]), (2000, 15000))
            for case in plan["cases"]:
                runner.start_spec(plan["client"], {
                    **plan["variables"], **case, "run_id": "overview", "artifact_dir": "/test/artifact",
                    "warmup_ms": plan["warmup_ms"], "duration_ms": plan["duration_ms"],
                    "drain_ms": plan["drain_ms"],
                }, "client")
        self.assertEqual({case["payload_bytes"] for case in cases}, {0, 64, 4096, 65536, 2097152})
        self.assertEqual({case["connections"] for case in cases}, {1, 4})
        self.assertEqual({case["inflight"] for case in cases}, {1, 4, 16, 64})
        self.assertEqual({case["method"] for case in cases},
                         {"serialize_cpu", "serialize_evb", "echo_cpu", "echo_evb", "noop_cpu", "noop_evb"})
        self.assertEqual(sum(case["transport"] == "tcp" for case in cases), 15)
        self.assertEqual(sum(case["transport"] == "urma" for case in cases), 63)
        app = self.plans["app"]
        for flag in ("sample_every", "profile_every", "scheduler_sample_every"):
            self.assertIn(f"--{flag}=100", argv_for(app, "server", cases[0]))
        self.assertIn("--sample_every=100", argv_for(app, "client", cases[0]))
        other_plans = v2_plans.generate(self.base, "overview-unit")
        for name in self.plans.keys() - set(v2_plans.DIAGNOSTIC_LAYERS):
            self.assertEqual(self.plans[name], other_plans[name])

    def test_noop_arguments_and_new_resource_conditions_are_valid(self):
        base = fixture()
        base["client"]["argv"].append("--work_iterations=1000")
        plans = v2_plans.generate(base, "overview", diagnostic_points="overview")
        for name in v2_plans.DIAGNOSTIC_LAYERS:
            for case in plans[name]["cases"]:
                argv = argv_for(plans[name], "client", case)
                self.assertIn("--work_iterations=0", argv)
                if case["method"].startswith("noop"):
                    self.assertIn("--request_bytes=0", argv)
                    self.assertIn("--response_bytes=0", argv)
                if case["transport"] != "urma":
                    continue
                self.assertLess(case["estimated_logical_arena_bytes_per_connection"] * case["connections"],
                                256 * 1024 * 1024)
                if case["payload_bytes"] == 4096:
                    self.assertGreater(case["slot_bytes"], 4096)
                if case["transfer_mode"] == "send":
                    required = ((case["payload_bytes"] + 4071) // 4072 + 2) * case["inflight"]
                    self.assertGreaterEqual(case["rx_slots"], required)
                    if (case["payload_bytes"], case["inflight"]) == (65536, 16):
                        self.assertEqual(case["rx_slots"], 512)
        for inflight in (1, 4):
            self.assertEqual(v2_plans.resource_config(65536, inflight, "send")["rx_slots"], 256)

    def test_manifest_budget_and_unknown_hugepage_mapping_are_explicit(self):
        manifest = v2_plans.diagnostic_campaign(self.plans, "overview")
        self.assertEqual(manifest["family_conditions"],
                         {"payload": 16, "load": 24, "application": 20, "polling": 18})
        self.assertEqual(manifest["conditions"], 78)
        self.assertEqual(manifest["process_pair_runs"], 936)
        self.assertEqual(manifest["scheduled_workload_seconds"], 15912)
        self.assertEqual(manifest["hardware_requirements"]["large_send"],
                         {"max_jfr_depth": 1024, "max_jfc_depth": 1040})
        huge = v2_plans.generate(self.base, "huge", diagnostic_points="overview",
                                 memory_mode="prefer_hugetlb", hugepage_bytes=0)
        self.assertIsNone(v2_plans.diagnostic_campaign(huge, "overview")["resource_peak"][
            "estimated_mapped_candidate_bytes_per_endpoint"])

    def test_cli_emits_overview_manifest_without_running_workload(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary) / "base.json"
            base.write_text(json.dumps(self.base))
            output = Path(temporary) / "plans"
            result = subprocess.run([
                sys.executable, "-B", str(Path(v2_plans.__file__)), "--base", str(base),
                "--output", str(output), "--diagnostic-points", "overview",
            ], capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
            index = json.loads((output / "index.json").read_text())
            self.assertEqual(index["status"], "prepared_not_executed")
            self.assertEqual(index["diagnostic_points"], "overview")
            self.assertEqual(index["diagnostic_campaign"]["conditions"], 78)
            self.assertEqual(index["plans"]["app"]["estimated_rounds"], 156)


if __name__ == "__main__":
    unittest.main()
