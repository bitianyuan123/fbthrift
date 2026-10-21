#!/usr/bin/env python3
"""JSONL control channel for processes owned by one benchmark run."""
from __future__ import annotations

import base64
import ast
import hashlib
import io
import json
import math
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

from collect import capabilities, dump_json, host_snapshot, metadata, process_snapshot, process_start, read


class Agent:
    def __init__(self):
        self.children = {}
        self.root = None

    def path(self, name):
        if self.root is None:
            raise ValueError("initialize first")
        path = (self.root / name).resolve()
        if self.root != path and self.root not in path.parents:
            raise ValueError("artifact path escapes run directory")
        return path

    def request(self, request):
        op = request["op"]
        if op == "initialize":
            if self.root is not None:
                raise ValueError("already initialized")
            self.root = Path(request["artifact_dir"]).expanduser().resolve()
            self.root.mkdir(parents=True, exist_ok=False)
            return {"artifact_dir": str(self.root), "metadata": metadata(
                request.get("repositories", []), request.get("binaries", []),
                request.get("metadata_files", [])),
                "capabilities": capabilities() if request.get("probe_tools") else {"status": "not_requested"}}
        if op == "start":
            role = request["role"]
            if role in self.children or not re.fullmatch(r"[A-Za-z0-9_-]+", role):
                raise ValueError("role must be a unique simple identifier")
            argv = request["argv"]
            if not isinstance(argv, list) or not argv or not all(isinstance(s, str) for s in argv):
                raise ValueError("argv must be a nonempty string array")
            stdout = self.path(role + ".stdout").open("wb")
            stderr = self.path(role + ".stderr").open("wb")
            try:
                process = subprocess.Popen(argv, cwd=request.get("cwd"),
                    env={**os.environ, **request.get("env", {})}, stdout=stdout, stderr=stderr,
                    start_new_session=True)
            finally:
                stdout.close()
                stderr.close()
            info = {"process": process, "start_ticks": process_start(process.pid)}
            self.children[role] = info
            return {"pid": process.pid, "start_ticks": info["start_ticks"],
                    "monotonic_ns": time.monotonic_ns()}
        if op == "poll":
            return {role: {"pid": item["process"].pid, "returncode": item["process"].poll(),
                           "start_ticks": item["start_ticks"]} for role, item in self.children.items()}
        if op == "snapshot":
            selected = request.get("roles", list(self.children))
            result = {}
            for role in selected:
                item = self.children[role]
                pid = item["process"].pid
                if item["process"].poll() is None and process_start(pid) == item["start_ticks"]:
                    result[role] = process_snapshot(pid, request.get("with_smaps", False))
                else:
                    result[role] = {"status": "process_exited", "returncode": item["process"].poll()}
            return {"processes": result, "host": host_snapshot()}
        if op == "stop":
            return self.stop(request["role"], request.get("grace_seconds", 3))
        if op == "read":
            path = self.path(request["name"])
            if not path.is_file():
                return {"status": "not_found"}
            offset = int(request.get("offset", 0))
            limit = min(int(request.get("limit", 262144)), 1048576)
            if offset < 0 or limit < 0:
                raise ValueError("invalid offset or limit")
            with path.open("rb") as stream:
                stream.seek(offset)
                data = stream.read(limit)
            return {"status": "valid", "data_b64": base64.b64encode(data).decode(),
                    "offset": offset, "next_offset": offset + len(data), "size": path.stat().st_size}
        if op == "list":
            return [str(p.relative_to(self.root)) for p in self.root.rglob("*") if p.is_file()]
        if op == "profile":
            return self.profile(request)
        if op == "decode_profile":
            return self.decode_profile(request)
        if op == "quit":
            self.close()
            return {"status": "closed"}
        raise ValueError("unknown operation: " + op)

    def stop(self, role, grace_seconds=3):
        grace_seconds = float(grace_seconds)
        if not math.isfinite(grace_seconds) or grace_seconds < 0:
            raise ValueError("grace_seconds must be finite and nonnegative")
        started = time.monotonic()
        item = self.children[role]
        process = item["process"]
        termination = {"was_running": process.poll() is None,
                       "term_sent": False, "forced_kill": False,
                       "grace_expired": False, "grace_seconds": grace_seconds,
                       "start_ticks": item["start_ticks"]}

        def owned_running():
            # Only retained children may be signalled, and recheck identity for
            # escalation too. A child exiting during the check needs no signal.
            if process.poll() is not None:
                return False
            if (item["start_ticks"] is None or
                    process_start(process.pid) != item["start_ticks"]):
                if process.poll() is not None:
                    return False
                raise RuntimeError("process identity mismatch; refusing signal")
            return True

        if termination["was_running"]:
            if owned_running():
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                    termination["term_sent"] = True
                except ProcessLookupError:
                    pass  # It exited between identity checking and signalling.
            try:
                process.wait(timeout=grace_seconds)
            except subprocess.TimeoutExpired:
                termination["grace_expired"] = True
                if owned_running():
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                        termination["forced_kill"] = True
                    except ProcessLookupError:
                        pass
                process.wait(timeout=5)
        termination["elapsed_seconds"] = time.monotonic() - started
        return {"pid": process.pid, "returncode": process.returncode,
                "termination": termination}

    def profile(self, request):
        role = request["role"]
        item = self.children[role]
        pid = item["process"].pid
        if item["process"].poll() is not None or process_start(pid) != item["start_ticks"]:
            return {"status": "process_exited"}
        mode = request["mode"]
        duration = float(request["duration_seconds"])
        prefix = role + "." + mode
        profile_role = role + "_profiler"
        layout = None
        if mode == "perf-stat":
            argv = ["perf", "stat", "--no-big-num", "-x", ";", "-o", str(self.path(prefix + ".txt")),
                    "-e", request.get("events", "task-clock,cycles,instructions,context-switches,cpu-migrations,page-faults"),
                    "-p", str(pid), "--", "sleep", str(duration)]
        elif mode == "perf-record":
            argv = ["perf", "record", "-o", str(self.path(prefix + ".data")),
                    "-F", str(request.get("frequency", 99)), "--sample-cpu", "-T", "-P", "-g", "--call-graph",
                    request.get("call_graph", "dwarf,8192"), "-p", str(pid), "--", "sleep", str(duration)]
        elif mode in ("bpf-syscalls", "bpf-offcpu"):
            tids = [int(p.name) for p in Path(f"/proc/{pid}/task").iterdir()]
            if mode == "bpf-offcpu":
                layout = sched_switch_layout_from_host()
                dump_json(self.path(prefix + ".sched-switch-layout.json"), layout)
            program = bpf_program(
                mode, pid, duration, tids,
                preempt_mask=layout.get("preempt_mask") if layout else None)
            script = self.path(prefix + ".bt")
            script.write_text(program)
            argv = ["bpftrace", "-B", "line", "-o", str(self.path(prefix + ".txt")), str(script)]
        else:
            raise ValueError("unknown profiler")
        try:
            # Machine-readable counters must not depend on the SSH login locale.
            result = self.request({"op": "start", "role": profile_role, "argv": argv,
                                   "env": {"LC_ALL": "C"}})
        except FileNotFoundError as exc:
            return {"status": "not_installed", "error": str(exc)}
        return {"status": "started_not_yet_validated", "argv": argv, **result,
                "window": "profiler_lifetime; not_exact_application_measure_window",
                **({"sched_switch_layout": {key: layout.get(key) for key in (
                    "status", "runqueue_attribution", "preempt_mask", "reason")}} if layout else {})}

    def decode_profile(self, request):
        role = request["role"]
        budget = float(request.get("timeout_seconds", 300))
        if not math.isfinite(budget) or not 0 < budget <= 3600:
            raise ValueError("decode timeout_seconds must be finite and in (0, 3600]")
        started = time.monotonic()
        deadline = started + budget
        path = self.path(role + ".perf-record.data")
        if not path.exists():
            return {"status": "not_collected"}
        commands = {
            "header": ["perf", "script", "-i", str(path), "--header-only"],
            "buildids": ["perf", "buildid-list", "-i", str(path)],
            "self": ["perf", "report", "-i", str(path), "--stdio", "--no-children",
                     "--show-nr-samples", "--percent-limit", "0", "--sort", "pid,dso,symbol",
                     "--call-graph", "graph,0,0,callee", "--field-separator", "\t"],
            "children": ["perf", "report", "-i", str(path), "--stdio", "--children",
                         "--show-nr-samples", "--percent-limit", "0", "--sort", "pid,dso,symbol",
                         "--call-graph", "graph,0,0,caller", "--field-separator", "\t"],
            "script": ["perf", "script", "-i", str(path), "--header",
                       "-F", "comm,pid,tid,cpu,time,event,period,ip,sym,dso"],
        }
        results = {"status": "decoding", "timeout_seconds": budget}
        manifest = self.path(role + ".perf-record.decode.json")
        for name, argv in commands.items():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                results[name] = {"status": "budget_exhausted", "argv": argv}
                dump_json(manifest, results)
                continue
            output = self.path(role + ".perf-record." + name + ".txt")
            errors = self.path(role + ".perf-record." + name + ".stderr")
            with output.open("wb") as stdout, errors.open("wb") as stderr:
                process = None
                try:
                    process = subprocess.Popen(argv, stdout=stdout, stderr=stderr,
                                               start_new_session=True, env={**os.environ, "LC_ALL": "C"})
                    process.wait(timeout=remaining)
                    results[name] = {"status": "valid" if process.returncode == 0 else "failed",
                                     "returncode": process.returncode, "argv": argv}
                except subprocess.TimeoutExpired:
                    results[name] = {"status": "timeout", "argv": argv}
                except OSError as exc:
                    results[name] = {"status": "failed", "argv": argv,
                                     "error": type(exc).__name__ + ": " + str(exc)}
                finally:
                    if process is not None and process.poll() is None:
                        # perf may own symbolizer subprocesses. Keep a timed-out
                        # decode from leaving them running after the RPC returns.
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        process.wait(timeout=5)
            dump_json(manifest, results)
        # Read TIDs from samples, not only final /proc: a worker may exit before decode.
        tids = set()
        script = self.path(role + ".perf-record.script.txt")
        inventory_complete = results["script"]["status"] == "valid"
        if script.exists():
            with script.open(errors="replace") as stream:
                for line in stream:
                    if time.monotonic() >= deadline:
                        inventory_complete = False
                        break
                    match = re.search(r"\s(\d+)/(\d+)\s+\[", line)
                    if match:
                        tids.add(int(match.group(2)))
        # perf's `pid` sort key is command + task TID, not process aggregation.
        # The two reports above already retain every thread and every symbol
        # (zero symbol/callgraph thresholds, unlimited callgraph rows).
        # Re-decoding the same data once per TID was both
        # redundant and unbounded in thread count (and silently capped at 256).
        reports_valid = all(results[name]["status"] == "valid" for name in ("self", "children"))
        reported = {}
        for name in ("self", "children"):
            report_tids = set()
            column, pid_first, complete = None, True, results[name]["status"] == "valid"
            report = self.path(f"{role}.perf-record.{name}.txt")
            if report.is_file():
                with report.open(errors="replace") as stream:
                    for line in stream:
                        if time.monotonic() >= deadline:
                            complete = False
                            break
                        fields = [field.strip() for field in line.split("\t")]
                        if line.startswith("#"):
                            for index, field in enumerate(fields):
                                key = field.lstrip("# ").lower()
                                if key in ("pid:command", "command:pid"):
                                    column, pid_first = index, key == "pid:command"
                        elif column is not None and len(fields) > column:
                            match = re.search(r"^(\d+):" if pid_first else r":(\d+)$", fields[column])
                            if match:
                                report_tids.add(int(match.group(1)))
            reported[name] = {"tids": sorted(report_tids), "complete": complete and column is not None,
                              "missing_sampled_tids": sorted(tids - report_tids)}
        present_in_both = set(reported["self"]["tids"]) & set(reported["children"]["tids"])
        coverage_valid = inventory_complete and reports_valid and bool(tids) and all(
            item["complete"] and not item["missing_sampled_tids"] for item in reported.values())
        results["thread_coverage"] = {
            "status": "valid" if coverage_valid else "incomplete",
            "requested": request.get("per_thread", True),
            "sampled_tids": sorted(tids), "inventory_complete": inventory_complete,
            "reported_tids": sorted(tids & present_in_both), "report_inventory": reported,
            "omitted_due_to_limit": 0,
            "representation": "self/children reports grouped by command and task TID (perf sort pid)",
            "reports": {name: f"{role}.perf-record.{name}.txt" for name in ("self", "children")},
            "note": "sampled TIDs come from perf script; no samples for a thread does not prove zero work"}
        results["status"] = "valid" if coverage_valid and all(
            results[name]["status"] == "valid" for name in commands) else "incomplete"
        results["elapsed_seconds"] = time.monotonic() - started
        dump_json(manifest, results)
        return results

    def close(self):
        for role in reversed(list(self.children)):
            try:
                self.stop(role, 1)
            except (OSError, RuntimeError):
                pass


def sched_switch_layout(text):
    """Recognize the tracepoint's printed R/R+ encoding; never assume a mask."""
    result = {"status": "unsupported", "runqueue_attribution": "disabled",
              "format_sha256": hashlib.sha256(text.encode()).hexdigest()}
    match = re.search(
        r'REC->prev_state\s*&\s*([0-9a-fAxX()\s|+<>-]+)\s*\?\s*"\+"', text)
    fields = all(re.search(r"field:[^;\n]*\b" + name + r";", text)
                 for name in ("prev_state", "prev_pid", "next_pid"))
    if not match or not fields or not re.search(r':\s*"R"\s*,\s*REC->prev_state', text):
        return {**result, "reason": "unrecognized sched_switch print format"}
    expression = match[1].strip()

    def evaluate(node):
        if isinstance(node, ast.Constant) and type(node.value) is int:
            value = node.value
        elif isinstance(node, ast.BinOp):
            left, right = evaluate(node.left), evaluate(node.right)
            if isinstance(node.op, ast.BitOr):
                value = left | right
            elif isinstance(node.op, ast.Add):
                value = left + right
            elif isinstance(node.op, ast.Sub):
                value = left - right
            elif isinstance(node.op, ast.LShift) and 0 <= right <= 32:
                value = left << right
            else:
                raise ValueError("unsupported expression operator")
        else:
            raise ValueError("unsupported expression node")
        if not 0 <= value <= 0xffffffff:
            raise ValueError("mask expression out of range")
        return value

    try:
        mask = evaluate(ast.parse(expression, mode="eval").body)
        states = [int(value, 0) for value in re.findall(
            r'\{\s*(0x[0-9a-fA-F]+|[0-9]+)\s*,\s*"[SDTtXZPI]"\s*\}', text)]
        state_mask = 0
        for value in states:
            state_mask |= value
        if not mask or mask & (mask - 1) or state_mask != mask - 1:
            raise ValueError("preempt bit and printed state flags do not form a verified partition")
    except (ValueError, SyntaxError) as exc:
        return {**result, "reason": str(exc), "preempt_expression": expression}
    return {**result, "status": "valid", "runqueue_attribution": "enabled",
            "preempt_mask": mask, "preempt_expression": expression, "state_mask": state_mask,
            "runnable_states": [0, mask],
            "interpretation": "R and R+ are runnable; sleeping state values are not runqueue entry"}


def sched_switch_layout_from_host():
    attempts = {}
    for path in ("/sys/kernel/tracing/events/sched/sched_switch/format",
                 "/sys/kernel/debug/tracing/events/sched/sched_switch/format"):
        record = attempts[path] = read(path)
        if record["status"] == "valid":
            return {**sched_switch_layout(record["text"]), "path": path,
                    "format": record["text"], "read_attempts": attempts}
    return {"status": "not_collected", "runqueue_attribution": "disabled",
            "reason": "sched_switch format unavailable", "read_attempts": attempts}


def bpf_capture_evidence(text, mode):
    """Recognize positive aggregate data, never bookkeeping map contents."""
    allowed = {"bpf-syscalls": {"calls", "wall_us"},
               "bpf-offcpu": {"offcpu_us", "runqueue_us"}}
    if mode not in allowed:
        raise ValueError("unknown BPF capture mode")
    counts = {"calls_nonzero_entries": 0, "wall_us_nonzero_buckets": 0,
              "offcpu_us_nonzero_buckets": 0, "runqueue_us_nonzero_buckets": 0}
    header = re.compile(r"^@(calls|wall_us|offcpu_us|runqueue_us)\[([0-9]+(?:,\s*-?[0-9]+)*)\]:\s*(.*?)\s*$")
    bound = r"(?:-?[0-9]+(?:\.[0-9]+)?[kKMGTPE]?|[-+]?inf)"
    bucket = re.compile(r"^\s*(?:\[" + bound + r"\]|[\[(]" + bound + r",\s*" +
                        bound + r"[)\]])\s+([0-9]+)\s+\|[^|]*\|\s*$")
    recognized, unrecognized, oversized = 0, 0, 0
    current = None
    for raw in io.StringIO(text):
        if len(raw) > 4096:
            oversized += 1
            current = None
            continue
        line = raw.strip()
        if not line:
            continue
        if line.startswith("@"):
            current = None
            match = header.fullmatch(line)
            if not match:
                if any(line.startswith("@" + name + "[") for name in allowed[mode]):
                    unrecognized += 1
                continue
            name, keys, value = match.groups()
            if name not in allowed[mode]:
                continue
            if len(keys.split(",")) != (1 if name == "runqueue_us" else 2):
                unrecognized += 1
                continue
            recognized += 1
            if name == "calls":
                if re.fullmatch(r"[0-9]+", value):
                    counts["calls_nonzero_entries"] += bool(value.strip("0"))
                else:
                    unrecognized += 1
            elif value:
                unrecognized += 1
            else:
                current = name
            continue
        if current:
            match = bucket.fullmatch(line)
            if match:
                counts[current + "_nonzero_buckets"] += bool(match[1].strip("0"))
            else:
                unrecognized += 1
                current = None
    sampled = any(counts.values())
    return {"status": "recorded" if sampled else "empty_aggregate", "sample_evidence": sampled,
            "counts": counts, "recognized_aggregate_headers": recognized,
            "unrecognized_aggregate_rows": unrecognized, "oversized_lines": oversized,
            "scope": "positive recognized aggregate data only; empty or absent records do not prove zero waits, no event loss, or exact application-window coverage"}


def bpf_program(mode, pid, duration, tids=(), preempt_mask=None):
    # pid is bpftrace's TGID. Only explicitly owned process(es) are selected.
    initialization = " ".join(f"@owned[{tid}] = 1;" for tid in tids)
    state_note = (f"runqueue_attribution=enabled preempt_mask={preempt_mask}"
                  if preempt_mask is not None else "runqueue_attribution=disabled unverified_sched_switch_format")
    note = f'printf("{state_note}\\n");' if mode == "bpf-offcpu" else ""
    prefix = f"BEGIN {{ printf(\"target_pid={pid}\\n\"); {note} {initialization} }}\n"
    if mode == "bpf-syscalls":
        body = f"""
tracepoint:raw_syscalls:sys_enter /pid == {pid}/ {{
  @enter[tid] = nsecs; @number[tid] = args->id;
}}
tracepoint:raw_syscalls:sys_exit /pid == {pid} && @enter[tid]/ {{
  $us = (nsecs - @enter[tid]) / 1000;
  @calls[tid, @number[tid]] = count();
  @wall_us[tid, @number[tid]] = hist($us);
  if (args->ret < 0) {{ @errors[tid, @number[tid]] = count(); }}
  delete(@enter[tid]); delete(@number[tid]);
}}
"""
    else:
        # A thread is admitted to @owned while it executes. Its next switch-in may
        # run in another task's context, so key the completion by next_pid.
        runnable = (
            f"if (args->prev_state == 0 || args->prev_state == {preempt_mask}) "
            "{ @wake[args->prev_pid] = nsecs; }"
            if preempt_mask is not None else "")
        wakeup = """
tracepoint:sched:sched_wakeup /@owned[args->pid] && !@wake[args->pid]/ {
  @wake[args->pid] = nsecs;
}
tracepoint:sched:sched_switch /@wake[args->next_pid]/ {
  @runqueue_us[args->next_pid] = hist((nsecs - @wake[args->next_pid]) / 1000);
  delete(@wake[args->next_pid]);
}
""" if preempt_mask is not None else ""
        wake_cleanup = "delete(@wake[tid]);" if preempt_mask is not None else ""
        body = f"""
tracepoint:sched:sched_switch /pid == {pid}/ {{
  @owned[args->prev_pid] = 1;
  @out[args->prev_pid] = nsecs;
  @state[args->prev_pid] = args->prev_state;
  {runnable}
}}
{wakeup}
tracepoint:sched:sched_switch /@out[args->next_pid]/ {{
  @offcpu_us[args->next_pid, @state[args->next_pid]] =
    hist((nsecs - @out[args->next_pid]) / 1000);
  delete(@out[args->next_pid]); delete(@state[args->next_pid]);
}}
tracepoint:sched:sched_process_exit /pid == {pid}/ {{
  delete(@out[tid]); delete(@state[tid]); {wake_cleanup} delete(@owned[tid]);
}}
"""
    # interval:s accepts integers; timeout extends by < 1 second and is recorded.
    return prefix + body + f"\ninterval:ms:{max(1, round(duration * 1000))} {{ exit(); }}\n"


def main():
    agent = Agent()
    def terminate(*_):
        raise SystemExit(143)
    signal.signal(signal.SIGTERM, terminate)
    try:
        for line in sys.stdin:
            request = {}
            try:
                request = json.loads(line)
                result = {"ok": True, "result": agent.request(request)}
            except Exception as exc:
                result = {"ok": False, "error": type(exc).__name__ + ": " + str(exc)}
            result["request_id"] = request.get("request_id") if isinstance(request, dict) else None
            print(json.dumps(result, ensure_ascii=False), flush=True)
            if isinstance(request, dict) and request.get("op") == "quit":
                break
    finally:
        agent.close()


if __name__ == "__main__":
    main()
