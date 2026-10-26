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


def poll_child(item):
    """Keep the first observed exit time; later artifact reads cannot extend it."""
    returncode = item['process'].poll()
    if returncode is not None and 'end_realtime_ns' not in item:
        item['end_realtime_ns'] = time.time_ns()
    return returncode


def journal_timestamp(nanoseconds):
    # journald timestamps have microsecond precision. Do not round the query
    # out to entire seconds, or extend it to the later log-collection time.
    return '@%d.%06d' % (nanoseconds // 1000000000, (nanoseconds % 1000000000) // 1000)


def child_journal(item, directory, role):
    """Bounded post-exit diagnostics for this agent's retained process only."""
    process = item['process']
    if poll_child(item) is None:
        raise ValueError('stop the owned child before journal collection')
    since = item.get('start_realtime_ns')
    if type(since) is not int or since <= 0:
        return {'status': 'unavailable', 'reason': 'owned_start_realtime_missing'}
    until = item['end_realtime_ns']
    if until < since:
        return {'status': 'unavailable', 'reason': 'realtime_clock_moved_backwards'}
    argv = ['journalctl', '--no-pager', '--quiet', '-b', '--output=short-iso',
            '--since=' + journal_timestamp(since),
            '--until=' + journal_timestamp(until), '--lines=40',
            '_PID=' + str(process.pid)]
    result = {'status': 'unavailable', 'pid': process.pid, 'argv': argv,
              'start_realtime_ns': since, 'end_realtime_ns': until,
              'scope': 'Current boot, retained child PID and start-to-first-observed-exit realtime window, '
                       'last40 candidate entries. PID plus time window does not prove process generation; '
                       'missing entries do not establish absence of provider errors. '
                       'Not a device-wide kernel log or errno inference.'}
    paths = {stream: directory / (role + '.journal.' + stream) for stream in ('stdout', 'stderr')}
    try:
        with paths['stdout'].open('wb') as stdout, paths['stderr'].open('wb') as stderr:
            completed = subprocess.run(argv, stdout=stdout, stderr=stderr, timeout=5, check=False)
        result.update(returncode=completed.returncode,
                      status='recorded' if completed.returncode == 0 else 'command_failed')
    except subprocess.TimeoutExpired:
        result['status'] = 'timeout'
    except OSError as error:
        result.update(status='unavailable', reason=type(error).__name__)
    for stream, path in paths.items():
        if not path.is_file():
            result[stream] = {'status': 'missing'}
            continue
        limit = 8192 if stream == 'stdout' else 1024
        with path.open('rb') as source:
            raw = source.read(limit)
        size = path.stat().st_size
        result[stream] = {'status': 'recorded', 'text': raw.decode(errors='replace'),
                          'bytes': size, 'included_bytes': len(raw),
                          'omitted_bytes': max(0, size - len(raw))}
    if result['status'] == 'recorded' and not result['stdout']['bytes']:
        result['status'] = 'no_entries'
    return result


def _decode_stderr_tail(path, limit=4096):
    if not path.is_file():
        return ""
    with path.open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - limit))
        return stream.read(limit).decode("utf-8", errors="replace")


def _decode_symbol_warnings(tail, stderr_bytes):
    # This is evidence classification, not a cache-corruption diagnosis. Keep
    # the full stderr artifact and state the limited scan scope explicitly.
    pattern = re.compile(
        r"addr2line.*(?:could not|failed|error|timeout|timed out)|"
        r"(?:failed|error|unable).*\b(?:unwind|dwarf|debuginfo)\b|"
        r"\b(?:libunwind|libdw)\b.*(?:failed|error)", re.IGNORECASE)
    warnings = [line for line in tail.splitlines() if pattern.search(line)]
    return {"status": "warning" if warnings else "not_observed_in_checked_tail",
            "checked_scope": "last_4096_stderr_bytes", "stderr_truncated": stderr_bytes > 4096,
            "warning_lines_in_checked_tail": len(warnings),
            "examples": [line[:512] for line in warnings[-8:]]}


def _decode_inventory(path, command_status, deadline):
    tids, samples, invalid = set(), 0, 0
    reasons = [] if command_status == "valid" else ["inventory_command_" + command_status]
    if not path.is_file():
        return {"tids": [], "samples": 0, "complete": False,
                "invalid_lines": 0, "reason_codes": reasons + ["inventory_missing"]}
    with path.open(errors="replace") as stream:
        for line in stream:
            if time.monotonic() >= deadline:
                reasons.append("inventory_verification_deadline")
                break
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            match = re.fullmatch(r"(\d+)\s*/\s*(\d+)", line)
            if match:
                samples += 1
                tids.add(int(match.group(2)))
            else:
                invalid += 1
    if invalid:
        reasons.append("inventory_format_unrecognized")
    if not samples:
        reasons.append("inventory_no_samples")
    return {"tids": sorted(tids), "samples": samples, "invalid_lines": invalid,
            "complete": not reasons, "reason_codes": reasons}


def _decode_report_inventory(path, command_status, sampled_tids, deadline):
    tids, rows, column, pid_first = set(), 0, None, True
    reasons = [] if command_status == "valid" else ["report_command_" + command_status]
    if not path.is_file():
        return {"tids": [], "rows": 0, "complete": False,
                "missing_sampled_tids": list(sampled_tids),
                "reason_codes": reasons + ["report_missing"]}
    with path.open(errors="replace") as stream:
        for line in stream:
            if time.monotonic() >= deadline:
                reasons.append("report_verification_deadline")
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
                    rows += 1
                    tids.add(int(match.group(1)))
    if column is None:
        reasons.append("report_header_unrecognized")
    missing = sorted(set(sampled_tids) - tids)
    if missing:
        reasons.append("report_sampled_tids_missing")
    return {"tids": sorted(tids), "rows": rows,
            "complete": not reasons, "missing_sampled_tids": missing,
            "reason_codes": reasons}


def decode_perf_file(raw, output_dir, role, timeout_seconds=300,
                     per_thread=True, detail="summary", inline=False):
    """Decode saved perf data without requiring a running Agent or workload.

    Summary preserves sample TIDs and flat self/cumulative histograms; callchains
    remain in the input data. Full additionally emits one symbolized stack script.
    Neither a successful process exit nor TID coverage certifies symbol quality.
    Existing decoded artifacts are never overwritten.
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]+", role):
        raise ValueError("role must be a simple identifier")
    budget = float(timeout_seconds)
    if isinstance(timeout_seconds, bool) or not math.isfinite(budget) or not 0 < budget <= 3600:
        raise ValueError("decode timeout_seconds must be finite and in (0, 3600]")
    if detail not in ("summary", "full") or type(inline) is not bool:
        raise ValueError("decode detail must be summary or full; inline must be boolean")
    raw, output_dir = Path(raw).resolve(), Path(output_dir).resolve()
    if not raw.is_file():
        return {"status": "not_collected", "reason_codes": ["input_missing"],
                "input": str(raw)}
    output_dir.mkdir(parents=True, exist_ok=True)
    prefix = role + ".perf-record."
    names = ("header", "buildids", "self", "children", "script", "inventory")
    outputs = [output_dir / (prefix + name + suffix)
               for name in names for suffix in (".txt", ".stderr")]
    manifest = output_dir / (prefix + "decode.json")
    manifest_temp = manifest.with_suffix(".json.tmp")
    if manifest.exists() or manifest_temp.exists() or any(path.exists() for path in outputs):
        raise FileExistsError("decode output already exists; use a new output directory")

    started = time.monotonic()
    deadline = started + budget
    # Retain time for parsing the last completed/partial report and writing the
    # manifest. Commands cannot consume the verification reserve.
    reserve = min(1.0, budget * .05)
    inline_option = "--inline" if inline else "--no-inline"
    inventory_name = "script" if detail == "summary" else "inventory"
    commands = {
        inventory_name: ["perf", "script", "-i", str(raw), "-G", "-F", "pid,tid"],
        "header": ["perf", "script", "-i", str(raw), "--header-only"],
        "buildids": ["perf", "buildid-list", "-i", str(raw)],
        "self": ["perf", "report", "-i", str(raw), "--stdio", "--no-children",
                 "--show-nr-samples", "--percent-limit", "0", "--sort", "pid,dso,symbol",
                 "--call-graph", "none", inline_option, "--field-separator", "\t"],
        "children": ["perf", "report", "-i", str(raw), "--stdio", "--children",
                     "--show-nr-samples", "--percent-limit", "0", "--sort", "pid,dso,symbol",
                     "--call-graph", "none", inline_option, "--field-separator", "\t"],
    }
    if detail == "full":
        commands["script"] = ["perf", "script", "-i", str(raw), "--header", inline_option,
                              "-F", "comm,pid,tid,cpu,time,event,period,ip,sym,dso"]
    results = {
        "schema_version": 2, "status": "decoding", "active_step": None,
        "timeout_seconds": budget, "verification_reserve_seconds": reserve,
        "detail": detail, "inline": inline, "input": str(raw),
        "input_bytes": raw.stat().st_size, "output_directory": str(output_dir),
        "step_order": list(commands),
        "representation": {
            "self": "flat leaf-symbol histogram grouped by sampled task TID",
            "children": "flat cumulative-symbol histogram grouped by sampled task TID",
            "script": "pid/tid sample inventory" if detail == "summary" else "symbolized sample callchains",
            "callchains": "raw_only" if detail == "summary" else "raw_and_script",
            "inline_expansion": inline,
        },
        "symbol_quality": {"status": "not_assessed",
                           "note": "Decode and sampled-TID coverage do not verify symbols or unwind fidelity."},
        "reason_codes": [],
    }
    inventory = {"tids": [], "samples": 0, "complete": False,
                 "invalid_lines": 0, "reason_codes": ["inventory_not_run"]}
    reports = {name: {"tids": [], "rows": 0, "complete": False,
                      "missing_sampled_tids": [], "reason_codes": ["report_not_run"]}
               for name in ("self", "children")}

    def publish():
        tids = set(inventory["tids"])
        covered = set(reports["self"]["tids"]) & set(reports["children"]["tids"])
        reasons = list(inventory["reason_codes"])
        for name, item in reports.items():
            reasons.extend(name + ":" + reason for reason in item["reason_codes"])
        valid = inventory["complete"] and all(item["complete"] for item in reports.values())
        results["thread_coverage"] = {
            "status": "valid" if valid else "incomplete", "requested": per_thread,
            "sampled_tids": sorted(tids), "sample_count": inventory["samples"],
            "inventory_complete": inventory["complete"],
            "inventory_file": prefix + inventory_name + ".txt",
            "inventory": inventory, "reported_tids": sorted(tids & covered),
            "report_inventory": reports, "omitted_due_to_limit": 0,
            "reason_codes": reasons,
            "representation": "self/children flat reports grouped by command and task TID (perf sort pid)",
            "reports": {name: prefix + name + ".txt" for name in reports},
            "note": "All sampled TIDs are checked; coverage does not certify callchains or symbols.",
        }
        warnings = {name: results[name]["symbolization_warnings"]
                    for name in commands if name in results and
                    results[name].get("symbolization_warnings", {}).get("status") == "warning"}
        results["symbol_quality"] = {
            "status": "warning" if warnings else "not_assessed",
            "warning_steps": warnings,
            "checked_scope": "last_4096_stderr_bytes_per_step",
            "note": "Decode/TID coverage is separate from symbol or unwind quality. "
                    "Warnings do not establish cache corruption; absent warnings do not prove fidelity.",
        }
        results["elapsed_seconds"] = time.monotonic() - started
        # Offline progress readers can inspect this while a command is running.
        # Replace atomically so they never observe a half-written JSON object.
        dump_json(manifest_temp, results)
        os.replace(manifest_temp, manifest)

    def run_step(name, argv):
        output = output_dir / (prefix + name + ".txt")
        errors = output_dir / (prefix + name + ".stderr")
        item = {"status": "running", "argv": argv, "returncode": None,
                "elapsed_seconds": 0, "stdout_bytes": 0, "stderr_bytes": 0,
                "stderr_tail": "", "reason_code": None}
        results[name] = item
        results["active_step"] = name
        publish()
        step_started = time.monotonic()
        remaining = deadline - step_started - reserve
        process = None
        try:
            if remaining <= 0:
                item.update(status="budget_exhausted", reason_code="decode_budget_exhausted")
                return
            with output.open("xb") as stdout, errors.open("xb") as stderr:
                process = subprocess.Popen(argv, stdout=stdout, stderr=stderr,
                    start_new_session=True, env={**os.environ, "LC_ALL": "C"})
                process.wait(timeout=remaining)
                item.update(status="valid" if process.returncode == 0 else "failed",
                            returncode=process.returncode,
                            reason_code=None if process.returncode == 0 else "perf_exit_nonzero")
        except subprocess.TimeoutExpired:
            item.update(status="timeout", reason_code="decode_step_timeout")
        except OSError as exc:
            item.update(status="failed", reason_code="decode_command_os_error",
                        error=type(exc).__name__ + ": " + str(exc))
        except BaseException as exc:
            item.update(status="interrupted", reason_code="decode_interrupted",
                        error=type(exc).__name__)
            raise
        finally:
            if process is not None and process.poll() is None:
                # This also runs for Ctrl-C in the offline decoder. Symbolizer
                # children share our freshly-created group and must not survive.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=5)
            if process is not None:
                item["returncode"] = process.returncode
            item["elapsed_seconds"] = time.monotonic() - step_started
            item["stdout_bytes"] = output.stat().st_size if output.is_file() else 0
            item["stderr_bytes"] = errors.stat().st_size if errors.is_file() else 0
            item["stderr_tail"] = _decode_stderr_tail(errors)
            item["stderr_tail_truncated"] = item["stderr_bytes"] > 4096
            item["symbolization_warnings"] = _decode_symbol_warnings(
                item["stderr_tail"], item["stderr_bytes"])
            results["active_step"] = None
            publish()

    try:
        publish()
        for name, argv in commands.items():
            run_step(name, argv)
            # Validate each completed artifact now, before a later DWARF pass
            # can consume the budget. Never recompute completed coverage later.
            if name == inventory_name:
                inventory = _decode_inventory(
                    output_dir / (prefix + name + ".txt"), results[name]["status"], deadline)
            elif name in reports:
                reports[name] = _decode_report_inventory(
                    output_dir / (prefix + name + ".txt"), results[name]["status"],
                    inventory["tids"], deadline)
            publish()
        results["reason_codes"] = [
            name + ":" + item["reason_code"] for name in commands
            if (item := results[name]).get("reason_code")]
        results["reason_codes"].extend(results["thread_coverage"]["reason_codes"])
        results["status"] = "valid" if not results["reason_codes"] else "incomplete"
    except BaseException as exc:
        results["status"] = "interrupted"
        results["active_step"] = None
        results["reason_codes"] = ["decode_interrupted:" + type(exc).__name__]
        raise
    finally:
        publish()
    return results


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
            start_realtime_ns = time.time_ns()
            try:
                process = subprocess.Popen(argv, cwd=request.get("cwd"),
                    env={**os.environ, **request.get("env", {})}, stdout=stdout, stderr=stderr,
                    start_new_session=True)
            finally:
                stdout.close()
                stderr.close()
            info = {"process": process, "start_ticks": process_start(process.pid),
                    "start_realtime_ns": start_realtime_ns}
            self.children[role] = info
            return {"pid": process.pid, "start_ticks": info["start_ticks"],
                    "monotonic_ns": time.monotonic_ns()}
        if op == "poll":
            return {role: {"pid": item["process"].pid, "returncode": poll_child(item),
                           "start_ticks": item["start_ticks"]} for role, item in self.children.items()}
        if op == "child_journal":
            role = request['role']
            return child_journal(self.children[role], self.root, role)
        if op == "listening":
            # Inspect only this retained child's sockets. Connecting to probe a
            # perftest listener would consume its single control connection.
            item = self.children[request["role"]]
            port = request["port"]
            if type(port) is not int or not 1 <= port <= 65535:
                raise ValueError("port must be1..65535")
            process = item["process"]
            returncode = poll_child(item)
            if returncode is not None:
                return {"status": "exited", "returncode": returncode}
            if item["start_ticks"] is None or process_start(process.pid) != item["start_ticks"]:
                raise RuntimeError("process identity mismatch during readiness")
            inodes = set()
            for fd in Path('/proc', str(process.pid), 'fd').iterdir():
                try:
                    target = os.readlink(fd)
                except FileNotFoundError:
                    continue
                if target.startswith('socket:[') and target.endswith(']'):
                    inodes.add(target[8:-1])
            for family in ('tcp', 'tcp6'):
                path = Path('/proc', str(process.pid), 'net', family)
                if not path.exists():
                    continue
                for line in path.read_text().splitlines()[1:]:
                    fields = line.split()
                    if (len(fields) >= 10 and fields[3] == '0A'
                            and fields[9] in inodes
                            and int(fields[1].rsplit(':', 1)[1], 16) == port):
                        return {"status": "listening", "port": port,
                                "pid": process.pid, "start_ticks": item["start_ticks"]}
            return {"status": "not_listening", "port": port}
        if op == "snapshot":
            selected = request.get("roles", list(self.children))
            result = {}
            for role in selected:
                item = self.children[role]
                pid = item["process"].pid
                if poll_child(item) is None and process_start(pid) == item["start_ticks"]:
                    result[role] = process_snapshot(pid, request.get("with_smaps", False))
                else:
                    result[role] = {"status": "process_exited", "returncode": poll_child(item)}
            return {"processes": result, "host": host_snapshot()}
        if op == "sdk_snapshot":
            from sdk_resources import snapshot
            item = self.children[request['role']]
            pid = item['process'].pid
            if poll_child(item) is not None:
                return {'status': 'process_exited', 'returncode': poll_child(item)}
            if item['start_ticks'] is None or process_start(pid) != item['start_ticks']:
                return {'status': 'identity_mismatch'}
            value = snapshot(pid, item['start_ticks'])
            if poll_child(item) is not None or process_start(pid) != item['start_ticks']:
                return {'status': 'process_exited_during_snapshot'}
            return value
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
        termination = {"was_running": poll_child(item) is None,
                       "term_sent": False, "forced_kill": False,
                       "grace_expired": False, "grace_seconds": grace_seconds,
                       "start_ticks": item["start_ticks"]}

        def owned_running():
            # Only retained children may be signalled, and recheck identity for
            # escalation too. A child exiting during the check needs no signal.
            if poll_child(item) is not None:
                return False
            if (item["start_ticks"] is None or
                    process_start(process.pid) != item["start_ticks"]):
                if poll_child(item) is not None:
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
            poll_child(item)
        termination["elapsed_seconds"] = time.monotonic() - started
        return {"pid": process.pid, "returncode": process.returncode,
                "termination": termination}

    def profile(self, request):
        role = request["role"]
        item = self.children[role]
        pid = item["process"].pid
        if poll_child(item) is not None or process_start(pid) != item["start_ticks"]:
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
        return decode_perf_file(
            self.path(role + ".perf-record.data"), self.root, role,
            timeout_seconds=request.get("timeout_seconds", 300),
            per_thread=request.get("per_thread", True),
            detail=request.get("detail", "summary"),
            inline=request.get("inline", False))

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
