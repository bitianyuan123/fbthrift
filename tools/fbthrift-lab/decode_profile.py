#!/usr/bin/env python3
"""Decode existing perf.data into a new directory, without running RPC traffic.

Run on the original endpoint, with the recorded binaries and DSOs available.
The input and original run.json are never modified. A successful decode validates
report/thread coverage, not the quality of symbols or the original measurement.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import platform
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

from collect import dump_json
from host_agent import decode_perf_file
from profile_decode_summary import decode_summary


def digest(path):
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def progress(output, role, stopped, started):
    """stderr only; the final summary remains the sole stdout JSON object."""
    while not stopped.wait(15):
        state = {}
        try:
            state = json.loads((output / (role + ".perf-record.decode.json")).read_text())
        except (OSError, ValueError):
            pass
        print(json.dumps({"event": "perf_decode_progress", "role": role,
                          "elapsed_seconds": round(time.monotonic() - started, 3),
                          "active_step": state.get("active_step", "prepare"),
                          "manifest": str(output / (role + ".perf-record.decode.json"))}),
              file=sys.stderr, flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="existing, closed perf.data file")
    parser.add_argument("--output", type=Path, required=True, help="new directory; must not exist")
    parser.add_argument("--role", choices=("server", "client"), required=True)
    parser.add_argument("--timeout-seconds", type=float, default=300,
                        help="total perf command/report-validation budget (default 300)")
    parser.add_argument("--detail", choices=("summary", "full"), default="summary",
                        help="summary: flat self/children and TIDs; full: also export sampled callchains")
    parser.add_argument("--inline", action="store_true",
                        help="expand inline functions explicitly (can be expensive for C++ DSOs)")
    args = parser.parse_args(argv)
    if not math.isfinite(args.timeout_seconds) or not 0 < args.timeout_seconds <= 3600:
        parser.error("timeout must be finite and in (0, 3600]")
    raw = args.input.resolve()
    if not raw.is_file() or raw.stat().st_size == 0:
        parser.error("input must be a nonempty perf.data file")
    output = args.output.absolute()
    try:
        output.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        parser.error("output already exists; use a new directory to preserve earlier evidence")

    started, stopped = time.monotonic(), threading.Event()
    heartbeat = threading.Thread(target=progress,
                                 args=(output, args.role, stopped, started), daemon=True)
    heartbeat.start()
    record = {"schema_version": 1, "status": "preparing", "role": args.role,
              "input": str(raw), "output": str(output),
              "scope": "offline decode only; original RPC/capture validity unchanged",
              "host": platform.node(), "machine": platform.machine(),
              "detail": args.detail, "inline": args.inline,
              "timeout_seconds": args.timeout_seconds,
              "symbol_lookup": "current host binaries/DSOs and perf build-ID cache; verify against recorded build IDs"}
    identity_path = output / "decode-source.json"
    print(json.dumps({"event": "perf_decode_start", "role": args.role,
                      "input": str(raw), "output": str(output),
                      "detail": args.detail, "inline": args.inline}), file=sys.stderr, flush=True)
    try:
        before = raw.stat()
        record["input_identity"] = {"bytes": before.st_size, "mtime_ns": before.st_mtime_ns,
                                    "sha256": digest(raw)}
        record["decoder_sha256"] = {
            name: digest(Path(__file__).with_name(name))
            for name in ("decode_profile.py", "host_agent.py", "profile_decode_summary.py", "collect.py")}
        version = subprocess.run(["perf", "version"], capture_output=True, text=True, timeout=10)
        record["perf"] = {"returncode": version.returncode,
                          "version": version.stdout.strip()[:512], "stderr": version.stderr[-512:]}
        addr2line = shutil.which("addr2line")
        record["addr2line"] = {"path": addr2line, "status": "missing"}
        if addr2line:
            try:
                version = subprocess.run([addr2line, "--version"], capture_output=True,
                                         text=True, timeout=5)
                record["addr2line"].update(status="recorded", returncode=version.returncode,
                                          version=version.stdout[:1024], stderr=version.stderr[-512:])
            except (OSError, subprocess.SubprocessError) as exc:
                record["addr2line"].update(status="unavailable", error=str(exc)[:512])
        record["status"] = "decoding"
        dump_json(identity_path, record)
        decoded = decode_perf_file(raw, output, args.role, args.timeout_seconds,
                                   per_thread=True, detail=args.detail, inline=args.inline)
        record["decode"] = decode_summary(decoded)
        after = raw.stat()
        stable = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns,
                  before.st_ctime_ns) == (after.st_dev, after.st_ino, after.st_size,
                                         after.st_mtime_ns, after.st_ctime_ns)
        record["input_stat_unchanged"] = stable
        record["status"] = decoded.get("status", "incomplete") if stable else "input_changed"
        record["manifest"] = str(output / (args.role + ".perf-record.decode.json"))
        # Do not turn the original failed run into a benchmark pass.
        returncode = 0 if record["status"] == "valid" else 2
    except KeyboardInterrupt:
        record.update(status="interrupted", error="operator interrupted offline decoding")
        returncode = 130
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        record.update(status="failed", error=type(exc).__name__ + ": " + str(exc)[:1024])
        returncode = 2
    finally:
        stopped.set()
        heartbeat.join(timeout=1)
        record["elapsed_seconds"] = time.monotonic() - started
        dump_json(identity_path, record)
    print(json.dumps(record, ensure_ascii=False), flush=True)
    return returncode


if __name__ == "__main__":
    raise SystemExit(main())
