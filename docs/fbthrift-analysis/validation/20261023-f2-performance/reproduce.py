#!/usr/bin/env python3
"""Read F.2 terminal evidence; split workflows without mixing repetitions."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / 'tools/fbthrift-lab'))
import campaign_terminal_analysis as campaign
import focused_terminal_analysis as focused
import terminal_log_analysis as terminal


def generate():
    source = ROOT / 'tmp_log/20261023/1400-013'
    lines = source.read_text().splitlines(keepends=True)
    events, markers = [], []
    for number, line in enumerate(lines, 1):
        try:
            row = terminal.strict_loads(line.strip())
        except ValueError:
            continue
        if isinstance(row, dict) and 'event' in row:
            events.append((number, row))
            if row['event'] in ('focused_plan', 'focused_end', 'identity_group',
                                'identity_end', 'overview_plan', 'overview_end',
                                'retirement_end', 'next_step_end'):
                markers.append(dict(line=number, **row))
    # Only parse the two complete focused workflows. The intervening build log
    # contains pretty-printed JSON from smoke_test.py, not malformed JSONL.
    parsed, spans = {}, {}
    with tempfile.TemporaryDirectory(prefix='f2-analysis-') as tmp:
        for name in ('before', 'after'):
            starts = [n for n, r in events if r['event'] == 'focused_plan'
                      and r['output'].endswith('/' + name)]
            ends = [n for n, r in events if r['event'] == 'focused_end'
                    and r['workflow'].endswith('/' + name)]
            if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
                raise ValueError('ambiguous/missing focused workflow boundaries')
            start, end = starts[0], ends[0]
            path = Path(tmp) / name
            # Preserve source line numbers; blank excluded lines instead of
            # renumbering snippets or swallowing a malformed workload record.
            path.write_text(''.join(line if start <= n <= end else '\n'
                                    for n, line in enumerate(lines, 1)))
            parsed[name] = terminal.parse_logs([str(path)])
            spans[name] = {'first_line': start, 'last_line': end}
            if parsed[name]['parse_issues'] or parsed[name]['conflicts']:
                raise ValueError((name, parsed[name]['parse_issues'], parsed[name]['conflicts']))
    comparison = focused.compare(parsed['before'], parsed['after'])
    runs = []
    for name, data in parsed.items():
        for condition in data['conditions']:
            for run in condition['runs']:
                row = {'campaign': name, 'condition_id': condition['id'],
                       'metadata': run['metadata'],
                       'rpc': campaign.first(run['roles']['client'], 'rpc'),
                       'rpc_line': campaign.source_line(run['roles']['client'], 'rpc'), 'roles': {}}
                for role, records in run['roles'].items():
                    row['roles'][role] = {kind: campaign.first(records, kind) for kind in
                        ('proc', 'resource', 'cpu_bounds', 'transport', 'poll_policy')}
                    row['roles'][role]['source_lines'] = {kind: campaign.source_line(records, kind)
                        for kind in ('proc', 'resource', 'transport', 'poll_policy')}
                    row['roles'][role]['top_threads'] = [x['values'] for x in sorted(
                        records.get('thread', []), key=lambda x: -(x['values'].get('cpu_seconds') or 0))[:4]]
                    if run['metadata']['plan'] == 'focus-app':
                        row['roles'][role]['app_stages'] = [dict(line=x['source_refs'][0]['line'], **x['values'])
                            for x in records.get('app_stage', [])]
                runs.append(row)
    counts = {name: sum(len(c['runs']) for c in p['conditions']) for name, p in parsed.items()}
    if counts != {'before': 48, 'after': 64}:
        # The system reporter shows control/app only. The 16 record runs have
        # separate profile records and must not be inserted as control repeats.
        raise ValueError(('unexpected control/app population', counts))
    if any(len(c['before']['run_ids']) != 3 or len(c['after']['run_ids']) != 3 for c in comparison):
        raise ValueError('each matched control condition must have three repetitions')
    return {'schema_version': 1,
        'source': {'path': str(source.relative_to(ROOT)), 'sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
                   'bytes': source.stat().st_size, 'lines': len(lines)},
        'spans': spans, 'markers': markers,
        'conditions': [{'id': c['id'], 'parameters': {k: v for k, v in c['parameters'].items() if v is not None}}
                       for c in parsed['after']['conditions']],
        'comparison': comparison, 'runs': runs,
        'scope': 'before48 controls; after48 controls+16 app+16 separately reported profiles; '
                 '31 functional and6 retirement are separate workloads; sequential groups, no ABAB causality, '
                 'no pooled P99, no addition of overlapping app populations or cross-host monotonic clocks',
        'issues': []}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    data = generate()
    with args.output.open('x') as stream:
        json.dump(data, stream, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        stream.write('\n')
    print(json.dumps({'conditions': len(data['comparison']), 'control_app_runs': len(data['runs']),
                      'issues': data['issues']}))
