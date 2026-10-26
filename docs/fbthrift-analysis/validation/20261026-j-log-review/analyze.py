#!/usr/bin/env python3
"""Review terminal evidence without counting reprints as new experiments."""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import statistics

ROOT = Path(__file__).resolve().parents[4]
OLD = ROOT / "tmp_log/20261023/1719-018"
NEW = ROOT / "tmp_log/20261023/1800-019"
REFERENCE = ROOT / "docs/fbthrift-analysis/evidence/20261023-j-briefing.json"
OUTPUT = ROOT / "docs/fbthrift-analysis/evidence/20261026-j-log-review.json"


def records(text):
    result = []
    for number, line in enumerate(text.splitlines(), 1):
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            result.append((number, value))
    return result


def decode(text):
    columns = {}
    unique = {}
    raw = records(text)
    for line, record in raw:
        if record.get("event") == "scope":
            columns = record["columns"]
        event = record.get("event")
        if event not in columns or "v" not in record:
            continue
        if len(record["v"]) != len(columns[event]):
            raise ValueError(f"column count mismatch at line {line}")
        value = dict(zip(columns[event], record["v"]))
        key = (event, record.get("c"), record.get("r"), record.get("side"),
               value.get("identity"), value.get("window_index"))
        if key in unique:
            if unique[key]["value"] != value:
                raise ValueError(f"conflicting reprint at line {line}: {key}")
            unique[key]["source_lines"].append(line)
        else:
            unique[key] = {"value": value, "source_lines": [line]}
    return raw, unique


def describe(values):
    return {"values": values, "median": statistics.median(values),
            "min": min(values), "max": max(values)}


def comparison(zero, one, unit):
    result = {"shared_0": describe(zero), "shared_1": describe(one), "unit": unit}
    base = result["shared_0"]["median"]
    result["change_percent"] = (result["shared_1"]["median"] / base - 1) * 100 if base else None
    return result


def analyze(old_path=OLD, new_path=NEW, reference_path=REFERENCE):
    old, new = old_path.read_text(), new_path.read_text()
    old_records, old_decoded = decode(old)
    new_records, decoded = decode(new)
    reference = json.loads(reference_path.read_text())
    suffix = new[len(old):] if new.startswith(old) else None
    runs = []
    for key, value in sorted(decoded.items(), key=lambda item: str(item[0])):
        if key[0] != "run":
            continue
        _, condition_index, replicate, _, _, _ = key
        def get(event, side=None):
            matches = [v for k, v in decoded.items()
                       if k[0] == event and k[1] == condition_index
                       and k[2] == replicate and k[3] == side]
            if len(matches) != 1:
                raise ValueError(f"expected one {event}/{side}, got {len(matches)}")
            return matches[0]
        condition = decoded[("condition", condition_index, None, None, None, None)]["value"]
        run = {"shared_poll_timer": condition["shared_poll_timer"],
               "replicate": replicate, "run": value, "condition": condition}
        for event in ("rpc", "resource"):
            run[event] = get(event, "client")
        for event in ("proc", "transport", "poll_policy", "thread_population"):
            run[event] = {side: get(event, side) for side in ("client", "server")}
        run["threads"] = {side: [v for k, v in decoded.items()
                                 if k[0] == "thread" and k[1] == condition_index
                                 and k[2] == replicate and k[3] == side]
                          for side in ("client", "server")}
        rpc, resource = run["rpc"]["value"], run["resource"]["value"]
        run["derived"] = {
            "qps_recomputed": rpc["success"] * 1e9 / rpc["elapsed_ns"],
            "cpu_us_per_rpc": (resource["user_cpu_ns"] + resource["system_cpu_ns"]) / rpc["success"] / 1000,
            "user_cpu_us_per_rpc": resource["user_cpu_ns"] / rpc["success"] / 1000,
            "system_cpu_us_per_rpc": resource["system_cpu_ns"] / rpc["success"] / 1000,
        }
        for side in ("client", "server"):
            threads = run["threads"][side]
            leader = max(threads, key=lambda t: t["value"]["cpu_seconds"])
            t = leader["value"]
            remaining = [x["value"] for x in threads if x is not leader]
            transport = run["transport"][side]["value"]
            run["derived"][side] = {
                "highest_cpu_thread": leader,
                "other_printed_threads_voluntary_switches": sum(x["voluntary_ctxt_switches"] for x in remaining),
                "highest_cpu_thread_share_of_printed_voluntary_percent": 100 * t["voluntary_ctxt_switches"] / sum(x["value"]["voluntary_ctxt_switches"] for x in threads),
                "outer_empty_poll_percent": transport["empty_polls"] / transport["poll_calls"] * 100,
                "send_wrs_per_post_call": transport["send_wrs"] / transport["post_calls"],
                "send_wrs_per_send_cqe": transport["send_wrs"] / transport["send_cqes"],
                "timer_dispatches_per_physical_read_event": transport["poll_timer_dispatches"] / transport["poll_timer_read_events"],
            }
        prior = next(r for r in reference["runs"] if r["run"]["run_id"] == value["value"]["run_id"])
        assert prior["condition"] == condition
        for event in ("rpc", "resource"):
            assert prior[event]["client"]["value"] == run[event]["value"]
        for event in ("proc", "transport", "poll_policy"):
            for side in ("client", "server"):
                assert prior[event][side]["value"] == run[event][side]["value"]
        runs.append(run)

    def metric(accessor, unit):
        return comparison(*[[accessor(r) for r in runs if r["shared_poll_timer"] == mode]
                            for mode in (0, 1)], unit)
    summary = {
        "qps": metric(lambda r: r["derived"]["qps_recomputed"], "successful RPC/s; 15 s business window"),
        "mean_rtt_us": metric(lambda r: r["rpc"]["value"]["mean_ns"] / 1000, "us; request cohort including drain"),
        "p99_bucket_upper_us": metric(lambda r: r["rpc"]["value"]["p99_ns"] / 1000, "us; histogram bucket upper bound"),
        "max_rtt_ms": metric(lambda r: r["rpc"]["value"]["max_ns"] / 1e6, "ms; each run maximum"),
    }
    for name in ("cpu_us_per_rpc", "user_cpu_us_per_rpc", "system_cpu_us_per_rpc"):
        summary["client_" + name] = metric(lambda r, name=name: r["derived"][name], "us/RPC; approximate business resource window")
    for name in ("voluntary_context_switches", "involuntary_context_switches", "minor_faults", "major_faults"):
        summary["client_business_" + name] = metric(lambda r, name=name: r["resource"]["value"][name], "count; approximate business resource window")
    for side in ("client", "server"):
        for name in ("voluntary_ctxt_switches", "nonvoluntary_ctxt_switches", "runqueue_wait_ns", "cpu_seconds"):
            summary[side + "_highest_cpu_thread_" + name] = metric(
                lambda r, s=side, n=name: r["derived"][s]["highest_cpu_thread"]["value"][n],
                "ns" if name.endswith("_ns") else "seconds" if name.endswith("seconds") else "count; per-thread first/last observation, not business window")
        for name in ("other_printed_threads_voluntary_switches", "highest_cpu_thread_share_of_printed_voluntary_percent", "outer_empty_poll_percent", "send_wrs_per_post_call", "send_wrs_per_send_cqe", "timer_dispatches_per_physical_read_event"):
            summary[side + "_" + name] = metric(lambda r, s=side, n=name: r["derived"][s][n], "same-source counters; thread or connection lifetime, not business window")
        for name in ("average_cpu_cores", "rss_peak_sampled_bytes", "minor_faults", "major_faults"):
            summary[side + "_process_" + name] = metric(lambda r, s=side, n=name: r["proc"][s]["value"][n], "first/last process observation; may include warmup/drain")
        for name in ("poll_timer_settime_calls", "poll_timer_read_calls", "poll_timer_dispatches", "poll_timer_stale_wakeups", "copied_tx_bytes", "copied_rx_bytes", "pool_misses", "remote_credit_stalls", "registration_calls", "protocol_errors", "uncertain_posts"):
            summary[side + "_" + name] = metric(lambda r, s=side, n=name: r["transport"][s]["value"][n], "connection lifetime; not divided by business RPCs")

    identities = [{"source_line": n, **r} for n, r in new_records if r.get("event") in ("identity_group", "identity_end")]
    ends = [{"source_line": n, **r} for n, r in new_records if r.get("event") in ("end", "focused_end")]
    def file_info(path):
        data = path.read_bytes()
        return {"path": str(path.relative_to(ROOT)), "bytes": len(data),
                "lines": len(data.splitlines()), "sha256": hashlib.sha256(data).hexdigest()}
    return {
        "schema_version": 1, "review_date": "2026-10-26", "measurement_date": "2026-10-23",
        "sources": [file_info(old_path), file_info(new_path), file_info(reference_path)],
        "duplicate_review": {
            "old_file_is_exact_byte_prefix": new.startswith(old), "added_text": suffix,
            "json_records_identical": [r for _, r in old_records] == [r for _, r in new_records],
            "decoded_measurements_identical": old_decoded == decoded,
            "json_record_count": len(new_records), "unique_control_runs": len(runs),
            "new_experiments": 0 if old_decoded == decoded else None,
            "reference_run_values_match": True,
        },
        "identity": identities, "printing_ends": ends,
        "summary": summary, "runs": runs,
        "interpretation": [
            "1800-019 repeats J; it cannot increase the repeat count or confidence interval.",
            "Client thread inventory is complete. Almost all client voluntary switching is in the highest-CPU unnamed fbthrift_transp thread. Source suggests the single EventBase worker, but the terminal contains no explicit owner-TID mapping.",
            "Server ThriftIO0 independently shows more voluntary switches; this is not evidence that every worker thread increases switching.",
            "Runqueue time and nonvoluntary switches do not show CPU-preemption saturation. They do not identify a blocking syscall or lock.",
            "Fewer physical timer reads but more voluntary switches is plausible: one EventBase iteration can consume several ready independent timer FDs. A timer read is not a blocking episode. No printed epoll call/return or off-CPU stack proves the exact mechanism.",
            "Same-source transport ratios describe batching, polling, and coalescing. They are not syscall/RPC or business-window rates.",
            "No new app spans, PMU, profile, BPF, OS, UB port counters, memory bandwidth, or exact post-to-CQE time. RTT cannot be decomposed additively or attributed wholly to a network delay.",
        ],
        "limits": {
            "server_omitted_thread_records": sum(r["thread_population"]["server"]["value"]["omitted_records"] for r in runs),
            "client_omitted_thread_records": sum(r["thread_population"]["client"]["value"]["omitted_records"] for r in runs),
            "thread_window": "first/last per-thread observation; edges may be unsampled, not process resource or transport window",
            "server_cpu_per_rpc": "not computed; client/server monotonic clock domains not validated identical",
            "zero_staging": "adapter copied bytes only; normal encoding and object construction remain",
            "major_faults_zero": "does not establish absence of all memory pressure or bandwidth bottlenecks",
        },
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    rendered = json.dumps(analyze(), indent=2, ensure_ascii=False) + "\n"
    if args.check:
        if OUTPUT.read_text() != rendered:
            raise SystemExit("saved evidence differs from reproduced output")
        print("J log review evidence reproduced exactly")
    else:
        OUTPUT.write_text(rendered)
        print(OUTPUT.relative_to(ROOT))


if __name__ == "__main__":
    main()
