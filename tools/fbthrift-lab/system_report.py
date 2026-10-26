#!/usr/bin/env python3
"""Page through saved global application, process, transport and perf evidence.

This consumes one workflow's analysis files and perf-stat text from that workflow
or an explicitly supplied artifact root. Inputs remain unchanged. An optional
new JSONL file exports all conditions; no profilers, connections or hardware PASS.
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
            'poll_timer_wake_count', 'poll_timer_wake_late_ns',
            'poll_timer_settime_calls', 'poll_timer_disarm_calls', 'poll_timer_read_calls',
            'poll_timer_read_events', 'poll_timer_stale_wakeups', 'poll_timer_dispatches',
            'poll_timer_due_continuations', 'poll_timer_dispatch_clock_reuses', 'callback_batched_writes',
            'accepted_write_operations', 'accepted_write_parts', 'attempted_batch_wrs',
            'accepted_batch_posts', 'accepted_batch_wrs', 'unposted_batch_posts', 'uncertain_batch_posts',
            'gathered_send_wrs', 'gathered_send_parts', 'gathered_send_bytes', 'rx_progress_yields')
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
                     'per-connection peak arenas and shared pool memory are not summed; '
                     'timer fd counters charge one selected live connection per operation, summed once; not per-connection causality; '
                     'settime includes disarm, read includes EINTR attempts, read_events counts successful reads; '
                     'due_continuations counts executed shared-owner userspace continuation batches, possibly zero callbacks, not kernel wakeups; '
                     'dispatches includes logical callbacks from physical reads and continuations; '
                     'summary excludes later destruction operations and is not a complete syscall trace'}


def thread_evidence(identity, thread):
    """Retain sampled thread lifetimes; do not substitute zero for missing CPU."""
    result = {'identity': identity,
              **pick(thread, ('comm', 'start_ticks', 'samples', 'coverage',
                              'schedstat_status', 'schedstat_note') + THREAD)}
    parts = identity.split(':')
    if (len(parts) == 2 and all(part.isdecimal() for part in parts)
            and int(parts[0]) > 0 and type(thread.get('start_ticks')) is int
            and int(parts[1]) == thread.get('start_ticks')):
        result['tid'] = int(parts[0])
        result['identity_status'] = 'tid_and_start_ticks'
    else:
        result['identity_status'] = 'unverified_source_key'
    user, system = thread.get('user_cpu_seconds'), thread.get('system_cpu_seconds')
    if all(numeric(value) and value >= 0 for value in (user, system)):
        result['cpu_seconds'] = user + system
        result['cpu_time_status'] = 'available'
    else:
        result['cpu_time_status'] = 'missing_or_invalid_components'
    return result


def process_evidence(process, thread_limit=16):
    if type(thread_limit) is not int or not 1 <= thread_limit <= 128:
        raise ValueError('thread_limit requires 1..128')
    result = pick(process, PROCESS)
    source = process.get('threads') or {}
    threads = list(source.values())
    records = [thread_evidence(identity, thread) for identity, thread in source.items()]
    records.sort(key=lambda record: ('cpu_seconds' not in record,
                                    -record.get('cpu_seconds', 0), record['identity']))
    result['threads'] = {'observed_lifetimes': len(threads), 'counters': sums(threads, THREAD),
                         'records': records[:thread_limit], 'records_total': len(records),
                         'omitted_records': max(0, len(records) - thread_limit),
                         'records_limit': thread_limit,
                         'cpu_time_available_lifetimes': sum('cpu_seconds' in row for row in records),
                         'ordering': 'descending sampled user+system CPU seconds; unavailable last; identity breaks ties',
                         'scope': 'sampled first/last thread observations; missing lifetime edges excluded; '
                                  'thread intervals can differ; CPU seconds are neither core counts nor CPU percentages; '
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


def run_evidence(root, plan, run, section, thread_limit=16):
    roles = {}
    result_relative = 'results/' + plan
    if section in ('all', 'cpu') and (plan == 'v2-perf-stat' or
            run.get('comparison_parameters', {}).get('measurement_profile', {}).get('layer') == 'perf-stat'):
        index_path = local_path(root, 'workflow-index.json')
        if index_path.exists():
            matches = [entry for entry in load(index_path).get('plans', [])
                       if entry.get('id') == plan]
            if len(matches) > 1:
                raise ValueError('duplicate workflow plan id')
            if matches and 'result_relative' in matches[0]:
                result_relative = matches[0]['result_relative']
                if (not isinstance(result_relative, str) or not result_relative or
                        Path(result_relative).is_absolute()):
                    raise ValueError('invalid workflow result_relative')
                local_path(root, result_relative)  # Reject paths outside the artifact root.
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
                    root, result_relative + '/' + ident + '/' + side + '/' + side + '.perf-stat.txt'))
        if section in ('all', 'process', 'cpu'):
            value['process'] = process_evidence((run.get('processes') or {}).get(side, {}), thread_limit)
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


def grouped_runs(root, suites=SUITES):
    workflow = load(local_path(root, 'workflow-index.json'))
    if workflow.get('schema_version') != 1 or not isinstance(workflow.get('plans'), list):
        raise ValueError('unknown workflow schema')
    groups, issues, seen = defaultdict(list), [], set()
    for entry in workflow['plans']:
        if not isinstance(entry, dict):
            raise ValueError('plan must be an object')
        if not entry.get('selected') or entry.get('suite') not in suites:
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
                 artifact_root=None, thread_limit=16, export_all=False):
    root = root.resolve()
    # Offline reanalysis writes fresh analysis without copying the raw results.
    # Only an explicit caller option changes the raw root; never follow paths
    # embedded in workflow metadata or individual analysis records.
    artifact_root = root if artifact_root is None else Path(artifact_root).resolve()
    used, printed, processed, failed, errors = 0, 0, 0, 0, []
    def emit(value):
        nonlocal used
        text = json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        size = len(text.encode()) + 1
        if (size > 1048576 if export_all else used + size > max_bytes - 1024):
            return False
        output(text); used += size; return True
    try:
        workflow, groups, issues = grouped_runs(root)
        identities = sorted(groups)
        emit({'event': 'system_scope', 'workflow': str(root), 'workflow_status': workflow.get('status'),
              'artifact_root': str(artifact_root),
              'thread_limit_per_role_run': thread_limit,
              'output_mode': 'all_conditions_file' if export_all else 'stdout_page',
              'condition_record_budget_bytes': 1048576 if export_all else None,
              'section': section, 'offset': offset, 'conditions': len(identities),
              'scope': 'read-only saved numeric evidence; no hardware PASS or causal claim; '
                       'ns stage intervals may overlap; perf/proc/transport windows differ from RPC window; '
                       'no source code, commands, environment, network or input changes',
              'not_reported': ['host-global network/IRQ/IO deltas', 'device port counters',
                               'unimplemented cold-stage durations', 'perf-record stacks and BPF aggregates']})
        selected = identities if export_all else identities[offset:offset + limit]
        for index, identity in enumerate(selected, start=0 if export_all else offset):
            processed += 1
            runs = groups[identity]
            condition_id = hashlib.sha256(identity.encode()).hexdigest()[:12]
            condition_error = None
            try:
                record = {'event': 'system_condition', 'index': index,
                          'condition_id': condition_id,
                          'business': pick(runs[0][1].get('parameters', {}), CONDITION_FIELDS),
                          'actual_memory': json.loads(identity).get('observed_arena_memory'),
                          'pairing_issues': sorted({v[2] for v in runs if v[2]}),
                          'runs': [run_evidence(artifact_root, plan, run, section, thread_limit)
                                   for plan, run, _ in runs]}
                if not emit(record):
                    condition_error = ('condition_exceeds_1MiB_record_budget; choose section or lower thread-limit'
                                       if export_all else
                                       'condition_exceeds_remaining_stdout_budget; choose section or increase max-bytes')
                else:
                    printed += 1
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
                condition_error = 'condition_read_' + type(error).__name__
            if condition_error:
                failed += 1
                errors.append(condition_error)
                if not export_all:
                    break
                emit({'event': 'system_condition_error', 'index': index,
                      'condition_id': condition_id, 'reason': condition_error})
        total = len(identities)
        errors.extend('analysis_' + item['reason'] for item in issues)
        if not total:
            errors.append('no_diagnostic_conditions')
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        total = 0
        errors.append('workflow_read_' + type(error).__name__)
    next_offset = offset + printed
    remaining_unvisited = max(0, total - (0 if export_all else offset) - processed)
    output(json.dumps({'event': 'system_end', 'conditions': total, 'printed_conditions': printed,
                       'processed_conditions': processed, 'failed_conditions': failed,
                       'remaining_unvisited_conditions': remaining_unvisited,
                       'next_offset': next_offset if not export_all and next_offset < total else None,
                       'remaining_conditions': remaining_unvisited if export_all else max(0, total - next_offset),
                       'omitted_conditions': max(0, total - printed) if export_all else max(0, total - next_offset),
                       'read_errors': len(errors), 'errors': errors[:4],
                       'omitted_errors': max(0, len(errors) - 4),
                       'stdout_budget_bytes': None if export_all else max_bytes,
                       'condition_record_budget_bytes': 1048576 if export_all else None,
                       'scope': ('File export visits each condition; failed conditions have explicit error records. '
                                 if export_all else 'next_offset continues the same sorted condition page. ') +
                                'Missing fields are unavailable, not zero; this does not change saved validation'},
                      separators=(',', ':')))
    return 2 if errors else 0


def export_report(root, destination, section='all', artifact_root=None, thread_limit=16):
    """One grouping pass, exclusive new file, bounded records, no benchmark rewrite."""
    written, last_line = 0, None
    # Exclusive create also refuses symlinks, including dangling symlinks.
    with Path(destination).open('x') as stream:
        def write(line):
            nonlocal written, last_line
            stream.write(line + '\n')
            written += len((line + '\n').encode())
            last_line = line
        code = print_report(root, section=section, output=write,
                            artifact_root=artifact_root, thread_limit=thread_limit, export_all=True)
    end = json.loads(last_line)
    summary = {'event': 'export_summary', 'output': str(Path(destination).resolve()),
               **pick(end, ('conditions', 'printed_conditions', 'processed_conditions', 'failed_conditions',
                            'remaining_conditions', 'remaining_unvisited_conditions', 'omitted_conditions',
                            'read_errors', 'errors', 'omitted_errors')),
               'bytes': written,
               'export_complete': code == 0 and end['omitted_conditions'] == 0,
               'scope': 'Completeness of this export only; does not change workload or capture acceptance. '
                        'Per-record thread/stage/sample limits and omissions remain in the file.'}
    return code, summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--artifact-root', type=Path,
                        help='read perf-stat originals from this root/results/<plan>/<run>/<role>; '
                             'analysis remains under directory/analysis (default: directory)')
    parser.add_argument('--offset', type=int, default=0)
    parser.add_argument('--limit', type=int, help='stdout page condition limit (default 2); not used with --output')
    parser.add_argument('--section', choices=('all', 'app', 'cpu', 'process', 'transport'), default='all')
    parser.add_argument('--max-bytes', type=int, help='stdout page byte budget (default 65536); not used with --output')
    parser.add_argument('--output', type=Path,
                        help='export all conditions to an exclusive new JSONL file; no offset/limit/max-bytes')
    parser.add_argument('--thread-limit', type=int, default=16,
                        help='maximum sampled thread lifetimes per role/run, ordered by CPU seconds (1..128)')
    args = parser.parse_args()
    limit = args.limit if args.limit is not None else 2
    max_bytes = args.max_bytes if args.max_bytes is not None else 65536
    if args.offset < 0 or not 1 <= limit <= 100 or not 2048 <= max_bytes <= 1048576:
        parser.error('offset >= 0; limit 1..100; max-bytes 2048..1048576')
    if not 1 <= args.thread_limit <= 128:
        parser.error('thread-limit requires 1..128')
    if args.output:
        if args.offset != 0 or args.limit is not None or args.max_bytes is not None:
            parser.error('--output exports all conditions; offset must be 0 and limit/max-bytes must be omitted')
        try:
            code, summary = export_report(args.directory, args.output, args.section,
                                          args.artifact_root, args.thread_limit)
        except OSError as error:
            code = 2
            summary = {'event': 'export_summary', 'output': str(args.output.resolve()),
                       'export_complete': False, 'error': type(error).__name__,
                       'scope': 'Output may contain partial evidence; existing files are never overwritten.'}
        print(json.dumps(summary, separators=(',', ':')))
        return code
    return print_report(args.directory, args.offset, limit, max_bytes, args.section,
                        artifact_root=args.artifact_root, thread_limit=args.thread_limit)


if __name__ == '__main__':
    raise SystemExit(main())
