#!/usr/bin/env python3
"""Count actual releaseArmed.exchange evaluations in validation-only Core builds.

Uses the current checkout plus --baseline-ref for the counterexample. Outputs
commands, source hashes, logs and statuses; does not time RPC or claim CPU gain.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[4])
parser.add_argument('--baseline-ref', required=True)
parser.add_argument('--output', type=Path, required=True)
args = parser.parse_args()
repo = args.repo.resolve()
source = repo / 'thrift/transport/urmalab'
output = args.output.resolve()
output.mkdir(parents=True, exist_ok=False)
path = 'thrift/transport/urmalab/Core.cpp'
resolved_ref = subprocess.check_output(['git', 'rev-parse', args.baseline_ref], cwd=repo, text=True).strip()
baseline = subprocess.check_output(['git', 'show', resolved_ref + ':' + path], cwd=repo)
current = (source / 'Core.cpp').read_bytes()
manifest = {'baseline_ref': resolved_ref, 'instrumentation':
    'Each of three releaseArmed.exchange call sites wraps the identical atomic operation with a thread-local increment.',
    'source_sha256': {'baseline': hashlib.sha256(baseline).hexdigest(),
                      'current': hashlib.sha256(current).hexdigest()}, 'runs': []}
for name, code, flags, expected in [
        ('baseline-release', baseline, ['-O2', '-DNDEBUG'], 2),
        ('current-release', current, ['-O2', '-DNDEBUG'], 0),
        ('current-asan-ubsan', current,
         ['-O1', '-g', '-fsanitize=address,undefined', '-fno-omit-frame-pointer'], 0)]:
    run = output / name
    run.mkdir()
    original = b'resources_->releaseArmed.exchange('
    assert code.count(original) == 3
    code = code.replace(original, b'countReleaseArmExchange(resources_->releaseArmed, ')
    (run / 'instrumented-Core.cpp').write_bytes(code)
    command = ['clang++-19', '-std=c++20', '-pthread', *flags, '-I' + str(run),
               '-I' + str(source), str(Path(__file__).with_name('release-arm-probe.cpp')),
               str(source / 'tests/FakeProvider.cpp'), str(source / 'ArenaMemory.cpp'),
               str(source / 'ProcessMemoryPool.cpp'), '-o', str(run / 'probe')]
    start = time.monotonic()
    with (run / 'build.log').open('w') as log:
        built = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, timeout=120)
    if built.returncode:
        raise SystemExit(f'Build failed: {run / "build.log"}')
    env = dict(os.environ, ASAN_OPTIONS='detect_leaks=1:abort_on_error=1',
               UBSAN_OPTIONS='halt_on_error=1:print_stacktrace=1')
    tested = subprocess.run([str(run / 'probe')], env=env, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30)
    (run / 'test.log').write_text(tested.stdout)
    record = {'name': name, 'compile_argv': command, 'test_argv': [str(run / 'probe')],
              'test_environment': {k: env[k] for k in ('ASAN_OPTIONS', 'UBSAN_OPTIONS')},
              'returncode': tested.returncode, 'expected_returncode': expected,
              'elapsed_seconds': time.monotonic() - start, 'stdout': tested.stdout}
    manifest['runs'].append(record)
    (output / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    print(name, tested.returncode, tested.stdout, flush=True)
    if tested.returncode != expected:
        raise SystemExit('Unexpected probe result')
