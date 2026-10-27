#!/usr/bin/env python3
"""Print saved RPC metrics for one explicit capture suite; never run collectors."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import statistics
import sys

sys.dont_write_bytecode = True
from overview_report import canonical, local_path
from system_report import grouped_runs, numeric, transport_evidence
from focused_workflow import workload_contract

SIDES = ('client', 'server')
SUITES = ('diagnostic-control', 'app', 'perf-record', 'bpf-syscalls', 'bpf-offcpu')
METRICS = ('post_calls', 'send_wrs', 'send_cqes', 'poll_calls', 'empty_polls',
           'poll_timer_settime_calls', 'poll_timer_read_events', 'poll_timer_due_continuations',
           'poll_timer_dispatches', 'copied_tx_bytes', 'copied_rx_bytes', 'pool_misses',
           'remote_credit_stalls', 'registration_calls', 'uncertain_posts', 'protocol_errors', 'write_errors',
           'callback_batched_writes', 'poll_timer_dispatch_clock_reuses')
BATCH_COUNTERS = ('accepted_write_operations', 'accepted_write_parts', 'attempted_batch_wrs',
                  'accepted_batch_posts', 'accepted_batch_wrs', 'unposted_batch_posts',
                  'uncertain_batch_posts', 'gathered_send_wrs', 'gathered_send_parts', 'gathered_send_bytes')
ZERO_EXPECTED = ('copied_tx_bytes', 'copied_rx_bytes', 'pool_misses', 'remote_credit_stalls',
                 'uncertain_posts', 'protocol_errors', 'write_errors')
RPC = ('window_status', 'success', 'elapsed_ns', 'qps', 'latency_count', 'mean_us',
       'p99_upper_us', 'max_ms', 'error', 'timeout', 'cancelled', 'latency_status')
CPU = ('status', 'normalization_status', 'total_us_per_rpc', 'user_us_per_rpc',
       'system_us_per_rpc', 'voluntary_context_switches', 'involuntary_context_switches',
       'minor_faults', 'major_faults')
TIME = ('rpc_begin_ns', 'rpc_end_ns', 'resource_begin_ns', 'resource_begin_read_end_ns',
        'resource_end_ns', 'resource_end_read_end_ns', 'begin_offset_ns', 'end_offset_ns', 'drain_ns')
SUMMARY = ('qps', 'mean_us', 'p99_upper_us', 'max_ms', 'client_cpu_us_per_rpc',
           'client_user_us_per_rpc', 'client_system_us_per_rpc')
FLAGS = ('io_threads', 'cpu_threads', 'load_model', 'connections', 'inflight',
         'urma_poll_mode', 'urma_idle_fallback', 'urma_spin_ns', 'urma_min_spin_ns',
         'urma_polls_per_turn', 'urma_poll_turn_ns', 'urma_idle_poll_min_ns',
         'urma_idle_poll_max_ns', 'urma_shared_poll_timer', 'urma_batch_size',
         'urma_signal_every', 'urma_cq_moderation_count', 'urma_cq_moderation_period_us',
         'urma_callback_batch_writes', 'urma_send_gather_parts', 'urma_yield_after_rx',
         'tcp_tx_pool_slots', 'tcp_tx_pool_bytes', 'observer_records', 'urma_shared_timer_dispatch_limit')
TCP_POOL_NUMBERS = ('slots_per_worker', 'bytes_per_slot', 'initialized_workers',
                    'acquire_calls', 'successful_buffers', 'returned_slots', 'misses',
                    'oversized_requests', 'metadata_failures', 'live_slots',
                    'peak_live_slots_sum', 'retained_data_bytes', 'retained_metadata_bytes')


def tcp_pool_values(summary):
    value = (summary.get('raw_summary') or {}).get('tcp_tx_pool')
    if not isinstance(value, dict):
        return {'status': 'not_reported'}
    return {'status': value.get('status') if value.get('status') in
            ('disabled', 'available', 'incomplete') else 'invalid',
            'enabled': value.get('enabled') if type(value.get('enabled')) is bool else None,
            **{key: number(value.get(key)) for key in TCP_POOL_NUMBERS}}


def read_object(root, relative):
    path = local_path(root, relative)
    if not path.is_file() or path.stat().st_size > 16 * 1024 * 1024:
        raise ValueError('missing_or_oversized_original')
    with path.open('rb') as stream:
        data = stream.read(16 * 1024 * 1024 + 1)
    if len(data) > 16 * 1024 * 1024:
        raise ValueError('oversized_original')
    value = json.loads(data)
    if not isinstance(value, dict):
        raise ValueError('original_not_object')
    return value


def fingerprint(metadata, side):
    """No environment, command line, dirty filenames or arbitrary file contents."""
    binary = [{'name': Path(name).name, 'status': item.get('status'), 'sha256': item.get('sha256')}
              for name, item in sorted(metadata.get('binaries', {}).items())]
    repositories = []
    for item in metadata.get('repositories', {}).values():
        head, status, diff = item.get('head', {}), item.get('status', {}), item.get('diff_sha256', {})
        repositories.append({'head': head.get('stdout', '').strip() if head.get('status') == 'valid' else None,
                             'head_status': head.get('status'), 'status_status': status.get('status'),
                             'dirty': bool(status.get('stdout')) if status.get('status') == 'valid' else None,
                             'diff_sha256': diff.get('sha256'), 'diff_status': diff.get('status')})
    value = {key: metadata.get(key) for key in ('hostname', 'kernel', 'machine')}
    value.update(role=side, binaries=binary, repositories=sorted(repositories, key=canonical),
                 boot_id=metadata.get('files', {}).get('/proc/sys/kernel/random/boot_id', {}).get('text'))
    valid = bool(binary) and all(item.get('status') == 'valid' and
        isinstance(item.get('sha256'), str) and re.fullmatch('[0-9a-fA-F]{64}', item['sha256']) for item in binary)
    key = hashlib.sha256(canonical(value).encode()).hexdigest()
    return key, value, valid


def flag_values(argv, name):
    """Preserve explicit argv values; absent flags do not establish defaults."""
    values = []
    for i, arg in enumerate(argv):
        if arg.startswith('--' + name + '='):
            values.append(arg.partition('=')[2])
        elif arg == '--' + name:
            values.append(argv[i + 1] if i + 1 < len(argv) and not argv[i + 1].startswith('--') else None)
    return values


def contract_evidence(plan, parameters):
    if not isinstance(plan, dict) or not plan:
        raise ValueError('effective_plan_missing_or_invalid')
    contract = workload_contract(plan, parameters)
    key = hashlib.sha256(canonical(contract).encode()).hexdigest()
    safe = {'event': 'contract', 'id': key, 'timing': contract['timing']}
    for side in SIDES:
        endpoint = contract[side]
        argv = endpoint['start']['argv']
        flags = [flag_values(argv, name) for name in FLAGS]
        # start_spec emits these wrapper options for explicit CPU/NUMA placement.
        placement = {'host': endpoint['host_id'], 'cpu_set': None, 'numa_node': None}
        for program, option, field in (('taskset', '--cpu-list', 'cpu_set'), ('numactl', '--membind', 'numa_node')):
            for i in range(len(argv) - 2):
                if argv[i:i + 2] == [program, option]:
                    placement[field] = argv[i + 2]
                    break
        safe[side] = {'placement': placement,
                      'flags': [values[0] if len(values) == 1 else None for values in flags],
                      'ambiguous_flags': [name for name, values in zip(FLAGS, flags) if len(values) > 1]}
    return key, safe


def bounded_text(value, limit):
    if value is None or value == '':
        return {'status': 'missing', 'text': value, 'omitted_chars': 0}
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(',', ':'))
    return {'status': 'available', 'text': text[:limit], 'omitted_chars': max(0, len(text) - limit)}


def bounded_items(value, source_omitted=None):
    if not isinstance(value, list):
        return {'status': 'missing' if value is None else 'invalid', 'items': None,
                'count': None, 'omitted_items': None, 'source_omitted_items': source_omitted}
    return {'status': 'available', 'items': [bounded_text(item, 256) for item in value[:3]],
            'count': len(value), 'omitted_items': max(0, len(value) - 3),
            'source_omitted_items': source_omitted}


def validation_evidence(record):
    result = {}
    for name in ('transport_validation', 'urma_feature_validation'):
        validation = record.get(name)
        validation = validation if isinstance(validation, dict) else {}
        result[name] = {'status': validation.get('status'),
                        'errors': bounded_items(validation.get('errors'), validation.get('errors_omitted')),
                        'missing_evidence': bounded_items(validation.get('missing_evidence'), validation.get('missing_evidence_omitted'))}
    return result


def failure_evidence(original, analysis):
    return {'original': {'stage': bounded_text(original.get('failure_stage'), 128),
                         'error': bounded_text(original.get('error'), 512), **validation_evidence(original)},
            'analysis': validation_evidence(analysis)}


def number(value):
    return value if numeric(value) and value >= 0 else None


def divide(value, scale):
    value = number(value)
    return value / scale if value is not None else None


def window_values(summary):
    window, latency, resource = (summary.get(k) or {} for k in ('window', 'success_latency', 'resource_window'))
    success, elapsed = number(window.get('success')), number(window.get('elapsed_ns'))
    qps = success * 1e9 / elapsed if success is not None and elapsed else None
    user, system = (number(resource.get(k)) if resource.get('status') == 'valid' else None
                    for k in ('user_cpu_ns', 'system_cpu_ns'))
    user_per_rpc = user / success / 1000 if user is not None and success else None
    system_per_rpc = system / success / 1000 if system is not None and success else None
    total = user_per_rpc + system_per_rpc if user_per_rpc is not None and system_per_rpc is not None else None
    rpc = [window.get('status'), success, elapsed, qps, number(latency.get('count')),
           divide(latency.get('mean_ns'), 1000), divide(latency.get('p99_ns'), 1000),
           divide(latency.get('max_ns'), 1e6)] + [number(window.get(k)) for k in ('error', 'timeout', 'cancelled')] + [latency.get('status')]
    cpu = [resource.get('status'), resource.get('normalization_status'), total, user_per_rpc, system_per_rpc] + [
        number(resource.get(k)) for k in ('voluntary_context_switches', 'involuntary_context_switches', 'minor_faults', 'major_faults')]
    times = [window.get('begin_ns'), window.get('end_ns'), resource.get('begin_monotonic_ns'),
             resource.get('begin_read_end_ns'), resource.get('end_monotonic_ns'), resource.get('end_read_end_ns'),
             resource.get('begin_offset_from_application_window_ns'), resource.get('end_offset_from_application_window_ns'),
             (summary.get('cohort') or {}).get('drain_ns')]
    return rpc, cpu, times


def transport_values(role, is_urma):
    if not is_urma:
        return {'status': 'not_applicable'}
    value = transport_evidence(role)
    counters = value['counters']
    sums = [counters.get(k, {}).get('sum') for k in METRICS]
    counts = [counters.get(k, {}).get('records') for k in METRICS]
    missing = [k for k, count in zip(METRICS, counts) if not value['records'] or count != value['records']]
    anomalies = [k for k in ZERO_EXPECTED if counters.get(k, {}).get('sum', 0) > 0]
    def ratio(top, bottom):
        a, b = counters.get(top, {}), counters.get(bottom, {})
        if a.get('records') != value['records'] or b.get('records') != value['records'] or not b.get('sum'):
            return None
        return a['sum'] / b['sum']
    records = [v.get('raw_summary', {}) for v in
               (role.get('application_profiles') or {}).get('transport', [])]
    actual = Counter('true' if r.get('callback_batch_writes') is True else
                     'false' if r.get('callback_batch_writes') is False else 'missing' for r in records)
    histograms = {}
    expected_bounds = [1, 2, 4, 8, 16, 32, None]
    for name in ('write_parts_histogram', 'accepted_post_wrs_histogram'):
        valid = [r[name] for r in records if r.get('batch_histogram_upper_bounds') == expected_bounds
                 and isinstance(r.get(name), list) and len(r[name]) == len(expected_bounds)
                 and all(type(n) is int and n >= 0 for n in r[name])]
        histograms[name] = {'records': len(valid),
            'status': 'complete' if records and len(valid) == len(records) else 'missing_or_partial',
            'sum': [sum(v[i] for v in valid) for i in range(len(expected_bounds))] if valid else None}
    result = {'records': value['records'], 'available': value['available_records'], 'v': sums, 'n': counts,
            **({'callback_batch_writes': dict(actual)} if any('callback_batch_writes' in r for r in records) else {}),
            'ratios': [ratio('send_wrs', 'post_calls'), ratio('send_wrs', 'send_cqes'), ratio('empty_polls', 'poll_calls')],
            'missing_or_partial': missing, 'nonzero_counters': anomalies}
    if any('shared_timer_dispatch_limit' in r for r in records):
        limits = Counter(str(r['shared_timer_dispatch_limit'])
                         if type(r.get('shared_timer_dispatch_limit')) is int
                         and 1 <= r['shared_timer_dispatch_limit'] <= 16
                         else 'missing_or_invalid' for r in records)
        result['shared_timer_dispatch'] = {
            'status': 'complete' if records and not limits['missing_or_invalid'] else 'missing_or_partial',
            'observed_limits': dict(limits),
            'owners_per_nonempty_dispatch': ratio('poll_timer_dispatches', 'poll_timer_dispatch_clock_reuses'),
            'scope': 'observed configuration per connection; ratio uses connection-lifetime counters, not RPCs or time'}
    if any('yield_after_rx' in r or 'rx_progress_yields' in r for r in records):
        configurations = Counter(str(bool(r['yield_after_rx'])).lower()
                                 if type(r.get('yield_after_rx')) in (bool, int) and r['yield_after_rx'] in (0, 1)
                                 else 'missing_or_invalid' for r in records)
        yields = [r['rx_progress_yields'] for r in records
                  if type(r.get('rx_progress_yields')) is int and r['rx_progress_yields'] >= 0]
        complete = bool(records) and len(yields) == len(records) and not configurations['missing_or_invalid']
        result['rx_yield'] = {
            'status': 'complete' if complete else 'missing_or_partial',
            'yield_after_rx': dict(configurations),
            'rx_progress_yields': {'sum': sum(yields) if yields else None, 'records': len(yields)},
            'mechanism_observed': any(count > 0 for count in yields) if complete else None,
            'scope': 'connection lifetime including warmup/drain; zero does not prove benefit or failure; not RPCs or kernel wakeups'}
    if any(key in r for r in records for key in BATCH_COUNTERS):
        result['batching'] = {
                'counters': {key: counters.get(key, {'sum': None, 'records': 0}) for key in BATCH_COUNTERS},
                'accepted_WR_per_post': ratio('accepted_batch_wrs', 'accepted_batch_posts'),
                'parts_per_accepted_write': ratio('accepted_write_parts', 'accepted_write_operations'),
                'histogram_upper_bounds': expected_bounds, **histograms,
                'send_gather_parts': dict(Counter(str(r.get('send_gather_parts', 'missing')) for r in records)),
                'scope': 'connection lifetime, includes warmup/drain; accepted batch WR includes bulk control and excludes independent SEND FIN; no RPC normalization'}
    return result


def build_rows(root, suite='diagnostic-control'):
    workflow, grouped, issues = grouped_runs(root, suites=(suite,))
    errors = list(issues)
    entries = {e['id']: e for e in workflow['plans'] if e.get('selected') and e.get('suite') == suite}
    if not entries:
        errors.append({'reason': 'no_selected_suite', 'suite': suite})
    identities, contracts, conditions = {}, {}, defaultdict(list)
    seen = Counter()
    raw_ids = {}
    for plan, entry in entries.items():
        relative = entry.get('result_relative', 'results/' + plan)
        if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
            raise ValueError('invalid_result_relative')
        folder = local_path(root, relative)
        raw_ids[plan] = {p.parent.name for p in folder.glob('*/run.json')} if folder.is_dir() else set()
    for business, values in grouped.items():
        for plan, run, pairing_issue in values:
            if plan not in entries:
                continue
            run_id = run['run_id']
            if not run_id or '/' in run_id or run_id in ('.', '..'):
                raise ValueError('invalid_run_id')
            seen[plan] += 1
            directory = str(Path(entries[plan].get('result_relative', 'results/' + plan)) / run_id)
            identity_keys, run_errors = {}, []
            original, contract_key = {}, None
            raw_status, repeat_index = None, None
            try:
                original = read_object(root, directory + '/run.json')
                if original.get('run_id') != run_id or original.get('parameters') != run['parameters']:
                    raise ValueError('analysis_original_identity_or_parameters_differ')
                raw_status = original.get('status')
                repeat_index = original.get('repeat_index')
                actual_mode = (original.get('effective_plan', {}).get('profile') or {}).get('mode', 'none')
                expected_mode = 'none' if suite in ('diagnostic-control', 'app') else suite
                if actual_mode != expected_mode:
                    run_errors.append('saved_profile_mode_does_not_match_selected_suite')
            except (OSError, ValueError, TypeError, KeyError) as exc:
                run_errors.append('run_original_' + type(exc).__name__)
            try:
                contract_key, contract = contract_evidence(original.get('effective_plan'), run['parameters'])
                contracts.setdefault(contract_key, contract)
            except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError) as exc:
                run_errors.append('effective_plan_contract_' + type(exc).__name__)
            for side in SIDES:
                try:
                    key, value, valid = fingerprint(read_object(root, directory + '/' + side + '-host.json')['metadata'], side)
                    identities.setdefault(key, {'event': 'identity', 'id': key, 'value': value, 'records': 0})['records'] += 1
                    identity_keys[side] = key
                    if not valid:
                        run_errors.append(side + '_binary_identity_missing_or_invalid')
                except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                    identity_keys[side] = None
                    run_errors.append(side + '_identity_' + type(exc).__name__)
            if pairing_issue:
                run_errors.append(pairing_issue)
            if run_errors:
                errors.append({'plan': plan, 'run_id': run_id, 'reasons': run_errors})
            # Missing identity/contract cannot create an artificial same-load group.
            condition_key = {'plan': plan, 'business': business, 'identities': identity_keys,
                             'contract': contract_key,
                             'unpaired_run': [plan, run_id] if run_errors else None}
            if suite != 'diagnostic-control':
                # grouped_runs pairs business across layers for system reports.
                # Here, distinct profiler settings must never become repeats.
                condition_key['measurement_profile'] = run.get('comparison_parameters', {}).get('measurement_profile')
                condition_key['original_profile'] = (original.get('effective_plan') or {}).get('profile')
            key = canonical(condition_key)
            summaries = (run.get('roles') or {}).get('client', {}).get('summaries') or []
            windows = [window_values(s) for s in summaries]
            parsed = sum(len((run.get('roles') or {}).get(side, {}).get('parse_errors') or []) for side in SIDES)
            row = {'event': 'run', 'run_id': run_id, 'source': directory, 'analysis': 'analysis/' + plan + '.json',
                   'repeat_index': repeat_index, 'contract': contract_key,
                   'status': [run.get('status'), raw_status, run.get('transport_validation', {}).get('status'),
                              run.get('urma_feature_validation', {}).get('status')],
                   'parse_errors': parsed + len(run.get('proc_parse_errors') or []),
                   'issues': run_errors, 'windows': [{'rpc': rpc, 'cpu': cpu, 'time': time} for rpc, cpu, time in windows],
                   'transport': {side: transport_values((run.get('roles') or {}).get(side, {}), run['parameters'].get('transport') == 'urma') for side in SIDES}}
            if run['parameters'].get('transport') == 'tcp' and (
                    'tcp_tx_pool_slots' in run['parameters'] or
                    any('tcp_tx_pool' in (s.get('raw_summary') or {}) for s in summaries)):
                row['tcp_tx_pool'] = [tcp_pool_values(s) for s in summaries]
            if suite == 'app':
                from stage_evidence import client_summary
                row['application_stages'] = {
                    'client': [client_summary(s.get('raw_summary') or {}) for s in summaries],
                    'server_local': (run.get('roles', {}).get('server', {}).get('application_profiles') or {}).get('server_local_stages', {'status': 'not_collected'}),
                    'independent_observers': 'processor/executor/eventbase populations are separate; no root_id causal join is computed'}
            raw_validation_status = [(original.get(name) or {}).get('status') for name in
                                     ('transport_validation', 'urma_feature_validation')]
            if any(status not in (None, 'completed', 'valid', 'not_requested')
                   for status in [*row['status'], *raw_validation_status]):
                row['failure'] = failure_evidence(original, run)
            if len(windows) != 1:
                errors.append({'run_id': run_id, 'reason': 'expected_one_business_window', 'observed': len(windows)})
            conditions[key].append((run, row, identity_keys, pairing_issue))
    plans = []
    for plan, entry in entries.items():
        analyzed_ids = {r['run_id'] for values in conditions.values() for _, r, _, _ in values if r['analysis'] == 'analysis/' + plan + '.json'}
        missing_raw, missing_analysis = analyzed_ids - raw_ids[plan], raw_ids[plan] - analyzed_ids
        expected = entry.get('process_pair_runs')
        plans.append({'plan': plan, 'expected_runs': expected, 'analysis_runs': seen[plan], 'original_run_files': len(raw_ids[plan]),
                      'missing_original_runids': sorted(missing_raw), 'missing_analysis_runids': sorted(missing_analysis),
                      'status': entry.get('status'), 'analysis_status': entry.get('analysis_status')})
        if missing_raw or missing_analysis or (expected is not None and expected != seen[plan]):
            errors.append({'plan': plan, 'reason': 'run_population_mismatch'})
    if workflow.get('status') not in (None, 'completed') or any(e.get('status') not in ('passed', 'completed') for e in entries.values()):
        errors.append({'reason': 'workflow_or_selected_plan_not_completed'})
    if not conditions:
        errors.append({'reason': 'no_selected_runs', 'suite': suite})
    rows = [{'event': 'scope', 'workflow': str(root), 'plans': plans,
             'selected_suite': suite,
             'measurement_scope': 'uninstrumented control' if suite == 'diagnostic-control' else
                 'instrumented workload metrics; not an uninstrumented performance baseline',
             'columns': {'rpc': RPC, 'cpu': CPU, 'time': TIME, 'transport': METRICS,
                         'status': ['analysis_status', 'original_run_status', 'transport_validation', 'urma_feature_validation'],
                         'contract_flags': FLAGS,
                         'transport_ratios': ['WR/post', 'WR/send_CQE', 'empty_polls/polls'],
                         'summary': SUMMARY, 'summary_stat': ['median', 'min', 'max', 'n']},
             'scope': 'Saved evidence only. Conditions split by plan, saved comparison parameters/window/collector/actual arena, both endpoint fingerprints and workload_contract SHA256 from each original effective_plan. Contract hashes argv/env/cwd/host/placement/timing; normalizes artifact/run/repeat identifiers and excludes application sampling flags already represented by measurement_profile. Only placement and explicit whitelisted flags are printed; null means unknown/not explicit, not a default. Missing contract separates runs. Run source is relative to workflow. QPS uses completion window, latency uses request cohort; P99 is bucket upper bound. CPU/RPC uses client approximate resource window; no server CPU/RPC. Transport counts include warmup/drain; not normalized by business RPCs. due_continuations are userspace batches, possibly0 dispatch, not kernel wakes. Missing is null; transport n preserves coverage. Nonzero counters are observations, not automatic benchmark failure. Binary identity covers only binaries explicitly SHA256-hashed in metadata, not unhashed SDK/shared libraries; contract path/env equality does not prove library content equality. Repository HEAD does not prove compiled identity.'}]
    rows.extend(identities[k] for k in sorted(identities))
    rows.extend(contracts[k] for k in sorted(contracts))
    for index, key in enumerate(sorted(conditions)):
        values = conditions[key]
        run, first_row, identities_for_condition, issue = values[0]
        memory = run.get('comparison_parameters', {}).get('observed_arena_memory')
        memory_valid = isinstance(memory, dict) and all(isinstance(memory.get(side), list) and memory[side]
            and all(isinstance(p, dict) and p.get('memory_mode') in ('system', 'hugetlb')
                    and number(p.get('arena_logical_bytes')) and number(p.get('arena_mapped_bytes'))
                    and (p.get('memory_mode') != 'hugetlb' or number(p.get('hugepage_bytes'))) for p in memory[side])
            for side in SIDES)
        rows.append({'event': 'condition', 'c': index, 'parameters': run['parameters'],
                     'identities': identities_for_condition,
                     'contract': first_row['contract'],
                     'contract_status': 'available' if first_row['contract'] else 'unknown',
                     'actual_memory': memory,
                     'memory_status': 'not_applicable' if run['parameters'].get('transport') != 'urma' else 'observed' if memory_valid else 'missing_or_invalid',
                     'measurement_profile': run.get('comparison_parameters', {}).get('measurement_profile'), 'runs': len(values)})
        eligible = []
        for source, row, _, _ in values:
            row['c'] = index
            rows.append(row)
            if (not row['issues'] and not row['parse_errors'] and 'failure' not in row and row['status'][:3] == ['completed', 'completed', 'valid']
                    and row['status'][3] in ('valid', 'not_requested') and len(row['windows']) == 1):
                window = row['windows'][0]
                if window['rpc'][0] == 'valid' and window['rpc'][8:11] == [0, 0, 0]:
                    latency_values = window['rpc'][5:8] if window['rpc'][11] == 'valid' else [None] * 3
                    eligible.append([window['rpc'][3], *latency_values, *window['cpu'][2:5]])
        stats = []
        for column in range(len(SUMMARY)):
            numeric_values = [r[column] for r in eligible if number(r[column]) is not None]
            stats.append([statistics.median(numeric_values), min(numeric_values), max(numeric_values), len(numeric_values)] if numeric_values else [None, None, None, 0])
        rows.append({'event': 'summary', 'c': index, 'runs': len(values), 'eligible_runs': len(eligible), 'v': stats,
                     'missing_metric_counts': [len(eligible) - stat[3] for stat in stats]})
    return rows, errors, len(conditions), sum(seen.values())


def encoded_row(row):
    return json.dumps(row, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def condition_blocks(rows):
    """Keep stable full-population indices and reject a partial condition block."""
    scopes, references, blocks = [], {}, {}
    for row in rows:
        event = row['event']
        if event == 'scope':
            scopes.append(row)
        elif event in ('identity', 'contract'):
            references[event, row['id']] = row
        elif event in ('condition', 'run', 'summary'):
            blocks.setdefault(row['c'], []).append(row)
        else:
            raise ValueError('unexpected_baseline_record')
    for index, block in blocks.items():
        if (block[0]['event'] != 'condition' or block[-1]['event'] != 'summary'
                or any(row['event'] != 'run' for row in block[1:-1])
                or len(block) - 2 != block[0]['runs'] or block[-1]['runs'] != block[0]['runs']):
            raise ValueError('incomplete_condition_' + str(index))
    return scopes, references, blocks


def print_report(workflow, max_bytes=102400, output=print, *, condition_ids=None, start_condition=None,
                 suite='diagnostic-control'):
    if suite not in SUITES:
        raise ValueError('unsupported capture suite')
    if type(max_bytes) is not int or not 4096 <= max_bytes <= 1048576:
        raise ValueError('max_bytes requires4096..1048576')
    if condition_ids is not None and start_condition is not None:
        raise ValueError('condition_ids and start_condition are mutually exclusive')
    if condition_ids is not None:
        condition_ids = list(condition_ids)
        if not condition_ids or any(type(c) is not int or c < 0 for c in condition_ids):
            raise ValueError('condition_ids requires nonnegative integers')
        condition_ids = sorted(set(condition_ids))
    if start_condition is not None and (type(start_condition) is not int or start_condition < 0):
        raise ValueError('start_condition requires a nonnegative integer')
    rows, errors, conditions, runs = [], [], 0, 0
    scopes, references, blocks = [], {}, {}
    try:
        rows, errors, conditions, runs = build_rows(Path(workflow).resolve(), suite)
        scopes, references, blocks = condition_blocks(rows)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        errors.append({'reason': 'workflow_read_' + type(exc).__name__})
    errors = list(errors)
    population_error_count = len(errors)
    available = sorted(blocks)
    if condition_ids is not None:
        unknown = sorted(set(condition_ids) - blocks.keys())
        selected = [c for c in condition_ids if c in blocks]
        mode = 'conditions'
        if unknown:
            errors.append({'reason': 'unknown_condition', 'condition_ids': unknown[:16],
                           'count': len(unknown), 'omitted_ids': max(0, len(unknown) - 16)})
    else:
        selected = [c for c in available if start_condition is None or c >= start_condition]
        mode = 'all' if start_condition is None else 'from_condition'
        if start_condition is not None and not selected:
            errors.append({'reason': 'start_condition_out_of_range', 'start_condition': start_condition})
    selection_error_count = len(errors) - population_error_count
    selected_runs = sum(blocks[c][0]['runs'] for c in selected)
    selected_refs, identity_records = set(), Counter()
    dependencies = {}
    for c in selected:
        condition = blocks[c][0]
        needed = {('identity', key) for key in condition['identities'].values() if key is not None}
        identity_records.update({key: condition['runs'] for key in condition['identities'].values() if key is not None})
        if condition['contract'] is not None:
            needed.add(('contract', condition['contract']))
        dependencies[c] = needed
        selected_refs.update(needed)
    selection = {'mode': mode, 'start_condition': start_condition,
                 'population_conditions': conditions, 'population_runs': runs,
                 'selected_conditions': len(selected), 'selected_runs': selected_runs,
                 'condition_ids': selected[:32], 'omitted_condition_ids': max(0, len(selected) - 32),
                 'scope': 'Condition IDs retain full-population ordering. Plans and identity records describe the full population; identity selected_records counts selected runs. Only dependencies of printed conditions are emitted. Validation errors cover the full saved population, including unselected conditions.'}
    header = [dict(row, selection=selection) for row in scopes]
    total_records = len(header) + len(selected_refs) + sum(len(blocks[c]) for c in selected)
    used, emitted, emitted_runs = 0, 0, 0
    printed, emitted_refs = [], set()
    reserve = 2048

    def emit_batch(batch):
        nonlocal used, emitted
        lines = [encoded_row(row) for row in batch]
        size = sum(len(line.encode()) + 1 for line in lines)
        if used + size > max_bytes - reserve:
            return False
        for line in lines:
            output(line)
        used += size
        emitted += len(lines)
        return True

    header_printed = emit_batch(header) if header else False
    blocked_bytes = None
    if header and not header_printed:
        errors.append({'reason': 'stdout_budget_exhausted', 'at': 'scope'})
    elif header_printed:
        for c in selected:
            needed = sorted(dependencies[c] - emitted_refs)
            missing = [key for key in needed if key not in references]
            if missing:
                errors.append({'reason': 'condition_reference_missing', 'condition': c})
                break
            dependencies_to_print = [dict(references[key], selected_records=identity_records[key[1]])
                                     if key[0] == 'identity' else references[key] for key in needed]
            batch = dependencies_to_print + blocks[c]
            if not emit_batch(batch):
                blocked_bytes = sum(len(encoded_row(row).encode()) + 1 for row in batch)
                errors.append({'reason': 'stdout_budget_exhausted', 'at': 'condition', 'condition': c,
                               'block_bytes_with_unprinted_dependencies': blocked_bytes})
                break
            printed.append(c)
            emitted_refs.update(needed)
            emitted_runs += blocks[c][0]['runs']
    remaining = selected[len(printed):]
    selection_complete = header_printed and not remaining and not selection_error_count
    whole_population_printed = selection_complete and len(printed) == conditions and emitted_runs == runs
    end = {'event': 'baseline_end', 'selected_suite': suite, 'conditions': conditions, 'runs': runs,
           'selection_mode': mode, 'selected_conditions': len(selected), 'selected_runs': selected_runs,
           'printed_conditions': len(printed), 'printed_runs': emitted_runs,
           'remaining_conditions': len(remaining), 'remaining_runs': selected_runs - emitted_runs,
           'next_condition': remaining[0] if remaining else None,
           'remaining_condition_ids': remaining[:32], 'omitted_remaining_condition_ids': max(0, len(remaining) - 32),
           'omitted_records': total_records - emitted, 'omitted_runs': selected_runs - emitted_runs,
           'population_unprinted_conditions': conditions - len(printed), 'population_unprinted_runs': runs - emitted_runs,
           'selection_complete': selection_complete, 'whole_population_printed': whole_population_printed,
           'complete': not errors and selection_complete,
           'population_error_count': population_error_count, 'errors': errors[:8], 'error_count': len(errors),
           'omitted_errors': max(0, len(errors) - 8), 'max_bytes': max_bytes, 'bytes_before_end': used,
           'scope': 'complete applies only to this selection and saved-evidence validation, not workload acceptance or prior printouts. omitted/remaining counts refer to this selection. Whole conditions are atomic. Resume all/from_condition with --start-condition next_condition; repeat --condition N for selected missing IDs. Read-only: never rerun workload for printing.'}
    encoded_end = encoded_row(end)
    while len(encoded_end.encode()) + 1 > reserve and end['errors']:
        end['errors'].pop()
        end['omitted_errors'] += 1
        encoded_end = encoded_row(end)
    while len(encoded_end.encode()) + 1 > reserve and end['remaining_condition_ids']:
        end['remaining_condition_ids'].pop()
        end['omitted_remaining_condition_ids'] += 1
        encoded_end = encoded_row(end)
    output(encoded_end)
    return 2 if errors else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workflow', type=Path)
    parser.add_argument('--suite', choices=SUITES, default='diagnostic-control',
                        help='select exactly one suite; profiler runs remain instrumented diagnostics')
    parser.add_argument('--max-bytes', type=int, default=102400, help='total stdout budget, default100KiB; 4096..1048576')
    selector = parser.add_mutually_exclusive_group()
    selector.add_argument('--condition', type=int, action='append', help='print only this stable condition ID; repeatable')
    selector.add_argument('--start-condition', type=int, help='print conditions at or after this stable ID')
    args = parser.parse_args()
    if not 4096 <= args.max_bytes <= 1048576:
        parser.error('--max-bytes must be4096..1048576')
    if args.condition is not None and any(c < 0 for c in args.condition):
        parser.error('--condition must be nonnegative')
    if args.start_condition is not None and args.start_condition < 0:
        parser.error('--start-condition must be nonnegative')
    return print_report(args.workflow, args.max_bytes, condition_ids=args.condition,
                        start_condition=args.start_condition, suite=args.suite)


if __name__ == '__main__':
    raise SystemExit(main())
