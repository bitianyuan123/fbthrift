#!/usr/bin/env python3
"""Reproduce D polling, wire A/B and retirement evidence from saved terminal text.

No target access. Completion of workload execution and completeness of its
printed OS projection are separate. Unknown counters never become zero.
"""
import argparse
from collections import Counter
import json
from pathlib import Path

import campaign_terminal_analysis as campaign
import focused_terminal_analysis as focused
import os_record_analysis as os_analysis
import terminal_log_analysis as terminal


EXTRA_MARKERS = {'identity_end', 'next_step_page_warning', 'retirement_plan', 'retirement_end'}
REQUIRED_OS = ('host.cpu_ticks.user', 'host.cpu_ticks.system', 'host.cpu_ticks.softirq',
    'host.memory.MemAvailable', 'host.memory.MemFree', 'host.memory.MemTotal',
    'host.vmstat.pgfault', 'host.vmstat.pgmajfault',
    'host.vmstat.pswpin', 'host.vmstat.pswpout', 'host.vmstat.pgscan_direct',
    'host.vmstat.pgscan_kswapd', 'host.Tcp.RetransSegs', 'host.TcpExt.TCPTimeouts',
    'process.io.read_bytes', 'process.io.write_bytes', 'process.status.HugetlbPages')


def ratio_distribution(runs, role, kind, numerator, denominator):
    values = []
    for run in runs:
        item = campaign.first(run['roles'][role], kind)
        n, d = item.get(numerator), item.get(denominator)
        values.append(n / d if type(n) in (int, float) and type(d) in (int, float) and d > 0 else None)
    return focused.distribution(values)


def poll_summary(parsed):
    result = []
    for condition in parsed['conditions']:
        stats = focused.condition_stats(condition)
        runs = focused.controls(condition)
        for role in ('server', 'client'):
            for label, n, d in (('polls_per_turn', 'poll_calls', 'turns'),
                ('count_yields_per_turn', 'count_budget_yields', 'turns'),
                ('time_yields_per_turn', 'time_budget_yields', 'turns'),
                ('empty_poll_fraction', 'empty_polls', 'poll_calls')):
                stats['metrics'][role + '_' + label] = ratio_distribution(runs, role, 'poll_policy', n, d)
        result.append({'condition_id': condition['id'],
                       'parameters': {k: v for k, v in condition['parameters'].items() if v is not None},
                       **stats})
    return result


def os_projection(parsed):
    """Keep exact per-role windows and present/missing fields, including partials."""
    windows, index = [], {}
    def window_id(window):
        if window is None:
            return None
        key = tuple(window)
        if key not in index:
            index[key] = len(windows)
            windows.append(window)
        return index[key]
    rows, contexts, issues, findings = [], [], [], []
    for run_id, item in parsed['os'].items():
        for segment in item['segments']:
            original = next(s for s in item['record']['segments']
                            if s['identity'] == segment['identity'])
            ctx = len(contexts)
            contexts.append({'run_id': run_id, 'condition_id': item['condition_id'], 'line': item['line'],
                'identity': segment['identity'], 'availability': segment['availability'],
                'omitted_metric_observations': original['omitted_metric_observations'],
                'raw_read_errors': item['record']['read_errors'], 'raw_read_truncated': item['record']['read_truncated'],
                'required_metrics_missing': [name for name in REQUIRED_OS if name not in segment['metrics']],
                'network_metric_series_retained': sum(name.startswith('host.net.') for name in segment['metrics']),
                'irq_scope': {k: v for k, v in original['irqs'].items() if k != 'records'}})
            if original['omitted_metric_observations']:
                issues.append({'run_id': run_id, 'role': segment['identity']['role'],
                               'kind': 'saved_terminal_projection_omitted_metrics',
                               'observations': original['omitted_metric_observations']})
            available = segment['metrics'].get('host.memory.MemAvailable', {})
            free = segment['metrics'].get('host.memory.MemFree', {})
            if available.get('maximum') == 0 and (free.get('minimum') or 0) > 0:
                findings.append({'context_id': ctx, 'kind': 'memavailable_zero_with_nonzero_memfree',
                    'scope': 'printed values retained; verify saved meminfo, do not infer exhaustion or replace metric'})
            for name, metric in segment['metrics'].items():
                if name in REQUIRED_OS or name.startswith(('host.cpu_ticks.', 'host.vmstat.', 'process.io.')):
                    rows.append([ctx, name, metric['unit'], metric['status'], window_id(metric['window']),
                                 metric.get('delta'), metric.get('minimum'), metric.get('maximum')])
            for irq in original['irqs']['records']:
                metric = os_analysis.decode_metrics(item['record'], {'metric_tables': irq['metric_tables']})['interrupts']
                rows.append([ctx, 'IRQ.' + irq['name'] + ':' + irq['identity']['label'], metric['unit'],
                             metric['status'], window_id(metric['window']), metric.get('delta'), None, None])
    return {'contexts': contexts, 'columns': ['context_id', 'name', 'unit', 'status', 'window_id',
        'delta', 'minimum', 'maximum'], 'rows': rows, 'windows_ns': windows, 'issues': issues,
        'data_quality_findings': findings,
        'scope': 'independent endpoint host/process observation windows; partial output remains partial; '
                 'IRQ host-shared top16, not process attribution; absent VM/TCP is not zero'}


def poll_runs(parsed):
    rows = []
    for condition in parsed['conditions']:
        for run in condition['runs']:
            row = {'condition_id': condition['id'], 'metadata': run['metadata'],
                   'rpc': campaign.first(run['roles']['client'], 'rpc'), 'roles': {}}
            for role, data in run['roles'].items():
                row['roles'][role] = {kind: campaign.first(data, kind) for kind in
                                     ('proc', 'resource', 'cpu_bounds', 'transport', 'poll_policy')}
                row['roles'][role]['source_lines'] = {kind: campaign.source_line(data, kind) for kind in
                                                       ('proc', 'resource', 'transport', 'poll_policy')}
                row['roles'][role]['top_threads'] = [x['values'] for x in sorted(data.get('thread', []),
                    key=lambda x: -(x['values'].get('cpu_seconds') or 0))[:4]]
            rows.append(row)
    return rows


def generate(poll, supplement, before, functional, after):
    sources, raw = {}, {}
    for name, path in (('poll', poll), ('supplement', supplement), ('before', before),
                       ('functional', functional), ('after', after)):
        raw[name], sources[name] = focused.event_summary(path)
        sources[name]['markers'] += [dict(source_line=line, **row) for line, row in raw[name]
            if row.get('event') in EXTRA_MARKERS or row.get('event') == 'os_end' and row.get('errors')]
        sources[name]['markers'].sort(key=lambda row: row['source_line'])
    wire = focused.generate(supplement, before, functional, after)
    wire.pop('sources')
    wire['scope'] = ('wire before12 old-binary controls; after12 new-binary controls+4app+4record; '
                     'retirement6 is separate, not another performance repetition')
    old_pool = wire.pop('pool_evidence')
    poll_parsed = terminal.parse_logs([str(poll)])
    os_data = {name: focused.parse_os(path, terminal.parse_logs([str(path)]))
               for name, path in (('poll', poll), ('before', before), ('after', after))}
    pool = focused.pool_evidence(raw['after'])
    pool['source'] = 'after'
    pool['scope'] = ('six newly executed short-churn experiments; identity attested separately in after source; '
                     'successful RPC execution is not proof of safe provider retirement')
    return {'schema_version': 1, 'sources': sources,
        'scope': 'Five terminal logs only; target unavailable. No new target execution. '
                 'Control, app, OS, record and pool populations remain separate; no pooled P99.',
        'poll_conditions': poll_summary(poll_parsed), 'poll_runs': poll_runs(poll_parsed),
        'wire': wire, 'os_projection': {name: os_projection(data) for name, data in os_data.items()},
        'saved_old_pool': old_pool, 'retirement': pool,
        'issues': poll_parsed['parse_issues'] + poll_parsed['conflicts'] + wire['issues'] +
                  [issue for source in sources.values() for issue in source['issues']]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('poll', 'supplement', 'before', 'functional', 'after'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    result = generate(args.poll, args.supplement, args.before, args.functional, args.after)
    with args.output.open('x') as stream:
        json.dump(result, stream, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        stream.write('\n')
    print(json.dumps({'output': str(args.output), 'poll_runs': len(result['poll_runs']),
        'wire_conditions': len(result['wire']['comparison']), 'retirement_runs': len(result['retirement']['runs']),
        'saved_partial_os_endpoints': {k: len(v['issues']) for k, v in result['os_projection'].items()},
        'parse_issues': result['issues']}))
    return bool(result['issues'])


if __name__ == '__main__':
    raise SystemExit(main())
