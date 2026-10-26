#!/usr/bin/env python3
"""Replay stored local adapter commands using an existing workspace dependency build.

Example:
  python3 replay-adapter.py --mode asan-ubsan --output /tmp/urma-u-replay

This compiles current checkout files, whose hashes must be compared with the
manifest before claiming reproduction. It needs clang++-19 and the fulltree
Folly/dependency build at WORKSPACE/.build-fbthrift-lab. It does not rebuild it.
"""
import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import shutil
import subprocess

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--mode', choices=['release', 'asan-ubsan'], required=True)
p.add_argument('--workspace', type=Path, default=Path('/root/redis_dev'))
p.add_argument('--output', type=Path, required=True)
a = p.parse_args()
workspace, output = a.workspace.resolve(), a.output.resolve()
if output.exists():
    raise SystemExit('Use a new output directory to preserve earlier evidence')
source = workspace / 'fbthrift/thrift/transport/urmalab'
shutil.copytree(source, output / 'snapshot')
(output / a.mode / 'bin').mkdir(parents=True)
commands = json.loads(Path(__file__).with_name(a.mode + '-commands.json').read_text())
for command in commands.values():
    command['cwd'] = command['cwd'].replace('/root/redis_dev', str(workspace))
    command['argv'] = [
        arg.replace('/tmp/fbthrift-u-dispatch-rx-20261026', str(output)).replace(
            '/root/redis_dev', str(workspace))
        for arg in command['argv']
    ]
(output / 'commands.json').write_text(json.dumps(commands, indent=2) + '\n')

def run(name):
    c = commands[name]
    with (output / a.mode / (name + '.log')).open('w') as log:
        result = subprocess.run(c['argv'], cwd=c['cwd'], stdout=log,
                                stderr=subprocess.STDOUT, timeout=180)
    return name, result.returncode

with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
    results = list(executor.map(run, [key for key in commands if key != 'link']))
if any(code for _, code in results):
    raise SystemExit(str(results))
if run('link')[1]:
    raise SystemExit('Link failed; see link.log')
env = dict(os.environ, ASAN_OPTIONS='detect_leaks=0:abort_on_error=1',
           UBSAN_OPTIONS='halt_on_error=1:print_stacktrace=1')
result = subprocess.run([str(output / a.mode / 'bin/urmalab_transport_test')],
                        env=env, text=True, stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT, timeout=60)
(output / a.mode / 'test.log').write_text(result.stdout)
print(result.stdout, end='')
raise SystemExit(result.returncode)
