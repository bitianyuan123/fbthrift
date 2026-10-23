#!/usr/bin/env python3
"""Size process pools, prepare real connection experiments, and read their JSONL.

The model is arithmetic, not a benchmark. `prepare` starts no processes. `analyze`
uses connection timestamps and pool counters; it never substitutes RPC latency
or the old transport registration_calls marker for missing measurements.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import shlex
import sys
import uuid

import run as runner
from analyze import arena_profiles, analyze_run as analyze_transport_run
from collect import key_values
from v2_plans import (build_plan, check_base, check_memory_settings, make_case,
                      memory_arguments, memory_settings, set_flag)


def integer(config, name, default=None, minimum=0):
    value = config.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def capacity_model(config):
    """Mirror ProcessMemoryPool's data/control arena, excluding other objects."""
    processes = integer(config, "processes", 2, 1)
    channels = integer(config, "channels_per_peer", 1, 1)
    topology = config.get("topology", "one_connection_per_pair")
    if topology == "one_connection_per_pair":
        endpoints = (processes - 1) * channels
        physical = processes * endpoints // 2
    elif topology == "each_process_dials_each_peer":
        endpoints = 2 * (processes - 1) * channels
        physical = processes * (processes - 1) * channels
    elif topology == "explicit":
        endpoints = integer(config, "connections_per_process", minimum=1)
        if processes * endpoints % 2:
            raise ValueError("explicit topology endpoint count must be even")
        physical = processes * endpoints // 2
    else:
        raise ValueError("unknown topology")
    global_tx = integer(config, "pool_tx_slots", 256, 1)
    windows = integer(config, "receive_windows", 128, 1)
    tx_quota = integer(config, "tx_quota_per_connection", 16, 1)
    rx = integer(config, "rx_slots_per_connection", 16, 1)
    slot = integer(config, "slot_bytes", 8192, 64)
    chunk = integer(config, "send_chunk_bytes", 4072, 1)
    mode = config.get("transfer_mode", "send")
    if mode not in ("send", "write_imm", "read"):
        raise ValueError("transfer_mode must be send, write_imm or read")
    if (global_tx > 4 * 1024 * 1024 or windows > 65536 or
            tx_quota > 65536 or rx > 65536 or slot > 16 * 1024 * 1024 or
            chunk > 16 * 1024 * 1024):
        raise ValueError("capacity exceeds ProcessMemoryPool's checked bounds")
    align = lambda value: (value + 63) // 64 * 64
    tx_stride = align(slot + 24)
    rx_stride = align((min(slot, chunk) if mode == "send" else slot) + 24)
    tx_bytes = global_tx * tx_stride
    # TABLE-mode remote grants start at 4 KiB, independently of host PAGE_SIZE.
    rx_padding = (-tx_bytes) % 4096 if mode == "write_imm" else 0
    private_rx_padding = (-tx_quota * tx_stride) % 4096 if mode == "write_imm" else 0
    rx_window = rx * rx_stride
    control_window = 64 * (tx_quota + rx)
    arena = tx_bytes + rx_padding + windows * (rx_window + control_window)
    memory_mode, hugepage_bytes = check_memory_settings(
        config.get("memory_mode", "system"), integer(config, "hugepage_bytes", 0))
    if memory_mode == "hugetlb" and hugepage_bytes == 0:
        raise ValueError("strict hugetlb capacity requires resolved hugepage_bytes; host default is unknown")
    retiring = integer(config, "retiring_connections_per_process", 0)
    quarantined = integer(config, "quarantined_connections_per_process", 0)
    prepared = integer(config, "prepared_ready_connections_per_process", 0)
    window_demand = endpoints + retiring + quarantined + prepared
    assumed_tx = integer(config, "assumed_live_tx_slots_per_connection", 1)
    quarantine_tx = integer(config, "quarantined_tx_slots", 0)
    tx_demand = endpoints * assumed_tx + quarantine_tx
    maximum = integer(config, "max_bytes_per_process", 1 << 30, 1)
    retirement_capacity = integer(config, "retirement_slots", 128, 1)
    private_logical = tx_quota * tx_stride + private_rx_padding + rx_window + control_window
    huge_mapped = ((arena + hugepage_bytes - 1) // hugepage_bytes * hugepage_bytes
                   if hugepage_bytes else None)
    if memory_mode == "system":
        reserved, reservation_status = arena, "system_exact"
    elif huge_mapped is None:
        reserved, reservation_status = None, "host_default_hugepage_size_unknown; system_fallback_allowed"
    elif memory_mode == "prefer_hugetlb" and huge_mapped > maximum:
        reserved, reservation_status = arena, "system_fallback_required_by_budget"
    else:
        reserved, reservation_status = huge_mapped, "hugetlb_candidate"
    private_mapped = (private_logical if memory_mode == "system" else
                      ((private_logical + hugepage_bytes - 1) // hugepage_bytes * hugepage_bytes
                       if hugepage_bytes else None))
    private_maximum = integer(config, "private_max_bytes_per_connection", 1 << 30, 1)
    private_huge_candidate = private_mapped if memory_mode != "system" else None
    if (memory_mode == "prefer_hugetlb" and private_mapped is not None and
            private_mapped > private_maximum):
        private_mapped = private_logical
    private_arena = endpoints * private_mapped if private_mapped is not None else None
    distinct_peers = processes - 1 if topology != "explicit" else (
        1 if processes == 2 and endpoints else None)
    minimum_imports = 0 if mode == "send" else distinct_peers
    return {
        "schema_version": 1, "evidence": "analytical_model_not_measurement",
        "inputs": config,
        "topology": {"processes": processes, "topology": topology,
                     "physical_connections": physical,
                     "connection_endpoints_per_process": endpoints,
                     "total_connection_endpoints": 2 * physical},
        "pool_per_process": {
            "tx_stride_bytes": tx_stride, "rx_stride_bytes": rx_stride,
            "shared_tx_reserved_bytes": tx_bytes,
            "rx_registration_alignment_padding_bytes": rx_padding,
            "rx_bytes_per_window": rx_window,
            "control_bytes_per_window": control_window,
            "receive_window_capacity": windows,
            "memory_mode": memory_mode, "hugepage_bytes": hugepage_bytes,
            "logical_arena_bytes": arena, "system_candidate_arena_bytes": arena,
            "hugetlb_candidate_arena_bytes": huge_mapped,
            "hugetlb_candidate_within_budget": huge_mapped <= maximum if huge_mapped is not None else None,
            "reserved_arena_bytes": reserved, "reservation_status": reservation_status,
            "max_bytes": maximum,
            "tx_lease_demand_assumption": tx_demand,
            "receive_window_demand_assumption": window_demand,
            "retirement_slot_demand_assumption": window_demand,
            "retirement_slot_capacity": retirement_capacity,
        },
        "modeled_total_arena_bytes": processes * reserved if reserved is not None else None,
        "minimum_segment_imports_one_pool_generation": {
            "per_process": minimum_imports,
            "global": minimum_imports * processes if minimum_imports is not None else None,
            "assumptions": "one successful import per contacted distinct peer pool in bulk mode; evictions/restarts can only add calls",
        },
        "private_per_connection_arena_reference_bytes_per_process": private_arena,
        "private_logical_arena_bytes_per_connection": private_logical,
        "private_mapped_candidate_bytes_per_connection": private_mapped,
        "private_hugetlb_candidate_bytes_per_connection": private_huge_candidate,
        "private_max_bytes_per_connection": private_maximum,
        "private_arena_within_budget": (private_mapped <= private_maximum if memory_mode == "hugetlb"
                                         else private_logical <= private_maximum),
        "private_rx_registration_padding_bytes_per_connection": private_rx_padding,
        "admission_checks": {
            "arena_within_budget": (huge_mapped <= maximum if memory_mode == "hugetlb"
                                    else arena <= maximum),
            "receive_windows_cover_assumed_live_and_retiring_connections":
                windows >= window_demand,
            "global_tx_covers_assumed_live_leases": global_tx >= tx_demand,
            "per_connection_tx_quota_covers_assumption": tx_quota >= assumed_tx,
            "retirement_slots_cover_assumed_connections": retirement_capacity >= window_demand,
        },
        "formulas": {
            "tx": "pool_tx_slots * align64(slot_bytes + 24)",
            "rx": "receive_windows * rx_slots_per_connection * rx_stride",
            "control": "receive_windows * 64 * (tx_quota_per_connection + rx_slots_per_connection)",
            "rx_padding": "(-tx) % 4096 for write_imm, otherwise 0; once per pool",
            "logical": "tx + rx_padding + rx + control; not connections * tx_quota * tx_stride",
            "reservation": "system=logical; hugetlb=round_up(logical, resolved hugepage_bytes); once per pool, once per private connection",
        },
        "source": "fbthrift/thrift/transport/urmalab/ProcessMemoryPool.cpp",
        "excluded": [
            "C++ metadata, per-connection queues/descriptors and allocator overhead",
            "URMA context/jetty/JFC/JFR/import-cache objects and kernel/driver memory",
            "Folly/fbthrift/application memory, stacks and page-table overhead",
            "hardware memory-lock limits, device queue depths and actual DMA lifetime",
        ],
        "notes": [
            "All receive_windows are allocated and prefaulted at prewarm, even if idle.",
            "tx_quota is a connection admission ceiling; its payload memory is shared.",
            "Control storage still scales with receive_windows and the per-connection TX quota.",
            "Retirement and quarantine consume capacity until safe release; local close alone is not proof.",
            "A prepared but not connected Core reserves an RX/control window and a retirement slot.",
            "Two-host runner experiments do not measure a full-mesh deployment.",
            "prefer_hugetlb is allowed to use system memory; candidate hugepage reservation is not proof of an actual huge allocation.",
            "An unknown default hugepage size leaves mapped bytes unknown; budget admission for prefer_hugetlb covers only its permitted system fallback.",
            "Import-cache misses have a distinct-peer-pool lower bound: a full mesh with one pool per peer still has O(N^2) imports globally; pooling removes repeats, not distinct peers.",
        ],
    }


def client_threads(base):
    argv = base["client"]["argv"]
    values = []
    for index, argument in enumerate(argv):
        if argument.startswith("--io_threads="):
            values.append(argument.split("=", 1)[1])
        elif argument == "--io_threads" and index + 1 < len(argv):
            values.append(argv[index + 1])
    if not values:
        return 1
    resolved = set()
    for case in base.get("cases", [{}]):
        for value in values:
            resolved.add(int(runner.expand(value, {**base.get("variables", {}), **case})))
    if len(resolved) != 1 or not 1 <= next(iter(resolved)) <= 64:
        raise ValueError("base client io_threads must resolve to one value in 1..64")
    return resolved.pop()


def effective_capacity(plan, case, role):
    """Validate actual expanded argv, rather than trusting descriptive case keys."""
    variables = {**plan.get("variables", {}), **case,
                 **{k: plan[k] for k in ("warmup_ms", "duration_ms", "drain_ms")},
                 "run_id": "capacity_validation", "artifact_dir": "/validation"}
    argv = runner.expand(plan[role]["argv"], variables)
    flags = {}
    for index, arg in enumerate(argv):
        if not arg.startswith("--"):
            continue
        if "=" in arg:
            name, value = arg[2:].split("=", 1)
        else:
            name = arg[2:]
            value = argv[index + 1] if index + 1 < len(argv) and not argv[index + 1].startswith("--") else "true"
        flags[name] = value
    config = {
        "processes": 2, "topology": "explicit", "connections_per_process": case["connections"],
        "pool_tx_slots": int(flags["urma_pool_tx_slots"]),
        "receive_windows": int(flags["urma_pool_rx_windows"]),
        "retirement_slots": int(flags["urma_max_connections"]),
        "tx_quota_per_connection": int(flags["urma_tx_slots"]),
        "rx_slots_per_connection": int(flags["urma_rx_slots"]),
        "slot_bytes": int(flags["urma_slot_bytes"]),
        "send_chunk_bytes": int(flags["urma_send_chunk_bytes"]),
        "transfer_mode": flags["urma_transfer_mode"],
        "memory_mode": flags.get("urma_memory_mode", "system"),
        "hugepage_bytes": int(flags.get("urma_hugepage_bytes", "0")),
        "max_bytes_per_process": int(flags["urma_pool_max_bytes"]),
        "prepared_ready_connections_per_process": int(flags["urma_prepared_connections"]),
        # Budget one previous round's asynchronous retirement, not arbitrary
        # held buffers or permanently quarantined failures.
        "retiring_connections_per_process": case["connections"],
        "assumed_live_tx_slots_per_connection": 4,
    }
    result = capacity_model(config)
    if flags["transport"] == "urma":
        if flags["urma_process_pool"] in ("true", "1"):
            failed = [key for key, passed in result["admission_checks"].items() if not passed]
            if failed:
                raise ValueError(role + " process pool capacity rejected: " + ", ".join(failed))
        else:
            if not result["private_arena_within_budget"]:
                raise ValueError(role + " private arena exceeds per-connection memory budget")
            needed = config["connections_per_process"] * 2 + config["prepared_ready_connections_per_process"]
            if needed > config["retirement_slots"]:
                raise ValueError(role + " private retirement capacity cannot cover active/prepared/one retiring round")
    result["actual_argv_role"] = role
    result["scope"] = "one endpoint process; includes a one-round retirement budget, not unlimited delayed release"
    return result


def generate_plans(base, namespace, *, connection_counts=(1, 4, 16, 64),
                   rounds=20, repeats=2, modes=("send", "write_imm", "read"),
                   memory_mode=None, hugepage_bytes=None):
    ports = check_base(base)
    memory_mode, hugepage_bytes = memory_settings(base, memory_mode, hugepage_bytes)
    if (not connection_counts or any(type(n) is not int or not 1 <= n <= 64
                                     for n in connection_counts) or
            type(rounds) is not int or not 2 <= rounds <= 10000 or
            type(repeats) is not int or not 1 <= repeats <= 100 or
            not modes or any(m not in ("send", "write_imm", "read") for m in modes)):
        raise ValueError("connections:1..64, rounds:2..10000, repeats:1..100; valid transfer modes required")
    threads = client_threads(base)
    excluded_counts = [k for k in connection_counts if k < threads]
    connection_counts = tuple(k for k in connection_counts if k >= threads)
    if not connection_counts:
        raise ValueError("no requested connection count covers the base client io_threads")
    plans = {}

    def cases(counts, round_count, pause):
        for k in counts:
            variants = [("tcp", "private", "send")]
            variants += [("urma", pool, mode) for mode in modes for pool in ("private", "process")]
            for transport, pool, mode in variants:
                case = make_case(ports, transport, inflight=k, connections=k, transfer_mode=mode,
                                 memory_mode=memory_mode, hugepage_bytes=hugepage_bytes)
                case.update(
                    connection_rounds=round_count, connection_round_pause_ms=pause,
                    pool_mode=pool, process_pool=str(pool == "process").lower(),
                    slot_bytes=8192, tx_slots=16, rx_slots=16, max_parts=16,
                    max_writes=16, pool_tx_slots=256, pool_rx_windows=128,
                    pool_max_bytes=1 << 30, pool_import_cache=256,
                    prepared_connections=0,
                )
                # make_case's old per-connection estimate describes a different
                # allocation; do not leak it into the process-pool plan.
                case.pop("estimated_data_arena_bytes_per_connection", None)
                case.pop("estimated_logical_arena_bytes_per_connection", None)
                case.pop("estimated_mapped_arena_bytes_per_connection", None)
                case.pop("mapped_estimate_scope", None)
                yield case

    def add(name, counts, round_count, pause, functional=False):
        plan = build_plan(
            base, namespace, name, list(cases(counts, round_count, pause)),
            "Same-process connection timing and pool reuse; each matrix case restarts both endpoints",
            functional=functional, repeats=repeats)
        plan.update(
            randomize=False if functional else True,
            warmup_ms=50 if functional else (500 if round_count == 1 else 0),
            duration_ms=100 if round_count > 1 else 2000,
            collector={"enabled": True, "interval_ms": 200, "smaps_interval_ms": 1000},
        )
        max_connections = max(counts)
        # Shutdown and setup timeout budgets are not measurement durations.
        plan["timeout_seconds"] = (
            30 + round_count * (
                (plan["warmup_ms"] + plan["duration_ms"] + pause) / 1000
                + 10 + 5 * max_connections))
        plan["connection_experiment"] = {
            "schema_version": 1, "rounds_per_process": round_count,
            "meaning": "connect/load/drain/close, then optional pause; not connect-only churn",
            "process_scope": "same server and client processes within a case; new processes between cases/repeats",
            "setup_boundary": "transport connected + Rocket channel constructed; first Rocket SETUP/RPC excluded",
            "phase_labels": "round 0 cold, later rounds warm labels do not prove cache hits",
            "memory_scope": "process snapshots and process pool, never sum unrelated process peaks",
        }
        for role in ("server", "client"):
            for flag, value in {
                "urma_process_pool": "{process_pool}",
                "urma_pool_tx_slots": "{pool_tx_slots}",
                "urma_pool_rx_windows": "{pool_rx_windows}",
                "urma_pool_max_bytes": "{pool_max_bytes}",
                "urma_pool_import_cache": "{pool_import_cache}",
                "urma_max_connections": 128,
                "urma_prepared_connections": "{prepared_connections}",
            }.items():
                set_flag(plan, role, flag, value)
        for flag in ("connection_rounds", "connection_round_pause_ms"):
            set_flag(plan, "client", flag, "{" + flag + "}")
        set_flag(plan, "server", "max_connections", 128)
        set_flag(plan, "server", "transport_records", round_count * max_connections + 16)
        set_flag(plan, "server", "duration_ms", 0)
        plans[name] = plan

    add("functional", (threads,), 3, 20, True)
    add("active", connection_counts, 1, 0)
    churn_counts = tuple(k for k in connection_counts if k <= 16)
    if churn_counts:
        add("churn", churn_counts, rounds, 0)
        add("churn-pause", churn_counts, rounds, 20)
    prepared_count = max(4, threads)
    prepared_counts = tuple(sorted({threads, prepared_count}))
    add("prepared", prepared_counts, rounds, 0)
    prepared_plan = plans["prepared"]
    prepared_plan["purpose"] = "Process pool fixed; separately compare prepared unbound queues with identical RPC and pause settings"
    source_cases = [c for c in prepared_plan["cases"]
                    if c["transport"] == "urma" and c["pool_mode"] == "process"]
    prepared_plan["cases"] = []
    window_capacity = max(128, 3 * max(prepared_counts) + prepared_count + 16)
    for source in source_cases:
        for count in (0, prepared_count):
            for pause in (0, 10):
                case = {**source, "prepared_connections": count,
                        "connection_round_pause_ms": pause,
                        "pool_rx_windows": window_capacity}
                prepared_plan["cases"].append(case)
    for role in ("server", "client"):
        set_flag(prepared_plan, role, "urma_max_connections", window_capacity)
    set_flag(prepared_plan, "server", "max_connections", window_capacity)
    prepared_plan["timeout_seconds"] += rounds * 0.010
    from poll_timer_plan import inherit as inherit_poll_timer
    for plan in plans.values():
        inherit_poll_timer(base, plan)
        plan["connection_experiment"]["client_io_threads"] = threads
        plan["connection_experiment"]["excluded_requested_connections_below_io_threads"] = excluded_counts
        plan["connection_experiment"]["capacity_budget"] = (
            "active + configured prepared + one prior retiring round; persistent held/quarantined resources may still exhaust capacity")
        for case in plan["cases"]:
            case["capacity_models"] = {
                role: effective_capacity(plan, case, role) for role in ("server", "client")}
        runner.validate_plan(plan)
        for repeat, case in runner.matrix(plan):
            variables = {**plan.get("variables", {}), **case, "run_id": "validation",
                         "artifact_dir": "/validation", "repeat_index": repeat,
                         **{k: plan[k] for k in ("warmup_ms", "duration_ms", "drain_ms")}}
            for role in ("server", "client"):
                runner.start_spec(plan[role], variables, role)
            runner.expand(plan["urma_requirements"], variables)
    return plans


def distribution(values):
    values = sorted(values)
    if not values:
        return {"status": "not_collected", "count": 0}
    return {"status": "observed", "count": len(values), "sum_ns": sum(values),
            "min_ns": values[0], "max_ns": values[-1],
            "mean_ns": sum(values) / len(values),
            "p50_ns": values[(len(values) * 50 + 99) // 100 - 1],
            "p99_ns": values[(len(values) * 99 + 99) // 100 - 1],
            "quantile": "nearest_rank_from_raw_connection_samples"}


def timestamp(record, key):
    value = record.get(key)
    return value if type(value) is int and value >= 0 else None


def connections(records, expected_count=None):
    """Never combine monotonic timestamps from different processes or hosts."""
    groups, errors, seen = defaultdict(list), [], set()
    for record in records:
        if record.get("record_type") != "connection_sample":
            continue
        instance = record.get("process_instance")
        role = record.get("role", "client")
        round_index = record.get("round_index", record.get("connection_round"))
        connection_id = record.get("connection_id")
        key = (instance, role, round_index, connection_id)
        if (not instance or type(round_index) is not int or round_index < 0 or
                connection_id is None):
            errors.append({"error": "missing_connection_identity", "record": record})
            continue
        if key in seen:
            errors.append({"error": "duplicate_connection_identity", "key": key})
            continue
        seen.add(key)
        begin, ready, close_begin, closed = (
            timestamp(record, k) for k in ("attempt_begin_ns", "ready_ns", "close_begin_ns", "closed_ns"))
        status = record.get("status")
        if (begin is None or status not in ("success", "error") or
                (status == "success" and (ready is None or ready < begin)) or
                (ready is not None and close_begin is not None and close_begin < ready) or
                (closed is not None and (close_begin is None or closed < close_begin))):
            errors.append({"error": "invalid_timestamp_order_or_status", "key": key})
            continue
        groups[(instance, role, record.get("transport", "unknown"))].append(record)
    summaries = []
    for (instance, role, transport), items in sorted(groups.items()):
        setup, close, timeline, starts, ends = [], [], [], [], []
        phases = defaultdict(list)
        unresolved = 0
        for item in items:
            begin = item["attempt_begin_ns"]
            starts.append(begin)
            round_index = item.get("round_index", item.get("connection_round"))
            if item["status"] == "success":
                ready = item["ready_ns"]
                elapsed = ready - begin
                setup.append(elapsed)
                phases["cold" if round_index == 0 else "later_round"].append(elapsed)
                if item.get("close_status") == "success" and timestamp(item, "closed_ns") is not None:
                    closed = item["closed_ns"]
                    close.append(closed - item["close_begin_ns"])
                    ends.append(closed)
                    if closed > ready:
                        timeline.extend(((ready, 1), (closed, -1)))
                else:
                    unresolved += 1
                    # Only the ready instant is known alive for an incomplete
                    # record. Holding it until all others close would overstate.
                    timeline.extend(((ready, 1), (ready + 1, -1)))
        active, high = 0, 0
        for _, change in sorted(timeline):
            active += change
            high = max(high, active)
        window = max(ends) - min(starts) if ends and starts else 0
        complete = len(ends) == len(items) and window > 0
        summaries.append({
            "process_instance": instance, "role": role, "transport": transport,
            "records": len(items), "connect_status_counts": dict(Counter(r["status"] for r in items)),
            "close_status_counts": dict(Counter(r.get("close_status", "missing") for r in items)),
            "setup_latency_ns": distribution(setup), "close_latency_ns": distribution(close),
            "setup_by_round_phase": {key: distribution(value) for key, value in phases.items()},
            "active_connections_peak": high, "active_connections_peak_scope":
                "complete_observed_intervals" if not unresolved else "lower_bound_incomplete_close_intervals",
            "unresolved_close_records": unresolved,
            "lifecycle_rate": {
                "status": "observed" if complete else "unverified",
                "completed_connections": len(ends),
                "window_begin_ns": min(starts) if starts else None,
                "window_end_ns": max(ends) if ends else None,
                "connections_per_second": len(ends) * 1e9 / window if complete else None,
                "includes": "setup, RPC load, drain, close, configured pause and client scheduling",
            },
        })
    count = sum(s["records"] for s in summaries)
    coverage_records = [r for r in records if r.get("record_type") == "connection_coverage"]
    missing = expected_count is not None and count != expected_count
    explicit_incomplete = any(r.get("complete") is False or r.get("dropped", 0)
                              for r in coverage_records)
    return {
        "status": "invalid" if errors else (
            "incomplete" if missing or explicit_incomplete else "observed" if count else "not_collected"),
        "expected_records": expected_count, "observed_records": count,
        "coverage_records": coverage_records, "processes": summaries, "errors": errors,
        "setup_boundary": "transport ready + Rocket channel construction; not first successful RPC",
        "close_boundary": "TCP local close return; URMA proof callback; not equivalent durability semantics",
        "phase_warning": "cold/later_round are ordinal labels; cache reuse requires counter evidence",
    }


# Only actual process-pool counters belong here. In particular, transport-level
# registration_calls is a Core prepare marker in the previous implementation.
POOL_COUNTERS = {
    "contexts_created", "registrations", "registered_bytes",
    "import_hits", "import_misses", "import_evictions", "import_failures",
    "import_calls", "import_successes",
    "async_events", "async_faults", "tx_acquire_misses", "receive_window_misses",
    "retire_attempts", "retire_completions",
    "retire_wait_calls", "retire_wait_events", "retire_wait_empty",
    "retire_wait_again", "retire_wait_interrupted", "retire_wait_errors",
    "retire_notify_fd_empty", "retire_notify_fd_ready", "retire_notify_fd_errors",
} | {"retire_blocked_" + stage for stage in (
    "async_consumer_dead", "peer_quiescence", "jetty_error",
    "notification_drain", "notification_empty", "cq_drain", "cq_empty",
    "flush", "flush_empty", "unbind", "delete_jetty", "unimport_jetty",
    "delete_jfr", "unimport_segment", "unregister_segment", "delete_jfc",
    "delete_jfce", "delete_context",
)}


def pool_snapshots(records):
    groups = defaultdict(list)
    errors = []
    for record in records:
        if record.get("record_type") != "process_pool_snapshot":
            continue
        if not record.get("enabled", True):
            continue
        if (not record.get("process_instance") or not record.get("pool_id") or
                timestamp(record, "monotonic_ns") is None):
            errors.append("pool snapshot missing process/pool identity or timestamp")
            continue
        groups[(record.get("role", "unknown"), record["process_instance"],
                str(record["pool_id"]))].append(record)
    result = []
    for (role, instance, pool_id), snapshots in sorted(groups.items()):
        snapshots.sort(key=lambda item: item["monotonic_ns"])
        metrics = [item.get("metrics", {}) for item in snapshots]
        fields = sorted(set().union(*(m.keys() for m in metrics)))
        values = {}
        for field in fields:
            series = [(s["monotonic_ns"], m[field]) for s, m in zip(snapshots, metrics)
                      if type(m.get(field)) is int and m[field] >= 0]
            if not series:
                continue
            if field in POOL_COUNTERS:
                valid = all(a[1] <= b[1] for a, b in zip(series, series[1:]))
                values[field] = {
                    "status": "counter_reset_or_invalid" if not valid else
                              "observed_delta" if len(series) > 1 else "single_snapshot",
                    "first": series[0][1], "last": series[-1][1],
                    "delta": series[-1][1] - series[0][1] if valid and len(series) > 1 else None,
                    "window_begin_ns": series[0][0], "window_end_ns": series[-1][0],
                }
            else:
                values[field] = {"first": series[0][1], "last": series[-1][1],
                                 "sampled_max": max(value for _, value in series),
                                 "scope": "explicit_high_water" if "high_water" in field else "sampled_gauge"}
        per_round = []
        for before in snapshots:
            if before.get("stage") != "before_round":
                continue
            round_index = before.get("round_index")
            after = [s for s in snapshots if s.get("stage") == "after_workers_destroyed"
                     and s.get("round_index") == round_index
                     and s["monotonic_ns"] >= before["monotonic_ns"]]
            if len(after) != 1:
                per_round.append({"round_index": round_index, "status": "missing_or_ambiguous_end"})
                continue
            after = after[0]
            deltas = {}
            for field in sorted(POOL_COUNTERS):
                begin_value = before.get("metrics", {}).get(field)
                end_value = after.get("metrics", {}).get(field)
                if type(begin_value) is int and type(end_value) is int:
                    deltas[field] = end_value - begin_value if end_value >= begin_value else None
            per_round.append({
                "round_index": round_index, "status": "observed",
                "window_begin_ns": before["monotonic_ns"], "window_end_ns": after["monotonic_ns"],
                "counter_deltas": deltas,
                "end_gauges": {field: value for field, value in after.get("metrics", {}).items()
                               if field not in POOL_COUNTERS},
            })
        prepared = {}
        for field in ("capacity", "ready", "checkout_hits", "checkout_misses",
                      "prepared", "refill_errors"):
            series = [s["prepared"][field] for s in snapshots
                      if type(s.get("prepared", {}).get(field)) is int]
            if series:
                is_counter = field not in ("capacity", "ready")
                prepared[field] = {
                    "first": series[0], "last": series[-1], "sampled_max": max(series),
                    "delta": series[-1] - series[0] if is_counter and len(series) > 1
                             and all(a <= b for a, b in zip(series, series[1:])) else None,
                    "scope": "cumulative_counter" if is_counter else "sampled_gauge",
                }
        result.append({
            "role": role, "process_instance": instance, "pool_id": pool_id,
            "snapshots": len(snapshots), "fields": values,
            "arena_memory_profiles": arena_profiles(snapshots),
            "arena_memory_scope": "one actual pool allocation; do not sum repeated snapshots or per-connection views",
            "missing_counters": sorted(POOL_COUNTERS - set(fields)),
            "round_deltas": per_round,
            "failed_observed": any(s.get("metrics", {}).get("failed") is True for s in snapshots),
            "prepared_pool": {"status": "observed" if prepared else "not_collected", "fields": prepared},
            "raw_snapshots": snapshots,
        })
    return {"status": "invalid" if errors else "observed" if result else "not_collected",
            "pools": result, "errors": errors,
            "disabled_snapshots": sum(r.get("record_type") == "process_pool_snapshot"
                                      and r.get("enabled") is False for r in records),
            "counter_semantics": {
                "contexts_created": "successful SDK create_context calls",
                "retire_attempts": "provider retirement calls before first success; retries included",
                "retire_completions": "first successful provider retire; may include incomplete prepare; not equal to released RX windows",
                "retire_blocked": "cumulative attempts returning false at the named stage; not failed connection counts",
                "retire_pending": "gauge of providers in or waiting at the named stage; may be inside a synchronous SDK call",
                "retire_notification": "wait calls, returned notification records, empty/again/interrupted/error classifications and independent JFCE fd readiness are cumulative; again is not proof of emptiness; missing old-version fields remain unknown",
                "quarantined_receive_windows": "retained windows after a retirement failure; successful retirement can still retain external references",
                "registrations": "successful SDK register_seg calls; not call attempts",
                "registered_bytes": "cumulative registered ranges; overlapping LOCAL_ONLY/exported ranges are counted twice",
                "import_hits_misses": "cache lookup counters; not assumed to equal SDK import calls",
                "import_calls": "SDK import_seg attempts when this optional counter is present",
                "import_successes": "SDK import_seg successes when this optional counter is present",
                "import_failures": "combined cache-full, eviction-unimport and SDK-import failures; not SDK failure count",
                "capacity_bytes": "one process pool payload/control arena; excludes provider/driver and C++ metadata",
                "arena_mapped_bytes": "one actual allocation, including hugetlb rounding; registration still uses logical ranges",
            },
            "unavailable": ["failed SDK registration attempts", "unregister/unimport call counts"],
            "warning": "No substitution from transport_summary.registration_calls; missing counters are unknown, not zero"}


def process_memory(records):
    groups = defaultdict(list)
    for wrapper in records:
        for role, snapshot in wrapper.get("processes", {}).items():
            if snapshot.get("record_type") != "proc_snapshot":
                continue
            start_ticks = snapshot.get("files", {}).get("stat", {}).get("values", {}).get("start_ticks")
            if start_ticks is None:
                continue
            identity = (wrapper.get("host_id", "unknown"), role, snapshot.get("pid"), start_ticks)
            files = snapshot.get("files", {})
            status = key_values(files.get("status", {}).get("text", ""))
            smaps = key_values(files.get("smaps_rollup", {}).get("text", ""))
            groups[identity].append({
                "begin_ns": snapshot.get("monotonic_begin_ns"),
                "end_ns": snapshot.get("monotonic_end_ns"), **status,
                "Pss": smaps.get("Pss"),
                "Shared_Hugetlb": smaps.get("Shared_Hugetlb"),
                "Private_Hugetlb": smaps.get("Private_Hugetlb"),
            })
    processes = []
    for (host, role, pid, start_ticks), snapshots in sorted(groups.items()):
        fields = {}
        for field in ("VmRSS", "VmHWM", "VmSize", "VmLck", "HugetlbPages", "Pss",
                      "Shared_Hugetlb", "Private_Hugetlb"):
            values = [r[field] for r in snapshots if type(r.get(field)) is int]
            fields[field] = {
                "status": "observed" if values else "not_collected",
                "max_bytes": max(values) if values else None,
                "scope": "kernel_process_lifetime_high_water_as_of_last_read" if field == "VmHWM"
                         else "maximum_among_snapshots",
            }
        processes.append({"host_id": host, "role": role, "pid": pid, "start_ticks": start_ticks,
                          "snapshots": len(snapshots), "fields": fields})
    return {"status": "observed" if processes else "not_collected", "processes": processes,
            "note": "VmHWM includes startup/prewarm; RSS/PSS do not include all hugetlb memory, read status HugetlbPages and smaps hugetlb fields separately (do not add them together); samples can miss peaks; independent process peaks are not summed"}


def read_jsonl(path):
    records, errors = [], []
    if not path.exists():
        return records, [{"path": str(path), "error": "not_found"}]
    for line_number, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
            if not isinstance(record, dict):
                raise ValueError("record must be an object")
            records.append(record)
        except (ValueError, json.JSONDecodeError) as error:
            errors.append({"path": str(path), "line": line_number, "error": str(error)})
    return records, errors


def analyze_run(directory):
    run = json.loads((directory / "run.json").read_text())
    records, parse_errors = [], []
    paths = []
    for role in ("client", "server"):
        path = directory / role / (role + ".jsonl")
        paths.append(str(path.resolve()))
        data, errors = read_jsonl(path)
        # Older records do not carry role, but the file does.
        records.extend({"role": role, **r} for r in data)
        parse_errors.extend(errors)
    proc, errors = read_jsonl(directory / "proc.jsonl")
    parse_errors.extend(errors)
    parameters = run.get("parameters", {})
    expected = None
    if all(type(parameters.get(k)) is int for k in ("connections", "connection_rounds")):
        expected = parameters["connections"] * parameters["connection_rounds"]
    connection_data = connections([r for r in records if r["role"] == "client"], expected)
    pools = pool_snapshots(records)
    transport_analysis = analyze_transport_run(directory)
    return {
        "run_id": run.get("run_id"), "parameters": parameters,
        "comparison_parameters": transport_analysis["comparison_parameters"],
        "source_directory": str(directory.resolve()), "source_files": paths,
        "execution_status": run.get("status"), "parse_errors": parse_errors,
        "valid_for_comparison": transport_analysis["status"] == "completed" and not parse_errors
                                and connection_data["status"] == "observed",
        "connections": connection_data, "process_pools": pools,
        "process_memory": process_memory(proc),
        "transport_validation": transport_analysis["transport_validation"],
        "urma_feature_validation": transport_analysis["urma_feature_validation"],
        "process_scope": "each run directory is a separate server/client process pair; reuse can be claimed only within that run",
    }


def analyze_paths(paths):
    directories = []
    files = []
    for path in paths:
        if path.is_file():
            files.append(path)
        elif (path / "run.json").exists():
            directories.append(path)
        else:
            directories.extend(sorted(p.parent for p in path.glob("*/run.json")))
    directories = list(dict.fromkeys(p.resolve() for p in directories))
    if not directories and not files:
        raise ValueError("no run.json or input JSONL files found")
    standalone = []
    for path in dict.fromkeys(p.resolve() for p in files):
        records, errors = read_jsonl(path)
        coverage = [r for r in records if r.get("record_type") == "connection_coverage"]
        expected = sum(r["planned"] for r in coverage) if coverage and all(
            type(r.get("planned")) is int for r in coverage) else None
        standalone.append({
            "source_file": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "parse_errors": errors, "connections": connections(records, expected),
            "process_pools": pool_snapshots(records), "process_memory": process_memory(records),
            "execution_status": "not_supplied", "valid_for_comparison": False,
            "note": "Standalone JSONL has no runner exit/transport validation; join the original execution evidence separately",
        })
    return {
        "schema_version": 1, "evidence": "recorded_results",
        "runs": [analyze_run(path) for path in directories],
        "standalone_files": standalone,
        "notes": [
            "No cross-process monotonic-clock subtraction and no average of per-round percentiles.",
            "No measured full-mesh n*n claim follows from these two-host experiments.",
            "No post-to-CQE or cache-hit latency is inferred from connection end-to-end timestamps.",
            "Registration/import calls require process_pool_snapshot metrics; absent fields remain unknown.",
            "A successful setup can have failed closure; setup statistics preserve that distinction.",
        ],
    }


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    model = commands.add_parser("model", help="analytical arena/topology budget; no measurements")
    model.add_argument("--config", type=Path, required=True)
    model.add_argument("--output", type=Path)
    prepare = commands.add_parser("prepare", help="derive plans locally; no SSH or RPC")
    prepare.add_argument("--base", type=Path, required=True)
    prepare.add_argument("--output", type=Path, required=True)
    prepare.add_argument("--connections", default="1,4,16,64")
    prepare.add_argument("--rounds", type=int, default=20)
    prepare.add_argument("--repeats", type=int, default=2)
    prepare.add_argument("--modes", default="send,write_imm,read")
    memory_arguments(prepare)
    analysis = commands.add_parser("analyze", help="read runner output; retain per-process and per-run scope")
    analysis.add_argument("results", nargs="+", type=Path, help="runner directories or individual raw JSONL files")
    analysis.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "model":
        value = capacity_model(json.loads(args.config.read_text()))
        if args.output:
            write_json(args.output, value)
        else:
            print(json.dumps(value, indent=2))
    elif args.command == "analyze":
        write_json(args.output, analyze_paths(args.results))
        print(args.output.resolve())
    else:
        base = json.loads(args.base.read_text())
        namespace = "connections-" + uuid.uuid4().hex
        plans = generate_plans(base, namespace,
                               connection_counts=tuple(int(v) for v in args.connections.split(",")),
                               rounds=args.rounds, repeats=args.repeats,
                               modes=tuple(args.modes.split(",")),
                               memory_mode=args.urma_memory_mode,
                               hugepage_bytes=args.urma_hugepage_bytes)
        output = args.output.resolve()
        output.mkdir(parents=True, exist_ok=False)
        index = {"schema_version": 1, "status": "prepared_not_executed",
                 "base_plan": str(args.base.resolve()),
                 "base_sha256": hashlib.sha256(args.base.read_bytes()).hexdigest(),
                 "generator_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                 "artifact_namespace": namespace, "plans": {}}
        shell = ["#!/usr/bin/env bash", "set -euo pipefail",
                 "# Run from the project root; failed functional validation stops subsequent plans."]
        for name, plan in plans.items():
            path, results = output / (name + ".json"), output / (name + "-results")
            write_json(path, plan)
            index["plans"][name] = {
                "path": str(path), "purpose": plan["purpose"],
                "process_pair_runs": len(runner.matrix(plan)),
                "client_connection_attempts": sum(
                    c["connections"] * c["connection_rounds"] for _, c in runner.matrix(plan)),
                "maximum_process_arena_bytes_by_role": {
                    role: (None if any(c["capacity_models"][role]["pool_per_process"]["reserved_arena_bytes"] is None
                                       for c in plan["cases"] if c["process_pool"] == "true") else
                           max(c["capacity_models"][role]["pool_per_process"]["reserved_arena_bytes"]
                               for c in plan["cases"] if c["process_pool"] == "true"))
                    for role in ("server", "client")},
            }
            cmd = ["python3", "tools/fbthrift-lab/run.py", str(path), "--output", str(results)]
            shell += [shlex.join(cmd + ["--validate-only"]), shlex.join(cmd),
                      shlex.join(["python3", "tools/fbthrift-lab/connection_pool_lab.py", "analyze",
                                  str(results), "--output", str(output / (name + "-connections.json"))])]
        write_json(output / "index.json", index)
        (output / "RUN-CONNECTIONS.sh").write_text("\n".join(shell) + "\n")
        print(json.dumps(index, indent=2))
        print("Run from project root:", shlex.join(["bash", str(output / "RUN-CONNECTIONS.sh")]))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError) as error:
        raise SystemExit(str(error)) from error
