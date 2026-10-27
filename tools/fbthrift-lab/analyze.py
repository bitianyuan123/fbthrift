#!/usr/bin/env python3
"""Analyze successful-RPC windows and mergeable latency histograms."""
from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from pathlib import Path

from collect import dump_json, key_values


def measurement_signature(execution):
    """Derive collection identity from the executed plan, not case labels.

    Missing legacy metadata stays unknown. In particular an old artifact
    without sampling flags is not evidence of an uninstrumented baseline.
    """
    plan = execution.get("effective_plan")
    if not isinstance(plan, dict):
        plan = {}
    profile = plan.get("profile", {"mode": "none"})
    mode = profile.get("mode", "none") if isinstance(profile, dict) else "unknown"
    variables = {}
    for source in (plan.get("variables"), execution.get("parameters")):
        if isinstance(source, dict):
            variables.update(source)
    application = {}
    for role, names in (
            ("server", ("enable_observer", "sample_every", "profile_every", "scheduler_sample_every",
                        "profile_contexts", "profile_records", "observer_records")),
            ("client", ("sample_every", "max_samples"))):
        flags = dict.fromkeys(names)
        endpoint = plan.get(role, {})
        argv = endpoint.get("argv", []) if isinstance(endpoint, dict) else []
        if not isinstance(argv, list):
            argv = []
        for index, arg in enumerate(argv):
            if not isinstance(arg, str) or not arg.startswith("--"):
                continue
            name, separator, value = arg[2:].partition("=")
            negated = name == "noenable_observer"
            if negated:
                name = "enable_observer"
            if name not in names:
                continue
            if not separator:
                value = argv[index + 1] if index + 1 < len(argv) else None
                if value is None or isinstance(value, str) and value.startswith("--"):
                    value = "true" if name == "enable_observer" else None
            try:
                value = value.format_map(variables)
                if name == "enable_observer":
                    flags[name] = {"true": True, "false": False, "1": True, "0": False,
                                   "t": True, "f": False, "yes": True, "no": False}[value.lower()]
                    if negated:
                        flags[name] = not flags[name]
                else:
                    rate = int(value)
                    flags[name] = rate if rate >= 0 else None
            except (AttributeError, KeyError, TypeError, ValueError):
                flags[name] = None
        application[role] = flags
    values = [application["server"][name] for name in (
        "enable_observer", "sample_every", "profile_every", "scheduler_sample_every")]
    values.append(application["client"]["sample_every"])
    if mode in ("perf-stat", "perf-record", "bpf-syscalls", "bpf-offcpu"):
        layer = mode
    elif mode != "none":
        layer = "unknown"
    elif any(value is not None and value > 0 for value in values):
        layer = "app"
    elif all(value is not None for value in values):
        layer = "baseline"
    else:
        layer = "unknown"
    return {"layer": layer, "profile": profile, "application": application,
            "collector": plan.get("collector"),
            "workload_window": {key: plan.get(key) for key in ("warmup_ms", "duration_ms")}}


def read_jsonl(path):
    records, errors = [], []
    if not Path(path).exists():
        return [], [{"status": "not_collected", "path": str(path)}]
    with Path(path).open(errors="replace") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
                if not isinstance(record, dict):
                    raise ValueError("record must be an object")
                records.append(record)
            except (json.JSONDecodeError, ValueError) as exc:
                errors.append({"line": line_number, "status": "parse_error", "error": str(exc)})
    return records, errors


def histogram_summary(histogram):
    if not isinstance(histogram, dict):
        return {"status": "not_collected"}
    try:
        buckets = histogram["buckets"]
        bounds = [int(bucket["upper_bound"]) for bucket in buckets]
        counts = [int(bucket["count"]) for bucket in buckets]
        if any(n < 0 for n in counts) or bounds != sorted(set(bounds)):
            raise ValueError("histogram counts must be nonnegative and bounds strictly increasing")
        count = int(histogram["count"])
        if count != sum(counts):
            raise ValueError("histogram count differs from sum of buckets")
        if count == 0:
            return {"status": "empty", "count": 0}
        result = {"status": "valid", "count": count,
                  "quantile_definition": "nearest-rank bucket upper bound; not exact latency"}
        for name, quantile in (("p50_ns", 0.5), ("p90_ns", 0.9), ("p99_ns", 0.99), ("p999_ns", 0.999)):
            rank, cumulative = max(1, math.ceil(count * quantile)), 0
            for bound, n in zip(bounds, counts):
                cumulative += n
                if cumulative >= rank:
                    result[name] = bound
                    break
        for name in ("sum", "min", "max"):
            if name in histogram:
                result[name + "_ns"] = histogram[name]
        if "sum" in histogram:
            result["mean_ns"] = histogram["sum"] / count
        result["p999_tail_observations"] = count / 1000
        return result
    except (KeyError, TypeError, ValueError) as exc:
        return {"status": "invalid_histogram", "error": str(exc)}


def merge_histograms(histograms):
    if not histograms:
        return {"status": "not_collected"}
    first = histograms[0]
    schemes = {histogram.get("bucket_scheme") for histogram in histograms}
    if len(schemes) != 1:
        return {"status": "incompatible_histograms", "error": "bucket schemes differ"}
    sparse = schemes == {"log2_64_subbuckets_ns"}
    if sparse:
        allowed = {i if i < 64 else ((65 + i % 64) << (i // 64 - 1)) - 1
                   for i in range(64 * 59)}
        bounds = sorted({b["upper_bound"] for h in histograms for b in h.get("buckets", [])})
        if not set(bounds) <= allowed:
            return {"status": "invalid_histogram", "error": "bucket bound is not part of declared log2_64 scheme"}
    else:
        bounds = [b["upper_bound"] for b in first.get("buckets", [])]
        if not bounds:
            return {"status": "invalid_histogram", "error": "no known bucket layout"}
    merged = {"count": 0, "sum": 0, "buckets": [{"upper_bound": b, "count": 0} for b in bounds]}
    by_bound = {b["upper_bound"]: b for b in merged["buckets"]}
    if sparse:
        merged["bucket_scheme"] = "log2_64_subbuckets_ns"
    extrema_min, extrema_max = [], []
    have_sum = True
    for histogram in histograms:
        if histogram_summary(histogram)["status"] not in ("valid", "empty"):
            return {"status": "invalid_histogram", "error": "an input histogram is invalid"}
        if not sparse and [b["upper_bound"] for b in histogram["buckets"]] != bounds:
            return {"status": "incompatible_histograms", "error": "bucket layouts differ; no percentile averaging"}
        merged["count"] += histogram["count"]
        if "sum" not in histogram:
            have_sum = False
        else:
            merged["sum"] += histogram["sum"]
        for source in histogram["buckets"]:
            by_bound[source["upper_bound"]]["count"] += source["count"]
        if histogram["count"]:
            if "min" in histogram:
                extrema_min.append(histogram["min"])
            if "max" in histogram:
                extrema_max.append(histogram["max"])
    if not have_sum:
        del merged["sum"]
    if extrema_min:
        merged["min"] = min(extrema_min)
    if extrema_max:
        merged["max"] = max(extrema_max)
    return {"status": "valid", "histogram": merged, "summary": histogram_summary(merged)}


def completion_window(summary):
    """Require a named completion window: cohort successes include drain."""
    window = summary.get("window", summary.get("completion_window"))
    if not isinstance(window, dict):
        return {"status": "not_collected", "reason": "no explicit completion window; cohort is not throughput"}
    elapsed = window.get("elapsed_ns")
    if elapsed is None and "begin_ns" in window and "end_ns" in window:
        elapsed = window["end_ns"] - window["begin_ns"]
    if not isinstance(elapsed, (int, float)) or elapsed <= 0:
        return {"status": "invalid_window", "reason": "elapsed_ns must be positive"}
    success = window.get("success")
    if not isinstance(success, int) or success < 0:
        return {"status": "invalid_window", "reason": "successful RPC count is missing"}
    return {"status": "valid", **window, "elapsed_ns": elapsed,
            "successful_rpc_per_second": success * 1e9 / elapsed,
            "unit": "successful unary RPC", "population": "completions inside measure window"}


def resource_window(summary, window):
    resource = summary.get("resource_window")
    if not isinstance(resource, dict):
        return {"status": "not_collected"}
    result = {"status": "valid", **resource}
    if window.get("status") != "valid":
        result["normalization_status"] = "no_valid_completion_window"
        return result
    begin = resource.get("begin_monotonic_ns")
    end = resource.get("end_monotonic_ns")
    result["begin_offset_from_application_window_ns"] = begin - window["begin_ns"] if isinstance(begin, int) else None
    result["end_offset_from_application_window_ns"] = end - window["end_ns"] if isinstance(end, int) else None
    if all(isinstance(resource.get(key), int) for key in ("user_cpu_ns", "system_cpu_ns")):
        cpu = resource["user_cpu_ns"] + resource["system_cpu_ns"]
        result["cpu_seconds_per_successful_rpc"] = cpu / 1e9 / window["success"] if window["success"] else None
        result["normalization_status"] = "approximate_window; inspect begin/end offsets and read duration"
    else:
        result["normalization_status"] = "cpu_not_collected"
    return result


def summarize_spans(records):
    stages = defaultdict(list)
    errors = []
    for record in records:
        if record.get("record_type") != "span":
            continue
        begin, end = record.get("begin_ns"), record.get("end_ns")
        if not isinstance(begin, int) or not isinstance(end, int) or end < begin:
            errors.append({"status": "invalid_span", "span_id": record.get("span_id")})
            continue
        if not record.get("clock_source") or not record.get("process_incarnation_id"):
            errors.append({"status": "unidentified_clock_or_process", "span_id": record.get("span_id")})
            continue
        stages[record.get("stage", "unnamed")].append(end - begin)
    output = {}
    for name, samples in stages.items():
        ordered = sorted(samples)
        output[name] = {"count": len(samples), "mean_ns": sum(samples) / len(samples),
                        "p50_ns": ordered[math.ceil(0.5 * len(samples)) - 1],
                        "p99_ns": ordered[math.ceil(0.99 * len(samples)) - 1],
                        "interpretation": "sampled inclusive wall time; do not sum with other stages"}
    return {"stages": output, "errors": errors,
            "end_to_end_stage_sum": {"status": "not_computed", "reason": "spans may overlap or nest"}}


def request_sample_summary(records):
    latency, lag = [], []
    invalid = 0
    for item in records:
        if item.get("record_type") != "request":
            continue
        begin, end, scheduled = item.get("start_ns"), item.get("end_ns"), item.get("scheduled_ns")
        if not isinstance(begin, int) or not isinstance(end, int) or end < begin:
            invalid += 1
            continue
        if item.get("status") == "success":
            latency.append(end - begin)
        if isinstance(scheduled, int) and begin >= scheduled:
            lag.append(begin - scheduled)
    def summarize(values):
        if not values:
            return {"status": "not_collected"}
        values.sort()
        return {"status": "valid", "count": len(values), "mean_ns": sum(values) / len(values),
                "p99_ns": values[math.ceil(0.99 * len(values)) - 1], "max_ns": values[-1],
                "population": "emitted samples; not all requests"}
    return {"successful_latency": summarize(latency), "generator_lag": summarize(lag),
            "invalid_samples": invalid}


def application_profiles(records):
    """Keep sampling populations and inclusive intervals separate."""
    output = {"processor": [], "executor": [], "eventbase": [], "transport": [],
              "scheduler_coverage": [], "transport_coverage": [], "sample_counts": {}}
    samples = defaultdict(int)
    for record in records:
        kind = record.get("record_type")
        if kind in ("processor_sample", "executor_sample"):
            samples[kind] += 1
        if kind == "processor_summary":
            output["processor"].append({
                "raw_summary": record,
                "stages": {name: histogram_summary(histogram)
                           for name, histogram in record.get("stages_ns", {}).items()},
                "interpretation": "sampled server lifetime wall intervals; pre_write excludes size pass and first buffer allocation"})
        elif kind == "executor_summary":
            output["executor"].append({
                "raw_summary": record, "wait": histogram_summary(record.get("wait_ns")),
                "run_wall": histogram_summary(record.get("run_wall_ns")),
                "interpretation": "sampled tasks, not RPCs; run_wall includes descheduling and excludes async continuations"})
        elif kind == "eventbase_summary":
            output["eventbase"].append({
                "raw_summary": record, "busy_wall": histogram_summary(record.get("busy_wall_ns")),
                "idle_wall": histogram_summary(record.get("idle_wall_ns")),
                "input_resolution_ns": record.get("input_resolution_ns"),
                "interpretation": "sampled event loop iterations; wall time is not CPU time"})
        elif kind == "transport_summary":
            output["transport"].append({
                "raw_summary": record,
                "normalization": "none; connection lifetime counters include warmup and drain",
                "copy_scope": "transport copy counters exclude codec, metadata, application and kernel copies"})
        elif kind == "scheduler_coverage":
            output["scheduler_coverage"].append(record)
        elif kind == "transport_coverage":
            output["transport_coverage"].append(record)
    output["sample_counts"] = dict(samples)
    from stage_evidence import server_summary
    output['server_local_stages'] = server_summary(records)
    output["stage_sum"] = {
        "status": "not_computed",
        "reason": "processor, executor and request observers sample independently; intervals may overlap"}
    return output


def validate_transports(client_records, server_records, expected):
    clients = [r for r in client_records if r.get("record_type") == "summary" and r.get("phase") == "measure"]
    servers = [r for r in server_records if r.get("record_type") == "server_summary"]
    if expected is None and clients:
        expected = clients[0].get("transport")
    if expected not in ("tcp", "urma"):
        return {"status": "unverified", "reason": "no identifiable expected transport"}
    errors = []
    missing = []
    if not clients:
        missing.append("client measure summary missing")
    if not servers:
        missing.append("server summary missing")
    for record in clients:
        if "transport" not in record:
            missing.append("client transport missing")
        elif record["transport"] != expected:
            errors.append("client measured transport differs from expected")
    for record in servers:
        observed = record.get("observed_transports", {})
        if "transport" not in record:
            missing.append("server transport missing")
        elif record["transport"] != expected:
            errors.append("server observed transport differs from expected")
        if not observed:
            missing.append("server observed_transports missing")
        elif observed.get(expected, 0) <= 0:
            errors.append("server has no positive observed count for expected transport")
        if any(count != 0 for name, count in observed.items() if name != expected):
            errors.append("server observed another transport")
    return {"status": "invalid" if errors else ("unverified" if missing else "valid"),
            "expected": expected, "errors": errors, "missing_evidence": missing}


ARENA_FIELDS = ("memory_mode", "arena_logical_bytes", "arena_mapped_bytes", "hugepage_bytes")


def arena_profiles(records, *, count_connections=False):
    """Allocation profiles, not a sum: several connections can share one pool."""
    profiles = defaultdict(int)
    for record in records:
        if all(key in record for key in ARENA_FIELDS):
            profiles[json.dumps({key: record[key] for key in ARENA_FIELDS}, sort_keys=True)] += 1
    return [{**json.loads(value), **({"connection_summary_records": profiles[value]}
                                    if count_connections else {})}
            for value in sorted(profiles)]


def validate_arena_memory(record, requirements, label):
    errors, missing = [], []
    requested = requirements.get("memory_mode")
    if requested is None:
        return errors, missing
    if requested not in ("system", "hugetlb", "prefer_hugetlb"):
        return [label + ": invalid requested memory_mode"], missing
    try:
        page_request = requirements.get("hugepage_bytes", 0)
        if isinstance(page_request, str):
            page_request = int(page_request)
        if (type(page_request) is not int or page_request < 0 or page_request > (1 << 62) or
                (page_request and (page_request < 4096 or page_request & (page_request - 1))) or
                (requested == "system" and page_request != 0)):
            raise ValueError()
    except (ValueError, TypeError):
        return [label + ": invalid requested hugepage_bytes"], missing
    fields = (*ARENA_FIELDS, "requested_memory_mode", "requested_hugepage_bytes",
              "memory_fallback_reason", "memory_fallback_errno")
    missing = [label + ": " + key for key in fields if key not in record]
    if missing:
        return errors, missing
    if record["requested_memory_mode"] != requested:
        errors.append(label + ": requested_memory_mode differs from plan")
    if type(record["requested_hugepage_bytes"]) is not int or record["requested_hugepage_bytes"] != page_request:
        errors.append(label + ": requested_hugepage_bytes differs from plan")
    actual = record["memory_mode"]
    logical, mapped, page = (record[key] for key in ARENA_FIELDS[1:])
    if any(type(value) is not int for value in (logical, mapped, page)) or logical <= 0 or mapped < logical:
        errors.append(label + ": invalid arena size evidence")
    elif actual == "hugetlb":
        if page < 4096 or page & (page - 1):
            errors.append(label + ": invalid actual hugepage size")
        elif mapped != ((logical + page - 1) // page) * page:
            errors.append(label + ": hugepage mapped bytes are not the rounded logical arena")
        if page_request and page != page_request:
            errors.append(label + ": actual hugepage size differs from requested size")
    elif actual == "system":
        if page != 0 or mapped != logical:
            errors.append(label + ": system allocation has inconsistent mapped size or hugepage size")
    else:
        errors.append(label + ": unknown actual memory_mode")
    if requested != "prefer_hugetlb" and actual != requested:
        errors.append(label + ": actual memory_mode differs from required mode")
    reason, error = record["memory_fallback_reason"], record["memory_fallback_errno"]
    if type(error) is not int or error < 0:
        errors.append(label + ": invalid fallback errno evidence")
    if requested == "prefer_hugetlb" and actual == "system":
        if not isinstance(reason, str) or not reason.strip():
            missing.append(label + ": system fallback requires a recorded reason")
    elif reason not in (None, "") or error != 0:
        errors.append(label + ": fallback evidence conflicts with actual allocation")
    return errors, missing


def validate_urma_features(client_records, server_records, expected, requirements):
    """Validate observed v2 behavior; configuration alone is not evidence."""
    if expected != "urma" or not requirements:
        return {"status": "not_requested"}
    errors, missing = [], []
    evidence = {}
    if requirements.get("transfer_mode") in ("write_imm", "read"):
        summaries = [r for r in client_records
                     if r.get("record_type") == "summary" and r.get("phase") == "measure"]
        if not summaries:
            missing.append("client: no measured summary with graceful shutdown evidence")
        for record in summaries:
            shutdown = record.get("transport_shutdown", {})
            if not all(key in shutdown for key in ("attempt", "success", "timeout", "unavailable", "error")):
                missing.append("client: incomplete graceful shutdown evidence")
            elif (shutdown["attempt"] <= 0 or shutdown["success"] != shutdown["attempt"]
                  or any(shutdown[key] for key in ("timeout", "unavailable", "error"))):
                errors.append("client: bulk transport did not shut down gracefully")
    expected_fields = {
        "transfer_mode": "transfer_mode", "poll_mode": "poll_mode",
        "idle_fallback": "poll_idle_fallback", "strict_zero_copy": "strict_zero_copy",
    }
    for role, records in (("client", client_records), ("server", server_records)):
        summaries = [r for r in records if r.get("record_type") == "transport_summary"
                     and r.get("transport") == "urma"]
        if not summaries:
            missing.append(role + ": no URMA connection summary")
        if role == "server":
            coverage = [r for r in records if r.get("record_type") == "transport_coverage"]
            if not coverage or not all(r.get("complete") is True for r in coverage):
                missing.append("server: complete transport coverage required")
        totals = {}
        for index, record in enumerate(summaries):
            label = f"{role}[{index}]"
            memory_errors, memory_missing = validate_arena_memory(record, requirements, label)
            errors.extend(memory_errors)
            missing.extend(memory_missing)
            if record.get("available") is False:
                missing.append(label + ": transport unavailable")
            if 'send_gather_parts' in requirements:
                requested = requirements['send_gather_parts']
                observed = record.get('send_gather_parts')
                if str(requested) not in tuple(map(str, range(1, 13))):
                    errors.append(label + ': invalid requested send_gather_parts')
                elif type(observed) is not int:
                    missing.append(label + ': send_gather_parts')
                elif observed != int(requested):
                    errors.append(label + ': send_gather_parts differs from requested mode')
            for requirement, field in expected_fields.items():
                if requirement not in requirements:
                    continue
                if field not in record:
                    missing.append(label + ": " + field)
                elif record[field] != requirements[requirement]:
                    errors.append(label + ": " + field + " differs from requested mode")
            for field in ('active_spin_ns', 'min_spin_ns', 'polls_per_turn', 'poll_turn_ns'):
                if field not in requirements:
                    continue
                expected_integer = requirements[field]
                if type(expected_integer) not in (int, str) or not str(expected_integer).isdigit() or int(expected_integer) <= 0:
                    errors.append(label + ': invalid requested ' + field)
                elif type(record.get(field)) is not int:
                    missing.append(label + ': ' + field)
                elif record[field] != int(expected_integer):
                    errors.append(label + ': ' + field + ' differs from requested mode')
            if 'shared_timer_dispatch_limit_by_role' in requirements:
                limits = requirements['shared_timer_dispatch_limit_by_role']
                requested = limits.get(role) if isinstance(limits, dict) else None
                observed = record.get('shared_timer_dispatch_limit')
                if type(requested) not in (int, str) or str(requested) not in tuple(map(str, range(1, 17))):
                    errors.append(label + ': invalid requested shared_timer_dispatch_limit')
                elif type(observed) is not int:
                    missing.append(label + ': shared_timer_dispatch_limit')
                elif observed != int(requested):
                    errors.append(label + ': shared_timer_dispatch_limit differs from requested role')
            for field in ('shared_poll_timer', 'callback_batch_writes', 'yield_after_rx'):
                if field not in requirements:
                    continue
                expected_boolean = requirements[field]
                if type(expected_boolean) not in (bool, int, str) or str(expected_boolean).lower() not in ("0", "1", "false", "true"):
                    errors.append(label + ": invalid requested " + field)
                elif field not in record:
                    missing.append(label + ": " + field)
                elif type(record[field]) not in (bool, int) or record[field] not in (0, 1):
                    errors.append(label + ": invalid observed " + field)
                elif bool(record[field]) != (str(expected_boolean).lower() in ("1", "true")):
                    errors.append(label + ": " + field + " differs from requested mode")
            if 'yield_after_rx' in requirements:
                # A zero count is valid: RX can finish at an existing budget yield.
                # Missing counters are unknown, not proof that the mechanism ran.
                if 'rx_progress_yields' not in record:
                    missing.append(label + ': rx_progress_yields')
                elif type(record['rx_progress_yields']) is not int or record['rx_progress_yields'] < 0:
                    errors.append(label + ': invalid observed rx_progress_yields')
                elif (type(record.get('yield_after_rx')) in (bool, int)
                      and record['yield_after_rx'] == 0 and record['rx_progress_yields']):
                    errors.append(label + ': rx_progress_yields must be zero when yield_after_rx is disabled')
            zero_fields = ["uncertain_posts", "protocol_errors", "write_errors"]
            if requirements.get("strict_zero_copy"):
                zero_fields += ["copied_tx_bytes", "copied_rx_bytes"]
            if requirements.get("poll_mode") == "busy" or (
                    requirements.get("poll_mode") == "adaptive" and
                    requirements.get("idle_fallback") == "timer"):
                zero_fields.append("cq_arm_calls")
            for field in zero_fields:
                if field not in record:
                    missing.append(label + ": " + field)
                elif record[field] != 0:
                    errors.append(label + ": " + field + " must be zero")
            operation = {"write_imm": "write_wrs", "read": "read_wrs"}.get(
                requirements.get("transfer_mode"))
            if operation:
                if operation not in record:
                    missing.append(label + ": " + operation)
                elif record[operation] <= 0:
                    errors.append(label + ": no observed " + operation)
            for field in ("send_wrs", "signaled_wrs", "send_cqes", "batch_posts",
                          "write_wrs", "read_wrs", "control_wrs",
                          "cq_arm_calls", "cq_event_calls"):
                if isinstance(record.get(field), (int, float)):
                    totals[field] = totals.get(field, 0) + record[field]
        wrs = totals.get("send_wrs", 0)
        evidence[role] = {
            "connections": len(summaries), "counters": totals,
            "arena_memory_profiles": arena_profiles(summaries),
            "memory_fallback_connections": sum(
                r.get("requested_memory_mode") == "prefer_hugetlb" and r.get("memory_mode") == "system"
                for r in summaries),
            "memory_fallback_reasons": sorted({r["memory_fallback_reason"] for r in summaries
                if isinstance(r.get("memory_fallback_reason"), str) and r["memory_fallback_reason"]}),
            "arena_scope": "actual allocation profiles; shared pool arenas must not be summed per connection",
            "cqes_per_tx_wr": totals.get("send_cqes", 0) / wrs if wrs else None,
            "tx_wrs_per_batch_post": wrs / totals["batch_posts"]
            if totals.get("batch_posts") else None,
        }
    memory_requested = "memory_mode" in requirements
    known_memory = memory_requested and not errors and not missing and all(
        evidence[role]["arena_memory_profiles"] for role in ("client", "server"))
    all_huge = known_memory and all(profile["memory_mode"] == "hugetlb"
        for role in ("client", "server") for profile in evidence[role]["arena_memory_profiles"])
    return {
        "status": "invalid" if errors else ("unverified" if missing else "valid"),
        "requirements": requirements, "errors": errors, "missing_evidence": missing,
        "observed": evidence,
        "hugetlb_evidence": {
            "status": "not_requested" if not memory_requested else "unverified" if not known_memory
                      else "all_connections_hugetlb" if all_huge else "system_or_mixed",
            "scope": "registered arena allocations only; prefer_hugetlb fallback is not hugepage performance evidence",
        },
        "scope": "connection lifetime; not a hardware benchmark or proof of no codec/application allocation",
    }


def proc_deltas(records):
    by_role = defaultdict(list)
    for snapshot in records:
        for role, process in snapshot.get("processes", {}).items():
            if process.get("record_type") == "proc_snapshot" and process["files"]["stat"].get("values"):
                by_role[role].append(process)
    results = {}
    for role, samples in by_role.items():
        first, last = samples[0], samples[-1]
        a = first["files"]["stat"]["values"]
        b = last["files"]["stat"]["values"]
        if a["start_ticks"] != b["start_ticks"]:
            results[role] = {"status": "process_identity_changed"}
            continue
        elapsed = (last["monotonic_begin_ns"] - first["monotonic_begin_ns"]) / 1e9
        if elapsed <= 0:
            results[role] = {"status": "insufficient_samples"}
            continue
        ticks = first["clock_ticks_per_second"]
        user = (b["user_ticks"] - a["user_ticks"]) / ticks
        system = (b["system_ticks"] - a["system_ticks"]) / ticks
        data = {
            "status": "valid", "elapsed_seconds": elapsed, "user_cpu_seconds": user,
            "system_cpu_seconds": system, "average_cpu_cores": (user + system) / elapsed,
            "minor_faults": b["minor_faults"] - a["minor_faults"],
            "major_faults": b["major_faults"] - a["major_faults"],
            "rss_peak_sampled_bytes": max(s["files"]["stat"]["values"]["resident_pages"] * s["page_size"] for s in samples),
            "window": "first_to_last_proc_snapshot; may_include_warmup_and_drain",
            "cpu_seconds_per_successful_rpc": {
                "status": "not_computed", "reason": "proc and application measurement windows are not identical"},
            "threads": {},
        }
        # Group by TID + start_ticks; a TID may be reused even within one process.
        threads = defaultdict(list)
        for sample in samples:
            for tid, thread in sample.get("threads", {}).items():
                values = thread.get("stat", {}).get("values")
                if values:
                    threads[(tid, values["start_ticks"])].append(thread)
        for (tid, start_ticks), observations in threads.items():
            if len(observations) < 2:
                continue
            before, after = observations[0], observations[-1]
            av, bv = before["stat"]["values"], after["stat"]["values"]
            entry = {
                "comm": bv["comm"], "start_ticks": start_ticks,
                "user_cpu_seconds": (bv["user_ticks"] - av["user_ticks"]) / ticks,
                "system_cpu_seconds": (bv["system_ticks"] - av["system_ticks"]) / ticks,
                "samples": len(observations),
                "coverage": "thread first/last observation; does not include unsampled lifetime edges",
            }
            if before["schedstat"]["status"] == after["schedstat"]["status"] == "valid":
                try:
                    prior = [int(x) for x in before["schedstat"]["text"].split()]
                    final = [int(x) for x in after["schedstat"]["text"].split()]
                    entry["scheduled_cpu_ns"] = final[0] - prior[0]
                    entry["runqueue_wait_ns"] = final[1] - prior[1]
                    entry["timeslices"] = final[2] - prior[2]
                    entry["schedstat_note"] = "zero may mean kernel schedstats disabled; inspect host metadata"
                except (ValueError, IndexError):
                    entry["schedstat_status"] = "parse_error"
            if before["status"]["status"] == after["status"]["status"] == "valid":
                prior = key_values(before["status"]["text"])
                final = key_values(after["status"]["text"])
                for key in ("voluntary_ctxt_switches", "nonvoluntary_ctxt_switches"):
                    if key in prior and key in final:
                        entry[key] = final[key] - prior[key]
            data["threads"][tid + ":" + str(start_ticks)] = entry
        results[role] = data
    return results


def bounded_cpu_cost(records, role, window, same_clock):
    if not same_clock:
        return {"status": "not_computed", "reason": "client and process monotonic clock domains are not verified identical"}
    if window.get("status") != "valid" or not all(k in window for k in ("begin_ns", "end_ns")):
        return {"status": "not_computed", "reason": "no valid application window"}
    samples = []
    for record in records:
        process = record.get("processes", {}).get(role)
        if process and process.get("record_type") == "proc_snapshot" and process["files"]["stat"].get("values"):
            samples.append(process)
    begin, end = window["begin_ns"], window["end_ns"]
    inside = [s for s in samples if s["monotonic_begin_ns"] >= begin and s["monotonic_end_ns"] <= end]
    before = [s for s in samples if s["monotonic_end_ns"] <= begin]
    after = [s for s in samples if s["monotonic_begin_ns"] >= end]
    def cpu(a, b):
        av, bv = a["files"]["stat"]["values"], b["files"]["stat"]["values"]
        if av["start_ticks"] != bv["start_ticks"]:
            return None
        delta = bv["user_ticks"] + bv["system_ticks"] - av["user_ticks"] - av["system_ticks"]
        return delta / a["clock_ticks_per_second"] if delta >= 0 else None
    lower = cpu(inside[0], inside[-1]) if len(inside) >= 2 else None
    upper = cpu(before[-1], after[0]) if before and after else None
    # /proc CPU counters are quantized in ticks. Expand bounds by two ticks.
    resolution = 2 / samples[0]["clock_ticks_per_second"] if samples else None
    lower = max(0, lower - resolution) if lower is not None else None
    upper = upper + resolution if upper is not None else None
    success = window["success"]
    return {
        "status": "bounded" if lower is not None and upper is not None else "partial_bounds",
        "cpu_seconds_lower": lower, "cpu_seconds_upper": upper,
        "cpu_seconds_per_successful_rpc_lower": lower / success if lower is not None and success else None,
        "cpu_seconds_per_successful_rpc_upper": upper / success if upper is not None and success else None,
        "success_denominator": success, "cpu_counter_quantization_allowance_seconds": resolution,
        "before_boundary_gap_ns": begin - before[-1]["monotonic_end_ns"] if before else None,
        "after_boundary_gap_ns": after[0]["monotonic_begin_ns"] - end if after else None,
        "note": "CPU includes errors, timeouts, all process threads and background work; no interpolation",
    }


def analyze_run(directory):
    # run imports analyze_matrix at module load, so import its shared recursive
    # expansion only when analyzing records, after both definitions exist.
    from run import expand

    directory = Path(directory)
    run = json.loads((directory / "run.json").read_text())
    roles, raw_records = {}, {}
    for role in ("client", "server"):
        records, errors = read_jsonl(directory / role / (role + ".jsonl"))
        raw_records[role] = records
        summaries = [r for r in records if r.get("record_type") == "summary" and r.get("phase") == "measure"]
        results = []
        for summary in summaries:
            window = completion_window(summary)
            results.append({
                "window": window,
                "cohort": summary.get("cohort", {"status": "not_collected"}),
                "success_latency": histogram_summary(summary.get("latency_ns")),
                "error_latency": histogram_summary(summary.get("error_latency_ns")),
                "timeout_latency": histogram_summary(summary.get("timeout_latency_ns")),
                "scheduled_latency": histogram_summary(summary.get("scheduled_latency_ns")),
                "generator_lag": histogram_summary(summary.get("generator_lag_ns")),
                "arrival": {name: summary.get(name) for name in (
                    "load_model", "rate_rps", "scheduled", "dropped_inflight", "dropped_generator_late")},
                "resource_window": resource_window(summary, window),
                "raw_summary": summary,
            })
        roles[role] = {"summaries": results, "parse_errors": errors,
                       "spans": summarize_spans(records), "request_samples": request_sample_summary(records),
                       "application_profiles": application_profiles(records)}
        roles[role]["server_summaries"] = [
            {"raw_summary": record,
             "stages": {stage: histogram_summary(histogram)
                        for stage, histogram in record.get("stages_ns", {}).items()},
             "stage_sum": {"status": "not_computed",
                           "reason": "read/process/write spans may overlap; server lifetime differs from client window"}}
            for record in records if record.get("record_type") == "server_summary"
        ]
    snapshots, errors = read_jsonl(directory / "proc.jsonl")
    clock_match = {}
    try:
        identities = {role: json.loads((directory / (role + "-host.json")).read_text())["metadata"]
                      for role in ("server", "client")}
        a, b = identities["server"]["files"], identities["client"]["files"]
        boot = "/proc/sys/kernel/random/boot_id"
        offsets = "/proc/self/timens_offsets"
        same_kernel = a[boot].get("text") is not None and a[boot].get("text") == b[boot].get("text")
        same_offsets = a.get(offsets) == b.get(offsets)
        clock_match = {"client": True, "server": same_kernel and same_offsets}
    except (OSError, KeyError, json.JSONDecodeError):
        clock_match = {"client": True, "server": False}
    windows = [s["window"] for s in roles["client"]["summaries"]]
    variables = {**run.get("effective_plan", {}).get("variables", {}), **run["parameters"]}
    expected_transport = run.get("effective_plan", {}).get("expected_transport")
    if expected_transport and "{" in expected_transport:
        expected_transport = expected_transport.format_map(variables)
    transport_validation = validate_transports(
        raw_records["client"], raw_records["server"], expected_transport)
    requirements = run.get("effective_plan", {}).get("urma_requirements", {})
    requirements = expand(requirements, variables)
    feature_validation = validate_urma_features(
        raw_records["client"], raw_records["server"], expected_transport, requirements)
    status = run.get("status")
    if status == "completed":
        if transport_validation["status"] != "valid":
            status = transport_validation["status"]
        elif feature_validation["status"] not in ("valid", "not_requested"):
            status = feature_validation["status"]
    comparison_parameters = dict(run["parameters"])
    comparison_parameters["measurement_profile"] = measurement_signature(run)
    if expected_transport == "urma":
        comparison_parameters["observed_arena_memory"] = {
            role: arena_profiles([r for r in raw_records[role]
                                  if r.get("record_type") == "transport_summary" and r.get("transport") == "urma"],
                                 count_connections=True)
            for role in ("client", "server")}
    return {
        "schema_version": 1, "run_id": run["run_id"], "parameters": run["parameters"],
        "comparison_parameters": comparison_parameters,
        "source_directory": str(directory.resolve()),
        "status": status,
        "execution_status": run.get("status"), "roles": roles,
        "transport_validation": transport_validation,
        "urma_feature_validation": feature_validation,
        "processes": proc_deltas(snapshots), "proc_parse_errors": errors,
        "application_window_cpu_bounds": {
            role: [bounded_cpu_cost(snapshots, role, window, clock_match[role]) for window in windows]
            for role in ("server", "client")},
        "host_metrics_scope": "shared counters in proc.jsonl; do not assign all network/IRQ/IO to the RPC process",
    }


def analyze_matrix(directory):
    directories = directory if isinstance(directory, (list, tuple)) else [directory]
    runs = [analyze_run(p.parent) for root in directories
            for p in sorted(Path(root).glob("*/run.json"))]
    groups = defaultdict(list)
    for run in runs:
        if run["status"] != "completed" or run["transport_validation"]["status"] != "valid":
            continue
        groups[json.dumps(run["comparison_parameters"], sort_keys=True)].append(run)
    aggregate = []
    for key, values in groups.items():
        histograms, windows = [], []
        for run in values:
            for summary in run["roles"]["client"]["summaries"]:
                if summary["window"]["status"] == "valid":
                    windows.append(summary["window"])
                histogram = summary["raw_summary"].get("latency_ns")
                if histogram:
                    histograms.append(histogram)
        elapsed = sum(w["elapsed_ns"] for w in windows)
        success = sum(w["success"] for w in windows)
        aggregate.append({
            "parameters": json.loads(key), "runs": len(values),
            "successful_rpc_per_second": success * 1e9 / elapsed if elapsed else None,
            "successful_rpcs": success, "summed_measure_elapsed_ns": elapsed,
            "latency": merge_histograms(histograms),
            "qps_per_run": [w["successful_rpc_per_second"] for w in windows],
            "note": "merged latency describes pooled requests; individual-run tails remain in runs",
        })
    return {"schema_version": 1, "runs": runs, "aggregate": aggregate}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path, nargs="+")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = (analyze_run(args.directory[0])
              if len(args.directory) == 1 and (args.directory[0] / "run.json").exists()
              else analyze_matrix(args.directory))
    if args.output:
        dump_json(args.output, result)
    else:
        print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
