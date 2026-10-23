#!/usr/bin/env python3
"""Read returned terminal logs only; never connect to a host or rerun a load.

Run from any directory. Output defaults to stdout; --output writes a new report.
This script preserves original lines, per-metric windows, missing fields and
the distinction between old evidence reprints and new executions.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import statistics
import sys

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / 'tools/fbthrift-lab'))
import campaign_terminal_analysis as campaign
import focused_terminal_analysis as focused
import os_record_analysis as os_analysis
import poll_wire_terminal_analysis as poll_wire
import terminal_log_analysis as terminal


def phase(source):
    for name in ('before', 'after', 'retirement', 'functional'):
        if '/' + name + '/' in source or source.endswith('/' + name):
            return name
    if 'poll-budget-' in source:
        return 'old_D_reprint'
    if 'wire-before-' in source:
        return 'old_wire_before_reprint'
    return 'unknown'


def os_evidence(sources):
    contexts, metrics, windows = [], [], []
    window_index = {}
    names, units, statuses = [], [], []
    def intern(values, value):
        if value not in values:
            values.append(value)
        return values.index(value)
    def wid(window):
        key = tuple(window) if window else None
        if key not in window_index:
            window_index[key] = len(windows)
            windows.append(window)
        return window_index[key]
    for source_id, objects in enumerate(sources):
        for line, record in objects:
            if record.get('event') != 'os_run':
                continue
            for segment in record['segments']:
                decoded = os_analysis.decode_metrics(record, segment)
                context = len(contexts)
                devices = {}
                for kind in ('network', 'disks', 'irqs'):
                    original = segment[kind]
                    devices[kind] = {k: v for k, v in original.items() if k != 'records'}
                    retained = original.get('records', [])[:2] if kind == 'disks' else original.get('records', [])
                    devices[kind]['printed'] = [
                        {'name': d['name'], 'identity':
                         {k: v for k, v in d['identity'].items() if k != 'cpu_columns'},
                         'ranking_delta': d['ranking_delta']}
                        for d in retained]
                    if kind == 'disks':
                        devices[kind]['analysis_only_retains_top_disks'] = 2
                    # Network detail is also represented by host.net metric rows.
                    if kind == 'network':
                        continue
                    for device in retained:
                        for key, value in os_analysis.decode_metrics(record, device).items():
                            decoded[kind + '.' + device['name'] + '.' + key] = value
                contexts.append({'source_id': source_id, 'line': line,
                    'phase': phase(record['source']), 'run_id': record['run_id'],
                    'source_proc': record['source'], 'parameters': record['parameters'],
                    'identity': segment['identity'], 'samples': segment['samples'],
                    'availability': segment['availability'],
                    'read_errors': record['read_errors'], 'read_truncated': record['read_truncated'],
                    'omitted_snapshots': record['omitted_snapshots'],
                    'omitted_metric_observations': segment['omitted_metric_observations'],
                    'omitted_metric_observations_by_prefix': segment.get('omitted_metric_observations_by_prefix'),
                    'required_missing': [k for k in poll_wire.REQUIRED_OS if k not in decoded],
                    'devices': devices})
                for name, value in decoded.items():
                    if not (name in poll_wire.REQUIRED_OS or name in ('host.ctxt', 'host.intr', 'host.softirq',
                        'host.Tcp.InSegs', 'host.Tcp.OutSegs') or name.startswith(('host.cpu_ticks.',
                        'host.memory.', 'host.vmstat.', 'process.cpu.', 'process.status.',
                        'process.smaps_rollup.', 'disks.', 'irqs.'))):
                        continue
                    metrics.append([context, intern(names, name), intern(units, value['unit']),
                        intern(statuses, value['status']), wid(value['window']),
                        value.get('samples'), value.get('delta'), value.get('minimum'),
                        value.get('maximum'), value.get('first'), value.get('last')])
    return {'contexts': contexts, 'metric_names': names, 'units': units, 'statuses': statuses,
        'columns': ['context_id', 'name_id', 'unit_id', 'status_id', 'window_id',
        'samples', 'delta', 'minimum', 'maximum', 'first', 'last'], 'rows': metrics,
        'windows_ns': windows,
        'scope': 'Endpoint-local host/process observation windows, not RPC measurement windows. '
                 'Host/IRQ/net/disk counters include unrelated work. Top16 interface/IRQ projections '
                 'are not complete hardware accounting; virtual and physical traffic can overlap. '
                 'This analysis retains required OS fields, CPU/memory/VM, process CPU/status/smaps, '
                 'TCP segment totals, IRQ top16 and disk top2. Interface byte ranking is in context '
                 'devices.network; other printed fields remain in the source terminal logs.'}


def thread_evidence(parsed, before_end_line):
    columns = ['identity', 'tid', 'start_ticks', 'comm', 'identity_status', 'cpu_time_status',
        'cpu_seconds', 'user_cpu_seconds', 'system_cpu_seconds', 'scheduled_cpu_ns',
        'runqueue_wait_ns', 'timeslices', 'voluntary_ctxt_switches',
        'nonvoluntary_ctxt_switches', 'samples', 'schedstat_status']
    contexts, rows = [], []
    for condition in parsed['conditions']:
        for run in condition['runs']:
            first_line = min(x['line'] for x in run['source_refs'])
            campaign_name = 'before' if first_line < before_end_line else 'after'
            for role, data in run['roles'].items():
                context = len(contexts)
                contexts.append({'phase': campaign_name, 'condition_id': condition['id'],
                    'parameters': {k: v for k, v in condition['parameters'].items() if v is not None},
                    'metadata': run['metadata'], 'role': role, 'first_source_line': first_line,
                    'thread_population': campaign.first(data, 'thread_population'),
                    'proc': campaign.first(data, 'proc'), 'cpu_bounds': campaign.first(data, 'cpu_bounds'),
                    'poll_policy': campaign.first(data, 'poll_policy'),
                    'transport': campaign.first(data, 'transport'),
                    'source_lines': {k: campaign.source_line(data, k) for k in
                                     ('proc', 'cpu_bounds', 'thread_population', 'poll_policy', 'transport')}})
                for item in data.get('thread', []):
                    rows.append([context, item['source_refs'][0]['line'],
                                 *[item['values'].get(k) for k in columns]])
    return {'contexts': contexts, 'columns': ['context_id', 'source_line', *columns], 'rows': rows,
        'scope': 'CPU and schedstat/context-switch deltas over each thread first/last observation. '
                 'Do not normalize these as strict RPC-window costs or sum percentile latencies. '
                 'Control and app runs remain separate; all printed threads retained.'}


def profile_evidence(objects):
    events = {'profile_run', 'profile_capture', 'profile_decode', 'profile_thread_selection',
              'perf_table', 'perf_tid_share', 'perf_thread', 'perf_symbol'}
    rows = [{'source_line': line, **row} for line, row in objects if row.get('event') in events]
    return {'records': rows,
        'scope': '16 independent perf-record experiments, both endpoints; 99Hz cycles:P, '
                 '10-second profiler duration, dwarf8192, flat self/children summaries. '
                 'The terminal selects top4 TIDs and top3 symbols per table/TID. '
                 'Self is a fraction of sampled event weight, not process CPU utilization; '
                 'children overlap. Raw callchains are not exported by this print.'}


def old_reprint_check(old_path, new_objects):
    old, issues = campaign.terminal_objects(old_path)
    old_runs = {(r['source'], r['run_id']): (line, r) for line, r in old if r.get('event') == 'os_run'}
    rows = []
    for line, new in new_objects:
        if new.get('event') != 'os_run':
            continue
        old_line, prior = old_runs[(new['source'], new['run_id'])]
        for segment in new['segments']:
            before = next(s for s in prior['segments'] if s['identity'] == segment['identity'])
            a = os_analysis.decode_metrics(prior, before)
            b = os_analysis.decode_metrics(new, segment)
            changed = [name for name in a.keys() & b.keys() if a[name] != b[name]]
            rows.append({'old_line': old_line, 'new_line': line, 'run_id': new['run_id'],
                'role': segment['identity']['role'],
                'raw_read_bytes_equal': prior['read_bytes'] == new['read_bytes'],
                'raw_read_lines_equal': prior['read_lines'] == new['read_lines'],
                'old_omitted_observations': before['omitted_metric_observations'],
                'new_omitted_observations': segment['omitted_metric_observations'],
                'restored_required': [k for k in poll_wire.REQUIRED_OS if k not in a and k in b],
                'required_still_missing': [k for k in poll_wire.REQUIRED_OS if k not in b],
                'changed_common_metrics': changed,
                'top16_network_projection_removed_metrics': sum(k.startswith('host.net.') for k in a.keys()-b.keys()),
                'new_nonnetwork_metrics': sorted(k for k in b.keys()-a.keys() if not k.startswith('host.net.'))})
    return {'old_source': str(old_path.relative_to(ROOT)),
        'old_sha256': hashlib.sha256(old_path.read_bytes()).hexdigest(), 'parse_issues': issues,
        'rows': rows, 'scope': 'Saved old D/wire-before data reprinted; zero new experiments. '
            'Common metric values/windows compared by name after dictionary decoding.'}


def summarize(result):
    os = result['os']
    metrics = {}
    for row in os['rows']:
        ctx, name_id, unit_id, status_id, window_id, samples, delta, low, high, first, last = row
        metrics.setdefault(ctx, {})[os['metric_names'][name_id]] = {
            'status': os['statuses'][status_id], 'unit': os['units'][unit_id],
            'window': os['windows_ns'][window_id], 'samples': samples,
            'delta': delta, 'minimum': low, 'maximum': high}
    summaries = {}
    keys = ('host.memory.MemTotal', 'host.memory.MemAvailable', 'host.memory.MemFree',
        'host.memory.Hugetlb', 'host.vmstat.pgmajfault', 'host.vmstat.pswpin', 'host.vmstat.pswpout',
        'host.vmstat.pgscan_direct', 'host.vmstat.pgscan_kswapd', 'host.Tcp.RetransSegs',
        'host.TcpExt.TCPTimeouts', 'host.cpu_ticks.iowait', 'process.io.read_bytes', 'process.io.write_bytes')
    for campaign_name in sorted({c['phase'] for c in os['contexts']}):
        ids = [i for i, c in enumerate(os['contexts']) if c['phase'] == campaign_name]
        summary = {'segments': len(ids), 'runs': len({os['contexts'][i]['run_id'] for i in ids}),
            'boot_ids_by_role': {role: sorted({os['contexts'][i]['identity']['metadata_boot_id']
                for i in ids if os['contexts'][i]['identity']['role'] == role}) for role in ('server', 'client')},
            'required_missing_segments': sum(bool(os['contexts'][i]['required_missing']) for i in ids),
            'omitted_metric_observations': sum(os['contexts'][i]['omitted_metric_observations'] for i in ids),
            'metrics': {}}
        for key in keys:
            rows = [(i, metrics[i].get(key)) for i in ids]
            available = [(i, m) for i, m in rows if m is not None]
            vals = [m['delta'] if m['delta'] is not None else m['minimum'] for _, m in available]
            summary['metrics'][key] = {'available': len(available), 'missing': len(rows)-len(available),
                'statuses': dict(Counter(m['status'] for _, m in available)),
                'value_kind': 'delta_or_minimum_of_each_window', 'distribution': focused.distribution(vals),
                'nonzero_values': sum(bool(v) for v in vals),
                'contexts_with_max_value': [i for i, m in available if
                    (m['delta'] if m['delta'] is not None else m['minimum']) == max(vals)] if vals else []}
        summaries[campaign_name] = summary
    profile = result['profiles']['records']
    decodes = [r for r in profile if r['event'] == 'profile_decode']
    tables = [r for r in profile if r['event'] == 'perf_table']
    profile_summary = {'runs': sum(r['event'] == 'profile_run' for r in profile),
        'decode_statuses': dict(Counter(r['status'] for r in decodes)),
        'coverage_statuses': dict(Counter(r['thread_coverage']['status'] for r in decodes)),
        'decode_seconds': focused.distribution([r['elapsed_seconds'] for r in decodes]),
        'samples_per_endpoint': focused.distribution([r['thread_coverage']['sample_count'] for r in decodes]),
        'table_statuses': dict(Counter(r['status'] for r in tables)),
        'source_tables_truncated': sum(r['source_state']['truncated'] for r in tables),
        'tables_with_lost_samples': sum(bool(r['metadata'].get('lost_samples_as_reported')) for r in tables),
        'unprinted_tid_selections': sum(r['omitted_tids'] for r in profile if r['event'] == 'profile_thread_selection'),
        'unprinted_symbol_rows_across_tables': sum(r['omitted_symbols'] for r in profile if r['event'] == 'perf_thread')}
    threads = result['threads']
    tid_rows = [dict(zip(threads['columns'], row)) for row in threads['rows']]
    control_rows = [r for r in tid_rows if threads['contexts'][r['context_id']]['metadata']['plan'] == 'focus-diagnostic-control']
    top_waits = sorted(control_rows, key=lambda r: -(r['runqueue_wait_ns'] or 0))[:10]
    return {'os': summaries, 'profiles': profile_summary,
        'control_threads_top10_runqueue': top_waits,
        'scope': 'Distributions across endpoint windows describe observed ranges, not statistical '
                 'confidence or a workload-normalized mean. Thread waits are cumulative by TID.'}


def generate(main_path, reprint_path, old_path):
    all_objects, sources = [], []
    for path in (main_path, reprint_path):
        objects, issues = campaign.terminal_objects(path)
        all_objects.append(objects)
        sources.append({'path': str(path.relative_to(ROOT)), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'bytes': path.stat().st_size, 'lines': len(path.read_text().splitlines()),
            'parse_issues': issues, 'events': dict(Counter(r.get('event', 'plain_json') for _, r in objects))})
    main, reprint = all_objects
    before_end = next(n for n, r in main if r.get('event') == 'focused_end' and r['workflow'].endswith('/before'))
    parsed = terminal.parse_logs([str(main_path)])
    keep = {'identity_group', 'identity_end', 'focused_end', 'focused_plan', 'next_step_end',
            'next_step_section_end', 'retirement_end', 'overview_plan', 'overview_end', 'reporter_identity'}
    markers = [{'source_id': i, 'source_line': line, **row}
               for i, objects in enumerate(all_objects) for line, row in objects if row.get('event') in keep]
    pools = focused.pool_evidence(main)
    pools['source'] = sources[0]['path']
    pools['scope'] = ('Six newly executed process-pool churn runs, 5 rounds of 4 connections; '
        'pause0/20ms are distinct conditions, not repetitions. Each field retains its own '
        'snapshot window; client final observation may precede final connection shutdown.')
    result = {'schema_version': 1, 'sources': sources, 'markers': markers,
        'scope': 'Terminal evidence only; no target access or workload execution. '
                 'F2 before/after same new boot but not the old D/wire boot. '
                 'Execution completion, saved-evidence print success, and safe resource retirement are separate.',
        'tabular_parser_diagnostics': {'issues': parsed['parse_issues'], 'conflicts': parsed['conflicts'],
            'note': 'JSON-like line diagnostics at functional pretty-JSON blocks are not corrupted '
                    'performance rows; multiline terminal_objects reports actual JSON parse issues separately.'},
        'os': os_evidence(all_objects), 'threads': thread_evidence(parsed, before_end),
        'profiles': profile_evidence(main), 'retirement': pools,
        'old_reprint_comparison': old_reprint_check(old_path, reprint)}
    result['summary'] = summarize(result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    result = generate(ROOT / 'tmp_log/20261023/1400-013', ROOT / 'tmp_log/20261023/1405-014',
                      ROOT / 'tmp_log/20261023/1256-012')
    text = json.dumps(result, ensure_ascii=False, separators=(',', ':'), allow_nan=False) + '\n'
    if args.output:
        args.output.write_text(text)
    else:
        print(text, end='')


if __name__ == '__main__':
    main()
