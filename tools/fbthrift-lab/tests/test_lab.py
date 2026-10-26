#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
from analyze import (application_profiles, bounded_cpu_cost, completion_window, histogram_summary,  # noqa: E402
                     merge_histograms, request_sample_summary, resource_window, summarize_spans,
                     validate_transports, validate_urma_features)
from collect import parse_stat, process_snapshot  # noqa: E402
from host_agent import Agent, bpf_program, sched_switch_layout  # noqa: E402
from run import Host, matrix, start_spec, validate_plan  # noqa: E402


def histogram(counts):
    return {"count": sum(counts), "buckets": [
        {"upper_bound": bound, "count": count}
        for bound, count in zip((10, 100, 1000), counts)]}


class AnalysisTests(unittest.TestCase):
    def test_merge_not_average_of_percentiles(self):
        # Small run P99=1000, large run P99=10. Pooled P99 is 10, not 505.
        combined = merge_histograms([histogram([0, 0, 1]), histogram([999, 0, 0])])
        self.assertEqual(combined["summary"]["p99_ns"], 10)
        self.assertEqual(combined["summary"]["count"], 1000)

    def test_reject_layout_mismatch_and_bad_counts(self):
        other = histogram([1, 0, 0])
        other["buckets"][1]["upper_bound"] = 101
        self.assertEqual(merge_histograms([histogram([1, 0, 0]), other])["status"], "incompatible_histograms")
        broken = histogram([1, 0, 0])
        broken["count"] = 0
        self.assertEqual(histogram_summary(broken)["status"], "invalid_histogram")

    def test_sparse_known_scheme_merges_missing_zero_buckets(self):
        def h(count, bound):
            return {"count": count, "bucket_scheme": "log2_64_subbuckets_ns",
                    "buckets": [{"upper_bound": bound, "count": count}] if count else []}
        result = merge_histograms([h(99, 63), h(1, 129), h(0, 0)])
        self.assertEqual(result["summary"]["count"], 100)
        self.assertEqual(result["summary"]["p99_ns"], 63)
        self.assertEqual(result["summary"]["p999_ns"], 129)
        self.assertEqual(merge_histograms([h(1, 128)])["status"], "invalid_histogram")
        self.assertEqual(merge_histograms([h(0, 0), h(0, 0)])["summary"]["status"], "empty")

    def test_cohort_cannot_be_throughput_window(self):
        summary = {"success": 1000, "elapsed_ns": 1_000_000_000,
                   "cohort": {"success": 1000},
                   "window": {"begin_ns": 0, "end_ns": 1_000_000_000, "success": 900}}
        self.assertEqual(completion_window(summary)["successful_rpc_per_second"], 900)
        del summary["window"]
        self.assertEqual(completion_window(summary)["status"], "not_collected")

    def test_overlapping_spans_not_summed(self):
        records = [
            {"record_type": "span", "stage": stage, "begin_ns": begin, "end_ns": end,
             "clock_source": "monotonic", "process_incarnation_id": "test"}
            for stage, begin, end in (("parent", 0, 100), ("child", 10, 90))]
        result = summarize_spans(records)
        self.assertEqual(result["stages"]["parent"]["mean_ns"], 100)
        self.assertEqual(result["end_to_end_stage_sum"]["status"], "not_computed")

    def test_open_loop_generator_lag_is_not_request_latency(self):
        result = request_sample_summary([
            {"record_type": "request", "status": "success", "scheduled_ns": 0, "start_ns": 100, "end_ns": 110},
            {"record_type": "request", "status": "success", "scheduled_ns": 200, "start_ns": 205, "end_ns": 225}])
        self.assertEqual(result["successful_latency"]["mean_ns"], 15)
        self.assertEqual(result["generator_lag"]["mean_ns"], 52.5)

    def test_cpu_bounds_require_same_clock(self):
        result = bounded_cpu_cost([], "server", {"status": "valid"}, False)
        self.assertEqual(result["status"], "not_computed")

    def test_resource_normalization_keeps_window_error(self):
        summary = {"resource_window": {"user_cpu_ns": 500, "system_cpu_ns": 100,
                   "begin_monotonic_ns": 12, "end_monotonic_ns": 109}}
        window = {"status": "valid", "begin_ns": 10, "end_ns": 100, "success": 2}
        result = resource_window(summary, window)
        self.assertEqual(result["end_offset_from_application_window_ns"], 9)
        self.assertAlmostEqual(result["cpu_seconds_per_successful_rpc"], 300e-9)
        self.assertIn("approximate_window", result["normalization_status"])

    def test_transport_identity_uses_server_observation_not_configuration(self):
        client = [{"record_type": "summary", "phase": "measure", "transport": "urma"}]
        server = [{"record_type": "server_summary", "configured_transport": "urma",
                   "transport": "tcp", "observed_transports": {"tcp": 10, "urma": 0, "other": 0}}]
        self.assertEqual(validate_transports(client, server, "urma")["status"], "invalid")
        server[0]["transport"] = "urma"
        server[0]["observed_transports"] = {"tcp": 0, "urma": 10, "other": 0}
        self.assertEqual(validate_transports(client, server, "urma")["status"], "valid")
        del server[0]["observed_transports"]
        self.assertEqual(validate_transports(client, server, "urma")["status"], "unverified")

    def test_profile_intervals_keep_observer_population_and_clock_resolution(self):
        records = [
            {"record_type": "processor_summary", "stages_ns": {"pre_read_to_post_read": histogram([1, 0, 0])}},
            {"record_type": "executor_summary", "wait_ns": histogram([0, 1, 0]), "run_wall_ns": histogram([0, 0, 1])},
            {"record_type": "eventbase_summary", "input_resolution_ns": 1000,
             "busy_wall_ns": histogram([1, 0, 0]), "idle_wall_ns": histogram([0, 1, 0])},
            {"record_type": "transport_summary", "phase": "connection_lifetime", "copied_tx_bytes": 0},
            {"record_type": "transport_coverage", "complete": False, "records_dropped": 1}]
        result = application_profiles(records)
        self.assertEqual(result["executor"][0]["wait"]["p99_ns"], 100)
        self.assertEqual(result["eventbase"][0]["input_resolution_ns"], 1000)
        self.assertEqual(result["stage_sum"]["status"], "not_computed")
        self.assertIn("codec", result["transport"][0]["copy_scope"])
        self.assertFalse(result["transport_coverage"][0]["complete"])
        self.assertEqual(result["transport_coverage"][0]["records_dropped"], 1)

    def test_urma_features_require_observed_bulk_and_both_copy_counters(self):
        requirements = {"strict_zero_copy": True, "transfer_mode": "write_imm",
                        "poll_mode": "busy", "idle_fallback": "timer"}
        record = {"record_type": "transport_summary", "transport": "urma",
                  "available": True, "transfer_mode": "write_imm",
                  "poll_mode": "busy", "poll_idle_fallback": "timer",
                  "strict_zero_copy": True, "uncertain_posts": 0,
                  "protocol_errors": 0, "write_errors": 0, "copied_tx_bytes": 0,
                  "copied_rx_bytes": 0, "cq_arm_calls": 0, "write_wrs": 10,
                  "send_wrs": 12, "send_cqes": 12, "batch_posts": 12}
        coverage = {"record_type": "transport_coverage", "complete": True}
        shutdown = {"record_type": "summary", "phase": "measure",
                    "transport_shutdown": {"attempt": 1, "success": 1, "timeout": 0,
                                           "unavailable": 0, "error": 0}}
        client, server = [dict(record), shutdown], [dict(record), coverage]
        check = lambda: validate_urma_features(client, server, "urma", requirements)
        # Low concurrency may force one signaled tail per WR; this is valid.
        self.assertEqual(check()["status"], "valid")
        self.assertEqual(check()["observed"]["server"]["cqes_per_tx_wr"], 1)
        server[0]["copied_tx_bytes"] = 64
        self.assertEqual(check()["status"], "invalid")
        server[0]["copied_tx_bytes"] = 0
        server[0]["write_wrs"] = 0
        self.assertEqual(check()["status"], "invalid")
        server[0]["write_wrs"] = 10
        client[0]["cq_arm_calls"] = 1
        self.assertEqual(check()["status"], "invalid")
        client[0]["cq_arm_calls"] = 0
        del server[0]["copied_rx_bytes"]
        self.assertEqual(check()["status"], "unverified")
        server[0]["copied_rx_bytes"] = 0
        shutdown["transport_shutdown"]["timeout"] = 1
        self.assertEqual(check()["status"], "invalid")
        self.assertEqual(validate_urma_features(client, server, "tcp", requirements)["status"],
                         "not_requested")

    def test_urma_features_require_complete_coverage_and_mode_match(self):
        requirements = {"transfer_mode": "read"}
        record = {"record_type": "transport_summary", "transport": "urma",
                  "transfer_mode": "read", "read_wrs": 1, "uncertain_posts": 0,
                  "protocol_errors": 0, "write_errors": 0}
        server = [dict(record), {"record_type": "transport_coverage", "complete": False}]
        result = validate_urma_features([record], server, "urma", requirements)
        self.assertEqual(result["status"], "unverified")
        server[1]["complete"] = True
        server[0]["transfer_mode"] = "send"
        result = validate_urma_features([record], server, "urma", requirements)
        self.assertEqual(result["status"], "invalid")

    def test_send_gather_requires_observed_integer_configuration_on_both_endpoints(self):
        record = {'record_type': 'transport_summary', 'transport': 'urma', 'transfer_mode': 'send',
                  'send_gather_parts': 8, 'uncertain_posts': 0, 'protocol_errors': 0, 'write_errors': 0}
        coverage = {'record_type': 'transport_coverage', 'complete': True}
        required = {'send_gather_parts': '8'}
        self.assertEqual(validate_urma_features([record], [record, coverage], 'urma', required)['status'], 'valid')
        for value in (1, 0, 13, True, '8'):
            bad = dict(record, send_gather_parts=value)
            self.assertNotEqual(validate_urma_features([record], [bad, coverage], 'urma', required)['status'], 'valid')
        old = dict(record)
        del old['send_gather_parts']
        self.assertEqual(validate_urma_features([old], [record, coverage], 'urma', required)['status'], 'unverified')


    def test_active_window_requires_integer_configuration_on_both_endpoints(self):
        record = {'record_type': 'transport_summary', 'transport': 'urma',
                  'active_spin_ns': 50000, 'min_spin_ns': 8000, 'polls_per_turn': 8, 'poll_turn_ns': 25000,
                  'uncertain_posts': 0, 'protocol_errors': 0, 'write_errors': 0}
        coverage = {'record_type': 'transport_coverage', 'complete': True}
        required = {'active_spin_ns': '50000', 'min_spin_ns': 8000, 'polls_per_turn': 8, 'poll_turn_ns': 25000}
        check = lambda client, server, req=required: validate_urma_features(
            [client], [server, coverage], 'urma', req)['status']
        self.assertEqual(check(record, record), 'valid')
        low = dict(record, active_spin_ns=8000)
        self.assertEqual(check(low, low, dict(required, active_spin_ns=8000)), 'valid')
        for field in required:
            for endpoint in ('client', 'server'):
                old = dict(record)
                del old[field]
                args = (old, record) if endpoint == 'client' else (record, old)
                self.assertEqual(check(*args), 'unverified')
                for value in (True, 1.5, str(record[field]), 1):
                    bad = dict(record, **{field: value})
                    args = (bad, record) if endpoint == 'client' else (record, bad)
                    self.assertNotEqual(check(*args), 'valid')
            for value in (0, -1, True, 1.5, '1.5', '-1'):
                self.assertEqual(check(record, record, dict(required, **{field: value})), 'invalid')
        self.assertEqual(validate_urma_features([record], [record, coverage], 'tcp', required)['status'], 'not_requested')

    def test_rx_yield_requires_configuration_and_counter_but_not_a_nonzero_hit(self):
        record = {'record_type': 'transport_summary', 'transport': 'urma',
                  'yield_after_rx': True, 'rx_progress_yields': 0,
                  'uncertain_posts': 0, 'protocol_errors': 0, 'write_errors': 0}
        coverage = {'record_type': 'transport_coverage', 'complete': True}
        required = {'yield_after_rx': '1'}
        check = lambda value: validate_urma_features([record], [value, coverage], 'urma', required)
        self.assertEqual(check(record)['status'], 'valid')
        self.assertEqual(check(dict(record, rx_progress_yields=123))['status'], 'valid')
        self.assertEqual(check(dict(record, yield_after_rx=False))['status'], 'invalid')
        for field in ('yield_after_rx', 'rx_progress_yields'):
            old = dict(record)
            del old[field]
            self.assertEqual(check(old)['status'], 'unverified')
        for count in (-1, True, 1.5, '0'):
            self.assertEqual(check(dict(record, rx_progress_yields=count))['status'], 'invalid')
        for boolean in (False, 0):
            disabled = dict(record, yield_after_rx=boolean)
            self.assertEqual(validate_urma_features([disabled], [disabled, coverage], 'urma',
                                                  {'yield_after_rx': 0})['status'], 'valid')
            self.assertEqual(validate_urma_features([disabled], [dict(disabled, rx_progress_yields=1), coverage],
                                                  'urma', {'yield_after_rx': 0})['status'], 'invalid')
        self.assertEqual(check(dict(record, yield_after_rx=1))['status'], 'valid')
        self.assertEqual(validate_urma_features([record], [record, coverage], 'tcp', required)['status'], 'not_requested')


class ProcessTests(unittest.TestCase):
    def test_ssh_agent_disables_tty_and_separates_protocol_from_diagnostics(self):
        with mock.patch("run.subprocess.Popen") as popen:
            Host({"ssh": "user@test-host", "agent_dir": "/private/lab tools"})
        argv = popen.call_args.args[0]
        self.assertEqual(argv[:2], ["ssh", "-T"])
        self.assertEqual(argv[-2], "user@test-host")
        self.assertEqual(popen.call_args.kwargs["stdout"], subprocess.PIPE)
        self.assertEqual(popen.call_args.kwargs["stderr"], subprocess.PIPE)

    def test_stat_handles_spaces_and_parentheses(self):
        fields = ["R"] + [str(i) for i in range(1, 50)]
        result = parse_stat("123 (comm ) with spaces) " + " ".join(fields))
        self.assertEqual(result["comm"], "comm ) with spaces")
        self.assertEqual(result["start_ticks"], 19)
        self.assertEqual(result["user_ticks"], 11)

    def test_snapshot_real_owned_process(self):
        result = process_snapshot(os.getpid(), with_smaps=True)
        self.assertEqual(result["files"]["stat"]["values"]["pid"], os.getpid())
        self.assertIn(str(os.getpid()), result["threads"])
        self.assertEqual(result["files"]["smaps_rollup"]["status"], "valid")

    def test_agent_restricts_artifacts_and_stops_its_child(self):
        with tempfile.TemporaryDirectory() as temporary:
            agent = Agent()
            agent.request({"op": "initialize", "artifact_dir": temporary + "/run"})
            with self.assertRaises(ValueError):
                agent.request({"op": "read", "name": "../secret"})
            item = agent.request({"op": "start", "role": "server",
                                  "argv": [sys.executable, "-c", "import time; time.sleep(30)"]})
            self.assertIsNone(agent.request({"op": "poll"})["server"]["returncode"])
            agent.close()
            self.assertIsNotNone(agent.request({"op": "poll"})["server"]["returncode"])
            self.assertFalse(Path(f"/proc/{item['pid']}").exists())

    def test_bpf_preserves_cpu_and_wait_boundaries(self):
        text = bpf_program("bpf-offcpu", 123, 1, [123, 124], preempt_mask=256)
        self.assertIn("pid == 123", text)
        self.assertIn("@runqueue_us", text)
        self.assertIn("@offcpu_us", text)
        self.assertIn("@owned[124] = 1", text)
        self.assertNotIn("pid == 0", text)
        self.assertIn("args->prev_state == 256", text)

    def test_tracepoint_layout_preempt_mask_and_unsupported_format(self):
        actual = (HERE / "tests/fixtures/sched_switch-linux-6.12.format").read_text()
        layout = sched_switch_layout(actual)
        self.assertEqual(layout["status"], "valid")
        self.assertEqual(layout["preempt_mask"], 256)
        self.assertEqual(layout["runnable_states"], [0, 256])
        # Do not assume that another kernel's bit partition matches this one.
        unknown = actual.replace('{ 0x00000080, "I" }', '{ 0x00000200, "I" }')
        self.assertEqual(sched_switch_layout(unknown)["status"], "unsupported")
        self.assertEqual(sched_switch_layout("different format")["status"], "unsupported")
        text = bpf_program("bpf-offcpu", 123, 1)
        self.assertNotIn("@runqueue_us", text)
        self.assertIn("runqueue_attribution=disabled", text)
        self.assertIn("@offcpu_us", text)

    def test_matrix_and_argv_no_shell(self):
        plan = {"schema_version": 1, "matrix": {"n": [1, 4]}, "repeats": 2,
                "server": {"argv": ["binary"]}, "client": {"argv": ["binary"]}}
        self.assertEqual(len(matrix(validate_plan(plan))), 4)
        spec = start_spec({"argv": ["binary", "{value}"], "cpu_set": "0-1"}, {"value": "$(false)"}, "client")
        self.assertEqual(spec["argv"][-1], "$(false)")
        self.assertEqual(spec["argv"][:3], ["taskset", "--cpu-list", "0-1"])
        plan["cases"] = [{"method": "noop", "bytes": 0}, {"method": "echo", "bytes": 64}]
        self.assertEqual(len(matrix(validate_plan(plan))), 8)
        plan["cases"] = [{"n": 2}]
        with self.assertRaises(ValueError):
            validate_plan(plan)


class RunnerIntegrationTests(unittest.TestCase):
    def test_complete_owned_pair_and_collect_raw_results(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fake = root / "fake.py"
            fake.write_text("""
import argparse,json,signal,time
from pathlib import Path
p=argparse.ArgumentParser()
p.add_argument('role');p.add_argument('--artifact-dir');p.add_argument('--run-id')
a=p.parse_args();d=Path(a.artifact_dir)
if a.role=='server':
    done=False
    def stop(*args):
        global done
        done=True
    signal.signal(signal.SIGTERM,stop)
    (d/'server.ready').write_text('{"status":"ready"}')
    while not done: time.sleep(.01)
    (d/'server.jsonl').write_text(json.dumps({'record_type':'server_summary','stages_ns':{},
        'transport':'tcp','observed_transports':{'tcp':1,'urma':0,'other':0}})+'\\n')
else:
    time.sleep(.08)
    begin=time.monotonic_ns();time.sleep(.25);end=time.monotonic_ns()
    r={'schema_version':1,'record_type':'summary','phase':'measure','run_id':a.run_id,'transport':'tcp',
       'cohort':{'attempt':10,'success':10},'window':{'begin_ns':begin,'end_ns':end,'success':9},
       'latency_ns':{'count':10,'sum':100,'min':10,'max':10,
                     'buckets':[{'upper_bound':10,'count':10},{'upper_bound':100,'count':0}]}}
    (d/'client.jsonl').write_text(json.dumps(r)+'\\n')
""")
            plan = {
                "schema_version": 1, "matrix": {"inflight": [1, 4]}, "repeats": 1,
                "expected_transport": "tcp",
                "warmup_ms": 80, "duration_ms": 250, "timeout_seconds": 10,
                "collector": {"interval_ms": 50, "smaps_interval_ms": 100},
                "server": {"argv": [sys.executable, str(fake), "server",
                                    "--artifact-dir={artifact_dir}", "--run-id={run_id}"]},
                "client": {"argv": [sys.executable, str(fake), "client",
                                    "--artifact-dir={artifact_dir}", "--run-id={run_id}"]},
            }
            (root / "plan.json").write_text(json.dumps(plan))
            result = subprocess.run([sys.executable, str(HERE / "run.py"), str(root / "plan.json"),
                                     "--output", str(root / "output")],
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            analysis = json.loads((root / "output" / "analysis.json").read_text())
            self.assertEqual(len(analysis["runs"]), 2)
            self.assertTrue(all(run["status"] == "completed" for run in analysis["runs"]))
            for run in analysis["runs"]:
                self.assertTrue(run["processes"]["server"]["elapsed_seconds"] > 0)
                self.assertEqual(run["roles"]["client"]["summaries"][0]["window"]["success"], 9)
                self.assertEqual(run["roles"]["server"]["parse_errors"], [])
                self.assertEqual(run["transport_validation"]["status"], "valid")
                self.assertEqual(run["application_window_cpu_bounds"]["server"][0]["status"], "bounded")


if __name__ == "__main__":
    unittest.main()
