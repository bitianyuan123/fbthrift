#!/usr/bin/env python3
"""Page through saved global application, process, transport and perf evidence.

Read-only: this consumes one workflow's analysis files and perf-stat text from
that workflow or an explicitly supplied artifact root. It does not run profilers,
connect to hosts, write files, or decide hardware PASS.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path
import sys

sys.dont_write_bytecode = True

from overview_report import CONDITION_FIELDS, canonical, local_path, pairing_identity
from profile_report import perf_stat

SUITES = ('diagnostic-control', 'app', 'perf-stat')
COUNTERS = ('app_tx_bytes', 'app_rx_bytes', 'post_calls', 'send_wrs', 'receive_posts',
            'send_cqes', 'receive_cqes', 'poll_calls', 'empty_polls', 'cq_arm_calls',
            'cq_event_calls', 'rx_release_wakeups', 'rx_scan_steps', 'release_drain_calls',
            'protocol_errors', 'uncertain_posts', 'copied_tx_bytes', 'copied_rx_bytes',
            'pool_misses', 'write_successes', 'write_errors', 'registration_calls',
            'batch_posts', 'receive_batch_posts', 'signaled_wrs', 'write_wrs', 'read_wrs',
            'control_wrs', 'write_bytes', 'read_bytes', 'remote_credit_stalls',
            'poll_timer_wake_count', 'poll_timer_wake_late_ns')
POLICY = ('turns', 'poll_calls', 'empty_polls', 'completions', 'active_poll_calls',
          'idle_poll_calls', 'yields', 'time_budget_yields', 'count_budget_yields',
          'timer_waits', 'requested_timer_ns', 'arms', 'event_waits', 'wakeups',
          'cq_wakeups', 'timer_wakeups', 'local_wakeups', 'release_wakeups')
RESOURCE = ('status', 'normalization_status', 'user_cpu_ns', 'system_cpu_ns',
            'cpu_seconds_per_successful_rpc', 'voluntary_context_switches',
            'involuntary_context_switches', 'minor_faults', 'major_faults',
            'begin_offset_from_application_window_ns', 'end_offset_from_application_window_ns',
            'begin_monotonic_ns', 'begin_read_end_ns', 'end_monotonic_ns', 'end_read_end_ns')
PROCESS = ('status', 'elapsed_seconds', 'average_cpu_cores', 'user_cpu_seconds',
           'system_cpu_seconds', 'minor_faults', 'major_faults', 'rss_peak_sampled_bytes', 'window')
THREAD = ('user_cpu_seconds', 'system_cpu_seconds', 'scheduled_cpu_ns', 'runqueue_wait_ns',
          'timeslices', 'voluntary_ctxt_switches', 'nonvoluntary_ctxt_switches')


def numeric(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def pick(value, keys):
    return {key: value[key] for key in keys if key in value}


def load(path):
    # Bound memory consumption on accidental or corrupt files. Normal saved
    # analysis is much smaller; a larger file remains available on the host.
    if path.stat().st_size > 512 * 1024 * 1024:
        raise ValueError('analysis object exceeds 512 MiB read limit')
    with path.open() as stream:
        value = json.load(stream)
    if not isinstance(value, dict):
        raise ValueError('object required')
    return value


def compact_histogram(value):
    return pick(value, ('status', 'count', 'mean_ns', 'p99_ns', 'max_ns'))


def bounded_list(values, transform, limit=8):
    return {'records': [transform(value) for value in values[:limit]],
            'records_total': len(values), 'omitted_records': max(0, len(values) - limit)}


def stages(value):
    keys = sorted(value)
    return {'stages': {key: compact_histogram(value[key]) for key in keys[:24]},
            'omitted_stages': max(0, len(keys) - 24)}


def app_evidence(role):
    profile = role.get('application_profiles') or {}
    result = {'sample_counts': profile.get('sample_counts'),
              'scope': 'sampled inclusive lifetime wall time; populations differ; do not sum stages'}
    for key in ('processor', 'server_summaries'):
        values = role.get(key, []) if key == 'server_summaries' else profile.get(key, [])
        result[key] = bounded_list(values, lambda v: {
            **stages(v.get('stages', {})),
            'coverage': pick(v.get('raw_summary', {}),
                             ('sample_every', 'profile_every', 'samples_dropped',
                              'records_dropped', 'sampled_contexts', 'context_pool_misses',
                              'contexts_live', 'invalid_timestamps'))})
    result['executor'] = bounded_list(profile.get('executor', []), lambda v: {
        'wait': compact_histogram(v.get('wait', {})),
        'run_wall': compact_histogram(v.get('run_wall', {})),
        'coverage': pick(v.get('raw_summary', {}), ('sample_every', 'cpu_observer_installed',
                                                   'tasks_processed', 'tasks_sampled', 'records_dropped'))})
    result['eventbase'] = bounded_list(profile.get('eventbase', []), lambda v: {
        'busy_wall': compact_histogram(v.get('busy_wall', {})),
        'idle_wall': compact_histogram(v.get('idle_wall', {})),
        'input_resolution_ns': v.get('input_resolution_ns')})
    result['request_samples'] = {key: compact_histogram(value)
                                 for key, value in (role.get('request_samples') or {}).items()
                                 if isinstance(value, dict)}
    result['scheduler_coverage'] = bounded_list(profile.get('scheduler_coverage', []),
        lambda v: pick(v, ('resource_pool_mode', 'executors_detected', 'executor_observers_installed',
                           'executors_with_tasks', 'tasks_processed', 'tasks_sampled',
                           'resource_pools_without_executor', 'missing_resource_pool_entries')))
    return result


def sums(records, keys):
    # An absent field remains absent; partial coverage is reported per field.
    output = {}
    for key in keys:
        values = [r[key] for r in records if numeric(r.get(key)) and r[key] >= 0]
        if values:
            output[key] = {'sum': sum(values), 'records': len(values)}
    return output


def transport_evidence(role):
    records = [v.get('raw_summary', {}) for v in
               (role.get('application_profiles') or {}).get('transport', [])]
    return {'records': len(records),
            'available_records': dict(Counter(str(r.get('available', 'missing')) for r in records)),
            'counters': sums(records, COUNTERS),
            'poll_policy': sums([r.get('poll_policy', {}) for r in records], POLICY),
            'scope': 'connection lifetime including warmup/drain; not divided by window RPCs; '
                     'poll_policy counts Core calls, outer poll_calls counts provider calls; '
                     'per-connection peak arenas and shared pool memory are not summed'}


def process_evidence(process):
    result = pick(process, PROCESS)
    threads = list((process.get('threads') or {}).values())
    result['threads'] = {'observed_lifetimes': len(threads), 'counters': sums(threads, THREAD),
                         'scope': 'sampled first/last thread observations; missing lifetime edges excluded; '
                                  'zero runqueue wait may mean kernel schedstats disabled'}
    return result


def stat_evidence(path):
    if not path.is_file():
        return {'status': 'missing', 'source': str(path)}
    with path.open('rb') as stream:
        data, extra = stream.read(1024 * 1024), stream.read(1)
    value = perf_stat(data.decode(errors='replace'))
    value['source'] = str(path)
    value['source_truncated'] = bool(extra)
    if extra:
        value['status'] = 'incomplete'
    cycles = [v for v in value['events'] if v['event'] == 'cycles']
    instructions = [v for v in value['events'] if v['event'] == 'instructions']
    ipc = None
    # Only display the reported-count ratio when both observations have the
    # same nonzero PMU runtime and running fraction. This is not proof of event
    # grouping, no-multiplexing, or exact alignment with the application window.
    if len(cycles) == len(instructions) == 1 and not extra:
        c, i = cycles[0], instructions[0]
        if (c['status'] == i['status'] == 'numeric' and c['unit'] == i['unit'] == ''
                and c['count_as_reported'] > 0
                and (c['event_runtime_ns'] or 0) > 0 and (c['running_percent'] or 0) > 0
                and c['event_runtime_ns'] == i['event_runtime_ns']
                and c['running_percent'] == i['running_percent']):
            ipc = i['count_as_reported'] / c['count_as_reported']
    value['instructions_per_cycle_reported_ratio'] = ipc
    value['ratio_scope'] = 'same reported runtime/fraction only; verify grouping and multiplexing; tool window'
    return value


def run_evidence(root, plan, run, section):
    roles = {}
    for side in ('client', 'server'):
        source = (run.get('roles') or {}).get(side, {})
        value = {'parse_error_count': len(source.get('parse_errors') or [])}
        if section in ('all', 'app'):
            value['application'] = app_evidence(source)
        if section in ('all', 'cpu'):
            value['resource_windows'] = bounded_list(source.get('summaries', []),
                lambda s: pick(s.get('resource_window', {}), RESOURCE))
            value['application_cpu_bounds'] = bounded_list(
                (run.get('application_window_cpu_bounds') or {}).get(side, []),
                lambda v: pick(v, ('status', 'cpu_seconds_lower', 'cpu_seconds_upper',
                    'cpu_seconds_per_successful_rpc_lower', 'cpu_seconds_per_successful_rpc_upper',
                    'success_denominator', 'before_boundary_gap_ns', 'after_boundary_gap_ns')))
            if plan == 'v2-perf-stat' or run.get('comparison_parameters', {}).get(
                    'measurement_profile', {}).get('layer') == 'perf-stat':
                ident = str(run.get('run_id', ''))
                if '/' in ident or ident in ('', '.', '..'):
                    raise ValueError('invalid run id')
                value['perf_stat'] = stat_evidence(local_path(
                    root, 'results/' + plan + '/' + ident + '/' + side + '/' + side + '.perf-stat.txt'))
        if section in ('all', 'process', 'cpu'):
            value['process'] = process_evidence((run.get('processes') or {}).get(side, {}))
        if section in ('all', 'transport'):
            value['transport'] = transport_evidence(source)
        roles[side] = value
    client = (run.get('roles') or {}).get('client', {})
    return {'plan': plan, 'run_id': run.get('run_id'), 'status': run.get('status'),
            'transport_validation': run.get('transport_validation', {}).get('status'),
            'urma_feature_validation': run.get('urma_feature_validation', {}).get('status'),
            'proc_parse_errors': len(run.get('proc_parse_errors') or []),
            'windows': bounded_list(client.get('summaries', []), lambda s: {
                'window': pick(s.get('window', {}), ('status', 'success', 'elapsed_ns', 'successful_rpc_per_second')),
                'latency': compact_histogram(s.get('success_latency', {}))}),
            'roles': roles}


def grouped_runs(root):
    workflow = load(local_path(root, 'workflow-index.json'))
    if workflow.get('schema_version') != 1 or not isinstance(workflow.get('plans'), list):
        raise ValueError('unknown workflow schema')
    groups, issues, seen = defaultdict(list), [], set()
    for entry in workflow['plans']:
        if not isinstance(entry, dict):
            raise ValueError('plan must be an object')
        if not entry.get('selected') or entry.get('suite') not in SUITES:
            continue
        plan = entry.get('id')
        if not isinstance(plan, str) or '/' in plan or plan in ('', '.', '..'):
            raise ValueError('invalid plan id')
        path = local_path(root, 'analysis/' + plan + '.json')
        try:
            data = load(path)
            if data.get('schema_version') != 1 or not isinstance(data.get('runs'), list):
                raise ValueError('unknown analysis schema')
            for run in data['runs']:
                if (not isinstance(run, dict) or run.get('schema_version') != 1
                        or not isinstance(run.get('run_id'), str)
                        or not isinstance(run.get('parameters'), dict)
                        or not isinstance(run.get('roles'), dict)):
                    raise ValueError('unknown analysis run schema')
                signature = run.get('comparison_parameters', {}).get('measurement_profile', {})
                expected = 'baseline' if entry['suite'] == 'diagnostic-control' else entry['suite']
                if signature.get('layer') != expected:
                    issues.append({'plan': plan, 'reason': 'suite_measurement_layer_mismatch'}); continue
                unique = (plan, run.get('run_id'))
                if unique in seen:
                    issues.append({'plan': plan, 'reason': 'duplicate_run_id'}); continue
                seen.add(unique)
                identity, issue = pairing_identity(run)
                if issue:
                    identity = canonical({'unpaired_plan': plan, 'unpaired_run': run.get('run_id')})
                groups[identity].append((plan, run, issue))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            issues.append({'plan': plan, 'reason': type(error).__name__})
    return workflow, groups, issues


def print_report(root, offset=0, limit=2, max_bytes=65536, section='all', output=print,
                 artifact_root=None):
    root = root.resolve()
    # Offline reanalysis writes fresh analysis without copying the raw results.
    # Only an explicit caller option changes the raw root; never follow paths
    # embedded in workflow metadata or individual analysis records.
    artifact_root = root if artifact_root is None else Path(artifact_root).resolve()
    used, printed, errors = 0, 0, []
    def emit(value):
        nonlocal used
        text = json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        size = len(text.encode()) + 1
        if used + size > max_bytes - 1024:
            return False
        output(text); used += size; return True
    try:
        workflow, groups, issues = grouped_runs(root)
        identities = sorted(groups)
        emit({'event': 'system_scope', 'workflow': str(root), 'workflow_status': workflow.get('status'),
              'artifact_root': str(artifact_root),
              'section': section, 'offset': offset, 'conditions': len(identities),
              'scope': 'read-only saved numeric evidence; no hardware PASS or causal claim; '
                       'ns stage intervals may overlap; perf/proc/transport windows differ from RPC window; '
                       'no source code, commands, environment, network or file writes',
              'not_reported': ['host-global network/IRQ/IO deltas', 'device port counters',
                               'unimplemented cold-stage durations', 'perf-record stacks and BPF aggregates']})
        for identity in identities[offset:offset + limit]:
            runs = groups[identity]
            try:
                record = {'event': 'system_condition', 'index': offset + printed,
                          'condition_id': hashlib.sha256(identity.encode()).hexdigest()[:12],
                          'business': pick(runs[0][1].get('parameters', {}), CONDITION_FIELDS),
                          'actual_memory': json.loads(identity).get('observed_arena_memory'),
                          'pairing_issues': sorted({v[2] for v in runs if v[2]}),
                          'runs': [run_evidence(artifact_root, plan, run, section)
                                   for plan, run, _ in runs]}
                if not emit(record):
                    errors.append('condition_exceeds_remaining_stdout_budget; choose section or increase max-bytes')
                    break
                printed += 1
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
                errors.append('condition_read_' + type(error).__name__)
                break
        total = len(identities)
        errors.extend('analysis_' + item['reason'] for item in issues)
        if not total:
            errors.append('no_diagnostic_conditions')
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        total = 0
        errors.append('workflow_read_' + type(error).__name__)
    next_offset = offset + printed
    output(json.dumps({'event': 'system_end', 'conditions': total, 'printed_conditions': printed,
                       'next_offset': next_offset if next_offset < total else None,
                       'remaining_conditions': max(0, total - next_offset),
                       'read_errors': len(errors), 'errors': errors[:4],
                       'omitted_errors': max(0, len(errors) - 4), 'stdout_budget_bytes': max_bytes,
                       'scope': 'next_offset continues the same sorted condition page; '
                                'missing fields are unavailable, not zero; this does not change saved validation'},
                      separators=(',', ':')))
    return 2 if errors else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--artifact-root', type=Path,
                        help='read perf-stat originals from this root/results/<plan>/<run>/<role>; '
                             'analysis remains under directory/analysis (default: directory)')
    parser.add_argument('--offset', type=int, default=0)
    parser.add_argument('--limit', type=int, default=2)
    parser.add_argument('--section', choices=('all', 'app', 'cpu', 'process', 'transport'), default='all')
    parser.add_argument('--max-bytes', type=int, default=65536)
    args = parser.parse_args()
    if args.offset < 0 or not 1 <= args.limit <= 100 or not 2048 <= args.max_bytes <= 1048576:
        parser.error('offset >= 0; limit 1..100; max-bytes 2048..1048576')
    return print_report(args.directory, args.offset, args.limit, args.max_bytes, args.section,
                        artifact_root=args.artifact_root)


if __name__ == '__main__':
    raise SystemExit(main())
