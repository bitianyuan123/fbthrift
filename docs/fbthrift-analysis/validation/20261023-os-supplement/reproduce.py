#!/usr/bin/env python3
"""Compare saved terminal projections and raw meminfo; no target access."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / 'tools/fbthrift-lab'))
from os_record_analysis import decode_metrics, read_events


def generate():
    sources, events = {}, {}
    for name in ('1102-007', '1113-009', '1130-011', '1256-012'):
        path = ROOT / 'tmp_log/20261023' / name
        rows, identity, issues = read_events(path)
        if issues:
            raise ValueError(f'{name}: {issues}')
        identity['path'] = str(path.relative_to(ROOT))
        events[name], sources[name] = rows, identity
    old = {(r['source'], r['run_id']): (name, n, r)
           for name in ('1102-007', '1113-009') for n, r in events[name]
           if r['event'] == 'os_run'}
    counts = Counter(r['event'] for _, r in events['1256-012'])
    compared, groups, scopes, meminfo = [], {}, [], []
    for line, row in events['1256-012']:
        if row['event'] == 'os_scope':
            scopes.append({'line': line, 'limits': row['limits']})
        elif row['event'] == 'os_run':
            key = (row['source'], row['run_id'])
            if key not in old:
                raise ValueError('unexpected new OS source/run identity')
            name, old_line, previous = old[key]
            changed = sorted(k for k in row.keys() | previous.keys()
                             if row.get(k) != previous.get(k))
            group = groups.setdefault(name, {'runs': 0, 'segments': 0,
                'partial_runs': 0, 'partial_segments': 0,
                'missing_vm_tcp_segments': 0, 'raw_read_errors': 0,
                'raw_truncated_runs': 0})
            partial = 0
            for segment in row['segments']:
                metrics = decode_metrics(row, segment)
                group['segments'] += 1
                partial += bool(segment['omitted_metric_observations'])
                required = ('host.vmstat.pgmajfault', 'host.Tcp.RetransSegs',
                            'host.TcpExt.TCPTimeouts')
                group['missing_vm_tcp_segments'] += any(k not in metrics for k in required)
            group['runs'] += 1
            group['partial_runs'] += partial > 0
            group['partial_segments'] += partial
            group['raw_read_errors'] += bool(row['read_errors'])
            group['raw_truncated_runs'] += bool(row['read_truncated'])
            compared.append({'source': row['source'], 'run_id': row['run_id'],
                'line': line, 'previous_log': name, 'previous_line': old_line,
                'changed_fields': changed})
        elif row['event'] == 'saved_meminfo':
            values = {}
            for raw in row['raw_lines']:
                name, value, unit = raw.split()
                if unit != 'kB':
                    raise ValueError('unexpected Linux meminfo unit')
                values[name.rstrip(':')] = int(value)
            meminfo.append({'line': line, **row, 'values_KiB': values})
    keyed = {(x['source'], x['run_id']) for x in compared}
    if not (len(compared) == len(keyed) == len(old) == 102):
        raise ValueError('unexpected OS coverage or duplicate source/run')
    if any(x['changed_fields'] for x in compared):
        raise ValueError('supplement differs from the original OS projection')
    if len(meminfo) != 8:
        raise ValueError('expected eight raw meminfo summaries')
    comparisons = []
    for role in ('server', 'client'):
        before = next(x for x in meminfo if x['role'] == role and x['sample'] == 'first'
                      and '/wire-before-' in x['source'])
        after = next(x for x in meminfo if x['role'] == role and x['sample'] == 'first'
                     and '/wire-after-' in x['source'])
        comparisons.append({'role': role, 'before_line': before['line'], 'after_line': after['line'],
            'memtotal_delta_bytes': (after['values_KiB']['MemTotal'] - before['values_KiB']['MemTotal']) * 1024,
            'before_memtotal_GiB': before['values_KiB']['MemTotal'] / 1024**2,
            'after_memtotal_GiB': after['values_KiB']['MemTotal'] / 1024**2,
            'after_memfree_GiB': after['values_KiB']['MemFree'] / 1024**2,
            'after_memavailable_bytes': after['values_KiB']['MemAvailable'] * 1024})
    wire_memory = {}
    for name in ('1113-009', '1130-011'):
        wire_memory[name] = []
        for line, row in events[name]:
            if row['event'] != 'os_run':
                continue
            for segment in row['segments']:
                metrics = decode_metrics(row, segment)
                wire_memory[name].append({'line': line, 'run_id': row['run_id'],
                    'identity': segment['identity'],
                    'metrics': {key: metrics.get('host.memory.' + key) for key in
                                ('MemTotal', 'MemFree', 'MemAvailable', 'Hugetlb')}})
    return {'schema_version': 1, 'sources': sources, 'event_counts': counts,
        'scope': 'Read-only comparison; 1256 contains no new RPC execution or F.2 result. '
                 '8 raw meminfo observations cover first/last of the first control run per workflow/endpoint only.',
        'new_os_runs': 0, 'unchanged_os_runs': len(compared), 'groups': groups,
        'comparison': compared, 'reporter_scopes': scopes,
        'end_markers': [dict(line=n, **r) for n, r in events['1256-012']
                        if r['event'] in ('next_step_section_end', 'next_step_end')],
        'raw_meminfo': meminfo, 'memory_comparison': comparisons,
        'existing_wire_memory_windows': wire_memory,
        'boundaries': ['OS gaps remain; unchanged old reporter projection',
            'raw after MemAvailable0 confirmed, not proof of memory exhaustion',
            'MemTotal4GiB drop is a changed reported managed-RAM state, cause unproven',
            'same boot does not prove unchanged memory accounting/configuration',
            'F.2 running by user statement; current stage, binary and result unknown']}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error('output must be a new file')
    data = generate()
    args.output.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'unchanged_os_runs': data['unchanged_os_runs'],
                      'groups': data['groups'], 'memory': data['memory_comparison']}, ensure_ascii=False))
