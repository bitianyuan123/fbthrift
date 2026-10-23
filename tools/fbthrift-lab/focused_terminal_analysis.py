#!/usr/bin/env python3
"""Reproduce before/after focused-campaign evidence from terminal text only.

No target access, no source edits, no pooled percentiles. A saved-evidence print
is not a new experiment; completed workflow markers remain separate from rows.
"""
import argparse
from collections import Counter
import copy
import hashlib
import json
import math
from pathlib import Path
import statistics

import campaign_terminal_analysis as campaign
import os_record_analysis as os_analysis
import terminal_log_analysis as terminal


CONTROL = 'focus-diagnostic-control'


def distribution(values):
    numeric = [v for v in values if type(v) in (int, float) and math.isfinite(v)]
    return {'n': len(numeric), 'missing': len(values) - len(numeric),
            'min': min(numeric) if numeric else None,
            'median': statistics.median(numeric) if numeric else None,
            'max': max(numeric) if numeric else None}


def controls(condition):
    return [r for r in condition['runs'] if r['metadata']['plan'] == CONTROL]


def one_value(run, role, event, field):
    return campaign.first(run['roles'][role], event).get(field)


METRICS = {
    'qps': ('client', 'rpc', 'successful_rpc_per_second'),
    'rtt_mean_ns': ('client', 'rpc', 'mean_ns'),
    'rtt_p99_upper_ns': ('client', 'rpc', 'p99_ns'),
    'client_cpu_s_per_rpc_approx': ('client', 'resource', 'cpu_seconds_per_successful_rpc'),
}
for _role in ('server', 'client'):
    for _field in ('elapsed_seconds', 'average_cpu_cores', 'user_cpu_seconds',
                   'system_cpu_seconds', 'minor_faults', 'major_faults', 'rss_peak_sampled_bytes'):
        METRICS[_role + '_' + _field] = (_role, 'proc', _field)


def condition_stats(condition):
    runs = controls(condition)
    if len(runs) != len({r['metadata']['run_id'] for r in runs}):
        raise ValueError('duplicate experiment identity')
    return {'run_ids': [r['metadata']['run_id'] for r in runs],
            'metrics': {name: distribution([one_value(r, *spec) for r in runs])
                        for name, spec in METRICS.items()}}


def compare(before, after):
    indexed = {}
    for c in before['conditions']:
        key = campaign.parameter_key(c['parameters'])
        if key in indexed:
            raise ValueError('ambiguous before condition')
        indexed[key] = c
    result = []
    after_keys = set()
    for current in after['conditions']:
        key = campaign.parameter_key(current['parameters'])
        if key in after_keys:
            raise ValueError('ambiguous after condition')
        after_keys.add(key)
        old = indexed.get(key)
        newer = condition_stats(current)
        row = {'condition_id': current['id'], 'after': newer,
               'before': condition_stats(old) if old else None}
        if old:
            older = row['before']
            oq, nq = older['metrics']['qps'], newer['metrics']['qps']
            row['qps_median_change_percent'] = (100 * (nq['median'] / oq['median'] - 1)
                                               if oq['median'] and nq['median'] is not None else None)
            row['qps_observed_ranges_overlap'] = (max(oq['min'], nq['min']) <= min(oq['max'], nq['max'])
                                                 if oq['n'] and nq['n'] else None)
            row['scope'] = 'sequential before/after groups; per-run min/median/max, not confidence intervals'
        else:
            row['scope'] = 'after-only three repetitions; no contemporaneous before group'
        result.append(row)
    return result


def pool_evidence(rows):
    """Retain saved numeric evidence without treating a reprint as execution.

    Counter fields keep their own first/last windows. Missing counters and the
    old VmHugetlb key remain unknown; do not reinterpret them using newer code.
    """
    result = {}
    parameters = ('transport', 'transfer_mode', 'pool_mode', 'connections',
                  'connection_rounds', 'connection_round_pause_ms', 'prepared_connections',
                  'pool_tx_slots', 'pool_rx_windows', 'slot_bytes', 'rx_slots', 'memory_mode')
    for line, row in rows:
        kind = row.get('event')
        if kind not in ('pool_run', 'pool_counters', 'pool_memory'):
            continue
        run_id = row['run_id']
        entry = result.setdefault(run_id, {'run_id': run_id, 'source_lines': {}})
        if kind in entry['source_lines']:
            raise ValueError('duplicate pool event identity')
        entry['source_lines'][kind] = line
        if kind == 'pool_run':
            entry.update(group=Path(row['source_directory']).parent.name,
                parameters={k: row['parameters'].get(k) for k in parameters},
                execution_status=row['execution_status'], valid_for_comparison=row['valid_for_comparison'],
                connection_coverage={k: v for k, v in row['connections'].items()
                                     if k not in ('processes', 'coverage_records')},
                client_connection_statistics=[r for r in row['connections'].get('processes', [])
                                              if r.get('role') == 'client'])
        elif kind == 'pool_counters':
            entry.update(counter_status=row['status'], counter_unavailable=row['unavailable'],
                pools=[{k: v for k, v in p.items() if k not in ('round_deltas', 'arena_memory_profiles')}
                       for p in row['pools']])
        else:
            entry.update(memory_status=row['status'], memory=row['processes'])
    return {'source': 'supplement', 'scope': 'saved old v3 pool experiments; binary identity not printed; '
            'pause0/10ms are distinct conditions, not independent repetitions', 'runs': list(result.values())}


def parse_os(path, parsed):
    # Existing parser joins literal v2 control names. Adapt the in-memory join
    # index only; retain original plan names in all emitted workload rows.
    join = copy.deepcopy(parsed)
    for condition in join['conditions']:
        for run in condition['runs']:
            if run['metadata']['plan'] == CONTROL:
                run['metadata']['plan'] = 'v2-diagnostic-control'
    return os_analysis.parse_evidence(path, join)


def event_summary(path):
    rows, issues = campaign.terminal_objects(path)
    plain = [(line, row) for line, row in rows
             if 'run_id' in row and 'status' in row and 'event' not in row]
    keep = {'identity_group', 'next_step_end', 'focused_end', 'focused_plan', 'pool_end',
            'saved_irq_capture', 'saved_irq_end', 'focused_saved_end', 'overview_plan', 'overview_end'}
    return rows, {'source': {'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                            'bytes': path.stat().st_size},
                  'events': dict(Counter(r.get('event', 'plain_json') for _, r in rows)),
                  'execution_records': len(plain), 'unique_execution_run_ids': len({r['run_id'] for _, r in plain}),
                  'execution_statuses': dict(Counter(r['status'] for _, r in plain)),
                  'markers': [dict(source_line=line, **r) for line, r in rows if r.get('event') in keep],
                  'issues': issues}


def generate(supplement, before_path, functional, after_path):
    sources, raw = {}, {}
    for name, path in (('supplement', supplement), ('before', before_path),
                       ('functional', functional), ('after', after_path)):
        raw[name], sources[name] = event_summary(path)
    before = terminal.parse_logs([str(before_path)])
    after = terminal.parse_logs([str(after_path)])
    os_data = {'before': parse_os(before_path, before), 'after': parse_os(after_path, after)}
    result = {'schema_version': 1, 'sources': sources,
              'scope': 'A=saved old campaign evidence; B=36 old-binary controls then 31 new functional; '
                       'C=60 hotpath plus20 large completed. D is reported running and has no result here. '
                       'RPC, app, OS and record populations/windows remain separate. No merged P99.',
              'conditions': [{'id': c['id'], 'parameters': {k: v for k, v in c['parameters'].items() if v is not None}}
                             for c in after['conditions']],
              'comparison': compare(before, after), 'issues': []}
    result['pool_evidence'] = pool_evidence(raw['supplement'])
    result['runs'] = []
    for name, parsed in (('before', before), ('after', after)):
        result['issues'] += parsed['parse_issues'] + parsed['conflicts'] + os_data[name]['issues']
        for condition in parsed['conditions']:
            for run in condition['runs']:
                item = {'campaign': name, 'condition_id': condition['id'], 'metadata': run['metadata'],
                        'rpc': campaign.first(run['roles']['client'], 'rpc'),
                        'rpc_line': campaign.source_line(run['roles']['client'], 'rpc'), 'roles': {}}
                for role, data in run['roles'].items():
                    item['roles'][role] = {kind: campaign.first(data, kind) for kind in
                                          ('proc', 'resource', 'cpu_bounds', 'transport', 'poll_policy')}
                    item['roles'][role]['top_threads'] = [x['values'] for x in sorted(data.get('thread', []),
                        key=lambda x: -(x['values'].get('cpu_seconds') or 0))[:4]]
                    if run['metadata']['plan'] == 'focus-app':
                        item['roles'][role]['app_stages'] = [dict(line=x['source_refs'][0]['line'], **x['values'])
                            for x in data.get('app_stage', []) if x['values'].get('status') == 'valid']
                result['runs'].append(item)
    windows, window_ids = [], {}
    def window_id(window):
        if window is None:
            return None
        key = tuple(window)
        if key not in window_ids:
            window_ids[key] = len(windows)
            windows.append(window)
        return window_ids[key]
    result['os_columns'] = ['campaign', 'condition_id', 'run_id', 'role', 'line', 'boot_id',
                            'clock_ticks_per_second', 'name', 'unit', 'status', 'window_id',
                            'delta', 'minimum', 'maximum']
    result['os_rows'], result['irq_rows'] = [], []
    result['irq_columns'] = ['campaign', 'condition_id', 'run_id', 'role', 'line', 'irq_name', 'label',
                             'cpu_columns_count', 'unit', 'status', 'window_id', 'delta']
    result['os_coverage'] = {}
    result['profiles'] = []
    for name, parsed in os_data.items():
        avail = Counter()
        for run_id, item in parsed['os'].items():
            for segment in item['segments']:
                role = segment['identity']['role']
                for key in segment['availability']:
                    avail[(role, key)] += 1
                for metric_name, metric in segment['metrics'].items():
                    if (metric_name.startswith(('process.cpu.', 'process.io.', 'process.numa_pages.',
                        'host.vmstat.', 'host.cpu_ticks.')) or metric_name in (
                        'host.intr', 'host.ctxt', 'host.memory.MemAvailable', 'process.status.VmRSS',
                        'process.smaps_rollup.Pss', 'process.status.HugetlbPages',
                        'host.Tcp.RetransSegs', 'host.TcpExt.TCPTimeouts',
                        'host.net.enp43s0.rx_bytes', 'host.net.enp43s0.tx_bytes')):
                        result['os_rows'].append([name, item['condition_id'], run_id, role, item['line'],
                            segment['identity']['metadata_boot_id'], segment['identity']['clock_ticks_per_second'],
                            metric_name, metric['unit'], metric['status'], window_id(metric['window']),
                            metric.get('delta'), metric.get('minimum'), metric.get('maximum')])
                for irq in segment['irqs']['records']:
                    decoded = os_analysis.decode_metrics(item['record'], {'metric_tables': irq['metric_tables']})
                    metric = decoded['interrupts']
                    result['irq_rows'].append([name, item['condition_id'], run_id, role, item['line'],
                        irq['name'], irq['identity']['label'], len(irq['identity']['cpu_columns']),
                        metric['unit'], metric['status'], window_id(metric['window']), metric['delta']])
        result['os_coverage'][name] = {'runs': len(parsed['os']),
            'source_read_truncated_runs': sum(v['record']['read_truncated'] for v in parsed['os'].values()),
            'source_read_error_runs': sum(bool(v['record']['read_errors']) for v in parsed['os'].values()),
            'availability': [[role, key, count] for (role, key), count in sorted(avail.items())],
            'irq_scope': 'printed top16 IRQ identities from1981 observed; host per-IRQ totals, not process attribution or CPU affinity'}
        for run_id, profile in parsed['profiles'].items():
            out = {'campaign': name, 'run_id': run_id, 'condition_ids': profile['condition_ids'],
                   'source_line': profile['line'], 'roles': {}}
            for role, records in profile['roles'].items():
                symbols = sorted([(line, r) for line, r in records['perf_symbol'] if r['report'] == 'self'],
                                 key=lambda x: -x[1]['percent_by_original_column']['Overhead'])
                out['roles'][role] = {'decode': records['profile_decode'][0][1],
                    'top_self': [dict(line=line, **r) for line, r in symbols[:4]]}
            result['profiles'].append(out)
    result['windows_ns'] = windows
    result['window_scope'] = 'host/process clocks local to role+boot; do not subtract server/client timestamps'
    for entry in sources.values():
        result['issues'] += entry['issues']
    return compact(result)


def compact(result):
    """Dictionary encode repeated identities, keeping nulls and exact units."""
    contexts, context_ids, metrics, metric_ids = [], {}, [], {}
    def intern(value, rows, ids):
        key = terminal.canonical(value)
        if key not in ids:
            ids[key] = len(rows)
            rows.append(value)
        return ids[key]
    result['os_context_columns'] = result['os_columns'][:7]
    result['os_metric_columns'] = result['os_columns'][7:10]
    result['os_rows'] = [[intern(row[:7], contexts, context_ids),
                          intern(row[7:10], metrics, metric_ids), *row[10:]]
                         for row in result['os_rows']]
    result['os_contexts'], result['os_metrics'] = contexts, metrics
    result['os_columns'] = ['context_id', 'metric_id', 'window_id', 'delta', 'minimum', 'maximum']
    irq_contexts, irq_ids, irq_names, irq_name_ids = [], {}, [], {}
    result['irq_context_columns'] = result['irq_columns'][:5]
    result['irq_identity_columns'] = result['irq_columns'][5:10]
    result['irq_rows'] = [[intern(row[:5], irq_contexts, irq_ids),
                           intern(row[5:10], irq_names, irq_name_ids), *row[10:]]
                          for row in result['irq_rows']]
    result['irq_contexts'], result['irq_identities'] = irq_contexts, irq_names
    result['irq_columns'] = ['context_id', 'identity_id', 'window_id', 'delta']
    # Each event has its own columns, so a missing metric is never shifted into
    # another event's slot. These are raw per-run values, not aggregated rounds.
    run_identities, tables = [], {}
    def tabulate(kind, identity, value):
        if not value:
            return
        table = tables.setdefault(kind, {'columns': [], 'temporary': []})
        for key in value:
            if key not in table['columns']:
                table['columns'].append(key)
        table['temporary'].append((identity, value))
    for index, run in enumerate(result.pop('runs')):
        run_identities.append({key: value for key, value in run.items() if key not in ('roles', 'rpc')})
        tabulate('rpc', [index, 'client'], run['rpc'])
        for role, data in run['roles'].items():
            for kind, value in data.items():
                for entry in value if isinstance(value, list) else [value]:
                    tabulate(kind, [index, role], entry)
    for table in tables.values():
        table['rows'] = [[*identity, *[value.get(key) for key in table['columns']]]
                         for identity, value in table.pop('temporary')]
        table['columns'] = ['run_index', 'role', *table['columns']]
    result['run_identities'], result['run_tables'] = run_identities, tables
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('supplement', 'before', 'functional', 'after'):
        parser.add_argument(name, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    result = generate(args.supplement, args.before, args.functional, args.after)
    with args.output.open('x') as stream:
        json.dump(result, stream, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        stream.write('\n')
    print(json.dumps({'output': str(args.output), 'conditions': len(result['conditions']),
                      'runs_with_cpu_app': len(result['run_identities']), 'issues': result['issues']}))
    return bool(result['issues'])


if __name__ == '__main__':
    raise SystemExit(main())
