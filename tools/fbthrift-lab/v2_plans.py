#!/usr/bin/env python3
"""Prepare v2 TCP/URMA plans without connecting to a host or starting a workload."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
from pathlib import Path, PurePosixPath
import shlex
import sys
import uuid

import run as runner


MEMORY_MODES = ("system", "hugetlb", "prefer_hugetlb")
DIAGNOSTIC_BASELINE_POINTS = ((64, 1), (64, 4), (65536, 1), (65536, 4))
DIAGNOSTIC_LAYERS = ("diagnostic-control", "app", "perf-stat", "perf-record",
                     "bpf-syscalls", "bpf-offcpu")
DEFAULT_PERF_EVENTS = (
    "task-clock,cycles,instructions,context-switches,cpu-migrations,page-faults,cache-misses")


def parse_diagnostic_points(value):
    """Select paired baseline loads without expanding the other test matrices."""
    if not isinstance(value, str):
        raise ValueError("diagnostic-points must be baseline or a size:inflight list")
    if value.strip() == "baseline":
        return DIAGNOSTIC_BASELINE_POINTS
    result = []
    for item in value.split(","):
        fields = item.strip().split(":")
        if len(fields) != 2 or not all(field.strip().isdigit() for field in fields):
            raise ValueError("diagnostic-points must be baseline or a size:inflight list")
        point = tuple(map(int, fields))
        if point not in DIAGNOSTIC_BASELINE_POINTS:
            raise ValueError("diagnostic points require size 64 or 65536 and inflight 1 or 4")
        if point in result:
            raise ValueError("duplicate diagnostic point: " + item.strip())
        result.append(point)
    return tuple(result)


def canonical_diagnostic_points(value):
    """Preserve named recipes; canonicalize the legacy size:inflight spelling."""
    if isinstance(value, str) and value.strip() in ("overview", "baseline"):
        return value.strip()
    return ",".join(f"{size}:{inflight}" for size, inflight in parse_diagnostic_points(value))


def checked_perf_events(value):
    # Leave perf's event/group syntax intact; unsupported events remain an
    # explicit capture failure rather than a silently changed experiment.
    if not isinstance(value, str) or not value.strip():
        raise ValueError("perf-events must not be empty")
    return value.strip()


def check_memory_settings(mode, page_bytes):
    if mode not in MEMORY_MODES:
        raise ValueError("memory_mode must be system, hugetlb or prefer_hugetlb")
    if (type(page_bytes) is not int or page_bytes < 0 or page_bytes > (1 << 62) or
            (page_bytes and (page_bytes < 4096 or page_bytes & (page_bytes - 1)))):
        raise ValueError("hugepage_bytes must be 0 (host default) or a power of two in 4096..2^62")
    if mode == "system" and page_bytes:
        raise ValueError("system memory_mode requires hugepage_bytes=0")
    return mode, page_bytes


def memory_settings(base, mode=None, page_bytes=None):
    """Preserve an unambiguous base choice; never resolve the remote default locally."""
    observed = set()
    for role in ("server", "client"):
        for case in base.get("cases", []):
            if case.get("transport") != "urma":
                continue
            argv = base[role]["argv"]
            flags = {}
            for i, arg in enumerate(argv):
                if arg.startswith("--urma_memory_mode=") or arg.startswith("--urma_hugepage_bytes="):
                    name, value = arg[2:].split("=", 1)
                    flags[name] = value
                elif arg in ("--urma_memory_mode", "--urma_hugepage_bytes"):
                    if i + 1 == len(argv):
                        raise ValueError("memory flag missing value")
                    flags[arg[2:]] = argv[i + 1]
            variables = {**base.get("variables", {}), **case}
            observed.add((runner.expand(flags.get("urma_memory_mode", "system"), variables),
                          int(runner.expand(flags.get("urma_hugepage_bytes", "0"), variables))))
    if len(observed) > 1 and (mode is None or page_bytes is None):
        raise ValueError("base memory settings differ; explicitly choose memory mode and hugepage bytes")
    old_mode, old_page = next(iter(observed), ("system", 0))
    selected_mode = old_mode if mode is None else mode
    selected_page = (0 if mode == "system" else old_page) if page_bytes is None else page_bytes
    return check_memory_settings(selected_mode, selected_page)


def memory_arguments(parser):
    parser.add_argument("--urma-memory-mode", "--urma_memory_mode", choices=MEMORY_MODES,
                        help="inherit base by default; hugetlb is strict, prefer_hugetlb permits recorded fallback")
    parser.add_argument("--urma-hugepage-bytes", "--urma_hugepage_bytes", type=int,
                        help="0 selects each host default; an explicit size permits exact capacity modeling")


def set_flag(plan, role, name, value):
    prefix = "--" + name
    clean, skip = [], False
    for arg in plan[role]["argv"]:
        if skip:
            skip = False
        elif arg == prefix:
            skip = True
        elif not arg.startswith(prefix + "="):
            clean.append(arg)
    clean.append(prefix + "=" + str(value))
    plan[role]["argv"] = clean


def check_base(base):
    runner.validate_plan(base)
    ports = {}
    for case in base.get("cases", []):
        if case.get("transport") in ("tcp", "urma"):
            port = case.get("port", base.get("variables", {}).get("port"))
            if not isinstance(port, int) or not 0 < port <= 65535:
                raise ValueError("base TCP/URMA cases require an integer port")
            if case["transport"] in ports and ports[case["transport"]] != port:
                raise ValueError("base has ambiguous ports for one transport")
            ports[case["transport"]] = port
    if set(ports) != {"tcp", "urma"}:
        raise ValueError("base must contain both TCP and URMA cases")
    for role in ("server", "client"):
        if "--transport={transport}" not in base[role]["argv"]:
            raise ValueError(role + " must contain --transport={transport}")
    for host, config in base["hosts"].items():
        if not PurePosixPath(config.get("artifact_root", "")).is_absolute():
            raise ValueError(host + ".artifact_root must be absolute")
    return ports


def resource_config(size, inflight, transfer_mode, memory_mode="system", hugepage_bytes=0):
    check_memory_settings(memory_mode, hugepage_bytes)
    # TX large slots and SEND RX frame slots have different native strides.
    if size == 2097152:
        slot_bytes, tx_slots = 4194304, 16
        rx_slots = 1024 if transfer_mode == "send" else 16
    elif size == 65536:
        slot_bytes, tx_slots = 262144, 32
        rx_slots = 256 if transfer_mode == "send" else 32
    elif size == 4096:
        # A 4-KiB application payload includes additional Thrift/Rocket bytes.
        # Keep an 8-KiB TX slot and allow multiple 4072-byte SEND fragments;
        # a 4-KiB slot would not hold the encoded request/response.
        slot_bytes = 8192
        tx_slots = max(64, 4 * inflight + 16)
        rx_slots = max(128, 4 * inflight + 16)
    else:
        slot_bytes = 8192
        tx_slots = max(64, 4 * inflight + 16)
        rx_slots = max(128, 4 * inflight + 16)
    if transfer_mode == "send":
        # Conservative per-connection envelope: provision for the global
        # inflight limit, even when several connections share that limit.
        # Two extra frames provide framing headroom, not an exact wire-size
        # assertion. Preserve all existing C=1/C=4 allocations.
        minimum_rx = ((size + 4071) // 4072 + 2) * inflight
        if minimum_rx > rx_slots:
            rx_slots = 1 << (minimum_rx - 1).bit_length()
    tx_stride = (slot_bytes + 24 + 63) & ~63
    rx_capacity = min(slot_bytes, 4072) if transfer_mode == "send" else slot_bytes
    rx_stride = (rx_capacity + 24 + 63) & ~63
    # TABLE-mode remote registration requires a 4 KiB aligned RX base.
    alignment_padding = (-tx_slots * tx_stride) % 4096 if transfer_mode == "write_imm" else 0
    data_bytes = tx_slots * tx_stride + alignment_padding + rx_slots * rx_stride
    logical_bytes = data_bytes + 64 * (tx_slots + rx_slots)
    mapped_bytes = (logical_bytes if memory_mode == "system" else
                    ((logical_bytes + hugepage_bytes - 1) // hugepage_bytes * hugepage_bytes
                     if hugepage_bytes else None))
    return {
        "slot_bytes": slot_bytes, "tx_slots": tx_slots, "rx_slots": rx_slots,
        "max_parts": tx_slots, "max_writes": max(64, inflight * 2),
        # This excludes descriptor/control storage and provider/driver memory.
        "estimated_data_arena_bytes_per_connection":
            data_bytes,
        "estimated_logical_arena_bytes_per_connection": logical_bytes,
        "estimated_mapped_arena_bytes_per_connection": mapped_bytes,
        "mapped_estimate_scope": ("system allocation" if memory_mode == "system" else
                                  "hugetlb candidate; prefer_hugetlb may fall back"),
    }


def make_case(ports, transport, size=64, inflight=1, connections=1,
              transfer_mode="send", poll_mode="adaptive", method="serialize_cpu",
              iobuf_mode="serialize_copy", batch_size=16, signal_every=16,
              moderation_count=-1, moderation_period_us=-1, idle_fallback="timer",
              memory_mode="system", hugepage_bytes=0):
    if transport == "tcp":
        memory_mode, hugepage_bytes = "system", 0
    return {
        "transport": transport, "port": ports[transport],
        "method": method, "payload_bytes": size,
        "inflight": inflight, "connections": connections,
        "transfer_mode": transfer_mode, "poll_mode": poll_mode,
        "idle_fallback": idle_fallback, "iobuf_mode": iobuf_mode,
        "batch_size": batch_size, "signal_every": signal_every,
        "moderation_count": moderation_count,
        "moderation_period_us": moderation_period_us,
        "memory_mode": memory_mode, "hugepage_bytes": hugepage_bytes,
        **resource_config(size, inflight, transfer_mode, memory_mode, hugepage_bytes),
    }


def paired_cases(ports, size, inflight=1, connections=1, **kwargs):
    yield make_case(ports, "tcp", size, inflight, connections, **kwargs)
    for mode in ("send", "write_imm", "read"):
        if size == 2097152 and mode == "send":
            continue
        yield make_case(ports, "urma", size, inflight, connections,
                        transfer_mode=mode, **kwargs)


def overview_cases(ports):
    """Bounded main-effect survey, not an exhaustive Cartesian product."""
    cases = []

    def add(size, inflight=1, connections=1, *, method="serialize_cpu",
            poll_mode="adaptive", idle_fallback="timer", urma_only=False):
        variants = [("urma", mode) for mode in ("send", "write_imm", "read")]
        if not urma_only:
            variants.insert(0, ("tcp", "send"))
        for transport, transfer_mode in variants:
            case = make_case(ports, transport, size, inflight, connections,
                             transfer_mode=transfer_mode, method=method,
                             poll_mode=poll_mode, idle_fallback=idle_fallback)
            cases.append(case)

    for size in (64, 4096, 65536, 2097152):
        add(size)
    for size, inflight, connections in (
            (64, 4, 1), (64, 16, 1), (64, 16, 4), (64, 64, 4),
            (65536, 4, 1), (65536, 16, 4)):
        add(size, inflight, connections)
    for method in ("noop_evb", "noop_cpu"):
        add(0, method=method)
    for method in ("serialize_evb", "echo_evb", "echo_cpu"):
        add(65536, 4, method=method)
    for size, inflight in ((64, 1), (65536, 4)):
        for poll, fallback in (("busy", "timer"), ("adaptive", "event"), ("event", "event")):
            add(size, inflight, poll_mode=poll,
                idle_fallback=fallback, urma_only=True)
    return cases


def diagnostic_campaign(plans, selection):
    """Describe actual generated work and bounded arena estimates, not host use."""
    selection = canonical_diagnostic_points(selection)
    cases = plans["diagnostic-control"]["cases"]
    families = {}
    for case in cases:
        family = "selected_points"
        if selection == "overview":
            if case["method"] != "serialize_cpu":
                family = "application"
            elif (case["poll_mode"], case["idle_fallback"]) != ("adaptive", "timer"):
                family = "polling"
            elif (case["inflight"], case["connections"]) != (1, 1):
                family = "load"
            else:
                family = "payload"
        families[family] = families.get(family, 0) + 1
    layers = {}
    for name in DIAGNOSTIC_LAYERS:
        plan = plans[name]
        runs = len(runner.matrix(plan))
        layers[name] = {
            "conditions": len(plan["cases"]), "repeats": plan["repeats"],
            "process_pair_runs": runs,
            "scheduled_workload_seconds": runs * (plan["warmup_ms"] + plan["duration_ms"]) / 1000,
        }
    urma = [case for case in cases if case["transport"] == "urma"]
    mapped = [case["estimated_mapped_arena_bytes_per_connection"]
              for case in urma]
    return {
        "selection": selection,
        "design": "bounded main effects and selected interactions; not a full Cartesian product",
        "conditions": len(cases), "family_conditions": families,
        "layers": layers,
        "process_pair_runs": sum(layer["process_pair_runs"] for layer in layers.values()),
        "scheduled_workload_seconds": sum(layer["scheduled_workload_seconds"] for layer in layers.values()),
        "duration_scope": "sum of per-run warmup + measurement; excludes setup, drain, close, profiling decode, functional gates and orchestration",
        "inflight_scope": "global client maximum across all connections and IO threads; not per connection",
        "resource_peak": {
            "estimated_logical_arena_bytes_per_endpoint": max(
                case["estimated_logical_arena_bytes_per_connection"] * case["connections"] for case in urma),
            "estimated_mapped_candidate_bytes_per_endpoint": (
                None if any(value is None for value in mapped) else max(
                    case["estimated_mapped_arena_bytes_per_connection"] * case["connections"] for case in urma)),
            "rx_slots_per_connection": max(case["rx_slots"] for case in urma),
            "scope": "one simultaneous process pair, arenas only; excludes provider/driver, descriptors, stacks, metadata and profiling storage; HugeTLB is a candidate, not observed allocation",
        },
        "hardware_requirements": {
            "large_send": {"max_jfr_depth": 1024, "max_jfc_depth": 1040}
        } if any(case["transport"] == "urma" and case["transfer_mode"] == "send"
                 and case["payload_bytes"] == 2097152 for case in cases) else {},
        "not_covered": ["process memory pools and churn (separate connection plans)",
                        "open-loop rate saturation and asymmetric request/response sizes",
                        "multi-IO-thread and NUMA-placement sweeps", "provider/driver hardware network counters",
                        "per-SDK-call and per-WR latency instrumentation"],
    }


def build_plan(base, namespace, name, cases, purpose, *,
               functional=False, profile="none", strict=True, repeats=2,
               perf_events=DEFAULT_PERF_EVENTS):
    plan = copy.deepcopy(base)
    plan.update(
        purpose=purpose, expected_transport="{transport}",
        cases=cases, matrix={}, repeats=1 if functional else repeats,
        randomize=not functional, random_seed=20261020,
        warmup_ms=200 if functional else 500,
        duration_ms=500 if functional else 2000,
        drain_ms=5000, timeout_seconds=90,
        collector={"enabled": True, "interval_ms": 1000, "smaps_interval_ms": 5000},
        profile={"mode": "none"},
        urma_requirements={
            "strict_zero_copy": strict, "transfer_mode": "{transfer_mode}",
            "poll_mode": "{poll_mode}", "idle_fallback": "{idle_fallback}",
            "memory_mode": "{memory_mode}", "hugepage_bytes": "{hugepage_bytes}",
        },
    )
    # ThriftServer allows its worker join up to 20s. Leave that framework
    # shutdown time plus transport drain margin after the measured workload;
    # this does not extend the workload timeout or accept a forced exit.
    plan["server"]["shutdown_grace_seconds"] = 30
    for settings in plan["hosts"].values():
        settings["artifact_root"] = str(
            PurePosixPath(settings["artifact_root"]) / namespace / name)
    both = {
        "transport": "{transport}", "port": "{port}",
        "iobuf_mode": "{iobuf_mode}",
        "urma_strict_zero_copy": str(strict).lower(),
        "urma_memory_mode": "{memory_mode}", "urma_hugepage_bytes": "{hugepage_bytes}",
        "urma_transfer_mode": "{transfer_mode}",
        "urma_poll_mode": "{poll_mode}", "urma_idle_fallback": "{idle_fallback}",
        "urma_batch_size": "{batch_size}", "urma_signal_every": "{signal_every}",
        "urma_slot_bytes": "{slot_bytes}", "urma_tx_slots": "{tx_slots}",
        "urma_rx_slots": "{rx_slots}", "urma_max_parts": "{max_parts}",
        "urma_max_writes": "{max_writes}", "urma_send_chunk_bytes": 4072,
        "urma_cq_moderation_count": "{moderation_count}",
        "urma_cq_moderation_period_us": "{moderation_period_us}",
        "urma_spin_ns": 50000, "urma_min_spin_ns": 8000,
        "urma_polls_per_turn": 8, "urma_poll_turn_ns": 25000,
        "urma_idle_poll_min_ns": 10000, "urma_idle_poll_max_ns": 1000000,
    }
    for role in ("server", "client"):
        for key, value in both.items():
            set_flag(plan, role, key, value)
    for flag in ("sample_every", "profile_every", "scheduler_sample_every"):
        set_flag(plan, "server", flag, 0)
    set_flag(plan, "server", "enable_observer", "false")
    set_flag(plan, "server", "verify_request", str(functional).lower())
    set_flag(plan, "server", "max_request_bytes", max(c["payload_bytes"] for c in cases))
    set_flag(plan, "server", "max_response_bytes", max(c["payload_bytes"] for c in cases))
    set_flag(plan, "client", "verify_payload", str(functional).lower())
    for key, value in {
        "sample_every": 0, "load_model": "closed_loop", "rate_rps": 0,
        "method": "{method}", "request_bytes": "{payload_bytes}",
        "response_bytes": "{payload_bytes}", "inflight": "{inflight}",
        "connections": "{connections}", "warmup_ms": "{warmup_ms}",
        "duration_ms": "{duration_ms}", "timeout_ms": 5000,
    }.items():
        set_flag(plan, "client", key, value)
    if profile != "none":
        plan.update(warmup_ms=2000, duration_ms=15000)
        if profile == "app":
            set_flag(plan, "server", "enable_observer", "true")
            for flag in ("sample_every", "profile_every", "scheduler_sample_every"):
                set_flag(plan, "server", flag, 1000)
            set_flag(plan, "server", "profile_contexts", 4096)
            set_flag(plan, "server", "profile_records", 200000)
            set_flag(plan, "client", "sample_every", 1000)
            set_flag(plan, "client", "max_samples", 200000)
        else:
            plan["profile"] = {
                "mode": profile, "roles": ["server", "client"], "duration_seconds": 10}
            if profile == "perf-stat":
                plan["profile"]["events"] = checked_perf_events(perf_events)
            elif profile == "perf-record":
                plan["profile"].update(
                    frequency=99, call_graph="dwarf,8192", decode=True, per_thread=True,
                    decode_timeout_seconds=300, detail="summary", inline=False)
    return plan


def generate(base, namespace, *, memory_mode=None, hugepage_bytes=None,
             diagnostic_points="64:1", perf_events=DEFAULT_PERF_EVENTS):
    ports = check_base(base)
    memory_mode, hugepage_bytes = memory_settings(base, memory_mode, hugepage_bytes)
    selection = canonical_diagnostic_points(diagnostic_points)
    points = None if selection == "overview" else parse_diagnostic_points(selection)
    perf_events = checked_perf_events(perf_events)
    specs = {}

    def add(name, cases, purpose, **kwargs):
        selected = []
        for case in cases:
            if case["transport"] == "urma":
                case.update(memory_mode=memory_mode, hugepage_bytes=hugepage_bytes)
                case.update(resource_config(case["payload_bytes"], case["inflight"],
                                            case["transfer_mode"], memory_mode, hugepage_bytes))
            selected.append(case)
        specs[name] = build_plan(base, namespace, name, selected, purpose, **kwargs)

    add("functional",
        (case for method in ("serialize_cpu", "echo_cpu")
         for size in (64, 65536, 2097152)
         for case in paired_cases(ports, size, method=method)),
        "Both directions verify bytes; strict URMA ordinary binary and IOBuf serialize_copy",
        functional=True)
    add("comparison",
        (case for size, concurrencies in ((64, (1, 4)), (65536, (1, 4)), (2097152, (1,)))
         for c in concurrencies for case in paired_cases(ports, size, c)),
        "Short paired TCP/URMA ordinary binary baseline; no profiling or byte verification")
    add("functional-send-large",
        (make_case(ports, transport, 2097152) for transport in ("tcp", "urma")),
        "Conditional 2-MiB SEND byte verification; requires native RX depth >=1024 and CQ depth >=1040",
        functional=True)
    add("codec",
        (case for method in ("serialize_evb", "serialize_cpu", "echo_evb", "echo_cpu")
         for size in (64, 65536, 2097152)
         for case in paired_cases(ports, size, method=method)),
        "Separate ordinary binary and IOBuf serialize_copy paths; EVB versus CPU dispatch")
    add("legacy-staging",
        (case for size in (64, 65536)
         for case in paired_cases(ports, size, method="echo_cpu", iobuf_mode="shared")),
        "Compatibility reference: shared IOBuf may require transport staging; not zero-copy acceptance",
        strict=False)
    add("concurrency-small",
        (case for c in (1, 4, 16, 64) for k in (1, 4)
         for case in paired_cases(ports, 64, c, k)),
        "64-byte concurrency/connection scan; 8-KiB slots and at least 4*C+16 TX slots")
    poll_cases = []
    for c in (1, 16):
        poll_cases.append(make_case(ports, "tcp", inflight=c))
        for mode in ("send", "write_imm", "read"):
            for poll, fallback in (("busy", "timer"), ("adaptive", "timer"),
                                   ("adaptive", "event"), ("event", "event")):
                poll_cases.append(make_case(
                    ports, "urma", inflight=c, transfer_mode=mode,
                    poll_mode=poll, idle_fallback=fallback))
    add("polling", poll_cases, "Polling ablation; adaptive timer/event fallback kept separate")
    add("batch-signal",
        (make_case(ports, "urma", size, 4, transfer_mode=mode,
                   batch_size=batch, signal_every=signal)
         for size in (64, 65536) for mode in ("send", "write_imm", "read")
         for batch, signal in ((16, 16), (1, 16), (16, 1))),
        "One setting changed from batch16/signal16; batch tails are still signaled")
    add("moderation",
        (make_case(ports, "urma", inflight=c, poll_mode="event",
                   idle_fallback="event", moderation_count=count,
                   moderation_period_us=period)
         for c in (1, 16)
         for count, period in ((-1, -1), (8, -1), (-1, 4), (8, 4))),
        "Optional provider-dependent JFC moderation; fail explicitly if unsupported")
    diagnostic_cases = (overview_cases(ports) if selection == "overview" else
                        [case for size, inflight in points
                         for case in paired_cases(ports, size, inflight)])
    add("diagnostic-control", diagnostic_cases,
        "Uninstrumented control at the selected diagnostic points and matching measurement windows")
    specs["diagnostic-control"].update(warmup_ms=2000, duration_ms=15000)
    for mode in ("app", "perf-stat", "perf-record", "bpf-syscalls", "bpf-offcpu"):
        add(mode, diagnostic_cases,
            "Separate both-endpoint " + mode + " diagnostic; do not merge with baseline",
            profile=mode, perf_events=perf_events)
    if selection == "overview":
        # Noop is an explicit protocol/dispatch floor. The survey varies the
        # method, not business CPU work; do not inherit a custom base workload.
        for name in DIAGNOSTIC_LAYERS:
            set_flag(specs[name], "client", "work_iterations", 0)
        # Large-message points have fewer RPCs. Use a declared 1/100 sample
        # rate across the survey's app layer, retaining fixed record limits.
        # The paired control quantifies its overhead; other layers stay off.
        for flag in ("sample_every", "profile_every", "scheduler_sample_every"):
            set_flag(specs["app"], "server", flag, 100)
        set_flag(specs["app"], "client", "sample_every", 100)
    # Validate all placeholder expansion locally; no host agent is created.
    from poll_timer_plan import inherit as inherit_poll_timer
    for plan in specs.values():
        inherit_poll_timer(base, plan)
        runner.validate_plan(plan)
        for repeat, case in runner.matrix(plan):
            variables = {
                **plan.get("variables", {}), **case, "run_id": "validation",
                "artifact_dir": "/validation", "repeat_index": repeat,
                "warmup_ms": plan["warmup_ms"], "duration_ms": plan["duration_ms"],
                "drain_ms": plan["drain_ms"],
            }
            for role in ("server", "client"):
                runner.start_spec(plan[role], variables, role)
            runner.expand(plan["urma_requirements"], variables)
    return specs


def main():
    parser = argparse.ArgumentParser(
        description="Derive v2 functional, comparison, ablation and profiler JSON plans locally; no SSH/RPC.")
    parser.add_argument("--base", required=True, type=Path,
                        help="two-host-plan.json from the deployed entry point")
    parser.add_argument("--output", required=True, type=Path,
                        help="new directory; existing directories are never overwritten")
    parser.add_argument("--diagnostic-points", default="64:1",
                        help="app/perf/BPF loads: overview (78 conditions), baseline, or size:inflight pairs; legacy sizes 64/65536, inflight 1/4")
    parser.add_argument("--perf-events", default=DEFAULT_PERF_EVENTS,
                        help="perf-stat event/group expression; unsupported events are not silently removed")
    memory_arguments(parser)
    args = parser.parse_args()
    try:
        args.diagnostic_points = canonical_diagnostic_points(args.diagnostic_points)
        points = (None if args.diagnostic_points == "overview" else
                  parse_diagnostic_points(args.diagnostic_points))
        args.perf_events = checked_perf_events(args.perf_events)
    except ValueError as error:
        parser.error(str(error))
    base_path = args.base.resolve()
    base = json.loads(base_path.read_text())
    output = args.output.resolve()
    namespace = "v2-" + uuid.uuid4().hex
    plans = generate(base, namespace, memory_mode=args.urma_memory_mode,
                     hugepage_bytes=args.urma_hugepage_bytes,
                     diagnostic_points=args.diagnostic_points, perf_events=args.perf_events)
    output.mkdir(parents=True, exist_ok=False)
    index = {
        "schema_version": 1, "status": "prepared_not_executed",
        "base_plan": str(base_path),
        "base_sha256": hashlib.sha256(base_path.read_bytes()).hexdigest(),
        "generator_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "artifact_namespace": namespace,
        "diagnostic_points": args.diagnostic_points if points is None else points,
        "diagnostic_campaign": diagnostic_campaign(plans, args.diagnostic_points), "plans": {},
        "notes": [
            "No binary, RPC, SSH or profiler was executed during generation.",
            "Default: functional then comparison. Optional plans are not automatically executed.",
            "2-MiB SEND is conditional: RX depth>=1024, CQ depth>=1040, native small SEND RX stride.",
            "If hardware capability is insufficient, retain an explicit skipped result; never silently reduce payload.",
            "Data estimates exclude control storage; logical/mapped arena estimates include it, but exclude provider/driver/C++ memory.",
            "hugepage_bytes=0 is resolved on the endpoint; mapped estimate remains unknown, never an assumed 2-MiB default.",
            "prefer_hugetlb may fall back with a recorded reason; compare actual memory profiles and do not label fallback runs as hugepage results.",
            "All URMA strict plans require actual both-endpoint transport, complete capture and zero staging copy.",
            "legacy-staging is a separate compatibility comparison, not strict zero-copy evidence.",
            "App/perf/BPF each run independently; diagnostic throughput is not the uninstrumented baseline.",
            "polling/codec/batch/moderation plans are ablations, not independent effects that may be added.",
            "Per-WR post-to-CQE/callback latency and steady-state registration uprobes are not provided by these plans.",
        ],
    }
    for name, plan in plans.items():
        path = output / (name + ".json")
        path.write_text(json.dumps(plan, indent=2) + "\n")
        index["plans"][name] = {
            "path": str(path), "purpose": plan["purpose"],
            "estimated_rounds": len(runner.matrix(plan)),
            "default_run": name in ("functional", "comparison"),
            "requirements": plan["urma_requirements"],
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "max_estimated_data_arena_bytes_per_endpoint": max(
                c["estimated_data_arena_bytes_per_connection"] * c["connections"]
                for c in plan["cases"] if c["transport"] == "urma"),
            "max_estimated_logical_arena_bytes_per_endpoint": max(
                c["estimated_logical_arena_bytes_per_connection"] * c["connections"]
                for c in plan["cases"] if c["transport"] == "urma"),
            "max_estimated_mapped_candidate_bytes_per_endpoint": (
                None if any(c["estimated_mapped_arena_bytes_per_connection"] is None
                            for c in plan["cases"] if c["transport"] == "urma") else
                max(c["estimated_mapped_arena_bytes_per_connection"] * c["connections"]
                    for c in plan["cases"] if c["transport"] == "urma")),
        }
    (output / "index.json").write_text(json.dumps(index, indent=2) + "\n")
    commands = ["#!/usr/bin/env bash", "set -euo pipefail",
                "# Run from the deployed project root; byte validation must pass first."]
    for name in ("functional", "comparison"):
        path = index["plans"][name]["path"]
        cmd = ["python3", "tools/fbthrift-lab/run.py", path,
               "--output", str(output / (name + "-results"))]
        commands.extend([shlex.join(cmd + ["--validate-only"]), shlex.join(cmd)])
    (output / "RUN-DEFAULT.sh").write_text("\n".join(commands) + "\n")
    print(json.dumps({"index": str(output / "index.json"),
                      "plans": {k: v["estimated_rounds"]
                                for k, v in index["plans"].items()}}, indent=2))
    print("Run from deployed project root:", shlex.join(["bash", str(output / "RUN-DEFAULT.sh")]))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError) as error:
        raise SystemExit(str(error)) from error
