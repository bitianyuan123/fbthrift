#!/usr/bin/env python3
"""Print saved system evidence as short JSONL rows for terminal copy/paste.

No output files, network, profiling or workload execution. Page boundaries are
whole conditions; a byte budget never silently drops rows within a condition.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True

from system_report import (CONDITION_FIELDS, COUNTERS, POLICY, PROCESS, RESOURCE,
                           grouped_runs, run_evidence)


BASE_COLUMNS = {
    'condition': CONDITION_FIELDS,
    'run': ('plan', 'run_id', 'status', 'transport_validation', 'urma_feature_validation', 'proc_parse_errors'),
    'rpc': ('window_index', 'window_status', 'success', 'elapsed_ns', 'successful_rpc_per_second',
            'latency_status', 'count', 'mean_ns', 'p99_ns', 'max_ns',
            'begin_ns', 'end_ns', 'error', 'timeout', 'cancelled', 'window_reason'),
    'cohort': ('window_index', 'attempt', 'success', 'error', 'timeout', 'cancelled', 'drain_ns'),
    'arrival': ('window_index', 'load_model', 'rate_rps', 'scheduled', 'dropped_inflight', 'dropped_generator_late'),
}
BOUND_COLUMNS = ('status', 'cpu_seconds_lower', 'cpu_seconds_upper',
                 'cpu_seconds_per_successful_rpc_lower', 'cpu_seconds_per_successful_rpc_upper',
                 'success_denominator', 'before_boundary_gap_ns', 'after_boundary_gap_ns',
                 'reason', 'cpu_counter_quantization_allowance_seconds')
THREAD_COLUMNS = ('identity', 'tid', 'start_ticks', 'comm', 'identity_status', 'cpu_time_status',
                  'cpu_seconds', 'user_cpu_seconds', 'system_cpu_seconds', 'scheduled_cpu_ns',
                  'runqueue_wait_ns', 'timeslices', 'voluntary_ctxt_switches', 'nonvoluntary_ctxt_switches',
                  'samples', 'coverage', 'schedstat_status')
SECTIONS = {
    'cpu': {'proc': PROCESS,
            'resource': ('window_index',) + RESOURCE,
            'cpu_bounds': ('window_index',) + BOUND_COLUMNS,
            'pmu_status': ('status', 'unrecognized_lines', 'omitted_events', 'source_truncated',
                           'instructions_per_cycle_reported_ratio'),
            'pmu': ('event', 'status', 'count_as_reported', 'unit', 'event_runtime_ns',
                    'running_percent', 'multiplexed')},
    'app': {'app_stage': ('population', 'record_index', 'stage', 'status', 'count', 'mean_ns', 'p99_ns', 'max_ns'),
            'app_population': ('population', 'records_total', 'omitted_records'),
            'app_coverage': ('population', 'record_index'),
            'app_resolution': ('population', 'record_index', 'input_resolution_ns')},
    'transport': {'transport': COUNTERS, 'poll_policy': POLICY,
                  'transport_population': ('records', 'available_records')},
    'threads': {'thread': THREAD_COLUMNS,
                'thread_population': ('observed_lifetimes', 'records_total', 'omitted_records',
                                      'records_limit', 'cpu_time_available_lifetimes')},
}
SCOPES = {
    'cpu': 'proc: sampled first/last lifetime; resource/cpu_bounds: existing analysis windows only. '
           'PMU counts are perf-reported, possibly scaled; never rescaled or divided by RPC totals. '
           'IPC is only the existing same-runtime/fraction ratio; not proof of event grouping.',
    'app': 'Inclusive sampled wall intervals can overlap; populations differ; do not add stages. '
           'Executor tasks are not RPCs; EventBase wall time is not CPU time. p99_ns is a bucket upper bound.',
    'transport': 'Connection lifetime including warmup/drain; no division by RPC totals. '
                 'n is contributing records per counter, not missing-as-zero. '
                 'poll_policy counts Core progress calls; outer poll_calls counts provider calls. '
                 'cq_event_calls is not hardware IRQ count; registration_calls is not SDK invocation count. '
                 'Timer fd counters charge one selected live connection once, not causal ownership: settime includes disarm; '
                 'read includes EINTR attempts; read_events counts successful reads; '
                 'due_continuations counts executed shared-owner userspace continuation batches, possibly zero callbacks, not kernel wakes; '
                 'dispatches includes callbacks from reads and continuations; '
                 'later destruction operations are outside summary, not a complete syscall trace.',
    'threads': 'TID+start_ticks identifies a sampled lifetime within this run/role. '
               'Descending sampled user+system CPU seconds; missing CPU components sort last. '
               'CPU seconds are not percentages/core counts; lifetime edges may be unsampled. '
               'Zero runqueue time may mean schedstats disabled.',
}


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def vector(mapping, columns):
    return [mapping.get(key) for key in columns]


def condition_rows(index, identity, entries, artifact_root, section, thread_limit):
    """Yield rows for one atomic page unit; all numeric fields come from analysis."""
    omissions = Counter()
    rows = []
    columns = {**BASE_COLUMNS, **SECTIONS[section]}
    rows.append({'event': 'condition', 'c': index,
                 'id': hashlib.sha256(identity.encode()).hexdigest()[:12],
                 'v': vector(entries[0][1]['parameters'], CONDITION_FIELDS),
                 'pairing_issues': sorted({item[2] for item in entries if item[2]})})
    for number, (plan, source, _) in enumerate(entries):
        evidence = run_evidence(artifact_root, plan, source,
                                'process' if section == 'threads' else section, thread_limit)
        base = {'c': index, 'r': number}
        rows.append({'event': 'run', **base, 'v': vector(evidence, columns['run'])})
        original_summaries = (source.get('roles') or {}).get('client', {}).get('summaries', [])
        for wi, summary in enumerate(evidence['windows']['records']):
            window, latency = summary['window'], summary['latency']
            original_summary = original_summaries[wi]
            original_window = original_summary.get('window', {})
            rows.append({'event': 'rpc', **base, 'side': 'client', 'v': [wi,
                window.get('status'), window.get('success'), window.get('elapsed_ns'),
                window.get('successful_rpc_per_second'), latency.get('status'),
                *vector(latency, ('count', 'mean_ns', 'p99_ns', 'max_ns')),
                *vector(original_window, ('begin_ns', 'end_ns', 'error', 'timeout', 'cancelled', 'reason'))]})
            for event in ('cohort', 'arrival'):
                rows.append({'event': event, **base, 'side': 'client',
                             'v': [wi, *vector(original_summary.get(event, {}), columns[event][1:])]})
        omissions['rpc_windows'] += evidence['windows']['omitted_records']
        if evidence['windows']['omitted_records'] or not evidence['windows']['records']:
            rows.append({'event': 'rpc_population', **base,
                         'total': evidence['windows']['records_total'],
                         'omitted': evidence['windows']['omitted_records']})
        for side, value in evidence['roles'].items():
            tag = {**base, 'side': side}
            def add(event, data, prefix=(), **extra):
                rows.append({'event': event, **tag, 'v': [*prefix, *vector(data, columns[event][len(prefix):])], **extra})
            if value.get('parse_error_count'):
                rows.append({'event': 'source_parse_errors', **tag, 'count': value['parse_error_count']})
            if section == 'cpu':
                add('proc', value['process'])
                for field, event in (('resource_windows', 'resource'), ('application_cpu_bounds', 'cpu_bounds')):
                    population = value[field]
                    omissions[field] += population['omitted_records']
                    for wi, item in enumerate(population['records']):
                        if event == 'cpu_bounds':
                            original = (source.get('application_window_cpu_bounds') or {}).get(side, [])[wi]
                            item = {**item, **{key: original[key] for key in
                                    ('reason', 'cpu_counter_quantization_allowance_seconds') if key in original}}
                        add(event, item, (wi,))
                    if population['omitted_records'] or not population['records']:
                        rows.append({'event': 'cpu_population', **tag, 'population': field,
                                     'total': population['records_total'], 'omitted': population['omitted_records']})
                if 'perf_stat' in value:
                    stat = value['perf_stat']
                    add('pmu_status', stat)
                    for event in stat.get('events', []):
                        add('pmu', event)
                    omissions['perf_events'] += stat.get('omitted_events', 0)
            elif section == 'threads':
                population = value['process']['threads']
                add('thread_population', population)
                for thread in population['records']:
                    add('thread', thread)
                omissions['threads'] += population['omitted_records']
            elif section == 'transport':
                population = value['transport']
                add('transport_population', population)
                for field, event in (('counters', 'transport'), ('poll_policy', 'poll_policy')):
                    counters = population[field]
                    rows.append({'event': event, **tag,
                                 'v': [counters.get(key, {}).get('sum') for key in columns[event]],
                                 'n': [counters.get(key, {}).get('records') for key in columns[event]]})
            else:
                application = value['application']
                rows.append({'event': 'app_samples', **tag, 'counts': application.get('sample_counts')})
                for population in ('processor', 'server_summaries', 'executor', 'eventbase', 'scheduler_coverage'):
                    observed = application[population]
                    add('app_population', observed, (population,))
                    omissions['app_records'] += observed['omitted_records']
                    for ri, item in enumerate(observed['records']):
                        if population in ('processor', 'server_summaries'):
                            histograms = item['stages']
                            omitted = item['omitted_stages']
                            omissions['app_stages'] += omitted
                            if omitted:
                                rows.append({'event': 'app_stages_omitted', **tag, 'population': population,
                                             'record_index': ri, 'omitted': omitted})
                        elif population == 'executor':
                            histograms = {key: item[key] for key in ('wait', 'run_wall')}
                        elif population == 'eventbase':
                            histograms = {key: item[key] for key in ('busy_wall', 'idle_wall')}
                            add('app_resolution', item, (population, ri))
                        else:
                            histograms = {}
                            add('app_coverage', {}, (population, ri), fields=item)
                        for name, histogram in histograms.items():
                            add('app_stage', histogram, (population, ri, name))
                        if 'coverage' in item:
                            add('app_coverage', {}, (population, ri), fields=item['coverage'])
                for name, histogram in application['request_samples'].items():
                    add('app_stage', histogram, ('request_samples', 0, name))
    return rows, omissions


def print_report(directory, artifact_root=None, section='cpu', offset=0, limit=8,
                 max_bytes=32768, thread_limit=16, output=print):
    directory = Path(directory).resolve()
    artifact_root = directory if artifact_root is None else Path(artifact_root).resolve()
    if (section not in SECTIONS or offset < 0 or not 1 <= limit <= 100
            or not 4096 <= max_bytes <= 1048576 or not 1 <= thread_limit <= 128):
        raise ValueError('invalid section/offset/limit/max-bytes/thread-limit')
    used, printed, total, errors, omissions = 0, 0, 0, [], Counter()
    stop_reason = None
    def emit(text):
        nonlocal used
        output(text)
        used += len(text.encode()) + 1
    try:
        workflow, groups, issues = grouped_runs(directory)
        identities = sorted(groups)
        total = len(identities)
        errors.extend({'plan': str(issue.get('plan'))[:120], 'reason': str(issue.get('reason'))[:240]}
                      for issue in issues)
        scope = {'event': 'scope', 'section': section, 'workflow_status': workflow.get('status'),
                 'conditions': total, 'offset': offset, 'limit': limit, 'thread_limit': thread_limit,
                 'columns': {**BASE_COLUMNS, **SECTIONS[section]},
                 'keys': {'c': 'original sorted condition index', 'r': 'run ordinal within condition',
                          'v': 'values in event columns; null means unavailable, not zero', 'side': 'process role'},
                 'units': 'Names ending _ns: nanoseconds; _seconds: seconds; RSS: bytes; PMU: its unit field. '
                          'QPS uses window successes; latency/cohort include initiated requests completed during drain. '
                          'Arrival drops are client-generator events. p99 is a bucket upper bound.',
                 'scope': SCOPES[section] + ' Saved evidence only; no measurement validity upgrade.'}
        scope_text = encode(scope)
        if len(scope_text.encode()) + 1 > max_bytes - 1024:
            stop_reason = 'scope_exceeds_budget'
        else:
            emit(scope_text)
            for index in range(offset, min(total, offset + limit)):
                try:
                    rows, row_omissions = condition_rows(index, identities[index], groups[identities[index]],
                                                         artifact_root, section, thread_limit)
                    texts = [encode(row) for row in rows]
                    length = sum(len(text.encode()) + 1 for text in texts)
                    if length > 1048576 or used + length > max_bytes - 1024:
                        stop_reason = 'next_complete_condition_exceeds_remaining_budget'
                        break
                    for text in texts:
                        emit(text)
                    printed += 1
                    omissions.update(row_omissions)
                except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
                    errors.append({'index': index, 'reason': type(error).__name__})
                    stop_reason = 'condition_read_error'
                    break
        if not total:
            errors.append({'reason': 'no_diagnostic_conditions'})
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        errors.append({'reason': 'workflow_read_' + type(error).__name__})
        stop_reason = 'workflow_read_error'
    next_offset = offset + printed
    end = {'event': 'end', 'conditions': total, 'printed_conditions': printed,
           'next_offset': next_offset if next_offset < total else None,
           'remaining_conditions': max(0, total - next_offset), 'errors': errors[:4],
           'error_count': len(errors), 'omitted_errors': max(0, len(errors) - 4),
           'omissions': dict(omissions), 'stop_reason': stop_reason,
           'max_bytes': max_bytes, 'bytes_before_end': used,
           'scope': 'Continue only at next_offset. No condition was partially printed. '
                    'Unavailable values are not zero; no workload or capture acceptance is changed.'}
    # Keep the reserved trailer bounded even if many bad plan names are long.
    while len(encode(end).encode()) + 1 > max_bytes - used and end['errors']:
        end['errors'].pop()
        end['omitted_errors'] += 1
    emit(encode(end))
    return 2 if errors or (stop_reason and not printed) else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--artifact-root', type=Path, help='original workflow containing results/; analysis stays in directory')
    parser.add_argument('--section', choices=tuple(SECTIONS), default='cpu')
    parser.add_argument('--offset', type=int, default=0)
    parser.add_argument('--limit', type=int, default=8, help='maximum complete conditions per page')
    parser.add_argument('--max-bytes', type=int, default=32768, help='stdout budget, 4096..1048576')
    parser.add_argument('--thread-limit', type=int, default=16, help='maximum sampled lifetimes per role/run, 1..128')
    args = parser.parse_args()
    try:
        return print_report(**vars(args))
    except ValueError as error:
        parser.error(str(error))


if __name__ == '__main__':
    raise SystemExit(main())
