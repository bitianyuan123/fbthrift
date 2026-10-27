#!/usr/bin/env python3
"""Print a bounded, read-only overview of one workflow's workload and capture evidence.

This reports saved statuses; it does not revalidate hardware, infer no fallback,
merge independent workflows, or turn missing observations into zero counters.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path

from analyze import merge_histograms

LAYERS = ('app', 'perf-stat', 'perf-record', 'bpf-syscalls', 'bpf-offcpu')
GAPS = ['cold SDK allocation/registration/import stage durations',
        'sampled post-to-CQE software latency', 'exact profiler/application phase alignment',
        'UB hardware port traffic/retry/congestion counters']
CONDITION_FIELDS = ('transport', 'transfer_mode', 'method', 'payload_bytes', 'request_bytes',
                    'response_bytes', 'inflight', 'connections', 'connection_rounds',
                    'load_model', 'rate_rps', 'poll_mode', 'idle_fallback', 'iobuf_mode',
                    'process_pool', 'prepared_connections', 'batch_size', 'signal_every',
                    'client_io_threads', 'server_io_threads', 'polls_per_turn', 'allocator_policy',
                    'malloc_mmap_threshold', 'malloc_trim_threshold', 'allocator_tunables',
                    'idle_poll_min_ns', 'idle_poll_max_ns', 'shared_poll_timer',
                    'callback_batch_writes', 'tcp_tx_pool_slots', 'tcp_tx_pool_bytes',
                    'convergence_point', 'convergence_arm', 'send_gather_parts', 'yield_after_rx', 'active_spin_ns', 'min_spin_ns', 'poll_turn_ns',
                    'server_shared_timer_dispatch_limit', 'client_shared_timer_dispatch_limit')


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def positive(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def load_object(path):
    with path.open() as stream:
        value = json.load(stream)
    if not isinstance(value, dict):
        raise ValueError('object required')
    return value


def local_path(root, relative):
    candidate = (root / relative).resolve()
    if not candidate.is_relative_to(root):
        raise ValueError('path outside workflow')
    return candidate


def reason_code(value):
    # Never copy runner commands, profiler stderr or environment from exceptions.
    if value in ('not_selected', 'prior_selected_plan_failed', 'device_capacity',
                 'device_capacity_unavailable_or_insufficient', 'local_only', 'offline_analysis'):
        return value
    return 'details_retained_in_workflow_index' if value else None


def capture_summary(entry):
    capture = entry.get('capture') or {}
    roles = Counter()
    missing = 0
    for run in capture.get('runs', []):
        for role in ('server', 'client'):
            status = (run.get('roles', {}).get(role) or {}).get('status', 'missing')
            roles[role + ':' + status] += 1
            missing += status != 'recorded'
    requested = entry.get('suite') in LAYERS
    expected = entry.get('process_pair_runs')
    if requested and isinstance(expected, int) and expected >= 0:
        recorded = sum(value for key, value in roles.items() if key.endswith(':recorded'))
        missing = max(missing, expected * 2 - recorded)
    return {'status': capture.get('status', 'missing' if requested else 'not_requested'),
            'runs': len(capture.get('runs', [])), 'expected_runs': expected if requested else None,
            'role_statuses': dict(roles),
            'missing_or_incomplete_roles': missing,
            'scope': 'saved capture checks; no raw stderr or environment printed'}


def pairing_identity(run):
    params = run.get('comparison_parameters')
    if not isinstance(params, dict):
        return None, 'comparison_parameters_missing'
    params = dict(params)
    signature = params.pop('measurement_profile', None)
    if not isinstance(signature, dict) or signature.get('layer') == 'unknown':
        return None, 'measurement_signature_missing_or_unknown'
    window = signature.get('workload_window')
    if (not isinstance(window, dict) or not positive(window.get('duration_ms'))
            or not isinstance(window.get('warmup_ms'), (int, float)) or window['warmup_ms'] < 0):
        return None, 'measurement_window_missing'
    if not isinstance(signature.get('collector'), dict):
        return None, 'collector_configuration_missing'
    params['measurement_window'] = signature['workload_window']
    params['collector'] = signature.get('collector')
    if params.get('transport') == 'urma':
        actual = params.get('observed_arena_memory')
        if not isinstance(actual, dict) or any(not actual.get(side) for side in ('client', 'server')):
            return None, 'actual_memory_missing'
        for side in ('client', 'server'):
            for profile in actual[side]:
                if not isinstance(profile, dict) or profile.get('memory_mode') not in ('system', 'hugetlb'):
                    return None, 'actual_memory_unknown'
                if any(not positive(profile.get(key)) for key in ('arena_logical_bytes', 'arena_mapped_bytes')):
                    return None, 'actual_memory_sizes_missing'
                if profile['memory_mode'] == 'hugetlb' and not positive(profile.get('hugepage_bytes')):
                    return None, 'actual_hugepage_size_missing'
        # Native arena profile order is not business identity; counts remain part of identity.
        params['observed_arena_memory'] = {s: sorted(actual[s], key=canonical) for s in ('client', 'server')}
    return canonical(params), None


def metrics(runs):
    elapsed, success, histograms, eligible = 0, 0, [], 0
    for run in runs:
        if (run.get('status') != 'completed' or run.get('transport_validation', {}).get('status') != 'valid'
                or run.get('urma_feature_validation', {}).get('status') not in ('valid', 'not_requested')):
            continue
        eligible += 1
        for summary in run.get('roles', {}).get('client', {}).get('summaries', []):
            window = summary.get('window', {})
            count = window.get('success')
            if (window.get('status') == 'valid' and positive(window.get('elapsed_ns'))
                    and isinstance(count, int) and not isinstance(count, bool) and count >= 0):
                elapsed += window['elapsed_ns']
                success += count
                histogram = summary.get('raw_summary', {}).get('latency_ns')
                if isinstance(histogram, dict):
                    histograms.append(histogram)
    merged = merge_histograms(histograms)
    latency = merged.get('summary', {}) if merged.get('status') == 'valid' else {}
    return {'analysis_runs': len(runs), 'eligible_runs': eligible,
            'run_statuses': dict(Counter(str(r.get('status', 'missing')) for r in runs)),
            'transport_validation': dict(Counter(str(r.get('transport_validation', {}).get('status', 'missing')) for r in runs)),
            'qps': success * 1e9 / elapsed if elapsed else None,
            'avg_us': latency.get('mean_ns') / 1000 if latency.get('mean_ns') is not None else None,
            'p99_upper_us': latency.get('p99_ns') / 1000 if latency.get('p99_ns') is not None else None,
            'latency_status': merged.get('status'), 'successful_rpcs': success,
            'summed_measure_seconds': elapsed / 1e9}


def overview(root):
    root = root.resolve()
    workflow = load_object(root / 'workflow-index.json')
    if workflow.get('schema_version') != 1 or not isinstance(workflow.get('plans'), list):
        raise ValueError('unknown workflow schema')
    plans, groups, issues = [], defaultdict(lambda: defaultdict(list)), []
    seen_runs = set()
    for entry in workflow['plans']:
        if not isinstance(entry, dict) or not entry.get('selected'):
            continue
        ident, suite = entry.get('id'), entry.get('suite')
        plan = {'event': 'overview_plan', 'plan': ident, 'suite': suite,
                'status': entry.get('status', 'missing'), 'reason_code': reason_code(entry.get('reason')),
                'analysis_status': entry.get('analysis_status', 'missing'),
                'planned_runs': entry.get('planned_process_pair_runs', entry.get('process_pair_runs')),
                'executable_runs': entry.get('process_pair_runs'),
                'skipped_cases': len(entry.get('skipped_cases') or []),
                'skipped_case_reasons': dict(Counter(reason_code(item.get('reason')) or 'unspecified'
                    for item in (entry.get('skipped_cases') or []) if isinstance(item, dict))),
                'capture': capture_summary(entry)}
        plans.append(plan)
        try:
            # Resolve under this workflow, including when a results directory was relocated.
            if not isinstance(ident, str) or '/' in ident or ident in ('.', '..'):
                raise ValueError('invalid plan id')
            path = local_path(root, 'analysis/' + ident + '.json')
            analysis = load_object(path)
            if analysis.get('schema_version') != 1 or not isinstance(analysis.get('runs'), list):
                plan.update(analysis_file='unknown_schema', analysis_runs=0)
                issues.append({'plan': ident, 'reason': 'unknown_analysis_schema'})
                continue
            plan['analysis_file'] = 'available'
            plan['analysis_runs'] = len(analysis['runs'])
            plan['transport_validation'] = dict(Counter(
                str(r.get('transport_validation', {}).get('status', 'missing'))
                for r in analysis['runs'] if isinstance(r, dict)))
            plan['run_statuses'] = dict(Counter(str(r.get('status', 'missing')) for r in analysis['runs'] if isinstance(r, dict)))
            if isinstance(entry.get('process_pair_runs'), int):
                plan['missing_runs'] = max(0, entry['process_pair_runs'] - len(analysis['runs']))
            for run in analysis['runs']:
                if (not isinstance(run, dict) or run.get('schema_version') != 1
                        or any(not isinstance(run.get(field), dict) for field in
                               ('parameters', 'comparison_parameters', 'roles'))):
                    issues.append({'plan': ident, 'reason': 'unknown_run_schema'}); continue
                run_id = run.get('run_id')
                unique = (ident, str(run_id))
                if unique in seen_runs:
                    issues.append({'plan': ident, 'run_id': run_id, 'reason': 'duplicate_run_id'}); continue
                seen_runs.add(unique)
                if suite not in (*LAYERS, 'diagnostic-control'):
                    continue
                signature = run.get('comparison_parameters', {}).get('measurement_profile', {})
                expected = 'baseline' if suite == 'diagnostic-control' else suite
                if signature.get('layer') != expected:
                    issues.append({'plan': ident, 'run_id': run_id, 'reason': 'suite_measurement_layer_mismatch'}); continue
                identity, error = pairing_identity(run)
                if error:
                    issues.append({'plan': ident, 'run_id': run_id, 'reason': error})
                    # Keep incomplete observations visible without permitting a match.
                    identity = canonical({'unpaired_plan': ident, 'unpaired_run': run_id,
                                          'parameters': run.get('parameters', {})})
                saved = next((item for item in (entry.get('capture') or {}).get('runs', [])
                              if item.get('run_id') == run_id), None)
                observed_capture = ('missing' if saved is None else 'recorded'
                    if all((saved.get('roles', {}).get(side) or {}).get('status') == 'recorded'
                           for side in ('client', 'server')) else 'incomplete')
                groups[identity][suite].append({**run, '_capture_status': observed_capture})
        except FileNotFoundError:
            plan.update(analysis_file='missing', analysis_runs=0, missing_runs=entry.get('process_pair_runs'))
            issues.append({'plan': ident, 'reason': 'analysis_file_missing'})
        except (OSError, ValueError, TypeError, KeyError) as exc:
            plan.update(analysis_file='unreadable_or_unknown_schema', analysis_runs=0)
            issues.append({'plan': ident, 'reason': 'analysis_' + type(exc).__name__})
    conditions = []
    memory_variants = defaultdict(set)
    for identity in groups:
        params = json.loads(identity)
        memory = params.pop('observed_arena_memory', None)
        memory_variants[canonical(params)].add(canonical(memory))
    for identity, layers in sorted(groups.items()):
        params = json.loads(identity)
        first = next(iter(layers.values()))[0]
        business = first.get('parameters', {})
        without_memory = dict(params)
        without_memory.pop('observed_arena_memory', None)
        variants = len(memory_variants[canonical(without_memory)])
        control_runs = layers.get('diagnostic-control', [])
        control = metrics(control_runs) if control_runs else None
        observations = {}
        for layer in LAYERS:
            if layer not in layers:
                continue
            report = metrics(layers[layer])
            captures = [r['_capture_status'] for r in layers[layer]]
            report['capture_statuses'] = dict(Counter(captures))
            capture_complete = bool(captures) and all(c == 'recorded' for c in captures)
            comparable = (control and positive(control['qps']) and report['qps'] is not None
                          and report['eligible_runs'] == report['analysis_runs']
                          and control['eligible_runs'] == control['analysis_runs'] and capture_complete)
            report['qps_change_percent_vs_control'] = (report['qps'] / control['qps'] - 1) * 100 if comparable else None
            report['comparison_status'] = ('paired_same_workflow' if comparable else
                                           'no_matching_control' if control is None else
                                           'capture_missing_or_incomplete' if not capture_complete else 'incomplete_or_failed_runs')
            observations[layer] = report
        conditions.append({'event': 'overview_condition',
                           'condition_id': hashlib.sha256(identity.encode()).hexdigest()[:12],
                           'condition': {key: business[key] for key in CONDITION_FIELDS if key in business},
                           'actual_memory': params.get('observed_arena_memory'),
                           'actual_memory_variants_for_same_business': variants,
                           'memory_note': 'different observed memory profiles remain separate' if variants > 1 else None,
                           'measurement_window': params.get('measurement_window'),
                           'control': control, 'layers': observations,
                           'missing_selected_layers': [layer for layer in LAYERS
                               if any(p['suite'] == layer for p in plans) and layer not in layers],
                           'pairing_status': 'unpaired_incomplete_identity' if 'unpaired_plan' in params else 'checked_parameters_and_actual_memory'})
    return workflow, plans, conditions, issues


def compact_condition(condition):
    """Column definitions are emitted once; identity checks precede compaction."""
    def rounded(value):
        return float(format(value, '.6g')) if isinstance(value, (int, float)) else value
    control = condition['control']
    memory = condition['actual_memory']
    memory_short = None if memory is None else {
        side: sorted({(item['memory_mode'], item['hugepage_bytes']) for item in profiles})
        for side, profiles in memory.items()}
    status_names = {'paired_same_workflow': 'paired', 'no_matching_control': 'no_control',
                    'capture_missing_or_incomplete': 'capture_gap',
                    'incomplete_or_failed_runs': 'invalid_runs'}
    layers = {}
    for name, row in condition['layers'].items():
        captures = row['capture_statuses']
        layers[name] = [rounded(row['qps']), rounded(row['qps_change_percent_vs_control']),
                       status_names.get(row['comparison_status'], row['comparison_status']),
                       row['eligible_runs'], row['analysis_runs'], captures.get('recorded', 0),
                       captures.get('incomplete', 0), captures.get('missing', 0)]
    return {'event': 'overview_condition', 'id': condition['condition_id'],
            'business': [condition['condition'].get(key) for key in CONDITION_FIELDS],
            'control': [rounded(control[key]) for key in
                        ('qps', 'avg_us', 'p99_upper_us', 'eligible_runs', 'analysis_runs')]
                       if control else None,
            'layers': layers, 'memory': memory_short,
            'memory_variants': condition['actual_memory_variants_for_same_business'],
            'missing_layers': condition['missing_selected_layers'],
            'pairing': 'checked' if condition['pairing_status'] == 'checked_parameters_and_actual_memory'
                       else 'incomplete_identity'}


def print_report(root, limit=100, max_bytes=65536, output=print, detail=False):
    used = 0
    def emit(record):
        nonlocal used
        text = json.dumps(record, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        length = len(text.encode()) + 1
        if used + length > max_bytes - 1024:
            return False
        output(text); used += length; return True
    try:
        workflow, plans, conditions, issues = overview(root)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        emit({'event': 'overview_error', 'reason': type(exc).__name__, 'source': 'workflow-index.json',
              'note': 'missing, malformed or unsupported workflow; source retained locally'})
        output(json.dumps({'event': 'overview_end', 'read_errors': 1, 'complete': False}))
        return 2
    emit({'event': 'overview_scope', 'directory': str(root.resolve()), 'workflow_status': workflow.get('status'),
          'scope': 'Saved evidence from one workflow only; no hardware revalidation or no-fallback claim. P99 is a histogram bucket upper bound. Changes versus control describe observed instrumentation perturbation, not causality.',
          'unimplemented_observation_details': GAPS,
          'format': 'full' if detail else 'compact_columns',
          'columns': None if detail else {
              'business': CONDITION_FIELDS,
              'control': ['qps', 'avg_us', 'p99_upper_us', 'eligible_runs', 'analysis_runs'],
              'layer': ['qps', 'qps_change_percent_vs_control', 'comparison_status', 'eligible_runs',
                        'analysis_runs', 'capture_recorded_runs', 'capture_incomplete_runs', 'capture_missing_runs'],
              'memory_per_role': ['actual_mode', 'hugepage_bytes'],
              'comparison_status': {'paired': 'same-workflow full parameters/window/collector/actual arena matched',
                                    'no_control': 'no exactly matching control',
                                    'capture_gap': 'capture missing or incomplete',
                                    'invalid_runs': 'failed or incomplete workload evidence'},
              'note': 'Numbers rounded to six significant digits; memory display is abbreviated but pairing uses full actual arena profiles. Full parameters, timing windows and per-run evidence remain in analysis/<plan>.json.'}})
    printed_plans = sum(emit(plan) for plan in plans)
    printed_conditions = 0
    for condition in conditions[:limit]:
        printed_conditions += emit(condition if detail else compact_condition(condition))
    printed_issues = sum(emit({'event': 'overview_issue', **issue}) for issue in issues)
    omitted = len(plans) - printed_plans + len(conditions) - printed_conditions + len(issues) - printed_issues
    output(json.dumps({'event': 'overview_end', 'selected_plans': len(plans), 'printed_plans': printed_plans,
                       'conditions': len(conditions), 'printed_conditions': printed_conditions,
                       'issues': len(issues), 'printed_issues': printed_issues,
                       'omitted_records': omitted, 'complete': not omitted and not issues,
                       'stdout_budget_bytes': max_bytes,
                       'scope': 'Missing/failed evidence remains missing/failed; saved workload and capture statuses are unchanged.'}, separators=(',', ':')))
    return 2 if issues or not plans else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--limit', type=int, default=100, help='maximum condition records')
    parser.add_argument('--max-bytes', type=int, default=65536)
    parser.add_argument('--detail', action='store_true', help='expanded condition records; may exceed default output budget')
    args = parser.parse_args()
    if not 1 <= args.limit <= 10000 or not 2048 <= args.max_bytes <= 1048576:
        parser.error('limit requires 1..10000; max-bytes requires 2048..1048576')
    return print_report(args.directory, args.limit, args.max_bytes, detail=args.detail)


if __name__ == '__main__':
    raise SystemExit(main())
