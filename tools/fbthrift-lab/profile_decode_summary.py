#!/usr/bin/env python3
"""Bounded, read-only perf decode diagnostics shared by runners and reports."""
from __future__ import annotations

import json
import math


DECODE_MANIFEST_LIMIT_BYTES = 4 * 1024 * 1024
DECODE_STEPS = ("header", "buildids", "inventory", "self", "children", "script")


def decode_summary(value):
    """Bound an old or new decode manifest without turning missing data into success."""
    if not isinstance(value, dict):
        return {"status": "invalid_manifest", "reason_code": "expected_object"}

    def fields(source, keys):
        result = {}
        for key in keys:
            item = source.get(key)
            if isinstance(item, str):
                result[key] = item[:500]
            elif item is None or type(item) in (bool, int) or (
                    type(item) is float and math.isfinite(item)):
                if key in source:
                    result[key] = item
        return result

    def reasons(source, target):
        values = source.get("reason_codes")
        if isinstance(values, list):
            target["reason_codes"] = [str(item)[:160] for item in values[:8]]
            target["omitted_reason_codes"] = max(0, len(values) - 8)

    def warnings(source):
        if not isinstance(source, dict):
            return {"status": "invalid"}
        result = fields(source, ("status", "checked_scope", "stderr_truncated",
                                 "warning_lines_in_checked_tail", "note"))
        examples = source.get("examples")
        if isinstance(examples, list):
            result["examples"] = [str(item)[:240] for item in examples[:2]]
            result["omitted_examples"] = max(0, len(examples) - 2)
        return result

    summary = fields(value, ("schema_version", "status", "elapsed_seconds", "timeout_seconds",
                             "input_bytes", "verification_reserve_seconds", "active_step",
                             "detail", "inline", "per_thread", "representation", "script_representation",
                             "reason_code", "error"))
    summary.setdefault("status", "invalid_manifest")
    summary.setdefault("detail", "unknown")
    if isinstance(value.get("representation"), dict):
        summary["representation"] = fields(value["representation"], (
            "self", "children", "script", "callchains", "inline_expansion"))
    if "representation" not in summary and "script_representation" not in summary:
        summary["representation"] = {"summary": "pid_tid_inventory_without_callchains",
                                     "full": "script_with_callchains"}.get(summary["detail"], "unknown")
    reasons(value, summary)
    steps = summary["steps"] = {}
    for name in DECODE_STEPS:
        if name not in value:
            continue
        source = value[name]
        if not isinstance(source, dict):
            steps[name] = {"status": "invalid_step"}
            continue
        step = steps[name] = fields(source, (
            "status", "elapsed_seconds", "returncode", "reason_code", "error",
            "stdout_bytes", "stderr_bytes", "stderr_tail_truncated"))
        step.setdefault("status", "unknown")
        tail = source.get("stderr_tail")
        if isinstance(tail, str):
            step["stderr_tail"] = tail[-1024:]
            step["stderr_tail_omitted_chars"] = max(0, len(tail) - 1024)
        if "symbolization_warnings" in source:
            step["symbolization_warnings"] = warnings(source["symbolization_warnings"])
        reasons(source, step)
    summary["failed_steps"] = [name for name, step in steps.items()
                               if step["status"] not in ("valid", "not_requested", "not_required")]
    coverage = value.get("thread_coverage")
    if isinstance(coverage, dict):
        result = summary["thread_coverage"] = fields(coverage, (
            "status", "requested", "sample_count", "inventory_complete", "omitted_due_to_limit",
            "reason_code", "error"))
        reasons(coverage, result)
        for key in ("sampled_tids", "reported_tids", "missing_sampled_tids"):
            entries = coverage.get(key)
            if isinstance(entries, list):
                result[key] = [item if type(item) is int else str(item)[:32] for item in entries[:32]]
                result[key + "_count"] = len(entries)
                result[key + "_omitted"] = max(0, len(entries) - 32)
        reports = coverage.get("report_inventory")
        if isinstance(reports, dict):
            result["report_inventory"] = {}
            for name in ("self", "children"):
                report = reports.get(name)
                if not isinstance(report, dict):
                    continue
                item = fields(report, ("status", "complete", "rows", "reason_code", "error"))
                reasons(report, item)
                missing = report.get("missing_sampled_tids")
                if isinstance(missing, list):
                    item["missing_sampled_tids"] = [tid if type(tid) is int else str(tid)[:32]
                                                    for tid in missing[:32]]
                    item["missing_sampled_tids_count"] = len(missing)
                    item["missing_sampled_tids_omitted"] = max(0, len(missing) - 32)
                result["report_inventory"][name] = item
    else:
        summary["thread_coverage"] = {"status": "not_recorded" if coverage is None else "invalid"}
    quality = value.get("symbol_quality")
    if isinstance(quality, dict):
        result = summary["symbol_quality"] = warnings(quality)
        warning_steps = quality.get("warning_steps")
        if isinstance(warning_steps, dict):
            result["warning_steps"] = {name: warnings(warning_steps[name]) for name in DECODE_STEPS
                                       if name in warning_steps}
    else:
        summary["symbol_quality"] = {"status": "not_recorded" if quality is None else "invalid"}
    return summary


def read_decode_summary(path):
    """Read a bounded local manifest; its presence is separate from decode validity."""
    result = {"source": str(path)}
    try:
        with path.open("rb") as stream:
            content = stream.read(DECODE_MANIFEST_LIMIT_BYTES + 1)
        if len(content) > DECODE_MANIFEST_LIMIT_BYTES:
            return {**result, "artifact_status": "oversized", "limit_bytes": DECODE_MANIFEST_LIMIT_BYTES}
        value = json.loads(content)
        if not isinstance(value, dict):
            return {**result, "artifact_status": "invalid", "error": "expected a JSON object"}
        return {**result, "artifact_status": "recorded", **decode_summary(value)}
    except FileNotFoundError:
        return {**result, "artifact_status": "missing"}
    except (ValueError, UnicodeError) as exc:
        return {**result, "artifact_status": "invalid", "error": (type(exc).__name__ + ": " + str(exc))[:240]}
    except OSError as exc:
        return {**result, "artifact_status": "read_error", "error": (type(exc).__name__ + ": " + str(exc))[:240]}
