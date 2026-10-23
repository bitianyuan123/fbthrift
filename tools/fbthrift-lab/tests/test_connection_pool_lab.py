#!/usr/bin/env python3
"""Deterministic synthetic records validate analysis; these are not RPC results."""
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
import connection_pool_lab as lab
import run as runner
from test_v2_plans import fixture, argv_for


def connection(index=0, *, round_index=0, begin=100, ready=200, closed=400,
               instance="synthetic-process", role="client"):
    return {
        "record_type": "connection_sample", "schema_version": 1,
        "process_instance": instance, "role": role, "round_index": round_index,
        "connection_id": index, "transport": "urma", "status": "success",
        "close_status": "success", "attempt_begin_ns": begin, "ready_ns": ready,
        "close_begin_ns": closed - 10, "closed_ns": closed,
    }


def snapshot(time, metrics, instance="synthetic-process", pool_id=19):
    return {"record_type": "process_pool_snapshot", "role": "client",
            "process_instance": instance, "pool_id": pool_id, "enabled": True,
            "monotonic_ns": time, "metrics": metrics}


class ModelTests(unittest.TestCase):
    def test_mesh_counts_physical_connections_and_endpoint_objects(self):
        one = lab.capacity_model({"processes": 4, "channels_per_peer": 2})
        directed = lab.capacity_model({
            "processes": 4, "channels_per_peer": 2,
            "topology": "each_process_dials_each_peer"})
        self.assertEqual(one["topology"]["physical_connections"], 12)
        self.assertEqual(one["topology"]["connection_endpoints_per_process"], 6)
        self.assertEqual(directed["topology"]["physical_connections"], 24)
        self.assertEqual(directed["topology"]["total_connection_endpoints"], 48)
        self.assertEqual(one["evidence"], "analytical_model_not_measurement")
        bulk = lab.capacity_model({"processes": 4, "channels_per_peer": 8, "transfer_mode": "read"})
        self.assertEqual(bulk["minimum_segment_imports_one_pool_generation"]["global"], 12)
        self.assertEqual(one["minimum_segment_imports_one_pool_generation"]["global"], 0)

    def test_global_tx_reservation_is_not_sum_of_connection_quotas(self):
        a = lab.capacity_model({"processes": 2})
        b = lab.capacity_model({"processes": 32})
        c = lab.capacity_model({"tx_quota_per_connection": 32})
        self.assertEqual(a["pool_per_process"]["reserved_arena_bytes"],
                         b["pool_per_process"]["reserved_arena_bytes"])
        self.assertEqual(a["pool_per_process"]["shared_tx_reserved_bytes"],
                         c["pool_per_process"]["shared_tx_reserved_bytes"])
        # A larger quota still increases the per-window control reservation.
        self.assertEqual(c["pool_per_process"]["reserved_arena_bytes"] -
                         a["pool_per_process"]["reserved_arena_bytes"], 128 * 16 * 64)

    def test_send_rx_stride_and_bulk_rx_are_different(self):
        send = lab.capacity_model({"slot_bytes": 4 * 1024 * 1024})
        bulk = lab.capacity_model({"slot_bytes": 4 * 1024 * 1024, "transfer_mode": "read"})
        self.assertEqual(send["pool_per_process"]["rx_stride_bytes"], 4096)
        self.assertEqual(bulk["pool_per_process"]["rx_stride_bytes"], 4194368)
        self.assertLess(send["pool_per_process"]["reserved_arena_bytes"],
                        bulk["pool_per_process"]["reserved_arena_bytes"])

    def test_retirement_and_quarantine_are_admission_inputs(self):
        result = lab.capacity_model({
            "processes": 4, "receive_windows": 4, "pool_tx_slots": 8,
            "retiring_connections_per_process": 1, "quarantined_connections_per_process": 1,
            "prepared_ready_connections_per_process": 2,
            "assumed_live_tx_slots_per_connection": 3, "quarantined_tx_slots": 2,
            "max_bytes_per_process": 10})
        checks = result["admission_checks"]
        self.assertFalse(checks["receive_windows_cover_assumed_live_and_retiring_connections"])
        self.assertFalse(checks["global_tx_covers_assumed_live_leases"])
        self.assertFalse(checks["arena_within_budget"])
        self.assertEqual(result["pool_per_process"]["tx_lease_demand_assumption"], 11)
        self.assertEqual(result["pool_per_process"]["receive_window_demand_assumption"], 7)
        self.assertEqual(result["pool_per_process"]["retirement_slot_demand_assumption"], 7)

    def test_write_imm_registration_gap_counts_once_per_pool(self):
        config = {"processes": 4, "pool_tx_slots": 5,
                  "tx_quota_per_connection": 4, "slot_bytes": 128,
                  "transfer_mode": "write_imm"}
        result = lab.capacity_model(config)
        read = lab.capacity_model({**config, "transfer_mode": "read"})
        pool = result["pool_per_process"]
        self.assertEqual(pool["shared_tx_reserved_bytes"], 960)
        self.assertEqual(pool["rx_registration_alignment_padding_bytes"], 3136)
        self.assertEqual(pool["reserved_arena_bytes"] -
                         read["pool_per_process"]["reserved_arena_bytes"], 3136)
        self.assertEqual(result["private_rx_registration_padding_bytes_per_connection"], 3328)
        self.assertEqual(result["private_per_connection_arena_reference_bytes_per_process"] -
                         read["private_per_connection_arena_reference_bytes_per_process"], 3 * 3328)
        for difference, allowed in ((-1, False), (0, True)):
            bounded = lab.capacity_model({**config,
                "max_bytes_per_process": pool["reserved_arena_bytes"] + difference})
            self.assertEqual(bounded["admission_checks"]["arena_within_budget"], allowed)
        aligned = lab.capacity_model({**config, "pool_tx_slots": 64})
        self.assertEqual(aligned["pool_per_process"]["rx_registration_alignment_padding_bytes"], 0)

    def test_bad_and_impossible_config_rejected(self):
        for config in ({"pool_tx_slots": True}, {"transfer_mode": "bogus"},
                       {"processes": 3, "topology": "explicit", "connections_per_process": 1},
                       {"receive_windows": 65537}):
            with self.subTest(config=config), self.assertRaises(ValueError):
                lab.capacity_model(config)


class ConnectionTests(unittest.TestCase):
    def test_quantiles_merge_raw_samples_not_round_quantiles(self):
        records = [connection(i, begin=i * 2000, ready=i * 2000 + 10, closed=i * 2000 + 20)
                   for i in range(999)]
        records.append(connection(0, round_index=1, begin=2_000_000,
                                  ready=2_001_000, closed=2_002_000))
        result = lab.connections(records, 1000)
        self.assertEqual(result["status"], "observed")
        self.assertEqual(result["processes"][0]["setup_latency_ns"]["p99_ns"], 10)
        self.assertEqual(result["processes"][0]["setup_by_round_phase"]["later_round"]["p99_ns"], 1000)

    def test_same_id_in_different_rounds_is_valid_duplicate_is_not(self):
        records = [connection(), connection(round_index=1, begin=500, ready=600, closed=700)]
        self.assertEqual(lab.connections(records)["status"], "observed")
        self.assertEqual(lab.connections(records + [records[0]])["status"], "invalid")

    def test_failed_close_keeps_successful_setup_but_not_complete_churn_rate(self):
        item = connection()
        item.update(close_status="timeout", closed_ns=None)
        result = lab.connections([item])["processes"][0]
        self.assertEqual(result["setup_latency_ns"]["count"], 1)
        self.assertEqual(result["close_latency_ns"]["count"], 0)
        self.assertEqual(result["lifecycle_rate"]["status"], "unverified")
        self.assertEqual(result["unresolved_close_records"], 1)

    def test_active_peak_uses_half_open_intervals_and_host_identity(self):
        records = [connection(0, begin=0, ready=100, closed=200),
                   connection(1, begin=50, ready=150, closed=300),
                   connection(2, begin=100, ready=200, closed=400),
                   connection(0, begin=0, ready=100, closed=200, instance="other-host-process")]
        result = lab.connections(records)
        peaks = {p["process_instance"]: p["active_connections_peak"] for p in result["processes"]}
        self.assertEqual(peaks, {"synthetic-process": 2, "other-host-process": 1})

    def test_invalid_times_missing_records_and_explicit_loss_are_not_valid(self):
        item = connection(ready=50)
        self.assertEqual(lab.connections([item])["status"], "invalid")
        self.assertEqual(lab.connections([connection()], 2)["status"], "incomplete")
        loss = {"record_type": "connection_coverage", "complete": False, "dropped": 1}
        self.assertEqual(lab.connections([connection(), loss])["status"], "incomplete")
        self.assertEqual(lab.connections([])["status"], "not_collected")

    def test_connect_failure_does_not_become_zero_ns_success(self):
        record = connection()
        record.update(status="error", ready_ns=None, close_begin_ns=None, closed_ns=None,
                      close_status="not_started")
        result = lab.connections([record])["processes"][0]
        self.assertEqual(result["setup_latency_ns"]["count"], 0)
        self.assertEqual(result["connect_status_counts"], {"error": 1})


class MetricTests(unittest.TestCase):
    def test_sdk_success_counts_and_import_cache_are_preserved(self):
        records = [
            snapshot(1, {"registrations": 2, "registered_bytes": 1000, "import_hits": 0}),
            snapshot(2, {"registrations": 2, "registered_bytes": 1000, "import_hits": 9}),
        ]
        result = lab.pool_snapshots(records)
        metrics = result["pools"][0]["fields"]
        self.assertEqual(metrics["registrations"]["last"], 2)
        self.assertEqual(metrics["registrations"]["delta"], 0)
        self.assertEqual(metrics["import_hits"]["delta"], 9)
        self.assertIn("overlapping", result["counter_semantics"]["registered_bytes"])
        self.assertNotIn("import_calls", metrics)

    def test_pool_ids_and_counter_reset_do_not_merge(self):
        result = lab.pool_snapshots([
            snapshot(1, {"registrations": 2}),
            snapshot(2, {"registrations": 1}),
            snapshot(3, {"registrations": 3}, pool_id=20)])
        self.assertEqual(len(result["pools"]), 2)
        self.assertEqual(result["pools"][0]["fields"]["registrations"]["status"], "counter_reset_or_invalid")
        self.assertIsNone(result["pools"][0]["fields"]["registrations"]["delta"])
        self.assertEqual(result["pools"][1]["fields"]["registrations"]["status"], "single_snapshot")

    def test_per_round_sdk_delta_excludes_prewarm_and_preserves_failed_flag(self):
        before = snapshot(10, {"registrations": 2, "import_calls": 1, "import_hits": 0})
        before.update(stage="before_round", round_index=1)
        after = snapshot(20, {"registrations": 2, "import_calls": 1, "import_hits": 3,
                              "receive_windows_in_use": 0, "failed": True})
        after.update(stage="after_workers_destroyed", round_index=1)
        before["prepared"] = {"capacity": 4, "ready": 4, "checkout_hits": 3, "checkout_misses": 0}
        after["prepared"] = {"capacity": 4, "ready": 2, "checkout_hits": 7, "checkout_misses": 1}
        pool = lab.pool_snapshots([before, after])["pools"][0]
        self.assertEqual(pool["round_deltas"][0]["counter_deltas"],
                         {"registrations": 0, "import_calls": 0, "import_hits": 3})
        self.assertTrue(pool["failed_observed"])
        self.assertEqual(pool["prepared_pool"]["fields"]["checkout_hits"]["delta"], 4)
        self.assertIsNone(pool["prepared_pool"]["fields"]["ready"]["delta"])

    def test_old_registration_marker_is_never_sdk_counter(self):
        result = lab.pool_snapshots([
            {"record_type": "transport_summary", "registration_calls": 1},
            {"record_type": "process_pool_snapshot", "enabled": False}])
        self.assertEqual(result["status"], "not_collected")
        self.assertEqual(result["disabled_snapshots"], 1)
        self.assertEqual(result["pools"], [])

    def test_peak_gauges_not_counters(self):
        result = lab.pool_snapshots([
            snapshot(1, {"tx_in_use": 5, "tx_high_water": 8}),
            snapshot(2, {"tx_in_use": 1, "tx_high_water": 10})])
        fields = result["pools"][0]["fields"]
        self.assertEqual(fields["tx_in_use"]["sampled_max"], 5)
        self.assertEqual(fields["tx_high_water"]["scope"], "explicit_high_water")
        self.assertNotIn("delta", fields["tx_in_use"])

    def test_process_memory_high_water_and_samples_not_summed(self):
        def proc(rss, hwm, role="client"):
            return {"host_id": role, "processes": {role: {
                "record_type": "proc_snapshot", "pid": 100,
                "monotonic_begin_ns": 1, "monotonic_end_ns": 2,
                "files": {"stat": {"values": {"start_ticks": 10}},
                          "status": {"text": f"VmRSS: {rss} kB\nVmHWM: {hwm} kB\n"}}}}}
        result = lab.process_memory([proc(10, 30), proc(20, 40), proc(5, 8, "server")])
        self.assertEqual(len(result["processes"]), 2)
        client = next(p for p in result["processes"] if p["role"] == "client")
        self.assertEqual(client["fields"]["VmRSS"]["max_bytes"], 20 * 1024)
        self.assertEqual(client["fields"]["VmHWM"]["max_bytes"], 40 * 1024)
        self.assertNotIn("total_peak_bytes", result)

    def test_retirement_retries_are_counters_pending_is_gauge(self):
        result = lab.pool_snapshots([
            snapshot(1, {"retire_attempts": 3, "retire_blocked_cq_empty": 2,
                         "retire_pending_cq_empty": 1, "retire_completions": 0}),
            snapshot(2, {"retire_attempts": 5, "retire_blocked_cq_empty": 3,
                         "retire_pending_cq_empty": 0, "retire_completions": 1}),
        ])
        fields = result["pools"][0]["fields"]
        self.assertEqual(fields["retire_attempts"]["delta"], 2)
        self.assertEqual(fields["retire_blocked_cq_empty"]["delta"], 1)
        self.assertEqual(fields["retire_completions"]["delta"], 1)
        self.assertEqual(fields["retire_pending_cq_empty"]["last"], 0)
        self.assertEqual(fields["retire_pending_cq_empty"]["sampled_max"], 1)
        self.assertNotIn("delta", fields["retire_pending_cq_empty"])
        self.assertNotIn("retire_blocked_delete_jetty", fields)
        reset = lab.pool_snapshots([
            snapshot(1, {"retire_blocked_delete_jetty": 2}),
            snapshot(2, {"retire_blocked_delete_jetty": 1})])
        reset_field = reset["pools"][0]["fields"]["retire_blocked_delete_jetty"]
        self.assertEqual(reset_field["status"], "counter_reset_or_invalid")
        self.assertIsNone(reset_field["delta"])

    def test_retirement_notification_counters_and_old_missing_fields(self):
        names = ("retire_wait_calls", "retire_wait_events", "retire_wait_empty",
                 "retire_wait_again", "retire_wait_interrupted", "retire_wait_errors",
                 "retire_notify_fd_empty", "retire_notify_fd_ready", "retire_notify_fd_errors")
        result = lab.pool_snapshots([
            snapshot(1, dict.fromkeys(names, 3)),
            snapshot(2, dict.fromkeys(names, 5))])
        for name in names:
            self.assertEqual(result["pools"][0]["fields"][name]["delta"], 2)
        old = lab.pool_snapshots([snapshot(1, {"retire_attempts": 1})])
        for name in names:
            self.assertNotIn(name, old["pools"][0]["fields"])
            self.assertIn(name, old["pools"][0]["missing_counters"])

    def test_linux_hugetlb_status_field_and_missing_are_distinct(self):
        def proc(status, smaps=""):
            return {"host_id": "host", "processes": {"client": {
                "record_type": "proc_snapshot", "pid": 100,
                "files": {"stat": {"values": {"start_ticks": 10}},
                          "status": {"text": status},
                          "smaps_rollup": {"text": smaps}}}}}
        result = lab.process_memory([
            proc("HugetlbPages: 2048 kB\n", "Private_Hugetlb: 2048 kB\n"),
            proc("HugetlbPages: 4096 kB\n", "Private_Hugetlb: 4096 kB\n"),
            proc("VmRSS: 1024 kB\n"),
        ])
        fields = result["processes"][0]["fields"]
        self.assertEqual(fields["HugetlbPages"]["status"], "observed")
        self.assertEqual(fields["HugetlbPages"]["max_bytes"], 4096 * 1024)
        self.assertEqual(fields["Private_Hugetlb"]["max_bytes"], 4096 * 1024)
        self.assertNotIn("VmHugetlb", fields)
        absent = lab.process_memory([proc("VmRSS: 1024 kB\n")])["processes"][0]["fields"]
        self.assertEqual(absent["HugetlbPages"]["status"], "not_collected")
        self.assertIsNone(absent["HugetlbPages"]["max_bytes"])
        zero = lab.process_memory([proc("HugetlbPages: 0 kB\n")])["processes"][0]["fields"]
        self.assertEqual(zero["HugetlbPages"]["status"], "observed")
        self.assertEqual(zero["HugetlbPages"]["max_bytes"], 0)


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.base = fixture()
        self.before = copy.deepcopy(self.base)
        self.plans = lab.generate_plans(self.base, "synthetic-validation")

    def test_rounds_and_actual_flag_names(self):
        self.assertEqual(len(runner.matrix(self.plans["functional"])), 7)
        self.assertEqual(len(runner.matrix(self.plans["active"])), 56)
        self.assertEqual(len(runner.matrix(self.plans["churn"])), 42)
        self.assertEqual(len(runner.matrix(self.plans["churn-pause"])), 42)
        self.assertEqual(len(runner.matrix(self.plans["prepared"])), 48)
        repo = Path(__file__).resolve().parents[3]
        if not (repo / "thrift").is_dir():
            repo = repo / "fbthrift"
        lab_path = repo / "thrift/benchmark/transport_lab"
        for role in ("server", "client"):
            source = (lab_path / "TransportConfig.h").read_text() + (lab_path / (role + ".cpp")).read_text()
            defined = set(re.findall(r"DEFINE_\w+\(\s*(\w+)\s*,", source))
            for plan in self.plans.values():
                for arg in plan[role]["argv"][1:]:
                    if arg.startswith("--"):
                        self.assertIn(arg[2:].split("=", 1)[0], defined)

    def test_plans_preserve_hosts_library_and_isolate_artifacts(self):
        self.assertEqual(self.before, self.base)
        roots = set()
        for plan in self.plans.values():
            for role in ("server", "client"):
                for field in ("host", "cpu_set", "numa_node", "env"):
                    self.assertEqual(plan[role][field], self.base[role][field])
                self.assertIn("--urma_library=/test/liburma.so", plan[role]["argv"])
            for name, config in plan["hosts"].items():
                self.assertNotIn(config["artifact_root"], roots)
                roots.add(config["artifact_root"])
                for field in self.base["hosts"][name]:
                    if field != "artifact_root":
                        self.assertEqual(config[field], self.base["hosts"][name][field])

    def test_pairing_and_capture_capacity_and_timeout(self):
        for name, plan in self.plans.items():
            self.assertEqual(plan["profile"], {"mode": "none"})
            functional = name == "functional"
            for case in plan["cases"]:
                client = argv_for(plan, "client", case)
                server = argv_for(plan, "server", case)
                self.assertIn("--connection_rounds=" + str(case["connection_rounds"]), client)
                self.assertIn("--verify_payload=" + str(functional).lower(), client)
                self.assertIn("--verify_request=" + str(functional).lower(), server)
                records = int(next(arg.split("=")[1] for arg in server if arg.startswith("--transport_records=")))
                self.assertGreater(records, case["connections"] * case["connection_rounds"])
                self.assertGreater(plan["timeout_seconds"],
                                   case["connection_rounds"] * (plan["warmup_ms"] + plan["duration_ms"]) / 1000)
                self.assertEqual(case["inflight"], case["connections"])
                for role in ("server", "client"):
                    self.assertIn("--urma_process_pool=" + case["process_pool"], argv_for(plan, role, case))
                if case["transport"] == "urma":
                    peers = [p for p in plan["cases"] if p["transport"] == "tcp" and
                             p["connections"] == case["connections"]]
                    self.assertEqual(len(peers), 0 if name == "prepared" else 1)

    def test_prepared_is_separate_ablation_with_reservation_headroom(self):
        for name, plan in self.plans.items():
            for case in plan["cases"]:
                if name != "prepared":
                    self.assertEqual(case["prepared_connections"], 0)
                    continue
                self.assertEqual(case["process_pool"], "true")
                self.assertEqual(case["transport"], "urma")
                self.assertIn(case["prepared_connections"], (0, 4))
                self.assertIn(case["connection_round_pause_ms"], (0, 10))
                self.assertGreater(case["pool_rx_windows"],
                                   case["connections"] + case["prepared_connections"])
                argv = argv_for(plan, "client", case)
                self.assertIn("--urma_prepared_connections=" + str(case["prepared_connections"]), argv)

    def test_client_thread_constraint_is_not_silently_violated(self):
        base = fixture()
        base["client"]["argv"].append("--io_threads=8")
        plans = lab.generate_plans(base, "threads", modes=("read",))
        for plan in plans.values():
            for case in plan["cases"]:
                self.assertGreaterEqual(case["connections"], 8)
                self.assertGreaterEqual(case["inflight"], 8)
            self.assertEqual(plan["connection_experiment"]["excluded_requested_connections_below_io_threads"], [1, 4])

    def test_actual_expanded_flags_enforce_memory_and_retirement_budget(self):
        plan = self.plans["active"]
        case = next(c for c in plan["cases"] if c["transport"] == "urma"
                    and c["pool_mode"] == "process" and c["transfer_mode"] == "read")
        for role in ("server", "client"):
            self.assertTrue(all(case["capacity_models"][role]["admission_checks"].values()))
        bad = copy.deepcopy(plan)
        from v2_plans import set_flag
        set_flag(bad, "server", "urma_slot_bytes", 4194304)
        set_flag(bad, "server", "urma_rx_slots", 64)
        with self.assertRaisesRegex(ValueError, "arena_within_budget"):
            lab.effective_capacity(bad, case, "server")
        bad = copy.deepcopy(plan)
        set_flag(bad, "client", "urma_max_connections", 1)
        with self.assertRaisesRegex(ValueError, "retirement_slots"):
            lab.effective_capacity(bad, case, "client")

    def test_cli_validator_and_analysis_of_synthetic_fixture(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, plan in self.plans.items():
                path = root / (name + ".json")
                path.write_text(json.dumps(plan))
                checked = subprocess.run(
                    [sys.executable, str(Path(runner.__file__)), str(path),
                     "--output", str(root / "unused"), "--validate-only"],
                    capture_output=True, text=True, check=True)
                self.assertEqual(json.loads(checked.stdout)["status"], "valid")
            run_dir = root / "synthetic"
            for role in ("client", "server"):
                (run_dir / role).mkdir(parents=True)
                (run_dir / role / (role + ".jsonl")).write_text(
                    json.dumps(connection()) + "\n" if role == "client" else "")
            (run_dir / "proc.jsonl").write_text("")
            (run_dir / "run.json").write_text(json.dumps({
                "status": "failed", "run_id": "synthetic",
                "parameters": {"connections": 1, "connection_rounds": 1}}))
            report = lab.analyze_paths([root])
            self.assertEqual(len(report["runs"]), 1)
            self.assertFalse(report["runs"][0]["valid_for_comparison"])
            self.assertEqual(report["runs"][0]["connections"]["observed_records"], 1)
            standalone = lab.analyze_paths([run_dir / "client/client.jsonl"])
            self.assertEqual(standalone["standalone_files"][0]["connections"]["observed_records"], 1)
            self.assertFalse(standalone["standalone_files"][0]["valid_for_comparison"])


if __name__ == "__main__":
    unittest.main()
