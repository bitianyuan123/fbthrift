#!/usr/bin/env python3
"""Run one owned server/client pair at a time and retain all raw artifacts."""
from __future__ import annotations

import argparse
import base64
import concurrent.futures
import hashlib
import itertools
import json
import math
import os
import random
import re
import select
import shlex
import subprocess
import sys
import time
import uuid
from pathlib import Path
from collections import deque

from analyze import analyze_matrix
from collect import dump_json
from profile_decode_summary import decode_summary
import binary_identity

HERE = Path(__file__).resolve().parent
MAX_AGENT_RESPONSE_BYTES = 16 * 1024 * 1024
PROGRESS_INTERVAL_SECONDS = 15


class DiagnosticPhase:
    """Durable, bounded progress; stderr never changes the JSON stdout protocol."""
    def __init__(self, run, directory, role, phase):
        self.run, self.directory = run, directory
        self.role, self.phase = role, phase
        self.started = time.monotonic()
        self.last_emitted = self.started
        self.record = {"status": "running", "start_realtime_ns": time.time_ns(),
                       "elapsed_seconds": 0}
        if phase.endswith("retrieval"):
            self.record.update(bytes=0, files=0, bytes_scope="retrieved_artifacts")

    def emit(self, event):
        self.record["elapsed_seconds"] = round(time.monotonic() - self.started, 6)
        dump_json(self.directory / "run.json", self.run)
        print(json.dumps({"event": "diagnostic_phase", "transition": event,
                          "run_id": self.run["run_id"], "role": self.role,
                          "phase": self.phase, **self.record}, ensure_ascii=False),
              file=sys.stderr, flush=True)
        self.last_emitted = time.monotonic()

    def __enter__(self):
        self.run.setdefault("diagnostic_phases", {}).setdefault(self.role, {})[self.phase] = self.record
        self.emit("start")
        return self

    def progress(self, **fields):
        self.record.update(fields)
        if time.monotonic() - self.last_emitted >= PROGRESS_INTERVAL_SECONDS:
            self.emit("progress")

    def __exit__(self, kind, error, traceback):
        self.record["status"] = "failed" if error is not None else "completed"
        if error is not None:
            self.record["error"] = (type(error).__name__ + ": " + str(error))[:500]
        self.emit("end")


class Host:
    def __init__(self, config):
        self.config = config
        argv = [config.get("python", "python3"), "-u", str(HERE / "host_agent.py")]
        if config.get("ssh"):
            destination = config["ssh"]
            if destination.startswith("-") or any(c.isspace() for c in destination):
                raise ValueError("ssh must be one host alias, optionally user@host")
            remote = [config.get("python", "python3"), "-u",
                      str(Path(config["agent_dir"]) / "host_agent.py")]
            argv = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", destination, shlex.join(remote)]
        self.process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True, bufsize=1)
        self.root = None
        self.request_id = 0
        self.protocol_error = None

    def rpc(self, op, *, rpc_timeout=120, progress=None, **kwargs):
        if self.protocol_error:
            raise RuntimeError("host agent channel unavailable: " + self.protocol_error)
        self.request_id += 1
        try:
            self.process.stdin.write(json.dumps({"op": op, "request_id": self.request_id, **kwargs}) + "\n")
            self.process.stdin.flush()
            deadline = time.monotonic() + rpc_timeout
            line = bytearray()
            while b"\n" not in line:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("host agent response timed out for " + op)
                wait = min(remaining, PROGRESS_INTERVAL_SECONDS) if progress else remaining
                ready = select.select([self.process.stdout], [], [], wait)[0]
                if progress:
                    progress()
                if not ready:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("host agent response timed out for " + op)
                    continue
                part = os.read(self.process.stdout.fileno(), 65536)
                if not part:
                    error = self.process.stderr.read() if self.process.poll() is not None else ""
                    raise RuntimeError("host agent ended: " + error)
                line.extend(part)
                if len(line) > MAX_AGENT_RESPONSE_BYTES:
                    raise RuntimeError("host agent response exceeds size limit for " + op)
            response = json.loads(line)
            if response.get("request_id") != self.request_id:
                raise RuntimeError("host agent response ID mismatch for " + op + "; deploy matching runner/agent")
            if type(response.get("ok")) is not bool or ("result" if response["ok"] else "error") not in response:
                raise RuntimeError("invalid host agent response for " + op)
        except Exception as exc:
            # A late response must never be mistaken for the next operation.
            self.protocol_error = str(exc)
            raise
        if not response["ok"]:
            raise RuntimeError(response["error"])
        return response["result"]

    def initialize(self, directory, repositories, binaries, probe_tools, metadata_files=()):
        data = self.rpc("initialize", artifact_dir=str(directory), repositories=repositories,
                        binaries=binaries, probe_tools=probe_tools, metadata_files=metadata_files)
        self.root = data["artifact_dir"]
        return data

    def read(self, name, limit=262144):
        result = self.rpc("read", name=name, limit=limit)
        return base64.b64decode(result["data_b64"]) if result["status"] == "valid" else None

    def retrieve(self, destination, *, exclude=(), progress=None):
        destination.mkdir(parents=True, exist_ok=True)
        names = [name for name in self.rpc("list", progress=progress) if name not in exclude]
        # Preserve endpoint records before potentially large profiler data.
        names.sort(key=lambda name: (name.endswith(".data"), name))
        total_bytes = 0
        for index, name in enumerate(names):
            path = destination / name
            path.parent.mkdir(parents=True, exist_ok=True)
            offset = 0
            partial = path.with_name(path.name + ".part")
            with partial.open("wb") as stream:
                while True:
                    result = self.rpc("read", name=name, offset=offset, limit=1048576,
                                      progress=progress)
                    if result["status"] != "valid":
                        raise RuntimeError("artifact disappeared: " + name)
                    chunk = base64.b64decode(result["data_b64"])
                    stream.write(chunk)
                    total_bytes += len(chunk)
                    if progress:
                        progress(bytes=total_bytes, files=index, total_files=len(names),
                                 current_file=name[:240])
                    offset = result["next_offset"]
                    if offset >= result["size"]:
                        break
            partial.replace(path)
            if progress:
                progress(bytes=total_bytes, files=index + 1, total_files=len(names))
        return names

    def close(self):
        try:
            if not self.protocol_error:
                self.rpc("quit", rpc_timeout=10)
        except (BrokenPipeError, RuntimeError, OSError):
            pass
        try:
            self.process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            self.process.communicate(timeout=5)


def expand(value, variables):
    if isinstance(value, str):
        return value.format_map(variables)
    if isinstance(value, list):
        return [expand(item, variables) for item in value]
    if isinstance(value, dict):
        return {key: expand(item, variables) for key, item in value.items()}
    return value


def validate_plan(plan):
    if plan.get("schema_version") != 1:
        raise ValueError("schema_version must be 1")
    for role in ("server", "client"):
        endpoint = plan.get(role, {})
        if not isinstance(endpoint.get("argv"), list) or not endpoint["argv"]:
            raise ValueError(role + ".argv must be a nonempty array")
        if not all(isinstance(arg, str) for arg in endpoint["argv"]):
            raise ValueError(role + ".argv elements must be strings")
        host = endpoint.get("host", "local")
        if host not in plan.get("hosts", {"local": {}}):
            raise ValueError(role + ".host is not in hosts")
        if "shutdown_grace_seconds" in endpoint:
            grace = endpoint["shutdown_grace_seconds"]
            try:
                valid_grace = type(grace) in (int, float) and math.isfinite(grace) and grace > 0
            except OverflowError:
                valid_grace = False
            if not valid_grace:
                raise ValueError(role + ".shutdown_grace_seconds must be a finite positive number")
    for name, values in plan.get("matrix", {}).items():
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name) or not isinstance(values, list) or not values:
            raise ValueError("matrix axes must be nonempty arrays with simple names")
    cases = plan.get("cases", [{}])
    if not isinstance(cases, list) or not cases or not all(isinstance(case, dict) for case in cases):
        raise ValueError("cases must be a nonempty array of objects")
    if any(set(case) & set(plan.get("matrix", {})) for case in cases):
        raise ValueError("case keys must not overlap matrix axes")
    from poll_timer_plan import validate as validate_poll_timer
    validate_poll_timer(plan)
    if not isinstance(plan.get("repeats", 1), int) or plan.get("repeats", 1) < 1:
        raise ValueError("repeats must be positive integer")
    for name in ("duration_ms", "timeout_seconds"):
        if name in plan and plan[name] <= 0:
            raise ValueError(name + " must be positive")
    profile = plan.get("profile", {})
    if 'binary_requirements' in plan:
        binary_identity.validate_requirements(plan['binary_requirements'])
    if profile.get("mode", "none") not in ("none", "perf-stat", "perf-record", "bpf-syscalls", "bpf-offcpu"):
        raise ValueError("unknown profile.mode")
    if profile.get("mode", "none") != "none":
        roles = profile.get("roles", ["server", "client"])
        if (not isinstance(roles, list) or not roles or
                any(role not in ("server", "client") for role in roles) or
                len(set(roles)) != len(roles)):
            raise ValueError("profile.roles must be a nonempty unique list of server/client")
    budget = profile.get("decode_timeout_seconds", 300)
    if type(budget) not in (int, float) or not math.isfinite(budget) or not 0 < budget <= 3600:
        raise ValueError("profile.decode_timeout_seconds must be finite and in (0, 3600]")
    if profile.get("detail", "summary") not in ("summary", "full"):
        raise ValueError("profile.detail must be summary or full")
    if type(profile.get("inline", False)) is not bool:
        raise ValueError("profile.inline must be boolean")
    if plan.get("collector", {}).get("interval_ms", 500) < 20:
        raise ValueError("collector interval_ms below 20 ms is not supported")
    return plan


def matrix(plan):
    axes = plan.get("matrix", {})
    keys = list(axes)
    points = [{**case, **dict(zip(keys, values))}
              for case in plan.get("cases", [{}])
              for values in itertools.product(*(axes[key] for key in keys))]
    # Alternate comparable transports instead of running all TCP, then all URMA.
    cases = [(repeat, point) for repeat in range(plan.get("repeats", 1)) for point in points]
    if plan.get("randomize"):
        random.Random(plan.get("random_seed", 1)).shuffle(cases)
    return cases


def start_spec(endpoint, variables, role):
    spec = expand({key: endpoint[key] for key in ("argv", "cwd", "env") if key in endpoint}, variables)
    if endpoint.get("cpu_set"):
        spec["argv"] = ["taskset", "--cpu-list", expand(endpoint["cpu_set"], variables), *spec["argv"]]
    if "numa_node" in endpoint:
        spec["argv"] = ["numactl", "--membind", str(endpoint["numa_node"]), *spec["argv"]]
    spec["role"] = role
    return spec


def wait_ready(host, endpoint, timeout):
    ready = endpoint.get("ready_file", "server.ready")
    started = time.monotonic()
    while time.monotonic() - started < timeout:
        state = host.rpc("poll")["server"]
        if state["returncode"] is not None:
            raise RuntimeError("server exited before ready: " + str(state["returncode"]))
        content = host.read(ready, 65536)
        if content:
            try:
                return json.loads(content)
            except json.JSONDecodeError:
                return {"status": "ready_file_present", "content": content.decode(errors="replace")}
        time.sleep(0.05)
    raise TimeoutError("server readiness file not observed: " + ready)


def profile_results(host, role, mode, start=None, requested=True):
    if mode == "none" or not requested:
        return {"status": "not_requested"}
    state = host.rpc("poll").get(role + "_profiler")
    if not state:
        return {"status": (start or {}).get("status", "not_started"),
                **({"start_error": start["error"]} if start and "error" in start else {})}
    stderr = host.read(role + "_profiler.stderr", 65536)
    text = stderr.decode(errors="replace") if stderr else ""
    status = "running" if state["returncode"] is None else ("valid_tool_exit" if state["returncode"] == 0 else "failed")
    if any(needle in text.lower() for needle in ("permission", "not permitted", "access denied")):
        status = "permission_denied"
    result = {"status": status, "returncode": state["returncode"], "stderr": text}
    if mode == "perf-stat":
        content = host.read(role + ".perf-stat.txt", 1048576)
        result["event_validity"] = "inspect individual events and time_running; zero exit is not all events supported"
        if content:
            decoded = content.decode(errors="replace")
            result["not_supported"] = decoded.count("<not supported>")
            result["not_counted"] = decoded.count("<not counted>")
            if result["not_supported"] or result["not_counted"]:
                result["status"] = "partial_events"
    if mode.startswith("bpf"):
        result["loss_status"] = "inspect raw stderr; absence of a printed loss line is not proof of zero loss"
    return result


def validate_bpf_capture(run, directory):
    """Keep business success separate from missing/empty requested diagnostics."""
    from host_agent import bpf_capture_evidence
    profile = run.get("effective_plan", {}).get("profile", {})
    mode = profile.get("mode")
    if mode not in ("bpf-syscalls", "bpf-offcpu"):
        return
    for role in profile.get("roles", ["server", "client"]):
        metadata = run.setdefault("profiles", {}).setdefault(role, {})
        reason = None
        if metadata.get("status") != "valid_tool_exit":
            reason = "profiler " + str(metadata.get("status", "not_started"))
        else:
            source = directory / role / (role + "." + mode + ".txt")
            try:
                with source.open("rb") as stream:
                    content = stream.read(8 * 1024 * 1024 + 1)
                if len(content) > 8 * 1024 * 1024:
                    reason = "aggregate exceeds validation read limit"
                else:
                    evidence = bpf_capture_evidence(content.decode(errors="replace"), mode)
                    metadata["aggregate_evidence"] = evidence
                    if not evidence["sample_evidence"]:
                        reason = "no positive aggregate evidence"
                    elif evidence["unrecognized_aggregate_rows"] or evidence["oversized_lines"]:
                        reason = "aggregate format incomplete"
            except OSError as error:
                reason = "aggregate unavailable: " + type(error).__name__
        metadata["capture_validation"] = {"status": "incomplete" if reason else "recorded",
                                          "reason": reason,
                                          "scope": "requested endpoint; not loss or exact-window validation"}
        if reason:
            fail_run(run, "profile_capture", role + ": " + reason)


def fail_run(run, stage, error):
    """Keep the first cause; later missing evidence must not hide a crash."""
    run["status"] = "failed"
    run.setdefault("error", error)
    run.setdefault("failure_stage", stage)
    run.setdefault("failures", []).append({"stage": stage, "error": error})


def diagnostic_failure_only(run):
    """Only independent diagnostic work may continue after these failures."""
    failures = run.get("failures", [])
    if run.get("status") != "failed" or not failures or run.get("workload_status") != "completed":
        return False
    if any(item.get("stage") not in ("profile_decode", "profile_retrieval", "profile_capture") for item in failures):
        return False
    for role in ("server", "client"):
        endpoint = run.get(role + "_exit", {})
        if endpoint.get("returncode") != 0 or endpoint.get("termination", {}).get("forced_kill"):
            return False
        if run.get("artifact_retrieval", {}).get(role, {}).get("status") != "recorded":
            return False
    if run.get("effective_plan", {}).get("expected_transport") is not None:
        if any(run.get(key, {}).get("status") not in ("valid", "not_requested") for key in (
                "transport_validation", "urma_feature_validation")):
            return False
    return True


def check_endpoint_exit(run, role, result):
    code = result.get("returncode")
    forced = result.get("termination", {}).get("forced_kill", False)
    if code != 0 or forced:
        detail = f"{role} exited with returncode={code}"
        if forced:
            detail += " after shutdown grace expired (SIGKILL)"
        elif isinstance(code, int) and code < 0:
            import signal
            try:
                detail += " (" + signal.Signals(-code).name + ")"
            except ValueError:
                pass
        fail_run(run, "endpoint_exit", detail + f"; inspect {role}/{role}.stderr")


def check_run_evidence(run, directory, expected, requirements):
    from analyze import read_jsonl, validate_transports, validate_urma_features
    client, client_errors = read_jsonl(directory / "client/client.jsonl")
    run["client_workload_summary"] = client_workload_summary(
        client, directory / "client/client.jsonl", client_errors)
    if expected is None:
        return
    server, server_errors = read_jsonl(directory / "server/server.jsonl")
    run["record_errors"] = {"client": client_errors, "server": server_errors}
    if client_errors or server_errors:
        fail_run(run, "result_records", "missing or invalid endpoint JSONL; inspect record_errors")
    run["transport_validation"] = validate_transports(client, server, expected)
    run["urma_feature_validation"] = validate_urma_features(client, server, expected, requirements)
    for key in ("transport_validation", "urma_feature_validation"):
        if run[key]["status"] not in ("valid", "not_requested"):
            fail_run(run, key, key + " failed; inspect errors and missing_evidence")


def client_workload_summary(records, source_file, record_errors):
    """Project already parsed evidence, keeping the last (possibly failed) rounds.

    This is diagnostic only: absent or malformed counters are never replaced
    with zero, and this projection does not decide whether a workload passed.
    """
    limit, error_limit = 4, 512
    summaries = deque(maxlen=limit)
    count = 0
    groups = {
        "cohort": ("attempt", "success", "error", "timeout", "cancelled", "drain_ns"),
        "window": ("begin_ns", "end_ns", "inflight_at_begin", "inflight_at_end",
                   "success", "error", "timeout", "cancelled"),
        "warmup": ("success", "error", "timeout", "cancelled"),
        "transport_shutdown": ("attempt", "success", "timeout", "unavailable", "error"),
    }
    for record in records:
        if (not isinstance(record, dict) or record.get("record_type") != "summary"
                or record.get("phase") != "measure"):
            continue
        row = {"summary_index": count, "phase": "measure"}
        missing, invalid = [], []

        def counters(source, target, fields, prefix=""):
            for field in fields:
                value = source.get(field)
                if field not in source:
                    missing.append(prefix + field)
                elif type(value) is int and 0 <= value <= (1 << 64) - 1:
                    target[field] = value
                else:
                    invalid.append(prefix + field)

        counters(record, row, ("round_index", "attempt", "success", "error", "timeout", "cancelled"))
        for group, fields in groups.items():
            value = record.get(group)
            if group not in record:
                missing.append(group)
            elif not isinstance(value, dict):
                invalid.append(group)
            else:
                row[group] = {}
                counters(value, row[group], fields, group + ".")
        error = record.get("first_error")
        if "first_error" not in record:
            missing.append("first_error")
        elif not isinstance(error, str):
            invalid.append("first_error")
        else:
            row["first_error"] = error[:error_limit]
            row["first_error_omitted_chars"] = max(0, len(error) - error_limit)
            row["first_error_truncated"] = len(error) > error_limit
        row["missing_fields"], row["invalid_fields"] = missing, invalid
        summaries.append(row)
        count += 1
    status = "available"
    if not count:
        status = ("not_collected" if any(e.get("status") == "not_collected" for e in record_errors)
                  else "missing_summary")
    elif record_errors or any(row["missing_fields"] or row["invalid_fields"] for row in summaries):
        status = "partial"
    return {"status": status, "source_file": str(source_file),
            "summary_count": count, "included_count": len(summaries),
            "omitted_count": count - len(summaries), "limit": limit, "selection": "last",
            "first_error_limit_chars": error_limit,
            "first_error_scope": "may include warmup; not necessarily the first measurement error",
            "record_error_count": len(record_errors), "summaries": list(summaries)}


def endpoint_stderr_tail(directory, role):
    """Read only a bounded tail of the endpoint's retrieved stderr artifact."""
    path = directory / role / (role + ".stderr")
    result = {"source_file": str(path), "limit_bytes": 1024}
    try:
        with path.open("rb") as stream:
            size = stream.seek(0, os.SEEK_END)
            stream.seek(max(0, size - result["limit_bytes"]))
            tail = stream.read(result["limit_bytes"])
    except FileNotFoundError:
        return {**result, "status": "not_collected"}
    except OSError as exc:
        return {**result, "status": "read_error", "error": type(exc).__name__}
    omitted = max(0, size - len(tail))
    return {**result, "status": "valid", "text": tail.decode(errors="replace"),
            "size_bytes": size, "included_bytes": len(tail),
            "omitted_bytes": omitted, "truncated": omitted > 0}


def console_result(run, directory):
    """Bound console diagnostics; full raw evidence remains in the run tree."""
    result = {key: run.get(key) for key in ("run_id", "parameters", "status", "error")}
    profile = run.get("effective_plan", {}).get("profile", {})
    if profile.get("mode") == "perf-record":
        result["profile"] = {key: profile.get(key, default) for key, default in (
            ("mode", "perf-record"), ("frequency", None), ("call_graph", None),
            ("duration_seconds", None), ("decode_timeout_seconds", 300),
            ("detail", "summary"), ("inline", False), ("decode", True))}
        result["profile_decode"] = {
            role: decode_summary(metadata["decode"])
            for role, metadata in run.get("profiles", {}).items() if "decode" in metadata}
        if "diagnostic_phases" in run:
            result["diagnostic_phases"] = run["diagnostic_phases"]
    if run["status"] == "completed":
        return result
    result["result_file"] = str(directory / "run.json")
    result["failure_stage"] = run.get("failure_stage")
    result["endpoint_stderr"] = {
        role: endpoint_stderr_tail(directory, role) for role in ("server", "client")}
    if "client_workload_summary" in run:
        result["client_workload_summary"] = run["client_workload_summary"]
    for role in ("server", "client"):
        if role + "_exit" in run:
            result[role + "_exit"] = run[role + "_exit"]
    for key in ("transport_validation", "urma_feature_validation"):
        if key not in run:
            continue
        source = run[key]
        summary = {"status": source["status"]}
        for field in ("errors", "missing_evidence"):
            rows = source.get(field, [])
            summary[field] = [str(row)[:300] for row in rows[:4]]
            summary[field + "_omitted"] = max(0, len(rows) - 4)
        result[key] = summary
    return result


def execute(plan, output, repeat, parameters, index):
    run_id = f"{index:04d}-{uuid.uuid4().hex[:10]}"
    directory = output / run_id
    directory.mkdir()
    run = {"schema_version": 1, "run_id": run_id, "repeat_index": repeat, "parameters": parameters,
           "status": "starting", "start_realtime_ns": time.time_ns(), "effective_plan": plan}
    dump_json(directory / "run.json", run)
    hosts = {}
    variables = {**plan.get("variables", {}), **parameters, "run_id": run_id,
                 "repeat_index": repeat, "warmup_ms": plan.get("warmup_ms", 2000),
                 "duration_ms": plan.get("duration_ms", 10000),
                 "drain_ms": plan.get("drain_ms", 5000)}
    deadline_seconds = plan.get("timeout_seconds", (variables["warmup_ms"] + variables["duration_ms"] + variables["drain_ms"]) / 1000 + 30)
    interval = plan.get("collector", {}).get("interval_ms", 500) / 1000
    collect_enabled = plan.get("collector", {}).get("enabled", True)
    smaps_interval = plan.get("collector", {}).get("smaps_interval_ms", 5000) / 1000
    profile = plan.get("profile", {})
    mode = profile.get("mode", "none")
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=2)
    snapshots = (directory / "proc.jsonl").open("w")
    try:
        role_vars = {}
        for role in ("server", "client"):
            endpoint = plan[role]
            config = plan.get("hosts", {"local": {}})[endpoint.get("host", "local")]
            host = hosts[role] = Host(config)
            artifact_base = expand(config.get("artifact_root", str(output / ".agent")), variables)
            artifact_dir = str(Path(artifact_base) / (run_id + "-" + role))
            v = role_vars[role] = {**variables, "artifact_dir": artifact_dir}
            binaries = expand(endpoint.get("binaries", [endpoint["argv"][0]]), v)
            data = host.initialize(artifact_dir, config.get("repositories", []), binaries, mode != "none",
                                   expand(config.get("metadata_files", []), v))
            dump_json(directory / (role + "-host.json"), data)
            if 'binary_requirements' in plan:
                run.setdefault('binary_identity_validation', {})[role] = binary_identity.verify(
                    plan['binary_requirements'], role, data.get('metadata'), expand(endpoint['argv'][0], v))
        server_started = hosts["server"].rpc("start", **start_spec(plan["server"], role_vars["server"], "server"))
        run["server_process"] = server_started
        run["server_ready"] = wait_ready(hosts["server"], plan["server"], plan.get("ready_timeout_seconds", 30))
        client_started = hosts["client"].rpc("start", **start_spec(plan["client"], role_vars["client"], "client"))
        run["client_process"] = client_started
        started = time.monotonic()
        next_sample, next_smaps = started, started
        profile_started = False
        run["status"] = "running"
        dump_json(directory / "run.json", run)
        while True:
            now = time.monotonic()
            if now - started > deadline_seconds:
                raise TimeoutError("client did not finish within run timeout")
            states = {role: host.rpc("poll") for role, host in hosts.items()}
            if states["server"]["server"]["returncode"] is not None:
                raise RuntimeError("server exited during client run")
            if states["client"]["client"]["returncode"] is not None:
                run["client_returncode"] = states["client"]["client"]["returncode"]
                if run["client_returncode"]:
                    raise RuntimeError("client returned " + str(run["client_returncode"]))
                break
            if not profile_started and mode != "none" and now - started >= variables["warmup_ms"] / 1000:
                run["profile_start"] = {}
                for role in profile.get("roles", ["server", "client"]):
                    run["profile_start"][role] = hosts[role].rpc(
                        "profile", role=role, mode=mode,
                        duration_seconds=profile.get("duration_seconds", max(0.1, variables["duration_ms"] / 1000 - 0.1)),
                        **{k: profile[k] for k in ("events", "frequency", "call_graph") if k in profile})
                profile_started = True
            if collect_enabled and now >= next_sample:
                with_smaps = now >= next_smaps
                futures = {role: pool.submit(host.rpc, "snapshot", roles=[role], with_smaps=with_smaps)
                           for role, host in hosts.items()}
                for role, future in futures.items():
                    result = future.result()
                    snapshots.write(json.dumps({"role": role, "host_id": plan[role].get("host", "local"), **result}) + "\n")
                snapshots.flush()
                next_sample = time.monotonic() + interval
                if with_smaps:
                    next_smaps = time.monotonic() + smaps_interval
            time.sleep(min(0.05, interval))
        if collect_enabled:
            for role, host in hosts.items():
                result = host.rpc("snapshot", roles=[role], with_smaps=True)
                snapshots.write(json.dumps({"role": role, "host_id": plan[role].get("host", "local"), **result}) + "\n")
            snapshots.flush()
        run["status"] = "completed"
    except Exception as exc:
        fail_run(run, "execution", type(exc).__name__ + ": " + str(exc))
    finally:
        snapshots.close()
        pool.shutdown(wait=True)
        run["profiles"] = {}
        run["artifact_retrieval"] = {}
        retrieved = {}
        # Stop and harvest BOTH endpoints before spending time on any decoder.
        # Endpoint exit status, stderr and JSONL survive a broken decoder/RPC.
        for role, host in hosts.items():
            try:
                states = host.rpc("poll")
                profiler = role + "_profiler"
                if profiler in states and states[profiler]["returncode"] is None:
                    host.rpc("stop", role=profiler)
            except Exception as exc:
                run.setdefault("cleanup_errors", []).append(role + " profiler: " + str(exc))
                fail_run(run, "cleanup", role + " profiler: " + str(exc))
            try:
                states = host.rpc("poll")
                if role in states:
                    run[role + "_exit"] = host.rpc(
                        "stop", role=role,
                        grace_seconds=plan[role].get("shutdown_grace_seconds", 3))
                    check_endpoint_exit(run, role, run[role + "_exit"])
            except Exception as exc:
                run.setdefault("cleanup_errors", []).append(role + ": " + str(exc))
                fail_run(run, "cleanup", role + ": " + str(exc))
            try:
                run["profiles"][role] = profile_results(
                    host, role, mode, run.get("profile_start", {}).get(role),
                    role in profile.get("roles", ["server", "client"]))
            except Exception as exc:
                run["profiles"][role] = {"status": "collection_error", "error": str(exc)}
                fail_run(run, "cleanup", role + " profiler metadata: " + str(exc))
            try:
                with DiagnosticPhase(run, directory, role, "raw_retrieval") as phase:
                    retrieved[role] = host.retrieve(directory / role, progress=phase.progress)
                run["artifact_retrieval"][role] = {"status": "recorded", "phase": "before_decode"}
            except Exception as exc:
                run["artifact_retrieval"][role] = {"status": "failed", "error": str(exc)}
                fail_run(run, "artifact_retrieval", role + ": " + str(exc))
        try:
            check_run_evidence(run, directory, expand(plan.get("expected_transport"), variables),
                               expand(plan.get("urma_requirements", {}), variables))
        except Exception as exc:
            run.setdefault("client_workload_summary", {
                "status": "read_error", "source_file": str(directory / "client/client.jsonl"),
                "error": type(exc).__name__})
            if plan.get("expected_transport") is not None:
                fail_run(run, "evidence_validation", type(exc).__name__ + ": " + str(exc))
        run["workload_status"] = "completed" if run["status"] == "completed" else "failed"
        validate_bpf_capture(run, directory)
        dump_json(directory / "run.json", run)
        for role, host in hosts.items():
            if (mode == "perf-record" and profile.get("decode", True)
                    and role in profile.get("roles", ["server", "client"]) and role in retrieved):
                try:
                    budget = profile.get("decode_timeout_seconds", 300)
                    with DiagnosticPhase(run, directory, role, "decode") as phase:
                        decoded = host.rpc("decode_profile", role=role,
                                           per_thread=profile.get("per_thread", True),
                                           detail=profile.get("detail", "summary"),
                                           inline=profile.get("inline", False),
                                           timeout_seconds=budget, rpc_timeout=budget + 60,
                                           progress=phase.progress)
                        run["profiles"][role]["decode"] = decoded
                        phase.progress(decode_status=decoded.get("status"),
                                       decoder_elapsed_seconds=decoded.get("elapsed_seconds"))
                        if decoded.get("status") != "valid":
                            raise RuntimeError("perf-record decode is " + str(decoded.get("status")))
                except Exception as exc:
                    run["profiles"][role].setdefault("decode", {"status": "error", "error": str(exc)})
                    run.setdefault("diagnostic_errors", []).append(role + " decode: " + str(exc))
                    fail_run(run, "profile_decode", role + ": " + str(exc))
                # Even a partial decode can provide useful output. A poisoned
                # RPC channel fails immediately; durable raw artifacts remain.
                try:
                    with DiagnosticPhase(run, directory, role, "decode_retrieval") as phase:
                        host.retrieve(directory / role, exclude=retrieved[role], progress=phase.progress)
                except Exception as exc:
                    run.setdefault("diagnostic_errors", []).append(role + " decoded artifacts: " + str(exc))
                    fail_run(run, "profile_retrieval", role + ": " + str(exc))
                dump_json(directory / "run.json", run)
            try:
                host.close()
            except Exception as exc:
                run.setdefault("cleanup_errors", []).append(role + " agent: " + str(exc))
                fail_run(run, "cleanup", role + " agent: " + str(exc))
        run["end_realtime_ns"] = time.time_ns()
        dump_json(directory / "run.json", run)
    print(json.dumps(console_result(run, directory), ensure_ascii=False), flush=True)
    return run


def load_selection(path, total_planned):
    """Select stable matrix identities; never infer retry safety or rewrite plans."""
    content = path.read_bytes()
    indices = json.loads(content)
    if not isinstance(indices, list) or not indices:
        raise ValueError("indices-file must be a nonempty JSON list")
    if any(type(index) is not int or index < 0 for index in indices):
        raise ValueError("indices-file entries must be nonnegative integers (not booleans)")
    if len(set(indices)) != len(indices):
        raise ValueError("indices-file must not contain duplicate indices")
    if any(index >= total_planned for index in indices):
        raise ValueError("indices-file index is outside the original matrix of " + str(total_planned))
    return {"schema_version": 1, "selection_file": str(path.resolve()),
            "selection_sha256": hashlib.sha256(content).hexdigest(),
            "requested_indices": indices, "indices": sorted(indices),
            "total_planned": total_planned, "selected_count": len(indices),
            "ordering": "original_matrix_order"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("plan", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--validate-only", action="store_true")
    parser.add_argument("--indices-file", type=Path,
                        help="JSON list of original matrix indices; new output, not resume")
    parser.add_argument("--keep-going", action="store_true")
    parser.add_argument("--continue-diagnostics", action="store_true",
                        help="continue only isolated diagnostic failures after a validated workload")
    args = parser.parse_args()
    plan_bytes = args.plan.read_bytes()
    plan = validate_plan(json.loads(plan_bytes))
    points = matrix(plan)
    selection = None
    if args.indices_file is not None:
        try:
            selection = load_selection(args.indices_file, len(points))
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        selection["plan_sha256"] = hashlib.sha256(plan_bytes).hexdigest()
    if args.validate_only:
        result = {"status": "valid", "cases": len(points)}
        if selection is not None:
            result["selected_count"] = selection["selected_count"]
        print(json.dumps(result))
        return 0
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    dump_json(output / "plan.json", plan)
    if selection is not None:
        dump_json(output / "selection.json", selection)
    selected = set(selection["indices"]) if selection is not None else None
    results = []
    for index, (repeat, parameters) in enumerate(points):
        if selected is not None and index not in selected:
            continue
        result = execute(plan, output, repeat, parameters, index)
        results.append(result)
        if (result["status"] != "completed" and not args.keep_going
                and not (args.continue_diagnostics and diagnostic_failure_only(result))):
            break
    dump_json(output / "analysis.json", analyze_matrix(output))
    return 0 if results and all(r["status"] == "completed" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
