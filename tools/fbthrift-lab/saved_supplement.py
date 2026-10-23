#!/usr/bin/env python3
"""Read saved pool metrics and IRQ capture reasons; never collect or rewrite data."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys

from connection_pool_lab import analyze_run
from next_step import active_runners
from profile_recovery import load

HERE = Path(__file__).resolve().parent


def emit(event, **fields):
    line = json.dumps({'event': event, **fields}, ensure_ascii=False)
    if len(line.encode()) > 512 * 1024:
        raise ValueError('one complete supplement record exceeds 512 KiB; not silently truncated')
    print(line, flush=True)


def directories(workflow, suite):
    workflow = workflow.resolve()
    index = load(workflow / 'workflow-index.json')
    if index.get('schema_version') != 1 or not isinstance(index.get('plans'), list):
        raise ValueError('unsupported workflow index')
    found, seen = [], set()
    for entry in index['plans']:
        if entry.get('selected') is not True or entry.get('suite') != suite:
            continue
        relative = entry.get('result_relative')
        if not isinstance(relative, str) or Path(relative).is_absolute():
            raise ValueError('invalid result path')
        directory = (workflow / relative).resolve()
        if directory == workflow or not directory.is_relative_to(workflow) or directory in seen:
            raise ValueError('duplicate or escaped result path')
        seen.add(directory)
        runs = sorted(directory.glob('*/run.json'))
        if not runs:
            raise ValueError('selected plan has no saved runs: ' + str(directory))
        for run in runs:
            if not run.resolve().is_relative_to(workflow):
                raise ValueError('run path escapes workflow')
            found.append(run.parent)
    if not found:
        raise ValueError('no selected saved ' + suite + ' plan')
    return found


def print_pools(workflow):
    runs, invalid = directories(workflow, 'pool'), 0
    for directory in runs:
        try:
            for relative in ('run.json','proc.jsonl','server/server.jsonl','client/client.jsonl'):
                if not (directory/relative).resolve().is_relative_to(workflow.resolve()):
                    raise ValueError('pool evidence path escapes workflow')
            valid = print_pool_run(directory)
            invalid += not valid
        except (OSError, ValueError, TypeError, KeyError) as error:
            invalid += 1
            emit('pool_run_error', source=str(directory), reason=str(error)[:512])
    emit('pool_end', runs=len(runs), invalid_runs=invalid,
         scope='Existing per-process connection/pool observations; no new experiment or full-mesh inference')
    return 2 if invalid else 0


def print_pool_run(directory):
    row = analyze_run(directory)
    emit('pool_run', **{key: row[key] for key in (
        'run_id','parameters','execution_status','valid_for_comparison','parse_errors',
        'connections','source_directory','process_scope')})
    pools = row['process_pools']
    # Retain all metric values/windows and first/last round deltas; the raw
    # snapshots duplicate those fields and stay in the original files.
    for pool in pools['pools']:
        snapshots = pool.pop('raw_snapshots')
        pool['raw_snapshots_omitted'] = len(snapshots)
        rounds = pool['round_deltas']
        if len(rounds) > 4:
            pool['round_deltas'] = rounds[:1] + rounds[-3:]
        pool['round_deltas_omitted'] = max(0, len(rounds) - 4)
        pool['round_selection'] = 'all if <=4, otherwise first and last three'
    emit('pool_counters', run_id=row['run_id'], **pools)
    emit('pool_memory', run_id=row['run_id'], **row['process_memory'])
    return row['valid_for_comparison']


def print_irq_reason(workflow):
    directory = directories(workflow, 'diagnostic-control')[0]
    seen = set()
    if not (directory/'proc.jsonl').resolve().is_relative_to(workflow.resolve()):
        raise ValueError('IRQ evidence path escapes workflow')
    with (directory / 'proc.jsonl').open('rb') as stream:
        for number in range(4096):
            line = stream.readline(16 * 1024 * 1024 + 1)
            if not line:
                break
            if len(line) > 16 * 1024 * 1024:
                raise ValueError('proc line exceeds read bound')
            row = json.loads(line)
            role = row.get('role')
            if role not in ('server', 'client') or role in seen:
                continue
            saved = row.get('host', {}).get('files', {}).get('/proc/interrupts')
            if not isinstance(saved, dict):
                continue
            fields = {k: saved[k] for k in ('status','representation','reason','error','truncated',
                        'raw_bytes_read','limit_bytes','included_bytes','limits') if k in saved}
            emit('saved_irq_capture', source=str(directory/'proc.jsonl'), line=number+1,
                 role=role, cpu_columns=len(saved.get('cpu_columns', [])),
                 stored_irq_rows=len(saved.get('rows', [])),
                 scalar_names=sorted(saved.get('scalar_counters', {})), **fields)
            seen.add(role)
            if len(seen) == 2:
                break
    emit('saved_irq_end', roles=sorted(seen), scope='First saved control run, first IRQ record per endpoint; no delta or repaired capture')
    return 0 if len(seen) == 2 else 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workflow', type=Path)
    parser.add_argument('--section', choices=('pool','irq','all'), default='all')
    parser.add_argument('--capture-tools', type=Path, default=HERE,
                        help='also refuse an active runner under this original tools directory')
    args = parser.parse_args(argv)
    if active_runners(args.capture_tools):
        emit('supplement_error', reason='owned run.py active; read saved evidence after capture')
        return 2
    result = 0
    for name, action in (('pool', print_pools), ('irq', print_irq_reason)):
        if args.section not in ('all',name):
            continue
        try:
            result |= action(args.workflow)
        except (OSError, ValueError, TypeError, KeyError) as error:
            emit('supplement_error', section=name, reason=str(error))
            result = 2
    return result


if __name__ == '__main__':
    raise SystemExit(main())
