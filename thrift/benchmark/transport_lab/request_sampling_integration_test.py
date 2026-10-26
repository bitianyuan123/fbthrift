#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise issue-time hash sampling, disabled sampling and retention over TCP.

This is a correctness test, not a throughput or statistical-uniformity claim.
"""
import argparse
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import time


def run(bin_dir, directory):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    ready = directory / 'server.ready'
    ready.unlink(missing_ok=True)
    results = []
    with (directory / 'server.stdout').open('w') as stdout, (directory / 'server.stderr').open('w') as stderr:
        server = subprocess.Popen([
            str(bin_dir / 'fbthrift_transport_lab_server'), '--transport=tcp',
            f'--port={port}', '--io_threads=1', '--cpu_threads=2',
            '--sample_every=0', f'--ready_file={ready}',
        ], stdout=stdout, stderr=stderr)
        try:
            deadline = time.monotonic() + 15
            while not ready.exists():
                if server.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError('local TCP server did not become ready')
                time.sleep(.02)
            for name, every, limit, duration in [('hash', 1000, 100000, 1000), ('capped', 1, 7, 100), ('disabled', 0, 0, 100)]:
                result = subprocess.run([
                    str(bin_dir / 'fbthrift_transport_lab_client'), '--transport=tcp',
                    f'--port={port}', '--io_threads=1', '--connections=4', '--inflight=64',
                    '--method=serialize_cpu', '--request_bytes=64', '--response_bytes=64',
                    '--warmup_ms=100', f'--duration_ms={duration}', f'--sample_every={every}',
                    f'--max_samples={limit}', f'--run_id={name}',
                ], capture_output=True, text=True, timeout=15)
                (directory / f'{name}.jsonl').write_text(result.stdout)
                (directory / f'{name}.stderr').write_text(result.stderr)
                assert result.returncode == 0, (name, result.stderr)
                rows = [json.loads(line) for line in result.stdout.splitlines()]
                summary = next(row for row in rows if row['record_type'] == 'summary')
                samples = [row for row in rows if row['record_type'] == 'request']
                assert summary['success'] > 0 and sum(summary[k] for k in ('error', 'timeout', 'cancelled')) == 0, summary
                policy = summary['sample_policy']
                assert policy['name'] == 'splitmix64_threshold_v1' and policy['enabled'] == bool(every), policy
                assert policy['retained'] == len(samples) == summary['client_stages']['retained_samples'], policy
                assert policy['selected_in_cohort'] == len(samples) + summary['samples_dropped'], policy
                connections = [0] * 4
                for sample in samples:
                    # One worker, no pre-issue interior cancellation: sequence
                    # and round-robin connection advance together for this run.
                    connections[((sample['request_id'] & ((1 << 48) - 1)) - 1) % 4] += 1
                if name == 'hash':
                    assert all(connections), (name, connections)
                    assert summary['samples_dropped'] == 0, summary
                elif name == 'capped':
                    assert len(samples) == 7 and summary['samples_dropped'] > 0, summary
                    assert policy['selected_in_cohort'] == summary['attempt'], summary
                else:
                    assert not samples and not summary['samples_dropped'] and not policy['selected_in_cohort'], summary
                results.append({'case': name, 'success': summary['success'], 'sample_policy': policy,
                                'samples_dropped': summary['samples_dropped'], 'inferred_connection_counts': connections})
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=3)
                raise
    (directory / 'results.json').write_text(json.dumps(results, indent=2) + '\n')
    print('PASS: 3 TCP sampling cases; hash covers four connections, cap and disabled accounting preserved')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bin-dir', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path)
    args = parser.parse_args()
    if args.output_dir:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        run(args.bin_dir.resolve(), args.output_dir)
    else:
        with tempfile.TemporaryDirectory(prefix='request-sampling-test-') as temporary:
            run(args.bin_dir.resolve(), Path(temporary))


if __name__ == '__main__':
    main()
