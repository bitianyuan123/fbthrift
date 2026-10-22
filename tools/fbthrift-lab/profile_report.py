#!/usr/bin/env python3
"""Print bounded, read-only evidence from separate diagnostic runs.

This is not a benchmark validator. In particular, perf's collection window is
not the application's RPC measurement window, and missing counters are not zero.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import math
from pathlib import Path
import re

from analyze import measurement_signature
from host_agent import bpf_capture_evidence
from profile_decode_summary import decode_summary, read_decode_summary


def number(text):
    # Collectors use the C locale. Never reinterpret decimal commas as integers.
    if not re.fullmatch(r"[+\-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+\-]?\d+)?", text):
        return None
    value = float(text)
    return value if math.isfinite(value) and value >= 0 else None


def perf_stat(text):
    """The agent's unaggregated-by-CPU, non-interval `perf stat -x ;` layout."""
    rows, unrecognized = [], []
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        fields = [value.strip() for value in line.split(";")]
        if len(fields) < 5 or not fields[2]:
            unrecognized.append(line[:240])
            continue
        raw, unit, event, runtime, percent = fields[:5]
        count = number(raw)
        status = ("not_supported" if raw == "<not supported>" else
                  "not_counted" if raw == "<not counted>" else
                  "numeric" if count is not None else "unrecognized_count")
        running = number(percent.rstrip("%"))
        if running is not None and running > 100:
            running = None
        rows.append({"event": event, "unit": unit, "status": status,
                     "count_as_reported": count, "event_runtime_ns": number(runtime),
                     "running_percent": running,
                     "multiplexed": running < 99.99 if running is not None else None})
    known = bool(rows) and all(r["status"] == "numeric" and (r["running_percent"] or 0) > 0
                               and (r["event_runtime_ns"] or 0) > 0 for r in rows)
    return {"status": "parsed" if known and not unrecognized else "incomplete",
            "events": rows[:32], "omitted_events": max(0, len(rows) - 32),
            "unrecognized_lines": len(unrecognized), "unrecognized_examples": unrecognized[:2],
            "scope": "perf tool lifetime; counts may be perf-scaled; no division by RPC window totals"}


def load(path):
    with path.open() as stream:
        result = json.load(stream)
    if not isinstance(result, dict):
        raise ValueError("expected a run object")
    return result


def profile_role(directory, role, mode, execution):
    root = directory / role
    metadata = execution.get("profiles", {}).get(role) or {}
    tool = {key: metadata[key] for key in (
        "status", "returncode", "not_supported", "not_counted", "event_validity", "loss_status")
            if key in metadata}
    stderr = metadata.get("stderr", "")
    if stderr:
        tool["stderr_excerpt"] = stderr[:500]
        tool["stderr_omitted_chars"] = max(0, len(stderr) - 500)
    report = {"role": role, "source": str(root),
              "tool": tool,
              "launch": execution.get("profile_start", {}).get(role),
              "window": "tool lifetime; exact RPC-window alignment is not established"}
    if mode == "perf-stat":
        path = root / (role + ".perf-stat.txt")
        if not path.is_file():
            report["perf_stat"] = {"status": "missing", "source": str(path)}
        else:
            with path.open("rb") as stream:
                text = stream.read(1024 * 1024)
                more = bool(stream.read(1))
            report["perf_stat"] = {**perf_stat(text.decode(errors="replace")),
                                   "source": str(path), "source_truncated": more}
            if more:
                report["perf_stat"]["status"] = "incomplete"
    elif mode == "none":
        path = root / (role + ".jsonl")
        kinds, invalid = Counter(), 0
        if path.is_file():
            with path.open(errors="replace") as stream:
                for line in stream:
                    try:
                        value = json.loads(line)
                        if not isinstance(value, dict) or not isinstance(value.get("record_type", "unknown"), str):
                            raise ValueError("not a record object")
                        kinds[value.get("record_type", "unknown")] += 1
                    except ValueError:
                        invalid += 1
        report["application_records"] = {"exists": path.is_file(), "counts": dict(kinds),
                                          "invalid_lines": invalid,
                                          "note": "Presence only; inspect dropped samples and stage coverage in analysis"}
    else:
        suffix = ".data" if mode == "perf-record" else ".txt"
        path = root / (role + "." + mode + suffix)
        report["artifact"] = {"source": str(path), "exists": path.is_file(),
                              "bytes": path.stat().st_size if path.is_file() else None}
        if mode.startswith("bpf") and path.is_file():
            with path.open("rb") as stream:
                data = stream.read(1024 * 1024)
                more = bool(stream.read(1))
            report["aggregate_evidence"] = {
                **bpf_capture_evidence(data.decode(errors="replace"), mode),
                "source_truncated": more}
            if more:
                report["aggregate_evidence"]["status"] = "incomplete_excerpt"
        if mode == "perf-record":
            report["hotspots"] = str(root / (role + ".perf-record.self.txt"))
            report["callers"] = str(root / (role + ".perf-record.children.txt"))
            manifest = root / (role + ".perf-record.decode.json")
            report["thread_coverage"] = str(manifest)  # Legacy source-path field.
            report["decode"] = read_decode_summary(manifest)
            if "decode" in metadata:
                # A missing/corrupt artifact never becomes "recorded" through
                # this independent runner copy, but its error is still useful.
                report["runner_decode"] = decode_summary(metadata["decode"])
            requested = execution.get("effective_plan", {}).get("profile", {})
            report["decode_requested"] = requested.get("decode", True)
    return report


def run_paths(root):
    if (root / "run.json").is_file():
        return [root / "run.json"]
    if (root / "results").is_dir():
        return sorted((root / "results").glob("*/*/run.json"))
    return sorted(root.glob("*/run.json"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--limit", type=int, default=8, help="maximum diagnostic runs printed")
    parser.add_argument("--max-bytes", type=int, default=24576, help="bounded JSONL stdout")
    args = parser.parse_args()
    if not 1 <= args.limit <= 100 or not 2048 <= args.max_bytes <= 1048576:
        parser.error("limit must be 1..100; max-bytes must be 2048..1048576")
    used, emitted, diagnostic, errors, omitted = 0, 0, 0, 0, 0

    def emit(value):
        nonlocal used
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        length = len(text.encode()) + 1
        if used + length > args.max_bytes - 512:
            return False
        print(text)
        used += length
        return True

    emit({"event": "diagnostic_scope", "directory": str(args.directory),
          "scope": "read-only bounded evidence; no benchmark pass claim, network or file creation"})
    for path in run_paths(args.directory):
        try:
            execution = load(path)
            signature = measurement_signature(execution)
            mode = execution.get("effective_plan", {}).get("profile", {}).get("mode", "none")
            # Sampled app plans use profile.mode=none, so inspect the signature.
            if signature["layer"] not in ("app", "perf-stat", "perf-record", "bpf-syscalls", "bpf-offcpu"):
                continue
            diagnostic += 1
            if emitted >= args.limit:
                omitted += 1
                continue
            row = {"event": "diagnostic_run", "source": str(path),
                   "run_id": execution.get("run_id"), "status": execution.get("status"),
                   "parameters": execution.get("parameters"), "measurement": signature,
                   "roles": [profile_role(path.parent, role, mode, execution)
                             for role in ("server", "client")]}
            if emit(row):
                emitted += 1
            else:
                omitted += 1
        except (OSError, ValueError, TypeError, KeyError) as exc:
            errors += 1
            emit({"event": "diagnostic_read_error", "source": str(path),
                  "error": type(exc).__name__ + ": " + str(exc)[:240]})
    print(json.dumps({"event": "diagnostic_end", "diagnostic_runs": diagnostic,
                      "printed_runs": emitted, "omitted_runs": omitted, "read_errors": errors,
                      "scope": "raw artifacts retained locally; omitted or missing evidence is not zero"}))
    return 2 if errors or diagnostic == 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
