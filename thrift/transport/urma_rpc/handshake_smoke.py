#!/usr/bin/env python3
"""Exercise routing, setup failure, timeout and shutdown without URMA hardware."""
import argparse
import json
from pathlib import Path
import signal
import socket
import subprocess
import time


MAGIC = b"URMARPC3" + bytes([0, 0, 0, 3, 0, 0, 0, 0])
ENDPOINT_BYTES = 160


def expect_closed(connection, timeout=9):
    connection.settimeout(timeout)
    try:
        assert connection.recv(1) == b"", "unexpected application data"
    except ConnectionResetError:
        pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    args = parser.parse_args()
    args.artifacts.mkdir(parents=True, exist_ok=False)
    binary = args.bin_dir.resolve()
    ready = args.artifacts / "ready.json"
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    transport_args = [
        "--transport=urma", "--urma_device=missing-test-device",
        "--urma_library=/nonexistent/fbthrift-handshake-test/liburma.so",
        "--urma_slot_bytes=4072", "--urma_tp_type=1",
        "--urma_max_connections=8",
    ]
    results = []
    log = (args.artifacts / "server.stderr").open("w")
    server = subprocess.Popen([
        str(binary / "fbthrift_transport_lab_server"), *transport_args,
        "--host=127.0.0.1", f"--port={port}",
        "--io_threads=1", "--cpu_threads=1", "--max_connections=8",
        f"--ready_file={ready}", f"--output={args.artifacts / 'server.jsonl'}",
    ], stdout=log, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 15
        while not ready.exists():
            if server.poll() is not None:
                raise RuntimeError("server exited; see server.stderr")
            if time.monotonic() > deadline:
                raise TimeoutError("server readiness")
            time.sleep(0.02)
        # Client fails before any RPC. It must not switch to the TCP transport.
        client = subprocess.run([
            str(binary / "fbthrift_transport_lab_client"), *transport_args,
            "--host=127.0.0.1", f"--port={port}", "--method=noop_evb",
            "--request_bytes=0", "--response_bytes=0",
            "--warmup_ms=0", "--duration_ms=20",
            f"--output={args.artifacts / 'client.jsonl'}",
        ], capture_output=True, text=True, timeout=15)
        (args.artifacts / "client.stderr").write_text(client.stderr)
        assert client.returncode == 1, client.stderr
        assert "liburma" in client.stderr, client.stderr
        results.append({"case": "native_unavailable_no_fallback", "passed": True})

        tcp_output = args.artifacts / "tcp-rejected.jsonl"
        tcp = subprocess.run([
            str(binary / "fbthrift_transport_lab_client"),
            "--transport=tcp", "--host=127.0.0.1", f"--port={port}",
            "--method=noop_evb", "--warmup_ms=0", "--duration_ms=20",
            "--request_bytes=0", "--response_bytes=0",
            f"--output={tcp_output}",
        ], capture_output=True, text=True, timeout=15)
        (args.artifacts / "tcp-rejected.stderr").write_text(tcp.stderr)
        assert tcp.returncode != 0, "URMA-only listener accepted TCP RPC"
        for row in map(json.loads, tcp_output.read_text().splitlines()):
            if row["record_type"] == "summary":
                assert row["cohort"]["success"] == 0, row
        results.append({"case": "tcp_rpc_rejected_on_urma_listener", "passed": True})

        with socket.create_connection(("127.0.0.1", port), timeout=3) as peer:
            peer.sendall(MAGIC[:15] + b"\x01" + bytes(ENDPOINT_BYTES))
            expect_closed(peer)
        results.append({"case": "hello_version_mismatch", "passed": True})

        # The first 13 bytes route the accepted TCP control connection to URMA.
        # A short record must be timed out by the URMA handshake itself.
        with socket.create_connection(("127.0.0.1", port), timeout=3) as peer:
            begin = time.monotonic()
            peer.sendall(MAGIC[:13])
            expect_closed(peer)
            elapsed = time.monotonic() - begin
            assert 3 < elapsed < 9, elapsed
        results.append({"case": "partial_hello_timeout", "passed": True,
                        "seconds": elapsed})

        # Full hello reaches cold resource preparation; repeat above slot
        # capacity to verify safe failures release their reservations.
        for _ in range(12):
            with socket.create_connection(("127.0.0.1", port), timeout=3) as peer:
                peer.sendall(MAGIC + bytes(ENDPOINT_BYTES))
                expect_closed(peer)
        results.append({"case": "repeated_native_library_failure", "passed": True,
                        "attempts": 12})
        # Drain a connection whose handshake has not completed.
        with socket.create_connection(("127.0.0.1", port), timeout=3) as peer:
            peer.sendall(MAGIC[:13])
            time.sleep(0.05)
            begin = time.monotonic()
            server.send_signal(signal.SIGTERM)
            server.wait(timeout=10)
            expect_closed(peer)
            elapsed = time.monotonic() - begin
        assert server.returncode == 0, server.returncode
        results.append({"case": "shutdown_partial_hello", "passed": True,
                        "seconds": elapsed})
    finally:
        if server.poll() is None:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
        log.close()
    stderr = (args.artifacts / "server.stderr").read_text()
    assert "URMA handshake timeout" in stderr, stderr
    assert "URMA handshake version/magic mismatch" in stderr, stderr
    assert stderr.count("/nonexistent/fbthrift-handshake-test/liburma.so") >= 12, stderr
    assert "retirement service capacity" not in stderr.lower(), stderr
    result = {"hardware_used": False, "cases": results}
    (args.artifacts / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
