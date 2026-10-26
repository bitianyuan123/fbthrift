#!/usr/bin/env python3
"""Reconstruct K from bounded terminal rows; preserve each observation window."""
import argparse
from collections import Counter
import hashlib
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("j_log_parser", HERE.parent / "20261026-j-log-review/analyze.py")
j = importlib.util.module_from_spec(spec)
spec.loader.exec_module(j)
SOURCE = ROOT / "tmp_log/20261026/0939-001"
J_EVIDENCE = ROOT / "docs/fbthrift-analysis/evidence/20261026-j-log-review.json"
OUTPUT = ROOT / "docs/fbthrift-analysis/evidence/20261026-k-results.json"


def analyze(source=SOURCE):
    raw, decoded = j.decode(source.read_text())
    runs = []
    for key, value in decoded.items():
        if key[0] != "run":
            continue
        _, c, r, _, _, _ = key
        def get(event, side=None):
            found = [v for k, v in decoded.items() if k[0] == event and k[1] == c and k[2] == r and k[3] == side]
            if len(found) != 1:
                raise ValueError(f"expected one {event}/{c}/{r}/{side}, got {len(found)}")
            return found[0]
        condition = decoded[("condition", c, None, None, None, None)]["value"]
        item = {"shared_poll_timer": condition["shared_poll_timer"], "ordinal_within_condition": r,
                "condition": condition, "run": value}
        for event in ("rpc", "resource", "cohort", "arrival"):
            item[event] = get(event, "client")
        for event in ("proc", "cpu_bounds", "transport", "poll_policy", "thread_population", "transport_population"):
            item[event] = {side: get(event, side) for side in ("client", "server")}
        item["threads"] = {side: [v for k, v in decoded.items() if k[0] == "thread" and k[1] == c and k[2] == r and k[3] == side] for side in ("client", "server")}
        item["transport_contributors"] = {}
        for n, record in raw:
            if record.get("event") == "transport" and record.get("c") == c and record.get("r") == r:
                fields = list(item["transport"][record["side"]]["value"])
                item["transport_contributors"][record["side"]] = {"values": dict(zip(fields, record["n"])), "source_line": n}
        rpc, resource = item["rpc"]["value"], item["resource"]["value"]
        item["derived"] = {
            "qps": rpc["success"] * 1e9 / rpc["elapsed_ns"],
            "mean_rtt_us": rpc["mean_ns"] / 1000,
            "p99_bucket_upper_us": rpc["p99_ns"] / 1000,
            "max_rtt_ms": rpc["max_ns"] / 1e6,
            "client_cpu_us_per_rpc": (resource["user_cpu_ns"] + resource["system_cpu_ns"]) / rpc["success"] / 1000,
            "client_user_cpu_us_per_rpc": resource["user_cpu_ns"] / rpc["success"] / 1000,
            "client_system_cpu_us_per_rpc": resource["system_cpu_ns"] / rpc["success"] / 1000,
        }
        for side in ("client", "server"):
            threads = item["threads"][side]
            leader = max(threads, key=lambda x: x["value"]["cpu_seconds"])
            transport = item["transport"][side]["value"]
            policy = item["poll_policy"][side]["value"]
            item["derived"][side] = {
                "highest_cpu_thread": leader,
                "other_printed_threads_voluntary_switches": sum(t["value"]["voluntary_ctxt_switches"] for t in threads if t is not leader),
                "highest_cpu_thread_share_of_printed_voluntary_percent": 100 * leader["value"]["voluntary_ctxt_switches"] / sum(t["value"]["voluntary_ctxt_switches"] for t in threads),
                "outer_empty_poll_percent": transport["empty_polls"] / transport["poll_calls"] * 100,
                "send_wrs_per_post_call": transport["send_wrs"] / transport["post_calls"],
                "send_wrs_per_send_cqe": transport["send_wrs"] / transport["send_cqes"],
                "timer_dispatches_per_physical_read_event": transport["poll_timer_dispatches"] / transport["poll_timer_read_events"],
                "timer_lateness_us": transport["poll_timer_wake_late_ns"] / transport["poll_timer_wake_count"] / 1000,
                "requested_timer_us": policy["requested_timer_ns"] / policy["timer_waits"] / 1000,
            }
        runs.append(item)
    runs.sort(key=lambda r: (r["shared_poll_timer"], r["ordinal_within_condition"]))
    ids = [r["run"]["value"]["run_id"] for r in runs]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate run identity across conditions")
    def metric(fn, unit):
        return j.comparison(*[[fn(r) for r in runs if r["shared_poll_timer"] == mode] for mode in (0, 1)], unit)
    summary = {}
    for name in ("qps", "mean_rtt_us", "p99_bucket_upper_us", "max_rtt_ms", "client_cpu_us_per_rpc", "client_user_cpu_us_per_rpc", "client_system_cpu_us_per_rpc"):
        summary[name] = metric(lambda r, n=name: r["derived"][n], "as named; QPS business window, latency cohort, resource approximate business window")
    for name in ("voluntary_context_switches", "involuntary_context_switches", "minor_faults", "major_faults"):
        summary["client_business_" + name] = metric(lambda r, n=name: r["resource"]["value"][n], "count; approximate business resource window")
    for side in ("client", "server"):
        for name in ("voluntary_ctxt_switches", "nonvoluntary_ctxt_switches", "runqueue_wait_ns", "cpu_seconds", "user_cpu_seconds", "system_cpu_seconds"):
            summary[side + "_highest_cpu_thread_" + name] = metric(lambda r, s=side, n=name: r["derived"][s]["highest_cpu_thread"]["value"][n], "as named; per-thread first/last observation, not business window")
        for name in ("other_printed_threads_voluntary_switches", "highest_cpu_thread_share_of_printed_voluntary_percent", "outer_empty_poll_percent", "send_wrs_per_post_call", "send_wrs_per_send_cqe", "timer_dispatches_per_physical_read_event", "timer_lateness_us", "requested_timer_us"):
            summary[side + "_" + name] = metric(lambda r, s=side, n=name: r["derived"][s][n], "same-source ratios; thread or connection lifetime, not business window")
        for name in ("average_cpu_cores", "rss_peak_sampled_bytes", "minor_faults", "major_faults"):
            summary[side + "_process_" + name] = metric(lambda r, s=side, n=name: r["proc"][s]["value"][n], "first/last process observation; may include warmup/drain")
        for name in runs[0]["transport"][side]["value"]:
            summary[side + "_" + name] = metric(lambda r, s=side, n=name: r["transport"][s]["value"][n], "connection lifetime including warmup/drain; not normalized by business successes")
        for name in ("timer_waits", "requested_timer_ns", "turns", "active_poll_calls", "idle_poll_calls", "time_budget_yields", "count_budget_yields"):
            summary[side + "_policy_" + name] = metric(lambda r, s=side, n=name: r["poll_policy"][s]["value"][n], "connection lifetime including warmup/drain")
    original_j = json.loads(J_EVIDENCE.read_text())
    cross = {}
    for name in ("qps", "mean_rtt_us", "p99_bucket_upper_us", "max_rtt_ms", "client_cpu_us_per_rpc", "client_user_cpu_us_per_rpc", "client_system_cpu_us_per_rpc", "client_business_voluntary_context_switches", "client_poll_timer_settime_calls", "client_poll_timer_read_calls", "server_poll_timer_settime_calls", "server_poll_timer_read_calls"):
        cross[name] = {}
        for mode in ("shared_0", "shared_1"):
            old, new = original_j["summary"][name][mode]["median"], summary[name][mode]["median"]
            cross[name][mode] = {"J_median": old, "K_median": new, "observed_change_percent": (new / old - 1) * 100 if old else None}
    def selected(events):
        return [{"source_line": n, **r} for n, r in raw if r.get("event") in events]
    functional = selected({"overview_plan"})
    ends = selected({"end", "focused_end", "overview_end", "next_step_section_end"})
    identity = selected({"identity_group", "identity_end"})
    groups = [r for r in identity if r["event"] == "identity_group"]
    data = source.read_bytes()
    checks = {
        "functional_plans": len(functional),
        "functional_planned": sum(r["planned_runs"] for r in functional),
        "functional_completed": sum(r["run_statuses"].get("completed", 0) for r in functional),
        "functional_transport_valid": sum(r["transport_validation"].get("valid", 0) for r in functional),
        "functional_missing": sum(r["missing_runs"] for r in functional),
        "unique_controls": len(runs), "new_executions": sum(r["planned_runs"] for r in functional) + len(runs),
        "controls_completed": sum(r["run"]["value"]["status"] == "completed" for r in runs),
        "controls_transport_valid": sum(r["run"]["value"]["transport_validation"] == "valid" for r in runs),
        "controls_features_valid": sum(r["run"]["value"]["urma_feature_validation"] == "valid" for r in runs),
        "business_errors_timeouts_cancelled": {field: sum(r["rpc"]["value"][field] for r in runs) for field in ("error", "timeout", "cancelled")},
        "identity_records": next(r["read_host_records"] for r in identity if r["event"] == "identity_end"),
        "identity_binary_groups_by_role": dict(Counter(r["identity"]["role"] for r in groups)),
        "all_continuation_counter_contributors_equal_four": all(r["transport_contributors"][side]["values"]["poll_timer_due_continuations"] == 4 for r in runs for side in ("client", "server")),
        "omitted_threads_by_role": {side: sum(r["thread_population"][side]["value"]["omitted_records"] for r in runs) for side in ("client", "server")},
        "completion_marker_present": "TIMER_CONTINUATION_COMPLETE=/home/bty/fbthrift_diag/timer-continuation-VjWYDVFJ" in source.read_text(),
    }
    return {
        "schema_version": 1, "date": "2026-10-26", "source": str(source.relative_to(ROOT)),
        "source_bytes": len(data), "source_lines": len(data.splitlines()), "source_sha256": hashlib.sha256(data).hexdigest(),
        "scope": "K same-binary shared0/1, three repeats each, SEND64B/C64/K4 fixed10us; terminal evidence only, no target access",
        "checks": checks, "functional": functional, "identity": identity,
        "print_ends": ends, "summary": summary, "runs": runs,
        "cross_version_J_to_K": {"reference": str(J_EVIDENCE.relative_to(ROOT)), "reference_sha256": hashlib.sha256(J_EVIDENCE.read_bytes()).hexdigest(),
            "scope": "Historical observation only. Different binaries/dates, no interleaved old/new shared1 test. Shared0 also changes. Not isolated due-continuation patch gain.", "metrics": cross},
        "limits": [
            "Three observations per mode are not a confidence interval; report ranges and max outlier. Shared1 has one9.887ms maximum, above all independent maxima.",
            "Client resource reads approximate business window; server CPU/RPC unavailable because clock domains not validated identical. Each metric median independent.",
            "Thread windows are sampled first/last lifetimes, not business window. Client owner role inferred from single worker source and highestCPU; no explicit ownerTID row.",
            "Connection counters include warmup/drain and omit later destruction. Not syscall/RPC or business-window rates. Due continuations are actual userspace batches, possibly zero dispatch, not kernel wakes.",
            "No new app spans, PMU, record, BPF, OS or UB-port data. Current log cannot give additive RTT decomposition or CPU microarchitecture/memory bandwidth/IRQ/transport device latency attribution.",
            "Adapter copied bytes0 is no staging proof within counter scope, not no encoding writes or entire-RPC zero allocation/copy.",
            "prefer_hugetlb requested in printed plan; actual arena profile is not printed here. Do not infer actual page mode from requested parameters alone.",
            "Feature/workload validations are saved statuses; this analysis does not independently revalidate hardware or inspect hidden raw files.",
        ],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    rendered = json.dumps(analyze(), indent=2, ensure_ascii=False) + "\n"
    if args.check:
        if OUTPUT.read_text() != rendered:
            raise SystemExit("K evidence differs from reproduced output")
        print("K results reproduced exactly")
    else:
        OUTPUT.write_text(rendered)
        print(OUTPUT.relative_to(ROOT))


if __name__ == "__main__":
    main()
