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


def resource_config(size, inflight, transfer_mode):
    # TX large slots and SEND RX frame slots have different native strides.
    if size == 2097152:
        slot_bytes, tx_slots = 4194304, 16
        rx_slots = 1024 if transfer_mode == "send" else 16
    elif size == 65536:
        slot_bytes, tx_slots = 262144, 32
        rx_slots = 256 if transfer_mode == "send" else 32
    else:
        slot_bytes = 8192
        tx_slots = max(64, 4 * inflight + 16)
        rx_slots = max(128, 4 * inflight + 16)
    tx_stride = (slot_bytes + 24 + 63) & ~63
    rx_capacity = min(slot_bytes, 4072) if transfer_mode == "send" else slot_bytes
    rx_stride = (rx_capacity + 24 + 63) & ~63
    # TABLE-mode remote registration requires a 4 KiB aligned RX base.
    alignment_padding = (-tx_slots * tx_stride) % 4096 if transfer_mode == "write_imm" else 0
    return {
        "slot_bytes": slot_bytes, "tx_slots": tx_slots, "rx_slots": rx_slots,
        "max_parts": tx_slots, "max_writes": max(64, inflight * 2),
        # This excludes descriptor/control storage and provider/driver memory.
        "estimated_data_arena_bytes_per_connection":
            tx_slots * tx_stride + alignment_padding + rx_slots * rx_stride,
    }


def make_case(ports, transport, size=64, inflight=1, connections=1,
              transfer_mode="send", poll_mode="adaptive", method="serialize_cpu",
              iobuf_mode="serialize_copy", batch_size=16, signal_every=16,
              moderation_count=-1, moderation_period_us=-1, idle_fallback="timer"):
    return {
        "transport": transport, "port": ports[transport],
        "method": method, "payload_bytes": size,
        "inflight": inflight, "connections": connections,
        "transfer_mode": transfer_mode, "poll_mode": poll_mode,
        "idle_fallback": idle_fallback, "iobuf_mode": iobuf_mode,
        "batch_size": batch_size, "signal_every": signal_every,
        "moderation_count": moderation_count,
        "moderation_period_us": moderation_period_us,
        **resource_config(size, inflight, transfer_mode),
    }


def paired_cases(ports, size, inflight=1, connections=1, **kwargs):
    yield make_case(ports, "tcp", size, inflight, connections, **kwargs)
    for mode in ("send", "write_imm", "read"):
        if size == 2097152 and mode == "send":
            continue
        yield make_case(ports, "urma", size, inflight, connections,
                        transfer_mode=mode, **kwargs)


def build_plan(base, namespace, name, cases, purpose, *,
               functional=False, profile="none", strict=True, repeats=2):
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
                plan["profile"]["events"] = (
                    "task-clock,cycles,instructions,context-switches,"
                    "cpu-migrations,page-faults,cache-misses")
            elif profile == "perf-record":
                plan["profile"].update(
                    frequency=99, call_graph="dwarf,8192", decode=True, per_thread=True)
    return plan


def generate(base, namespace):
    ports = check_base(base)
    specs = {}

    def add(name, cases, purpose, **kwargs):
        specs[name] = build_plan(base, namespace, name, list(cases), purpose, **kwargs)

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
    for mode in ("app", "perf-stat", "perf-record", "bpf-syscalls", "bpf-offcpu"):
        add(mode, paired_cases(ports, 64, 16),
            "Separate both-endpoint " + mode + " diagnostic; do not merge with baseline",
            profile=mode)
    # Validate all placeholder expansion locally; no host agent is created.
    for plan in specs.values():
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
    args = parser.parse_args()
    base_path = args.base.resolve()
    base = json.loads(base_path.read_text())
    output = args.output.resolve()
    namespace = "v2-" + uuid.uuid4().hex
    plans = generate(base, namespace)
    output.mkdir(parents=True, exist_ok=False)
    index = {
        "schema_version": 1, "status": "prepared_not_executed",
        "base_plan": str(base_path),
        "base_sha256": hashlib.sha256(base_path.read_bytes()).hexdigest(),
        "generator_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "artifact_namespace": namespace, "plans": {},
        "notes": [
            "No binary, RPC, SSH or profiler was executed during generation.",
            "Default: functional then comparison. Optional plans are not automatically executed.",
            "2-MiB SEND is conditional: RX depth>=1024, CQ depth>=1040, native small SEND RX stride.",
            "If hardware capability is insufficient, retain an explicit skipped result; never silently reduce payload.",
            "Arena estimates exclude control/descriptors/provider/driver memory; actual reserved/RSS/memlock decide admission.",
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
