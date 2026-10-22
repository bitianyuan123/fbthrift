#!/usr/bin/env python3
"""Join saved OS/record terminal evidence to previously printed conditions.

Read-only: no target access, symbol guessing, profiler runs or cross-window sums.
The compact output retains all run identities and explicitly selects top symbols.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
from terminal_log_analysis import ANSI, MAX_LINE_BYTES, canonical, parse_logs, strict_loads


def read_events(path):
    events, issues, digest = [], [], hashlib.sha256()
    with Path(path).open('rb') as stream:
        for number, raw in enumerate(stream, 1):
            digest.update(raw)
            if len(raw) > MAX_LINE_BYTES:
                issues.append({'line': number, 'kind': 'oversized_line'})
                continue
            text = ANSI.sub('', raw.decode('utf-8', errors='replace')).strip()
            if not text.startswith('{'):
                continue
            try:
                row = strict_loads(text)
                if isinstance(row, dict) and isinstance(row.get('event'), str):
                    events.append((number, row))
            except ValueError:
                issues.append({'line': number, 'kind': 'invalid_json'})
    return events, {'path': str(path), 'sha256': digest.hexdigest(), 'bytes': Path(path).stat().st_size}, issues


def decode_metrics(run, segment):
    """Resolve each row's own unit/window/status; reject malformed dictionaries."""
    dictionary = run['metric_dictionary']
    if dictionary.get('schema_version') != 1 or dictionary.get('indexing') != 'zero_based':
        raise ValueError('unsupported metric dictionary')
    result = {}
    for table in segment['metric_tables']:
        columns = table['columns']
        if len(set(columns)) != len(columns):
            raise ValueError('duplicate metric columns')
        for vector in table['rows']:
            if len(vector) != len(columns):
                raise ValueError('metric vector length mismatch')
            row = dict(zip(columns, vector))
            name = '.'.join(filter(None, (table['prefix'], row.pop('name'))))
            for column, field in (('unit_id', 'units'), ('status_id', 'statuses'), ('window_id', 'windows')):
                index = row.pop(column)
                if type(index) is not int or not 0 <= index < len(dictionary[field]):
                    raise ValueError('invalid dictionary index')
                row[field[:-1] if field != 'statuses' else 'status'] = dictionary[field][index]
            if name in result:
                raise ValueError('duplicate metric identity')
            result[name] = row
    return result


def match_condition(parameters, conditions):
    """Match every printed condition dimension; never use matrix index as identity."""
    return [c['id'] for c in conditions
            if all(parameters.get(key) == value for key, value in c['parameters'].items())]


def parse_evidence(path, previous):
    events, source, issues = read_events(path)
    os_runs, profiles = {}, {}
    mode = None
    for line, row in events:
        event, run_id = row['event'], row.get('run_id')
        if event == 'os_run':
            if run_id in os_runs:
                if canonical(os_runs[run_id]['record']) != canonical(row):
                    issues.append({'line': line, 'kind': 'conflicting_os_run', 'run_id': run_id})
                continue
            item = {'record': row, 'line': line, 'segments': []}
            for segment in row['segments']:
                try:
                    item['segments'].append({'identity': segment['identity'],
                        'availability': segment['availability'], 'metrics': decode_metrics(row, segment),
                        'disks': segment['disks'], 'irqs': segment['irqs']})
                except (KeyError, TypeError, ValueError) as error:
                    issues.append({'line': line, 'kind': 'invalid_os_schema', 'error': str(error)})
            os_runs[run_id] = item
        elif event == 'profile_scope':
            mode = row.get('mode')
        elif event == 'profile_run' and mode == 'perf-record':
            if run_id in profiles and canonical(profiles[run_id]['record']) != canonical(row):
                issues.append({'line': line, 'kind': 'conflicting_profile_run', 'run_id': run_id})
            else:
                profiles.setdefault(run_id, {'record': row, 'line': line, 'roles': {}})
        elif event in ('profile_capture', 'profile_decode', 'perf_table', 'perf_symbol',
                       'perf_tid_share', 'profile_thread_selection', 'perf_thread') and mode == 'perf-record':
            if run_id not in profiles:
                issues.append({'line': line, 'kind': 'missing_profile_context'})
                continue
            entries = profiles[run_id]['roles'].setdefault(row['role'], {}).setdefault(event, [])
            if not any(value == row for _, value in entries):
                entries.append((line, row))
    conditions = previous['conditions']
    control_ids = {r['metadata']['run_id']: c['id'] for c in conditions for r in c['runs']
                   if r['metadata']['plan'] == 'v2-diagnostic-control'}
    for run_id, item in os_runs.items():
        item['condition_id'] = control_ids.get(run_id)
        if not item['condition_id']:
            issues.append({'line': item['line'], 'kind': 'os_control_identity_missing', 'run_id': run_id})
    for run_id, item in profiles.items():
        matches = match_condition(item['record']['parameters'], conditions)
        item['condition_ids'] = matches
        if len(matches) != 1:
            issues.append({'line': item['line'], 'kind': 'profile_condition_match_not_unique',
                           'run_id': run_id, 'matches': matches})
    return {'source': source, 'issues': issues, 'events': events, 'os': os_runs, 'profiles': profiles,
            'previous': previous}


def compact_summary(parsed):
    conditions = parsed['previous']['conditions']
    symbols, symbol_ids = [], {}
    windows, window_ids = [], {}
    def window_id(value):
        if value is None:
            return None
        key = tuple(value)
        if key not in window_ids:
            window_ids[key] = len(windows)
            windows.append(value)
        return window_ids[key]
    os_rows, profile_rows = [], []
    os_columns = ('run_id', 'condition_id', 'line', 'role', 'process_window_id', 'user_ticks',
                  'system_ticks', 'rss_max_bytes', 'pss_max_bytes', 'hugetlb_max_bytes',
                  'mem_available_min_bytes', 'swapin', 'swapout', 'direct_scan', 'major_faults_host',
                  'tcp_retrans_segments', 'tcp_timeouts', 'process_read_bytes', 'process_write_bytes',
                  'clock_ticks_per_second', 'host_window_id', 'smaps_window_id',
                  'numa_page_ranges', 'enp43s0_rx_bytes', 'enp43s0_tx_bytes')
    for run_id, item in parsed['os'].items():
        for segment in item['segments']:
            metrics = segment['metrics']
            def get(name, field):
                return metrics.get(name, {}).get(field)
            os_rows.append([run_id, item['condition_id'], item['line'], segment['identity']['role'],
                window_id(get('process.cpu.user_ticks', 'window')), get('process.cpu.user_ticks', 'delta'),
                get('process.cpu.system_ticks', 'delta'), get('process.status.VmRSS', 'maximum'),
                get('process.smaps_rollup.Pss', 'maximum'), get('process.status.HugetlbPages', 'maximum'),
                get('host.memory.MemAvailable', 'minimum'), get('host.vmstat.pswpin', 'delta'),
                get('host.vmstat.pswpout', 'delta'), get('host.vmstat.pgscan_direct', 'delta'),
                get('host.vmstat.pgmajfault', 'delta'), get('host.Tcp.RetransSegs', 'delta'),
                get('host.TcpExt.TCPTimeouts', 'delta'), get('process.io.read_bytes', 'delta'),
                get('process.io.write_bytes', 'delta'), segment['identity'].get('clock_ticks_per_second'),
                window_id(get('host.Tcp.RetransSegs', 'window')), window_id(get('process.smaps_rollup.Pss', 'window')),
                [[name.removeprefix('process.numa_pages.'), metric.get('minimum'), metric.get('maximum'),
                  window_id(metric.get('window'))] for name, metric in metrics.items() if name.startswith('process.numa_pages.')],
                get('host.net.enp43s0.rx_bytes', 'delta'), get('host.net.enp43s0.tx_bytes', 'delta')])
    for run_id, item in parsed['profiles'].items():
        out = {'run_id': run_id, 'condition_ids': item['condition_ids'], 'line': item['line'], 'roles': {}}
        for role, records in item['roles'].items():
            self_rows = [(line, v) for line, v in records.get('perf_symbol', []) if v.get('report') == 'self']
            self_rows.sort(key=lambda item: -item[1]['percent_by_original_column'].get('Overhead', -1))
            top = []
            for line, value in self_rows[:3]:
                identity = (value['dso'], value['symbol'], value.get('symbol_truncated', False),
                            value.get('unresolved_address', False))
                if identity not in symbol_ids:
                    symbol_ids[identity] = len(symbols)
                    symbols.append(list(identity))
                top.append([symbol_ids[identity], value['percent_by_original_column'].get('Overhead'),
                            value.get('samples_column'), value['tid'], value['comm'], line])
            decode = records.get('profile_decode', [])
            tables = [v for _, v in records.get('perf_table', []) if v.get('report') == 'self']
            shares = [v for _, v in records.get('perf_tid_share', [])]
            dominant = max(shares, key=lambda v: v.get('self_overhead_percent_sum', -1), default={})
            out['roles'][role] = {
                'decode': decode[0][1].get('status') if decode else None,
                'sample_count': decode[0][1].get('thread_coverage', {}).get('sample_count') if decode else None,
                'self_rows': sum(t.get('rows_read', 0) for t in tables),
                'unresolved_self_rows': sum(t.get('unresolved_address_rows', 0) for t in tables),
                'dominant_tid': dominant.get('tid'),
                'dominant_self_event_share': dominant.get('self_overhead_percent_sum'), 'top_self': top}
        profile_rows.append(out)
    availability = Counter()
    for item in parsed['os'].values():
        for segment in item['segments']:
            for key in segment['availability']:
                availability[(segment['identity']['role'], key)] += 1
    event_counts = Counter(row['event'] for _, row in parsed['events'])
    tables = [row for _, row in parsed['events'] if row['event'] == 'perf_table']
    os_records = [item['record'] for item in parsed['os'].values()]
    zero_metrics = {}
    all_segments = [s for item in parsed['os'].values() for s in item['segments']]
    names = sorted({name for s in all_segments for name in s['metrics'] if name.startswith('host.vmstat.')})
    for name in names:
        observations = [s['metrics'].get(name, {}).get('delta') for s in all_segments]
        numeric = [v for v in observations if isinstance(v, (float, int))]
        zero_metrics[name] = {'observed_segments': len(numeric), 'maximum_delta': max(numeric) if numeric else None,
                              'nonzero_segments': sum(v != 0 for v in numeric)}
    return {'schema_version': 1, 'source': parsed['source'], 'previous_sources': [
        {'path': s['path'], 'sha256': s['sha256']} for s in parsed['previous']['sources']],
        'scope': 'Historical binaries: report-tool revision is not a new workload run. '
                 'OS rows cover sampled process/host lifetime; host deltas include other workloads. '
                 'Record covers an independent configured 10-second window at 99 Hz. Top self symbols are '
                 'selected from the printed top 3 per selected TID, not the complete original report. '
                 'Percentages retain perf process/event denominator, never CPU utilization. '
                 'Hugetlb remains separate from RSS/PSS; separate maxima are not simultaneous totals.',
        'coverage': {'event_counts': dict(event_counts), 'os_runs': len(parsed['os']), 'os_segments': len(all_segments),
                     'os_read_truncated_runs': sum(bool(r['read_truncated']) for r in os_records),
                     'os_read_error_runs': sum(bool(r['read_errors']) for r in os_records),
                     'profile_runs': len(parsed['profiles']), 'table_invalid_rows': sum(t['invalid_rows'] for t in tables),
                     'table_source_truncations': sum(t['source_state'].get('truncated', False) for t in tables),
                     'table_unresolved_rows': sum(t['unresolved_address_rows'] for t in tables),
                     'table_rows': sum(t['rows_read'] for t in tables),
                     'reported_lost_sample_values': sorted(set(t['metadata'].get('lost_samples_as_reported') for t in tables)),
                     'availability_segment_counts': [[*key, value] for key, value in sorted(availability.items())],
                     'vmstat_delta_coverage': zero_metrics},
        'conditions': [{'id': c['id'], 'parameters': {key: value for key, value in c['parameters'].items()
                                                    if value is not None}} for c in conditions],
        'condition_parameter_scope': 'Null/unspecified fields omitted here only; matching uses every original printed field.',
        'os_columns': os_columns, 'os_rows': os_rows,
        'windows_ns': windows,
        'numa_page_range_columns': ['node_and_kernel_page_bytes', 'minimum_pages_as_reported',
                                    'maximum_pages_as_reported', 'window_id'],
        'symbol_columns': ['dso', 'symbol', 'symbol_truncated', 'unresolved_address'], 'symbols': symbols,
        'top_self_columns': ['symbol_id', 'overhead_percent', 'samples', 'tid', 'comm', 'source_line'],
        'profiles': profile_rows, 'issues': parsed['issues']}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('log', type=Path)
    parser.add_argument('--previous', nargs='+', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True, help='new file, never overwrite evidence')
    args = parser.parse_args(argv)
    previous = parse_logs(args.previous)
    parsed = parse_evidence(args.log, previous)
    output = compact_summary(parsed)
    output['issues'].extend(previous['parse_issues'])
    output['issues'].extend(previous['conflicts'])
    with args.output.open('x') as stream:
        json.dump(output, stream, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        stream.write('\n')
    print(json.dumps({'os_runs': len(parsed['os']), 'record_runs': len(parsed['profiles']),
                      'issues': len(output['issues']), 'output_bytes': args.output.stat().st_size}))
    return 2 if output['issues'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
