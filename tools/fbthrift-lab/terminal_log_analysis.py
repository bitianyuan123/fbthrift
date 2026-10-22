#!/usr/bin/env python3
"""Decode saved terminal JSONL using its printed schemas; never run workloads.

Repeated terminal output is deduplicated by run and metric identity. Conflicting
values are retained and reported, never averaged into a new measurement.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import sys

sys.dont_write_bytecode = True
MAX_LINE_BYTES = 4 * 1024 * 1024
SYSTEM_SECTIONS = ('cpu', 'app', 'transport', 'threads')
IDENTITY_KEYS = {
    'rpc': ('window_index',), 'cohort': ('window_index',), 'arrival': ('window_index',),
    'resource': ('window_index',), 'cpu_bounds': ('window_index',), 'pmu': ('event',),
    'cpu_population': ('population',), 'app_stage': ('population', 'record_index', 'stage'),
    'app_population': ('population',), 'app_coverage': ('population', 'record_index'),
    'app_resolution': ('population', 'record_index'), 'thread': ('identity',),
}
ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def strict_loads(text):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('duplicate key')
            result[key] = value
        return result
    return json.loads(text, object_pairs_hook=unique,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError('nonfinite number')))


def parse_logs(paths):
    """Return evidence with source line references; arrays retain conflicting values."""
    sources, conditions, identities, issues, conflicts = [], {}, {}, [], []
    sections = {name: {'condition_ids': set(), 'runs': set(), 'end_records': []} for name in SYSTEM_SECTIONS}
    metrics, condition_ids, run_conditions = {}, {}, {}
    profile_runs = defaultdict(set)
    bpf_runs, bpf_rows = {}, {}
    repeated = 0
    for source_index, source_path in enumerate(paths):
        path = Path(source_path).resolve()
        counts = Counter()
        source = {'path': str(path), 'bytes': path.stat().st_size, 'sha256': None,
                  'lines': 0, 'json_like_parse_errors': [], 'oversized_lines': 0,
                  'next_step_ends': [], 'section_ends': []}
        sources.append(source)
        digest = hashlib.sha256()
        scope, local_conditions, local_runs, profile_mode = {}, {}, {}, None
        with path.open('rb') as stream:
            for lineno, raw in enumerate(stream, 1):
                source['lines'] = lineno
                digest.update(raw)
                if len(raw) > MAX_LINE_BYTES:
                    source['oversized_lines'] += 1
                    issues.append({'kind': 'oversized_line', 'source_index': source_index, 'line': lineno})
                    continue
                text = ANSI.sub('', raw.decode('utf-8', errors='replace')).strip()
                if not text.startswith('{'):
                    continue
                try:
                    row = strict_loads(text)
                except ValueError:
                    source['json_like_parse_errors'].append(lineno)
                    issues.append({'kind': 'malformed_json_like_line', 'source_index': source_index, 'line': lineno})
                    continue
                if not isinstance(row, dict) or not isinstance(row.get('event'), str):
                    continue
                event = row['event']
                counts[event] += 1
                ref = {'source_index': source_index, 'line': lineno}
                if event == 'identity_group':
                    key = canonical(row)
                    item = identities.setdefault(key, {'record': row, 'source_refs': []})
                    item['source_refs'].append(ref)
                if event == 'next_step_end':
                    source['next_step_ends'].append({**row, 'line': lineno})
                if event == 'next_step_section_end':
                    source['section_ends'].append({**row, 'line': lineno})
                if event == 'profile_scope':
                    profile_mode = row.get('mode')
                elif event == 'profile_run':
                    profile_runs[profile_mode].add(row.get('run_id'))
                    if profile_mode in ('bpf-syscalls', 'bpf-offcpu'):
                        key = (profile_mode, row.get('run_id'))
                        bpf_runs.setdefault(key, {'mode': profile_mode, 'run': row,
                                                  'source_refs': [], 'roles': {}})['source_refs'].append(ref)
                if (profile_mode in ('bpf-syscalls', 'bpf-offcpu') and row.get('role')
                        and event in ('profile_capture', 'profile_stderr', 'bpf_table',
                                      'profile_thread_selection', 'bpf_tid_counts', 'bpf_thread',
                                      'bpf_aggregate', 'bpf_histogram', 'bpf_bucket')):
                    key = (profile_mode, row.get('run_id'))
                    if key not in bpf_runs:
                        issues.append({'kind': 'missing_profile_run_context', 'event': event, **ref})
                    else:
                        value = {key: value for key, value in row.items() if key not in ('event', 'role', 'run_id')}
                        identity = (key, row['role'], event, canonical(value))
                        if identity in bpf_rows:
                            bpf_rows[identity]['source_refs'].append(ref)
                        else:
                            entry = {'values': value, 'source_refs': [ref]}
                            bpf_rows[identity] = entry
                            bpf_runs[key]['roles'].setdefault(row['role'], {}).setdefault(event, []).append(entry)
                if event == 'scope':
                    scope = row if row.get('section') in SYSTEM_SECTIONS else {}
                    # A new page must carry condition/run context, never inherit a partial page.
                    local_conditions, local_runs = {}, {}
                    continue
                section = scope.get('section')
                if not section:
                    continue
                ref['section'] = section
                if event == 'end':
                    sections[section]['end_records'].append({'record': row, 'source_ref': ref})
                    continue
                if event not in scope.get('columns', {}) and 'c' not in row:
                    continue
                if 'v' in row:
                    columns = scope.get('columns', {}).get(event)
                    if (not isinstance(columns, list) or not isinstance(row['v'], list)
                            or len(columns) != len(row['v']) or len(set(columns)) != len(columns)):
                        issues.append({'kind': 'schema_or_vector_mismatch', 'event': event, **ref})
                        continue
                    values = dict(zip(columns, row['v']))
                else:
                    values = {}
                if event == 'condition':
                    key = canonical(values)
                    ident = row.get('id')
                    if ident in condition_ids and condition_ids[ident] != key:
                        conflicts.append({'kind': 'condition_id_parameters_changed', 'id': ident, **ref})
                    condition_ids[ident] = key
                    condition = conditions.setdefault(key, {'id': ident, 'parameters': values,
                        'pairing_issues': [], 'source_refs': [], 'runs': {}})
                    condition['source_refs'].append(ref)
                    condition['pairing_issues'] = sorted(set(condition['pairing_issues'] + row.get('pairing_issues', [])))
                    local_conditions[row['c']] = key
                    sections[section]['condition_ids'].add(key)
                    continue
                if row.get('c') not in local_conditions:
                    if 'c' in row:
                        issues.append({'kind': 'missing_condition_context', 'event': event, **ref})
                    continue
                condition_key = local_conditions[row['c']]
                condition = conditions[condition_key]
                if event == 'run':
                    run_key = (values.get('plan'), values.get('run_id'))
                    if run_key in run_conditions and run_conditions[run_key] != condition_key:
                        conflicts.append({'kind': 'run_parameters_changed', 'run': list(run_key), **ref})
                    run_conditions[run_key] = condition_key
                    run = condition['runs'].setdefault(run_key, {'metadata': values, 'source_refs': [],
                                                                'roles': {}, 'events': {}})
                    if run['metadata'] != values:
                        conflicts.append({'kind': 'run_metadata_changed', 'run': list(run_key),
                                          'previous': run['metadata'], 'new': values, **ref})
                    run['source_refs'].append(ref)
                    local_runs[(row['c'], row['r'])] = run_key
                    sections[section]['runs'].add(run_key)
                    continue
                run_key = local_runs.get((row.get('c'), row.get('r')))
                if run_key is None:
                    issues.append({'kind': 'missing_run_context', 'event': event, **ref})
                    continue
                run = condition['runs'][run_key]
                extra = {key: value for key, value in row.items()
                         if key not in ('event', 'c', 'r', 'v', 'side')}
                payload = {'values': values, 'extra': extra}
                identity = {**extra, **values}
                metric_key = (condition_key, run_key, row.get('side'), event,
                              canonical([identity.get(key) for key in IDENTITY_KEYS.get(event, ())]))
                variants = metrics.setdefault(metric_key, {})
                encoded = canonical(payload)
                if encoded in variants:
                    variants[encoded]['source_refs'].append(ref)
                    repeated += 1
                    continue
                entry = {**payload, 'source_refs': [ref]}
                if variants:
                    conflicts.append({'kind': 'metric_values_changed', 'condition_id': condition['id'],
                                      'run': list(run_key), 'role': row.get('side'), 'event': event, **ref})
                variants[encoded] = entry
                target = run['roles'].setdefault(row['side'], {}) if row.get('side') else run['events']
                target.setdefault(event, []).append(entry)
        source['sha256'] = digest.hexdigest()
        source['event_counts'] = dict(counts)
    section_summary = {}
    for name, value in sections.items():
        section_summary[name] = {
            'unique_conditions': len(value['condition_ids']), 'unique_runs': len(value['runs']),
            'page_end_records': value['end_records'],
            'terminal_cursor_reached_end': any(x['record'].get('next_offset') is None
                                               for x in value['end_records']),
            'reported_error_count': sum(x['record'].get('error_count', 0) for x in value['end_records']),
        }
    result_conditions = []
    for key in sorted(conditions):
        condition = conditions[key]
        condition['runs'] = [condition['runs'][key] for key in sorted(condition['runs'])]
        result_conditions.append(condition)
    os_events = sum(count for source in sources for event, count in source['event_counts'].items()
                    if event.startswith('os_'))
    return {'schema_version': 1, 'sources': sources,
            'scope': 'Saved terminal evidence. Duplicate printing is not a repeat experiment; '
                     'source HEAD is not compiled binary identity; missing fields remain missing.',
            'coverage': {'system_sections': section_summary, 'system_conditions': len(conditions),
                         'system_runs': len(run_conditions), 'deduplicated_metric_rows': repeated,
                         'profile_unique_runs': {str(mode): len(runs) for mode, runs in profile_runs.items()},
                         'os_event_rows': os_events,
                         'os_status': 'returned' if os_events else 'not_returned_in_supplied_logs'},
            'identity_groups': list(identities.values()), 'parse_issues': issues, 'conflicts': conflicts,
            'conditions': result_conditions, 'bpf_runs': list(bpf_runs.values())}


def values(container, name):
    return [row['values'] for row in container.get(name, [])]


def run_summary(run):
    rpc = values(run['roles'].get('client', {}), 'rpc')
    result = {'metadata': run['metadata'], 'rpc_windows': rpc, 'source_refs': run['source_refs'], 'roles': {}}
    for role, events in run['roles'].items():
        threads = values(events, 'thread')
        threads.sort(key=lambda row: -(row.get('cpu_seconds') if row.get('cpu_seconds') is not None else -1))
        result['roles'][role] = {
            name: values(events, name) for name in ('proc', 'resource', 'cpu_bounds', 'pmu_status', 'pmu',
                                                   'thread_population', 'transport', 'poll_policy')}
        result['roles'][role]['top_threads_by_sampled_cpu'] = threads[:4]
        result['roles'][role]['app_stages'] = [row for row in values(events, 'app_stage')
                                               if row.get('count') is not None and row['count'] > 0]
    return result


def focused_analysis(parsed):
    """Select explicit load groups; keep control/app/stat measurements separate."""
    groups = defaultdict(list)
    for condition in parsed['conditions']:
        p = condition['parameters']
        tags = []
        if p.get('method') == 'serialize_cpu':
            if p.get('payload_bytes') == 2097152 and p.get('inflight') == 1 and p.get('connections') == 1:
                tags.append('large_2mib_c1_k1')
            if p.get('payload_bytes') == 65536 and p.get('inflight') == 4 and p.get('connections') == 1:
                tags.append('64kib_c4_k1_transport_and_polling')
            if p.get('payload_bytes') == 64 and p.get('inflight') in (16, 64):
                tags.append('64b_connection_and_concurrency')
            if p.get('payload_bytes') == 64 and p.get('inflight') == 1 and p.get('connections') == 1:
                tags.append('64b_c1_k1_polling')
        for tag in tags:
            groups[tag].append({'condition_id': condition['id'], 'parameters': p,
                                'runs': [run_summary(run) for run in condition['runs']]})
    return {'method': 'Explicit groups, no averages across runs/layers; compare printed condition fields. '
                      'Unprinted dimensions require source plan verification. p99 and Children are never added.',
            'cpu_scope': 'proc/thread CPU spans sampled lifetime and may include warmup/drain. '
                         'Client resource is an approximate application window with printed boundary offsets. '
                         'CPU bounds may lack upper bounds. PMU window is separate; no PMU/RPC division.',
            'os_scope': 'Only printed proc CPU/fault/RSS/thread metrics are available when os events are absent; '
                        'no NUMA, PSI, disk, network or IRQ conclusions are inferred.',
            'groups': dict(groups)}


def compact_summary(parsed):
    """Numerical rows for charts, without repeating terminal provenance per metric."""
    conditions = []
    for condition in parsed['conditions']:
        grouped = defaultdict(list)
        for run in condition['runs']:
            grouped[run['metadata']['plan']].append(run_summary(run))
        conditions.append({'condition_id': condition['id'], 'parameters': condition['parameters'],
                           'layers': {plan: runs[0] for plan, runs in grouped.items() if len(runs) == 1},
                           'repeated_layer_runs': {plan: runs for plan, runs in grouped.items() if len(runs) > 1}})
    bpf = []
    endpoint_statuses = Counter()
    for run in parsed.get('bpf_runs', []):
        parameters = run['run']['parameters']
        matches = [c['condition_id'] for c in conditions
                   if all(parameters.get(key) == value for key, value in c['parameters'].items())]
        item = {'mode': run['mode'], 'run_id': run['run']['run_id'], 'parameters': parameters,
                'condition_ids_matching_printed_fields': matches, 'saved_run_status': run['run'].get('status'),
                'configured_timing': run['run'].get('configured_timing'),
                'profile_options': run['run'].get('profile_options'), 'roles': {}}
        for role, events in run['roles'].items():
            capture = values(events, 'profile_capture')
            table = values(events, 'bpf_table')
            endpoint_statuses[(role, capture[0].get('status') if capture else 'missing',
                               table[0].get('status') if table else 'missing')] += 1
            aggregates = values(events, 'bpf_aggregate')
            calls = Counter()
            for aggregate in aggregates:
                if aggregate.get('kind') == 'syscall' and 'calls' in aggregate:
                    calls[aggregate['syscall_id']] += aggregate['calls']
            item['roles'][role] = {'capture': capture, 'table': table,
                'thread_selection': values(events, 'profile_thread_selection'),
                'all_tid_counts': values(events, 'bpf_tid_counts'),
                'displayed_threads': values(events, 'bpf_thread'),
                'displayed_aggregates': aggregates, 'displayed_buckets': values(events, 'bpf_bucket'),
                'displayed_calls_by_syscall': dict(calls),
                'scope': 'Displayed top aggregates only; omitted syscall calls are unknown, not zero. '
                         'Histograms preserve microsecond buckets, not exact total duration. '
                         'Offcpu and runqueue remain separate; missing client capture is not zero wait.'}
        bpf.append(item)
    return {'sources': [{'path': s['path'], 'sha256': s['sha256']} for s in parsed['sources']],
            'coverage': {key: value for key, value in parsed['coverage'].items() if key != 'system_sections'},
            'identity_groups': parsed['identity_groups'], 'conditions': conditions, 'bpf_runs': bpf,
            'bpf_endpoint_statuses': [{'role': key[0], 'capture': key[1], 'table': key[2], 'count': count}
                                     for key, count in sorted(endpoint_statuses.items())],
            'scope': 'One run per printed condition/layer; no cross-layer averaging. '
                     'Control is the unprofiled reference. Client resource windows are approximate; '
                     'proc and thread CPU spans can include warmup/drain. Source HEAD is not compiled identity.'}


def key_metrics(parsed):
    """Small chart input; retain distinct run IDs and status beside every number."""
    output = {'sources': [{'path': s['path'], 'sha256': s['sha256']} for s in parsed['sources']],
              'scope': 'No averages across runs or collection layers. proc CPU/faults/RSS cover sampled '
                       'lifetime; client resource cost is approximate application-window CPU/RPC. '
                       'P99 is a histogram bucket upper bound. BPF counts refer to independent profiler windows; '
                       'do not divide them by another run RPC count. Unprinted syscalls and absent client capture are unknown.',
              'os_status': parsed['coverage']['os_status'], 'conditions': [], 'bpf': []}
    for condition in parsed['conditions']:
        entry = {'id': condition['id'], 'parameters': condition['parameters'], 'runs': []}
        for run in condition['runs']:
            row = {**run['metadata'], 'rpc': [], 'roles': {}}
            for rpc in values(run['roles'].get('client', {}), 'rpc'):
                row['rpc'].append({key: rpc.get(key) for key in (
                    'window_status', 'successful_rpc_per_second', 'mean_ns', 'p99_ns',
                    'success', 'error', 'timeout', 'cancelled', 'elapsed_ns')})
            for role, events in run['roles'].items():
                stages = [{key: s.get(key) for key in ('population', 'stage', 'count', 'mean_ns', 'p99_ns')}
                          for s in values(events, 'app_stage') if s.get('count') and s.get('mean_ns') is not None]
                threads = sorted(values(events, 'thread'), key=lambda t: -(t.get('cpu_seconds') or 0))[:2]
                row['roles'][role] = {
                    'proc': values(events, 'proc'),
                    'resource': [{key: r.get(key) for key in ('status', 'normalization_status',
                                 'cpu_seconds_per_successful_rpc', 'minor_faults', 'major_faults',
                                 'begin_offset_from_application_window_ns', 'end_offset_from_application_window_ns')}
                                 for r in values(events, 'resource')],
                    'cpu_bound_status': [b.get('status') for b in values(events, 'cpu_bounds')],
                    'top_threads': [{key: t.get(key) for key in ('tid', 'comm', 'cpu_seconds',
                                    'user_cpu_seconds', 'system_cpu_seconds', 'runqueue_wait_ns')}
                                    for t in threads],
                    'app_stages': stages,
                    'pmu': [{key: e.get(key) for key in ('event', 'status', 'count_as_reported', 'unit',
                                                       'event_runtime_ns', 'running_percent')}
                            for e in values(events, 'pmu')],
                }
            entry['runs'].append(row)
        output['conditions'].append(entry)
    for run in parsed.get('bpf_runs', []):
        params = run['run']['parameters']
        matches = [c['id'] for c in parsed['conditions']
                   if all(params.get(key) == value for key, value in c['parameters'].items())]
        row = {'mode': run['mode'], 'run_id': run['run']['run_id'], 'condition_ids': matches,
               'saved_run_status': run['run'].get('status'), 'roles': {}}
        for role, events in run['roles'].items():
            counts, calls, buckets = Counter(), Counter(), defaultdict(Counter)
            for tid in values(events, 'bpf_tid_counts'):
                for name in ('calls', 'wall_us_samples', 'offcpu_us_samples', 'runqueue_us_samples'):
                    if name in tid:
                        counts[name] += tid[name]
            for agg in values(events, 'bpf_aggregate'):
                if 'syscall_id' in agg and 'calls' in agg:
                    calls[agg['syscall_id']] += agg['calls']
            for bucket in values(events, 'bpf_bucket'):
                if bucket.get('map') in ('offcpu_us', 'runqueue_us'):
                    buckets[bucket['map']][bucket['bucket']] += bucket['count']
            row['roles'][role] = {
                'capture': [r.get('status') for r in values(events, 'profile_capture')],
                'table': [r.get('status') for r in values(events, 'bpf_table')],
                'all_tid_sample_counts': dict(counts),
                'displayed_syscall_counts': {str(key): calls.get(key) for key in (22, 29, 98, 86)},
                'displayed_histogram_bucket_counts_us': {key: dict(value) for key, value in buckets.items()},
                'histogram_scope': 'Pooled displayed TIDs/states only; original per-TID/state buckets remain in full analysis. '
                                   'Integer microsecond [0] is not proof of exactly zero elapsed time.'}
        output['bpf'].append(row)
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('logs', nargs='+', type=Path)
    parser.add_argument('--output', required=True, type=Path, help='new output file; existing files are refused')
    parser.add_argument('--summary-output', type=Path, help='optional new compact numerical summary for charts')
    parser.add_argument('--metrics-output', type=Path, help='optional new small chart metrics file')
    args = parser.parse_args(argv)
    result = parse_logs(args.logs)
    result['focused_analysis'] = focused_analysis(result)
    with args.output.open('x') as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')
    if args.summary_output:
        with args.summary_output.open('x') as stream:
            json.dump(compact_summary(result), stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write('\n')
    if args.metrics_output:
        with args.metrics_output.open('x') as stream:
            json.dump(key_metrics(result), stream, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
            stream.write('\n')
    print(json.dumps({'output': str(args.output), 'conditions': result['coverage']['system_conditions'],
                      'runs': result['coverage']['system_runs'], 'parse_issues': len(result['parse_issues']),
                      'conflicts': len(result['conflicts'])}))
    return 2 if result['parse_issues'] or result['conflicts'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
