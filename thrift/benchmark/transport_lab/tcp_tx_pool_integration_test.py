#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Local TCP correctness and bounded-allocation failure tests, not a benchmark.

python3 tcp_tx_pool_integration_test.py --bin-dir /path/to/build/bin
"""

import argparse
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import time


def run(bin_dir, directory):
    client = str(bin_dir / "fbthrift_transport_lab_client")
    server = str(bin_dir / "fbthrift_transport_lab_server")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    ready = directory / "server.ready"
    ready.unlink(missing_ok=True)
    server_args = [
        server, "--transport=tcp", f"--port={port}", "--io_threads=1",
        "--cpu_threads=2", "--max_request_bytes=65536",
        "--max_response_bytes=65536", "--verify_request=1",
        "--sample_every=0", f"--ready_file={ready}",
    ]
    results = []
    with (directory / "server.stdout").open("w") as stdout, (
        directory / "server.stderr"
    ).open("w") as stderr:
        process = subprocess.Popen(server_args, stdout=stdout, stderr=stderr)
        try:
            deadline = time.monotonic() + 10
            while not ready.exists():
                if process.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("local TCP server did not become ready")
                time.sleep(0.02)
            cases = [
                ("disabled", 0, 0, 1, 1, None),
                ("enabled", 16, 131072, 1, 1, None),
                ("two_workers", 16, 131072, 2, 2, None),
                ("undersized", 16, 1024, 1, 1, "oversized_requests"),
                ("exhausted", 1, 131072, 1, 1, "misses"),
            ]
            for name, slots, capacity, threads, connections, failure in cases:
                args = [
                    client, "--transport=tcp", f"--port={port}",
                    f"--io_threads={threads}", f"--connections={connections}",
                    "--inflight=4", "--method=serialize_cpu",
                    "--request_bytes=65536", "--response_bytes=65536",
                    "--verify_payload=1", f"--warmup_ms={0 if failure else 100}",
                    "--duration_ms=300",
                    f"--tcp_tx_pool_slots={slots}",
                    f"--tcp_tx_pool_bytes={capacity}", f"--run_id={name}",
                ]
                result = subprocess.run(
                    args, text=True, capture_output=True, timeout=10
                )
                (directory / f"{name}.jsonl").write_text(result.stdout)
                (directory / f"{name}.stderr").write_text(result.stderr)
                rows = [json.loads(line) for line in result.stdout.splitlines()]
                summary = next(row for row in rows if row["record_type"] == "summary")
                pool = summary["tcp_tx_pool"]
                if failure is None:
                    assert result.returncode == 0, (name, result.stderr)
                    assert summary["success"] > 0, summary
                    assert summary["error"] == summary["timeout"] == summary["cancelled"] == 0, summary
                    if slots:
                        assert pool["enabled"] and pool["status"] == "available", pool
                        assert pool["initialized_workers"] == threads, pool
                        assert pool["successful_buffers"] >= summary["attempt"], pool
                        assert pool["misses"] == pool["oversized_requests"] == pool["metadata_failures"] == 0, pool
                        assert pool["retained_data_bytes"] == threads * slots * capacity, pool
                    else:
                        assert pool["status"] == "disabled" and pool["acquire_calls"] == 0, pool
                else:
                    # A serialization failure can invoke the callback's detach
                    # error before issue() catches bad_alloc. The run must finish
                    # with exactly one completion per request, never underflow
                    # active_ or silently allocate beyond the pool.
                    assert result.returncode == 2 and summary["error"] > 0, summary
                    assert pool[failure] > 0, pool
                    if failure == "oversized_requests":
                        assert pool["successful_buffers"] == 0, pool
                assert pool["returned_slots"] == pool["successful_buffers"], pool
                assert pool["live_slots"] == 0, pool
                assert summary["attempt"] == sum(
                    summary[key] for key in ("success", "error", "timeout", "cancelled")
                ), summary
                results.append({
                    "case": name, "returncode": result.returncode,
                    "success": summary["success"], "error": summary["error"],
                    "tcp_tx_pool": pool,
                })
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                raise
    (directory / "results.json").write_text(json.dumps(results, indent=2) + "\n")
    print("PASS: 5 local TCP cases; pool failure completes without fallback or hang")
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin-dir", required=True, type=Path)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    if args.output_dir:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        run(args.bin_dir.resolve(), args.output_dir)
    else:
        with tempfile.TemporaryDirectory(prefix="tcp-tx-pool-test-") as temporary:
            run(args.bin_dir.resolve(), Path(temporary))


if __name__ == "__main__":
    main()
