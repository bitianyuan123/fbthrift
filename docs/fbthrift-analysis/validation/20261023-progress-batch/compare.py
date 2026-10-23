#!/usr/bin/env python3
"""Same-source/flags software empty-progress comparison; no URMA/RPC claim."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import tempfile


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--baseline', default='94b8502b46')
    ap.add_argument('--compiler', default='c++')
    ap.add_argument('--iterations', type=int, default=4000000)
    ap.add_argument('--output', type=Path, required=True)
    args = ap.parse_args()
    if args.iterations < 64:
        ap.error('iterations must be >= 64')
    here = Path(__file__).resolve().parent
    repo = here.parents[3]
    source = repo / 'thrift/transport/urmalab'
    baseline = subprocess.check_output(['git', 'rev-parse', '--verify', args.baseline + '^{commit}'], cwd=repo, text=True).strip()
    affinity = sorted(os.sched_getaffinity(0))
    os.sched_setaffinity(0, {affinity[0]})
    flags = ['-std=c++20', '-O2', '-g1', '-DNDEBUG', '-fno-omit-frame-pointer', '-pthread']
    files = [*source.glob('*.h'), *(source / n for n in ['Core.cpp', 'ArenaMemory.cpp', 'ProcessMemoryPool.cpp', 'tests/FakeProvider.h', 'tests/FakeProvider.cpp'])]
    result = {'scope': 'empty FakeProvider; host x86 software cost, not ARM/UB/RPC gain',
              'baseline': baseline, 'current_head': subprocess.check_output(['git','rev-parse','HEAD'],cwd=repo,text=True).strip(),
              'compiler': subprocess.check_output([args.compiler, '--version'],text=True).splitlines()[0],
              'flags': flags, 'iterations_requested_per_condition': args.iterations,
              'machine': platform.machine(), 'affinity': [affinity[0]],
              'benchmark_sha256': hashlib.sha256((here/'benchmark.cpp').read_bytes()).hexdigest(),
              'execution_order': ['before','after','after','before','before','after'], 'runs': {}, 'sources':{}, 'commands':{}}
    with tempfile.TemporaryDirectory(prefix='fbthrift-progress-batch-') as tmp:
        for label in ('before','after'):
            directory = Path(tmp)/label
            directory.mkdir()
            hashes = {}
            for path in files:
                content = subprocess.check_output(['git','show',f'{baseline}:{path.relative_to(repo)}'],cwd=repo) if label == 'before' else path.read_bytes()
                (directory/path.name).write_bytes(content)
                hashes[str(path.relative_to(repo))] = hashlib.sha256(content).hexdigest()
            result['sources'][label] = hashes
            argv = [args.compiler,*flags,'-I',str(directory),str(here/'benchmark.cpp'),
                    *(str(directory/n) for n in ['Core.cpp','ArenaMemory.cpp','ProcessMemoryPool.cpp','FakeProvider.cpp']),
                    '-o',str(directory/'benchmark')]
            result['commands'][label] = argv
            subprocess.run(argv,check=True)
            result['runs'][label] = []
        for label in result['execution_order']:
            output = subprocess.check_output([str(Path(tmp)/label/'benchmark'),str(args.iterations)],text=True)
            result['runs'][label].append([json.loads(line) for line in output.splitlines()])
    summary = []
    for scope,polls in [('standalone',1),*[('outer_batch',p) for p in (1,8,32,64)]]:
        row = {'scope':scope,'polls_per_turn':polls}
        for label,runs in result['runs'].items():
            row[label+'_cpu_ns_median'] = statistics.median(r['cpu_ns_per_progress'] for run in runs for r in run if r['polls_per_turn']==polls and r['scope']==scope)
        row['cpu_ns_change_percent']=(row['after_cpu_ns_median']/row['before_cpu_ns_median']-1)*100
        summary.append(row)
    result['summary']=summary
    args.output.write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(summary,indent=2))

if __name__ == '__main__':
    main()
