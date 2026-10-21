#!/usr/bin/env python3
"""Plot measured runs only; matplotlib is optional and separate from the runner."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path


def validate_plot_scope(data):
    """This historical plot does not group by transport or connection count."""
    if not data.get("runs") or not data.get("aggregate"):
        raise ValueError("No measured runs and aggregates to plot")
    supported = {("noop_evb", 0), ("noop_cpu", 0), ("echo_cpu", 64),
                 ("echo_cpu", 1024), ("echo_cpu", 65536)}
    for run in data["runs"]:
        if run.get("status") != "completed" or run.get("transport_validation", {}).get("status") != "valid":
            raise ValueError("Historical plot requires completed, transport-validated runs; inspect failed runs first")
        p = run["parameters"]
        if set(p) - {"method", "payload_bytes", "inflight", "connections", "transport"}:
            raise ValueError("Historical plot cannot group additional matrix dimensions; use the recorded JSON table")
        if p.get("connections") != 1 or (p.get("method"), p.get("payload_bytes")) not in supported:
            raise ValueError("This historical plot supports only its single-connection noop/echo matrix")
        summaries = run.get("roles", {}).get("client", {}).get("summaries", [])
        if not summaries or any(s.get("raw_summary", {}).get("transport") != "tcp"
                                or s.get("arrival", {}).get("load_model") != "closed_loop"
                                for s in summaries):
            raise ValueError("This historical plot accepts explicit TCP closed-loop evidence only; "
                             "do not use it for TCP/URMA comparison")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("analysis", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    data = json.loads(args.analysis.read_text())
    validate_plot_scope(data)
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import ScalarFormatter

    args.output.mkdir(parents=True, exist_ok=True)
    rows = []
    labels = {
        ("noop_evb", 0): "noop / EventBase",
        ("noop_cpu", 0): "noop / CPU worker",
        ("echo_cpu", 64): "echo 64 B / CPU worker",
        ("echo_cpu", 1024): "echo 1 KiB / CPU worker",
        ("echo_cpu", 65536): "echo 64 KiB / CPU worker",
    }
    for run in data["runs"]:
        if run["status"] != "completed" or run["transport_validation"]["status"] != "valid":
            continue
        p = run["parameters"]
        for s in run["roles"]["client"]["summaries"]:
            if s["arrival"]["load_model"] != "closed_loop":
                raise ValueError("This plot requires closed-loop measurements.")
            rows.append({
                "method": p["method"], "payload_bytes": p["payload_bytes"],
                "inflight": p["inflight"], "connections": p["connections"],
                "run_id": run["run_id"], "source_directory": run["source_directory"],
                "qps": s["window"]["successful_rpc_per_second"],
                "p50_us": s["success_latency"]["p50_ns"] / 1000,
                "p99_us": s["success_latency"]["p99_ns"] / 1000,
                "client_cpu_us_per_success": s["resource_window"]["cpu_seconds_per_successful_rpc"] * 1e6,
            })
    with (args.output / "closed-loop-runs.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    plt.rcParams.update({
        "font.size": 10, "axes.spines.top": False, "axes.spines.right": False,
        "svg.fonttype": "none", "pdf.fonttype": 42, "figure.dpi": 140,
    })
    figure, axes = plt.subplots(1, 2, figsize=(12.4, 4.9), layout="constrained")
    colors = plt.get_cmap("tab10").colors
    for index, (case, label) in enumerate(labels.items()):
        points = [x for x in data["aggregate"]
                  if (x["parameters"]["method"], x["parameters"]["payload_bytes"]) == case]
        points.sort(key=lambda x: x["parameters"]["inflight"])
        selected = [r for r in rows if (r["method"], r["payload_bytes"]) == case]
        x = [p["parameters"]["inflight"] for p in points]
        qps = [p["successful_rpc_per_second"] / 1000 for p in points]
        p99 = [p["latency"]["summary"]["p99_ns"] / 1000 for p in points]
        color = colors[index]
        axes[0].plot(x, qps, "-o", color=color, ms=4, label=label)
        axes[1].plot(x, p99, "-o", color=color, ms=4, label=label)
        for axis, field, factor in ((axes[0], "qps", 1000), (axes[1], "p99_us", 1)):
            axis.scatter([r["inflight"] for r in selected],
                         [r[field] / factor for r in selected],
                         color=color, marker="x", s=25, alpha=.72)
    for axis in axes:
        axis.set_xscale("log", base=4)
        axis.set_xticks([1, 4, 16, 64, 256])
        axis.xaxis.set_major_formatter(ScalarFormatter())
        axis.set_xlabel("Maximum in-flight RPCs (one connection)")
        axis.grid(True, which="major", alpha=.20)
    axes[0].set_ylabel("Successful completions / second (thousands)")
    axes[0].set_ylim(bottom=0)
    axes[0].set_title("Completion-window throughput")
    axes[1].set_yscale("log")
    axes[1].set_ylabel("P99 latency, histogram upper bound (µs)")
    axes[1].set_title("Successful request cohort latency")
    axes[1].legend(loc="upper left", fontsize=8)
    figure.suptitle(
        "fbthrift Rocket / TCP — recorded closed-loop runs\n"
        "× = individual run; ● = pooled result; no confidence interval",
        fontsize=11)
    for suffix in ("svg", "pdf", "png"):
        figure.savefig(args.output / f"tcp-concurrency.{suffix}")
    metadata = {
        "source_analysis": str(args.analysis.resolve()),
        "source_sha256": hashlib.sha256(args.analysis.read_bytes()).hexdigest(),
        "matplotlib_version": matplotlib.__version__,
        "included_runs": len(rows),
        "throughput": "sum(completion-window success) / sum(window seconds)",
        "latency": "nearest-rank upper bound of merged sparse log2_64 histogram",
        "markers": {"x": "individual observed run", "circle": "pooled result"},
        "uncertainty": "repeats as recorded in input; no statistical confidence interval",
        "hardware_scope": "TCP only; host, CPU budget and duration must be read from original run evidence",
    }
    (args.output / "plot-metadata.json").write_text(json.dumps(metadata, indent=2) + "\n")


if __name__ == "__main__":
    main()
