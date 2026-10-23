#!/usr/bin/env python3
"""Linux /proc readers. Missing data is explicit; clocks never cross hosts."""
from __future__ import annotations

import bisect
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import time
from pathlib import Path


def read(path):
    try:
        return {"status": "valid", "text": Path(path).read_text(errors="replace")}
    except PermissionError as exc:
        return {"status": "permission_denied", "error": str(exc)}
    except FileNotFoundError:
        return {"status": "not_found"}
    except OSError as exc:
        return {"status": "error", "error": str(exc)}


def read_bounded(path, limit_bytes):
    """Keep a bounded prefix; proc/sysfs stat sizes do not describe their data."""
    try:
        with Path(path).open("rb") as stream:
            data = stream.read(limit_bytes + 1)
    except PermissionError as exc:
        return {"status": "permission_denied", "error": str(exc)}
    except FileNotFoundError:
        return {"status": "not_found"}
    except OSError as exc:
        return {"status": "error", "error": str(exc)}
    truncated = len(data) > limit_bytes
    prefix = data[:limit_bytes]
    return {"status": "partial" if truncated else "valid",
            "text": prefix.decode(errors="replace"), "limit_bytes": limit_bytes,
            "included_bytes": len(prefix), "truncated": truncated,
            "omitted_bytes_at_least": int(truncated)}


def read_interrupts(path="/proc/interrupts", *, limit_bytes=16 * 1024 * 1024,
                    line_limit=256 * 1024, cpu_limit=4096, row_limit=16384,
                    nonzero_limit=262144):
    """Read all bounded IRQ rows, storing only verified nonzero CPU counters.

    Sparse storage preserves each CPU (including zeros) and reset detection;
    summing on capture would hide a reset on one CPU behind another's increase.
    A partial capture is retained for diagnosis, never accepted as a full delta.
    """
    limits = (limit_bytes, line_limit, cpu_limit, row_limit, nonzero_limit)
    if any(type(value) is not int or value < 1 for value in limits):
        raise ValueError("interrupt capture limits must be positive integers")
    result = {"status": "valid", "representation": "interrupts_sparse_v1",
              "cpu_columns": [], "rows": [], "scalar_counters": {},
              "zero_elision": "absent CPU indices have verified zero counts",
              "raw_bytes_read": 0, "nonzero_counters": 0, "truncated": False,
              "limits": dict(zip(("bytes", "line", "cpus", "rows", "nonzero"), limits))}

    def incomplete(reason, truncated=False):
        result.update(status="partial", reason=reason, truncated=truncated)
        return result

    try:
        with Path(path).open("rb") as stream:
            names = set()
            first = True
            while True:
                line = stream.readline(min(line_limit, limit_bytes - result["raw_bytes_read"]) + 1)
                if not line:
                    break
                result["raw_bytes_read"] += len(line)
                if result["raw_bytes_read"] > limit_bytes or len(line) > line_limit:
                    return incomplete("byte_or_line_limit", True)
                fields = line.decode("utf-8", errors="strict").split()
                if first:
                    first = False
                    if (not fields or len(fields) > cpu_limit or len(set(fields)) != len(fields)
                            or not all(re.fullmatch(r"CPU[0-9]+", value) for value in fields)):
                        return incomplete("invalid_or_oversized_cpu_header")
                    result["cpu_columns"] = fields
                    continue
                if not fields:
                    continue
                name, sep, tail = line.decode("utf-8").partition(":")
                name, values = name.strip(), tail.split()
                if not sep or not name or name in names:
                    return incomplete("invalid_or_duplicate_irq_row")
                names.add(name)
                # ARM64 arch_show_interrupts uses "Err"; x86 uses "ERR"/"MIS".
                if name in ("ERR", "MIS", "Err") and len(values) == 1 and values[0].isdigit():
                    result["scalar_counters"][name] = int(values[0])
                    continue
                count = len(result["cpu_columns"])
                if len(values) < count:
                    return incomplete("malformed_per_cpu_counts")
                if len(result["rows"]) >= row_limit:
                    return incomplete("row_limit", True)
                nonzero = []
                for index, value in enumerate(values[:count]):
                    if value == "0":
                        continue
                    if not value.isdigit():
                        return incomplete("malformed_per_cpu_counts")
                    number = int(value)
                    if number:
                        nonzero.append([index, number])
                if result["nonzero_counters"] + len(nonzero) > nonzero_limit:
                    return incomplete("nonzero_counter_limit", True)
                result["nonzero_counters"] += len(nonzero)
                result["rows"].append({"name": name, "label": " ".join(values[count:]),
                                       "counts": nonzero})
            if first:
                return incomplete("missing_cpu_header")
    except PermissionError as exc:
        result.update(status="permission_denied", error=str(exc))
    except FileNotFoundError:
        result.update(status="not_found")
    except (OSError, UnicodeError, ValueError) as exc:
        result.update(status="error", error=str(exc))
    return result


def directory_names(path, limit, *, directories_only=False):
    """Count entries while retaining only a bounded, sorted set of names."""
    names, count = [], 0
    try:
        with os.scandir(path) as entries:
            for entry in entries:
                if directories_only and not entry.is_dir():
                    continue
                count += 1
                bisect.insort(names, entry.name)
                if len(names) > limit:
                    names.pop()
    except PermissionError as exc:
        return {"status": "permission_denied", "error": str(exc), "names": []}
    except FileNotFoundError:
        return {"status": "not_found", "names": []}
    except OSError as exc:
        return {"status": "error", "error": str(exc), "names": []}
    return {"status": "partial" if count > limit else "valid", "names": names,
            "entry_count": count, "limit": limit, "omitted_count": count - len(names),
            "truncated": count > limit}


def pmu_inventory(root=Path("/sys/bus/event_source/devices"),
                  device_limit=64, event_limit=64, value_limit_bytes=512):
    """Advertised PMUs are inventory, not proof that a counter can be opened."""
    root = Path(root)
    listing = directory_names(root, device_limit, directories_only=True)
    devices = {}
    for name in listing["names"]:
        path = root / name
        devices[name] = {
            "files": {field: read_bounded(path / field, value_limit_bytes)
                      for field in ("type", "cpumask", "cpus")},
            "event_files": directory_names(path / "events", event_limit),
        }
    return {"source_directory": str(root), "listing": listing, "devices": devices,
            "value_limit_bytes": value_limit_bytes,
            "scope": "sysfs PMU presence and event-file names (including possible scale/unit metadata) only; not proof of perf_event_open permission, usable hardware events, or time_enabled/time_running coverage"}


def parse_stat(text):
    # comm may contain spaces and ')' characters. The last ')' terminates it.
    left, right = text.index("("), text.rindex(")")
    fields = text[right + 2 :].split()
    return {
        "pid": int(text[:left].strip()),
        "comm": text[left + 1 : right],
        "state": fields[0],
        "ppid": int(fields[1]),
        "minor_faults": int(fields[7]),
        "major_faults": int(fields[9]),
        "user_ticks": int(fields[11]),
        "system_ticks": int(fields[12]),
        "thread_count": int(fields[17]),
        "start_ticks": int(fields[19]),
        "virtual_bytes": int(fields[20]),
        "resident_pages": int(fields[21]),
        "last_cpu": int(fields[36]) if len(fields) > 36 else None,
    }


def parsed_stat(path):
    result = read(path)
    if result["status"] == "valid":
        try:
            result["values"] = parse_stat(result["text"])
        except (ValueError, IndexError) as exc:
            result["status"] = "parse_error"
            result["error"] = str(exc)
    return result


def key_values(text):
    result = {}
    for line in text.splitlines():
        key, sep, value = line.partition(":")
        if sep:
            value = value.strip()
            parts = value.split()
            if parts and parts[0].isdigit():
                result[key] = int(parts[0]) * (1024 if len(parts) > 1 and parts[1] == "kB" else 1)
            else:
                result[key] = value
    return result


def process_start(pid):
    data = parsed_stat(f"/proc/{pid}/stat")
    return data.get("values", {}).get("start_ticks")


def process_snapshot(pid, with_smaps=False):
    begin = time.monotonic_ns()
    base = Path(f"/proc/{pid}")
    files = {name: read(base / name) for name in ("status", "io", "sched", "schedstat", "cgroup")}
    files["stat"] = parsed_stat(base / "stat")
    if with_smaps:
        files["smaps_rollup"] = read(base / "smaps_rollup")
        files["numa_maps"] = read(base / "numa_maps")
        files["maps"] = read(base / "maps")
    threads = {}
    try:
        tids = sorted(base.joinpath("task").iterdir(), key=lambda p: int(p.name))
        thread_enumeration = {"status": "valid", "enumerated_count": len(tids)}
    except PermissionError as exc:
        tids = []
        thread_enumeration = {"status": "permission_denied", "error": str(exc)}
    except FileNotFoundError:
        tids = []
        thread_enumeration = {"status": "not_found"}
    except OSError as exc:
        tids = []
        thread_enumeration = {"status": "error", "error": str(exc)}
    for tid in tids:
        threads[tid.name] = {
            "stat": parsed_stat(tid / "stat"),
            "schedstat": read(tid / "schedstat"),
            "status": read(tid / "status"),
        }
    return {
        "record_type": "proc_snapshot",
        "monotonic_begin_ns": begin,
        "monotonic_end_ns": time.monotonic_ns(),
        "realtime_ns": time.time_ns(),
        "pid": pid,
        "clock_ticks_per_second": os.sysconf("SC_CLK_TCK"),
        "page_size": os.sysconf("SC_PAGE_SIZE"),
        "files": files,
        "threads": threads,
        "thread_enumeration": thread_enumeration,
        "thread_coverage": ("enumerated_during_snapshot; exited_threads_may_be_missing"
                            if thread_enumeration["status"] == "valid"
                            else "thread_enumeration_failed; no per-thread coverage"),
    }


def page_configuration(huge_root=Path("/sys/kernel/mm/hugepages"),
                       node_root=Path("/sys/devices/system/node")):
    """Read pool inventory only; free/reserved counts are shared, not ownership proof."""
    paths = sorted(huge_root.glob("hugepages-*kB")) + sorted(
        node_root.glob("node[0-9]*/hugepages/hugepages-*kB"))
    return {
        "base_page_bytes": os.sysconf("SC_PAGE_SIZE"),
        "meminfo": read("/proc/meminfo"),
        "hugetlb_pools": {str(path): {name: read(path / name) for name in (
            "nr_hugepages", "free_hugepages", "resv_hugepages", "surplus_hugepages")}
            for path in paths},
        "scope": "host and NUMA pool inventory; actual arena mode/size requires transport_summary",
    }


def host_snapshot():
    begin = time.monotonic_ns()
    paths = (
        "/proc/stat", "/proc/meminfo", "/proc/vmstat", "/proc/softirqs",
        "/proc/net/dev", "/proc/net/snmp", "/proc/net/netstat",
        "/proc/pressure/cpu", "/proc/pressure/memory", "/proc/pressure/io",
    )
    files = {path: read(path) for path in paths}
    files["/proc/diskstats"] = read_bounded("/proc/diskstats", 1048576)
    files["/proc/interrupts"] = read_interrupts()
    memory_pages = page_configuration()
    return {
        "record_type": "host_snapshot",
        "monotonic_begin_ns": begin,
        "monotonic_end_ns": time.monotonic_ns(),
        "files": files,
        "memory_pages": memory_pages,
        "scope": "host_or_network_namespace_shared_with_other_workloads",
    }


def run_tool(argv, timeout=5):
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return {"status": "valid" if result.returncode == 0 else "failed",
                "returncode": result.returncode, "stdout": result.stdout, "stderr": result.stderr}
    except FileNotFoundError:
        return {"status": "not_installed"}
    except subprocess.TimeoutExpired:
        return {"status": "timeout"}
    except OSError as exc:
        return {"status": "error", "error": str(exc)}


def sha256(path):
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return {"status": "valid", "sha256": digest.hexdigest()}
    except OSError as exc:
        return {"status": "not_collected", "error": str(exc)}


def metadata(repositories=(), binaries=(), metadata_files=()):
    files = (
        "/proc/sys/kernel/random/boot_id", "/proc/cpuinfo",
        "/sys/devices/system/cpu/online",
        "/sys/devices/system/cpu/smt/active",
        "/sys/kernel/mm/transparent_hugepage/enabled",
        "/proc/self/status", "/proc/self/cgroup",
        "/proc/self/timens_offsets",
        "/proc/sys/kernel/perf_event_paranoid",
        "/proc/sys/kernel/kptr_restrict",
        "/proc/sys/kernel/sched_schedstats",
        "/etc/ld.so.preload",
    )
    return {
        "hostname": platform.node(), "kernel": platform.release(), "machine": platform.machine(),
        "python": platform.python_version(), "realtime_ns": time.time_ns(),
        "monotonic_ns": time.monotonic_ns(), "files": {p: read(p) for p in files},
        "memory_pages": page_configuration(),
        "tools": {name: shutil.which(name) for name in ("perf", "bpftrace", "numactl", "taskset", "g++")},
        "repositories": {
            path: {
                "head": run_tool(["git", "-C", path, "rev-parse", "HEAD"]),
                "status": run_tool(["git", "-C", path, "status", "--porcelain"]),
                "diff_sha256": _diff_hash(path),
            } for path in repositories
        },
        "binaries": {path: sha256(path) for path in binaries},
        "binary_linked_libraries": {path: run_tool(["ldd", path]) for path in binaries},
        "metadata_files": {path: {**read(path), **sha256(path)} for path in metadata_files},
        "tool_versions": {
            "perf": run_tool(["perf", "--version"]),
            "bpftrace": run_tool(["bpftrace", "--version"]),
            "compiler": run_tool(["g++", "--version"]),
            "glibc": run_tool(["getconf", "GNU_LIBC_VERSION"]),
            "ldd": run_tool(["ldd", "--version"]),
        },
        "lscpu": run_tool(["lscpu", "--json"]),
        "ip_address": run_tool(["ip", "-json", "address"]),
        "ip_route": run_tool(["ip", "-json", "route"]),
    }


def _diff_hash(path):
    result = run_tool(["git", "-C", path, "diff", "--binary", "HEAD"], timeout=15)
    if result["status"] == "valid":
        return {"status": "valid", "sha256": hashlib.sha256(result["stdout"].encode()).hexdigest(),
                "includes_untracked_files": False}
    return result


def capabilities():
    # Probe only a child that this function starts. Do not change sysctls.
    perf = run_tool(["perf", "stat", "-e", "task-clock", "--", "sleep", "0.02"])
    if perf["status"] == "failed":
        message = (perf.get("stdout", "") + perf.get("stderr", "")).lower()
        if any(word in message for word in ("permission", "not permitted", "access denied", "paranoid")):
            perf["status"] = "permission_denied"
    return {
        "perf_task_clock_probe": perf,
        "pmu_inventory": pmu_inventory(),
        "bpftrace": run_tool(["bpftrace", "--version"]),
        "btf": read("/sys/kernel/btf/vmlinux")["status"] if not Path("/sys/kernel/btf/vmlinux").exists() else "present",
        "bpf_attach_permission": "not_tested_until_requested",
        "perf_event_paranoid": read("/proc/sys/kernel/perf_event_paranoid"),
    }


def dump_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
