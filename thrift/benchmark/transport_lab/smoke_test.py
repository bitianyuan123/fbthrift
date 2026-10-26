#!/usr/bin/env python3
"""Run real Rocket RPCs, then validate accounting and sampled timestamps."""

import argparse
import contextlib
import json
import signal
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path


def run_client(command, output, case, expected, timeout=15):
    """Keep process evidence even when stderr is empty or the child times out."""
    stdout_path = output / f"{case}.stdout"
    stderr_path = output / f"{case}.stderr"
    metadata_path = output / f"{case}-process.json"
    metadata = {"command": list(map(str, command)), "expected_returncode": expected,
                "stdout_path": str(stdout_path), "stderr_path": str(stderr_path),
                "returncode": None, "timed_out": False}
    evidence = f"{metadata_path}, {stdout_path}, {stderr_path}"

    def persist(stdout, stderr):
        def text(value):
            return value.decode(errors="replace") if isinstance(value, bytes) else value or ""
        stdout_path.write_text(text(stdout))
        stderr_path.write_text(text(stderr))
        metadata_path.write_text(json.dumps(metadata, indent=2) + "\n")

    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        metadata["timed_out"] = True
        persist(error.stdout, error.stderr)
        raise RuntimeError(f"{case}: client process timed out after {timeout}s; see {evidence}") from error
    except OSError as error:
        metadata["launch_error"] = str(error)
        persist("", str(error))
        raise RuntimeError(f"{case}: client could not start; see {evidence}: {error}") from error
    metadata["returncode"] = result.returncode
    persist(result.stdout, result.stderr)
    if result.returncode != expected:
        detail = (result.stderr or result.stdout)[-1000:].strip() or "<empty stdout/stderr>"
        raise RuntimeError(f"{case}: got exit {result.returncode}, expected {expected}; "
                           f"see {evidence}; {detail}")
    return result


@contextlib.contextmanager
def unresponsive_peer():
    """Accept and drain a TCP stream without returning application responses."""
    stop = threading.Event()
    state = {"accepted": False, "received_bytes": 0, "error": None, "thread_joined": False}
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(0.1)
        state["port"] = listener.getsockname()[1]

        def serve():
            try:
                while not stop.is_set():
                    try:
                        connection, _ = listener.accept()
                    except socket.timeout:
                        continue
                    state["accepted"] = True
                    with connection:
                        connection.settimeout(0.1)
                        while not stop.is_set():
                            try:
                                data = connection.recv(65536)
                            except socket.timeout:
                                continue
                            if not data:
                                return
                            state["received_bytes"] += len(data)
                    return
            except OSError as error:
                state["error"] = str(error)

        thread = threading.Thread(target=serve, name="smoke-unresponsive-peer", daemon=True)
        thread.start()
        try:
            yield state
        finally:
            stop.set()
            thread.join(timeout=2)
            state["thread_joined"] = not thread.is_alive()
            if not state["thread_joined"]:
                raise RuntimeError("timeout fixture thread did not stop")


def check_timeout_and_drain(client, output):
    path = output / "timeout.jsonl"
    # A fixed CPU loop does not promise a wall-clock delay, and the request
    # timer is quantized. Hold back every response instead. With one request
    # and a timeout longer than the submission window, completion must drain
    # after the window. Other smoke cases still exercise the real RPC server.
    peer = {}
    try:
        with unresponsive_peer() as peer:
            run_client([
                str(client), f"--port={peer['port']}", "--method=echo_cpu",
                "--request_bytes=0", "--response_bytes=0", "--work_iterations=0",
                "--io_threads=1", "--connections=1", "--inflight=1",
                "--warmup_ms=0", "--duration_ms=200", "--timeout_ms=1000",
                "--sample_every=1", f"--output={path}",
            ], output, "timeout", expected=2)
    finally:
        (output / "timeout-peer.json").write_text(json.dumps(peer, indent=2) + "\n")
    summary = validate(path)
    cohort = summary["cohort"]
    assert peer["accepted"] and peer["received_bytes"] > 0 and not peer["error"], peer
    assert cohort["attempt"] > 0, ("timeout: no requests issued in measurement window", summary)
    assert cohort["timeout"] == cohort["attempt"], summary
    assert cohort["success"] == cohort["error"] == cohort["cancelled"] == 0, summary
    assert summary["window"]["inflight_at_end"] == 1 and cohort["drain_ns"] > 0, summary
    assert all(row["reply_received_ns"] == 0 for row in records(path)
               if row["record_type"] == "request"), summary


def records(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def validate(path, open_loop=False):
    rows = records(path)
    summary = next(row for row in rows if row["record_type"] == "summary")
    cohort = summary["cohort"]
    assert cohort["attempt"] == sum(
        cohort[key] for key in ("success", "error", "timeout", "cancelled")
    ), summary
    assert summary["latency_ns"]["count"] == cohort["success"], summary
    assert summary["error_latency_ns"]["count"] == cohort["error"], summary
    assert summary["timeout_latency_ns"]["count"] == cohort["timeout"], summary
    for name in ("latency_ns", "error_latency_ns", "timeout_latency_ns"):
        hist = summary[name]
        assert hist["count"] == sum(bucket["count"] for bucket in hist["buckets"])
        assert all(
            a["upper_bound"] < b["upper_bound"]
            for a, b in zip(hist["buckets"], hist["buckets"][1:])
        )
    if open_loop:
        assert summary["scheduled"] == (
            cohort["attempt"]
            + summary["dropped_inflight"]
            + summary["dropped_generator_late"]
        ), summary
        assert summary["scheduled_latency_ns"]["count"] == cohort["success"]
        assert summary["generator_lag_ns"]["count"] == cohort["attempt"]
        rate = summary["rate_rps"]
        begin = summary["warmup_ms"] * rate
        end = (summary["warmup_ms"] + summary["duration_ms"]) * rate
        assert summary["scheduled"] == (end + 999) // 1000 - (begin + 999) // 1000
    else:
        window = summary["window"]
        assert (
            window["inflight_at_begin"] + cohort["attempt"]
            - sum(window[key] for key in ("success", "error", "timeout", "cancelled"))
            == window["inflight_at_end"]
        ), summary
    for row in rows:
        if row["record_type"] == "request":
            assert row["start_ns"] <= row["end_ns"]
            if open_loop:
                assert row["scheduled_ns"] <= row["start_ns"]
    sampled = [row for row in rows if row["record_type"] == "request"]
    stages = summary["client_stages"]
    expected = {key: 0 for key in ("retained_samples", "successful_samples", "valid_samples",
                "excluded_unsuccessful", "missing_request_sent", "missing_reply_received", "invalid_order")}
    durations = {key: [] for key in ("start_to_request_sent", "request_sent_to_reply_received",
                                    "reply_received_to_complete", "start_to_complete")}
    for row in sampled:
        expected["retained_samples"] += 1
        if row["status"] != "success":
            expected["excluded_unsuccessful"] += 1
            continue
        expected["successful_samples"] += 1
        start, sent, reply, end = (row[k] for k in (
            "start_ns", "request_sent_ns", "reply_received_ns", "end_ns"))
        if not sent:
            expected["missing_request_sent"] += 1
        elif not reply:
            expected["missing_reply_received"] += 1
        elif not (0 < start <= sent <= reply <= end):
            expected["invalid_order"] += 1
        else:
            expected["valid_samples"] += 1
            for key, value in zip(durations, (sent-start, reply-sent, end-reply, end-start)):
                durations[key].append(value)
    assert all(stages[key] == value for key, value in expected.items()), (stages, expected)
    for key, values in durations.items():
        hist = stages["stages_ns"][key]
        assert hist["count"] == len(values) and hist["sum"] == sum(values), (key, hist, values)
    # Real TCP wiring must record the callback entry, not only pass the helper's
    # synthetic timestamp tests. Other transports may have different TX lifetimes.
    assert expected["missing_request_sent"] == expected["missing_reply_received"] == expected["invalid_order"] == 0
    assert sum(sum(durations[key]) for key in list(durations)[:3]) == sum(durations["start_to_complete"])
    channel = summary["client_channel_timing"]
    assert channel["retained_samples"] == len(sampled)
    assert channel["excluded_unsuccessful"] == sum(row["status"] != "success" for row in sampled)
    successes = [row["channel_timing"] for row in sampled if row["status"] == "success"]
    # Exercise actual Rocket stats wiring, not only the aggregation helper.
    assert all(row["observed"] for row in successes)
    assert channel["valid_samples"] == len(successes)
    assert channel["missing"] == channel["invalid"] == 0
    assert channel["zero_first_frame"] == sum(row["first_response_payload_frame_ns"] == 0 for row in successes)
    for key in ("request_write", "response_round_trip", "first_response_payload_frame"):
        values = [row[key + "_ns"] for row in successes]
        hist = channel["stages_ns"][key]
        assert hist["count"] == len(values) and hist["sum"] == sum(values)
    return summary


def validate_server_transports(rows, expect_complete=True):
    coverage = next(row for row in rows if row["record_type"] == "transport_coverage")
    snapshots = [row for row in rows if row["record_type"] == "transport_summary"]
    assert coverage["complete"] == expect_complete, coverage
    assert coverage["records"] == len(snapshots), coverage
    assert coverage["capture_attempts"] == coverage["observed_connections"], coverage
    assert coverage["capture_attempts"] == coverage["records"] + coverage["records_dropped"], coverage
    assert coverage["unavailable_records"] == coverage["capture_errors"] == coverage["pending_captures"] == 0, coverage
    assert len({row["connection_index"] for row in snapshots}) == len(snapshots)
    for row in snapshots:
        assert row["role"] == "server" and row["phase"] == "connection_lifetime", row
        assert row["available"] and not row["capture_error"], row
        assert row["transport"] == "tcp" and row["capture_ns"] > 0 and row["capture_tid"] > 0, row
    assert sum(row["app_tx_bytes"] for row in snapshots) > 0
    assert sum(row["app_rx_bytes"] for row in snapshots) > 0
    return coverage


def check_transport_record_limit(server, client, output):
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    ready = output / "bounded-transport.ready"
    ready.unlink(missing_ok=True)
    with (output / "bounded-transport.stderr").open("w") as log:
        process = subprocess.Popen([
            str(server), f"--port={port}", "--transport_records=1",
            "--iobuf_mode=serialize_copy", "--verify_request",
            "--enable_observer=false", f"--ready_file={ready}",
            f"--output={output / 'bounded-transport.jsonl'}",
        ], stdout=log, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 10
            while not ready.exists():
                if process.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("bounded transport test server failed readiness")
                time.sleep(0.02)
            run_client([
                str(client), f"--port={port}", "--connections=2", "--inflight=2",
                "--warmup_ms=20", "--duration_ms=60", "--method=echo_cpu",
                "--request_bytes=65536", "--response_bytes=65536", "--work_iterations=0",
                "--iobuf_mode=serialize_copy", "--verify_payload",
                f"--output={output / 'bounded-transport-client.jsonl'}",
            ], output, "bounded-transport-client", expected=0, timeout=10)
        finally:
            process.send_signal(signal.SIGTERM)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                raise
    assert process.returncode == 0
    coverage = validate_server_transports(
        records(output / "bounded-transport.jsonl"), expect_complete=False)
    assert coverage["records"] == 1 and coverage["records_dropped"] == 1, coverage
    server_rows = records(output / "bounded-transport.jsonl")
    summary = next(row for row in server_rows if row["record_type"] == "server_summary")
    assert not summary["stage_samples"]["requested"]
    assert not summary["stage_samples"]["complete"]
    assert not any(row["record_type"] == "server_stage_sample" for row in server_rows)
    assert validate(output / "bounded-transport-client.jsonl")["client_stages"]["retained_samples"] == 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--artifacts", type=Path)
    args = parser.parse_args()
    output = args.artifacts or Path(tempfile.mkdtemp(prefix="fbthrift-lab-smoke-"))
    output.mkdir(parents=True, exist_ok=True)
    client = args.bin_dir.resolve() / "fbthrift_transport_lab_client"
    server = args.bin_dir.resolve() / "fbthrift_transport_lab_server"
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    ready = output / "ready.json"
    ready.unlink(missing_ok=True)
    server_log = (output / "server.stderr").open("w")
    process = subprocess.Popen(
        [
            str(server), f"--port={port}", "--io_threads=2", "--cpu_threads=2",
            "--sample_every=1", "--observer_records=8", "--max_response_bytes=2097152",
            "--max_request_bytes=2097152",
            "--profile_every=1", "--profile_records=10000",
            "--scheduler_sample_every=100",
            "--verify_request", f"--ready_file={ready}",
            f"--output={output / 'server.jsonl'}",
        ],
        stdout=server_log, stderr=subprocess.STDOUT,
    )
    completed = []
    try:
        deadline = time.monotonic() + 20
        while not ready.exists():
            if process.poll() is not None:
                raise RuntimeError(f"server exited: {output / 'server.stderr'}")
            if time.monotonic() > deadline:
                raise TimeoutError("server readiness timeout")
            time.sleep(0.02)
        # These checks exercise both handler execution paths, IOBuf payload
        # chains, independent thread/connection counts, and post-window drain.
        cases = [
            ("noop_evb", 0, 0, [], 0),
            ("noop_cpu", 0, 0, [], 0),
            ("echo_evb", 17, 32768, [], 0),
            ("echo_cpu", 32768, 17, [], 0),
            ("echo_cpu", 64, 64,
             ["--load_model=open_loop", "--rate_rps=10000"], 0),
            ("echo_cpu", 64, 64,
             ["--load_model=open_loop", "--rate_rps=13"], 0),
            ("echo_cpu", 64, 2097153, [], 2),
            ("serialize_evb", 64, 64, [], 0),
            ("serialize_cpu", 65536, 65536, [], 0),
            ("serialize_cpu", 2097152, 2097152, [], 0),
        ]
        for index, (method, request, response, extra, expected) in enumerate(cases):
            path = output / f"case-{index}.jsonl"
            command = [
                str(client), f"--port={port}", f"--method={method}",
                f"--request_bytes={request}", f"--response_bytes={response}",
                "--work_iterations=0",
                "--io_threads=2", "--connections=3", "--inflight=8",
                "--warmup_ms=50", "--duration_ms=150", "--timeout_ms=500",
                "--sample_every=7", "--verify_payload", f"--output={path}",
                f"--run_id=smoke-{index}", *extra,
            ]
            run_client(command, output, f"case-{index}", expected=expected)
            summary = validate(path, bool(extra))
            if expected == 0:
                assert summary["cohort"]["success"] > 0
                assert summary["cohort"]["error"] == 0
            else:
                assert summary["cohort"]["error"] > 0
            completed.append({"case": index, "method": method, "status": "passed"})
        path = output / "connection-rounds.jsonl"
        run_client([
            str(client), f"--port={port}", "--method=serialize_cpu",
            "--request_bytes=64", "--response_bytes=64", "--verify_payload",
            "--io_threads=2", "--connections=3", "--inflight=3",
            "--connection_rounds=3", "--connection_round_pause_ms=5",
            "--warmup_ms=10", "--duration_ms=50", "--timeout_ms=500",
            f"--output={path}",
        ], output, "connection-rounds", expected=0)
        rows = records(path)
        summaries = [row for row in rows if row["record_type"] == "summary"]
        samples = [row for row in rows if row["record_type"] == "connection_sample"]
        coverage = [row for row in rows if row["record_type"] == "connection_coverage"]
        assert [row["round_index"] for row in summaries] == [0, 1, 2]
        assert len(samples) == 9 and len(coverage) == 3
        assert len({row["process_instance"] for row in summaries + samples}) == 1
        assert len({row["connection_id"] for row in samples}) == 9
        for row in summaries:
            assert row["cohort"]["success"] > 0 and not row["cohort"]["error"]
            assert row["connection_rounds"] == 3
        for row in coverage:
            assert row["complete"] and row["records"] == row["attempted"] == 3
        for row in samples:
            assert row["status"] == row["close_status"] == "success", row
            assert row["attempt_begin_ns"] <= row["ready_ns"] <= row["close_begin_ns"] <= row["closed_ns"]
            assert row["close_semantics"] == "local_close_return"
        completed.append({"case": "same_process_connection_rounds", "status": "passed"})
        # Drop arrivals at the client's inflight cap; this is not server admission.
        path = output / "overload.jsonl"
        run_client([
            str(client), f"--port={port}", "--method=echo_cpu",
            "--request_bytes=0", "--response_bytes=0", "--work_iterations=10000",
            "--load_model=open_loop", "--rate_rps=1000000", "--inflight=1",
            "--warmup_ms=20", "--duration_ms=100", "--timeout_ms=1000",
            "--sample_every=7", f"--output={path}",
        ], output, "overload", expected=0)
        summary = validate(path, True)
        assert summary["dropped_inflight"] > 0
        completed.append({"case": "overload", "status": "passed"})
        check_timeout_and_drain(client, output)
        completed.append({"case": "timeout_and_drain", "status": "passed"})
    finally:
        process.send_signal(signal.SIGTERM)
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            raise
        server_log.close()
    assert process.returncode == 0, process.returncode
    server_rows = records(output / "server.jsonl")
    validate_server_transports(server_rows)
    server_summary = next(
        row for row in server_rows if row["record_type"] == "server_summary"
    )
    assert server_summary["record_type"] == "server_summary"
    assert server_summary["received"] > 0
    assert server_summary["stages_ns"]["read_end_to_write_end"]["count"] > 0
    server_samples = [row for row in server_rows if row["record_type"] == "server_stage_sample"]
    stage_coverage = server_summary["stage_samples"]
    assert stage_coverage["requested"] and stage_coverage["capacity"] == 8
    assert stage_coverage["retained"] == len(server_samples) == 8
    assert stage_coverage["records_dropped"] == stage_coverage["sampled_calls"] - len(server_samples) > 0
    assert stage_coverage["invalid_retained_timestamps"] == 0 and not stage_coverage["complete"]
    assert [row["sample_id"] for row in server_samples] == list(range(1, 9))
    assert stage_coverage["reply_ready"] == {
        "valid_samples": 8, "missing": 0, "invalid": 0, "excluded_invalid_base": 0}
    assert stage_coverage["write_submitted"] == {
        "valid_samples": 8, "missing": 0, "invalid": 0, "excluded_invalid_base": 0}
    for row in server_samples:
        values = [row[key] for key in ("read_end_ns", "process_begin_ns", "process_end_ns",
                                     "write_begin_ns", "write_end_ns")]
        assert row["completed_tid"] > 0 and row["ordered_complete"]
        assert all(0 < a <= b for a, b in zip(values, values[1:])), row
        assert sum(b-a for a, b in zip(values, values[1:])) == values[-1] - values[0]
        assert values[1] <= row["reply_ready_ns"] <= values[2], row
        assert ((row["reply_ready_ns"] - values[1]) +
                (values[2] - row["reply_ready_ns"])) == values[2] - values[1]
        assert values[3] <= row["write_submitted_ns"] <= values[4], row
        assert ((row["write_submitted_ns"] - values[3]) +
                (values[4] - row["write_submitted_ns"])) == values[4] - values[3]
    profile_summary = next(
        row for row in server_rows if row["record_type"] == "processor_summary"
    )
    assert profile_summary["stages_ns"]["pre_read_to_post_read"]["count"] > 0
    assert profile_summary["stages_ns"]["pre_write_to_post_write"]["count"] > 0
    assert profile_summary["contexts_live"] == 0
    scheduler_coverage = next(
        row for row in server_rows if row["record_type"] == "scheduler_coverage"
    )
    assert scheduler_coverage["eventbase_observers_installed"] == 2
    executor_summary = next(
        row for row in server_rows if row["record_type"] == "executor_summary"
    )
    executors = executor_summary["executors"]
    assert scheduler_coverage["resource_pool_mode"], scheduler_coverage
    assert scheduler_coverage["executors_detected"] == len(executors)
    assert scheduler_coverage["executor_observers_installed"] == sum(
        executor["observer_installed"] for executor in executors
    ) > 0
    assert scheduler_coverage["executors_with_tasks"] == sum(
        executor["tasks_processed"] > 0 for executor in executors
    ) > 0
    assert executor_summary["tasks_processed"] >= executor_summary["tasks_sampled"] > 0
    for field in ("tasks_processed", "tasks_sampled"):
        assert executor_summary[field] == sum(executor[field] for executor in executors)
        assert scheduler_coverage[field] == executor_summary[field]
    for distribution in ("wait_ns", "run_wall_ns"):
        assert executor_summary[distribution]["count"] == executor_summary["tasks_sampled"]
        for executor in executors:
            assert executor[distribution]["count"] == executor["tasks_sampled"], executor
    default_async = next(
        executor for executor in executors
        if "DefaultAsync" in executor["resource_pools"]
    )
    assert default_async["observer_installed"], default_async
    assert default_async["tasks_processed"] >= default_async["tasks_sampled"] > 0, default_async
    assert default_async["observation"] == "tasks_observed", default_async
    path = output / "closed-port.jsonl"
    run_client([
        str(client), f"--port={port}", "--method=noop_cpu",
        "--request_bytes=0", "--response_bytes=0",
        "--work_iterations=0",
        "--warmup_ms=0", "--duration_ms=40", "--timeout_ms=100",
        "--sample_every=7", f"--output={path}",
    ], output, "closed-port", expected=1)
    error_text = (output / "closed-port.stderr").read_text()
    assert "setup failed" in error_text, error_text
    failed_connections = [
        row for row in records(path) if row["record_type"] == "connection_sample"
    ]
    assert len(failed_connections) == 1
    assert failed_connections[0]["status"] == "error"
    assert "ready_ns" not in failed_connections[0]
    completed.append({"case": "connection_refused", "status": "passed"})
    check_transport_record_limit(server, client, output)
    completed.append({"case": "bounded_server_transport_records", "status": "passed"})
    (output / "test-result.json").write_text(json.dumps(completed, indent=2) + "\n")
    print(json.dumps({"artifacts": str(output), "checks": completed}, indent=2))


if __name__ == "__main__":
    main()
