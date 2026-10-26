#!/usr/bin/env python3
"""Recompute N.1 capture/terminal coverage; never run or decode a workload."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SOURCE = ROOT / 'tmp_log/20261026/1403-007'
EVIDENCE = ROOT / 'docs/fbthrift-analysis/evidence/20261026-n-profile-status.json'
HASHES = {
    'server': '99d196e7c26d57d1d1520e985224a0083fba2b8947d06ba98c6e1a3dc65dba95',
    'client': '2e8fe1b2bac1f262939ba39a6b060920ea963e0cc5e2c0c77381666cb841b7e2',
}


def parse(raw):
    rows, issues = [], []
    for number, line in enumerate(raw.decode().splitlines(), 1):
        if not line.startswith('{'):
            continue
        try:
            value = json.loads(line)
        except ValueError:
            issues.append(f'invalid_json_line:{number}')
            continue
        if isinstance(value, dict):
            rows.append((number, value, hashlib.sha256(line.encode()).hexdigest()))
    return rows, issues


def analyze(raw, source_name='tmp_log/20261026/1403-007'):
    records, issues = parse(raw)
    plans = [(n, r) for n, r, _ in records if r.get('kind') == 'tcp-tx-pool' and
             r.get('profile_mode') == 'perf-record']
    runs = [(n, r) for n, r, _ in records if 'parameters' in r and 'profile_decode' in r]
    if len(plans) != 1 or len(runs) != 2:
        issues.append('unexpected_plan_or_run_count')
    plan_line, plan = plans[0] if plans else (None, {})
    selected = {}
    for event in ('scope', 'baseline_end', 'profile_scope', 'profile_end', 'tuning_end'):
        matching = [(n, r) for n, r, _ in records if r.get('event') == event]
        if len(matching) != 1:
            issues.append(f'unexpected_{event}_count')
        line, record = matching[0] if matching else (None, {})
        selected[event] = {'source_line': line, **record}

    extracted = []
    for line, run in runs:
        rid = run.get('run_id')
        if run.get('status') != 'completed' or run.get('error') is not None:
            issues.append(f'{rid}:capture_not_completed')
        profile = run.get('profile', {})
        expected_profile = {'mode': 'perf-record', 'frequency': 99, 'call_graph': 'dwarf,8192',
                            'duration_seconds': 10, 'decode_timeout_seconds': 60,
                            'detail': 'summary', 'inline': False, 'decode': True}
        if profile != expected_profile:
            issues.append(f'{rid}:unexpected_profile_contract')
        endpoints = {}
        for role in ('server', 'client'):
            dec = run.get('profile_decode', {}).get(role, {})
            tc = dec.get('thread_coverage', {})
            reports = tc.get('report_inventory', {})
            steps = dec.get('steps', {})
            if (dec.get('status') != 'valid' or dec.get('failed_steps') != [] or
                    set(steps) != {'header', 'buildids', 'self', 'children', 'script'} or
                    any(step.get('status') != 'valid' or step.get('returncode') != 0
                        for step in steps.values())):
                issues.append(f'{rid}:{role}:decode_not_valid')
            if (tc.get('status') != 'valid' or not tc.get('inventory_complete') or
                    tc.get('omitted_due_to_limit') != 0 or
                    tc.get('sampled_tids_omitted') != 0 or tc.get('reported_tids_omitted') != 0 or
                    set(tc.get('sampled_tids', [])) != set(tc.get('reported_tids', [])) or
                    not tc.get('sample_count') or set(reports) != {'self', 'children'} or
                    any(not report.get('complete') or report.get('missing_sampled_tids') != []
                        for report in reports.values())):
                issues.append(f'{rid}:{role}:thread_coverage_not_complete')
            phases = run.get('diagnostic_phases', {}).get(role, {})
            if (set(phases) != {'raw_retrieval', 'decode', 'decode_retrieval'} or
                    any(phase.get('status') != 'completed' for phase in phases.values())):
                issues.append(f'{rid}:{role}:phase_not_completed')
            endpoints[role] = {
                'decode_status': dec.get('status'), 'decode_elapsed_seconds': dec.get('elapsed_seconds'),
                'decode_timeout_seconds': dec.get('timeout_seconds'), 'raw_data_bytes': dec.get('input_bytes'),
                'representation': dec.get('representation'), 'thread_coverage': tc,
                'symbol_quality': dec.get('symbol_quality'),
                'decode_step_outcomes': {name: {key: step.get(key) for key in
                    ('status', 'returncode', 'elapsed_seconds', 'stdout_bytes', 'stderr_bytes',
                     'stderr_tail_truncated', 'symbolization_warnings')}
                    for name, step in steps.items()},
                'diagnostic_phases': phases,
            }
        extracted.append({'source_line': line, 'run_id': rid, 'capture_reported_status': run.get('status'),
                          'error': run.get('error'), 'parameters': run.get('parameters'),
                          'profile_contract': profile, 'endpoints': endpoints})
    pool_configs = [(r.get('parameters', {}).get('tcp_tx_pool_slots'),
                     r.get('parameters', {}).get('tcp_tx_pool_bytes')) for _, r in runs]
    if pool_configs != [(0, 0), (16, 131072)]:
        issues.append('unexpected_pool_control_pair')

    baseline, profile_end = selected['baseline_end'], selected['profile_end']
    if (baseline.get('runs') != 0 or baseline.get('complete') is not False or
            {e.get('reason') for e in baseline.get('errors', [])} !=
            {'no_selected_diagnostic_control', 'no_control_runs'}):
        issues.append('baseline_print_failure_differs')
    if (profile_end.get('matching_runs') != 2 or profile_end.get('completed_run_records') != 0 or
            profile_end.get('next_offset') != 0 or profile_end.get('budget_blocked_run_offset') != 0 or
            profile_end.get('read_errors') != 0 or profile_end.get('remaining_runs') != 2 or
            profile_end.get('stop_reason') != 'next_complete_run_exceeds_remaining_budget'):
        issues.append('profile_print_budget_failure_differs')
    totals = {'captured_process_pairs': len(extracted), 'decoded_endpoints': 0,
              'samples': 0, 'raw_data_bytes': 0, 'decoder_seconds_sum': 0.0,
              'raw_retrieval_bytes': 0, 'raw_retrieval_seconds_sum': 0.0,
              'decode_retrieval_bytes': 0, 'decode_retrieval_seconds_sum': 0.0}
    for run in extracted:
        for endpoint in run['endpoints'].values():
            totals['decoded_endpoints'] += endpoint['decode_status'] == 'valid'
            totals['samples'] += endpoint['thread_coverage'].get('sample_count', 0)
            totals['raw_data_bytes'] += endpoint.get('raw_data_bytes') or 0
            totals['decoder_seconds_sum'] += endpoint.get('decode_elapsed_seconds') or 0
            for phase in ('raw_retrieval', 'decode_retrieval'):
                p = endpoint['diagnostic_phases'].get(phase, {})
                totals[phase + '_bytes'] += p.get('bytes', 0)
                totals[phase + '_seconds_sum'] += p.get('elapsed_seconds', 0)
    text = raw.decode()
    gates = {role: value in text for role, value in HASHES.items()}
    if not all(gates.values()):
        issues.append('expected_binary_hash_gate_text_missing')
    return {
        'schema_version': 1, 'event': 'tcp_tx_pool_profile_terminal_audit',
        'status': 'capture_complete_terminal_readout_missing' if not issues else 'audit_incomplete',
        'issues': issues,
        'source': {'path': source_name, 'sha256': hashlib.sha256(raw).hexdigest(),
                   'bytes': len(raw), 'lines': len(text.splitlines()), 'json_records': len(records),
                   'json_record_index': [{'line': n, 'event': r.get('event', r.get('run_id', r.get('kind'))),
                                          'sha256_without_line_ending': h} for n, r, h in records]},
        'scope': 'Offline N.1 review of operator terminal text; SDK N.0 has separate evidence. No target access or new load.',
        'plan': {'source_line': plan_line, **plan},
        'identity': {
            'binary_sha256_preflight_expected': HASHES,
            'hash_gate_literals_observed': gates,
            'gate_observation': 'The pasted set -e shell checks both hashes before printing the result root and executing the plan; continuation is consistent with successful preflight checks.',
            'limit': 'No per-run endpoint identity metadata, current repository SHA, shared-library hashes or RPC host boot identity was printed; shell checks are not substituted for those records.',
            'tested_runtime_association': 'Expected binary hashes match the previously measured M binaries, whose source association was 84c0d0c80e; no new build or deployment is shown.'},
        'runs': extracted, 'totals': totals,
        'execution_cost_scope': {
            'nominal_workload_lower_bound_seconds': plan.get('workload_seconds_lower_bound'),
            'whole_workflow_wall_seconds': None,
            'reason': 'The log lacks the workload start/end wall-clock boundaries. Phase durations are measured individually; sums are not whole workflow elapsed time.',
            'artifact_transfer_scope': 'Transfers within the two-host test environment into its saved result directory; no artifact transfer to this analysis workspace.'},
        'terminal_readout': selected,
        'returned_performance': {'rpc_metrics_runs': 0, 'cpu_metrics_runs': 0, 'hotspot_runs': 0,
                                 'thread_hotspot_rows': 0, 'bpf_runs': 0,
                                 'sample_inventory_available': True,
                                 'actual_pool_hit_and_fault_counters_available': False},
        'not_established': [
            'QPS, RTT, business error counts, CPU/RPC, fault counts or pool hit counts for these two profiled runs.',
            'Any symbol hotspot, kernel function attribution, TCP fault cost, lock bottleneck or additive RPC latency split.',
            'Symbol resolution or unwind fidelity: decoder explicitly reports symbol_quality=not_assessed.',
            'Zero work on unsampled threads, CPU utilization from sample count, or performance improvement from successful capture.',
            'A repeated uninstrumented TCP performance result; this is one instrumented run per arm.'],
        'recovery': {
            'workload_rerun_required': False, 'decode_rerun_required_by_present_evidence': False,
            'directory': selected['profile_scope'].get('directory'),
            'workflow': selected['tuning_end'].get('workflow'),
            'read_only_outputs_needed': [
                'Metrics and endpoint identity/contract for both saved perf-record runs, using a reader that selects the profiling plan.',
                'Both endpoint self/children top symbols and selected TIDs from each saved decoded report, bounded with explicit omissions/continuation.',
                'Saved decode/collector status and original workload validation counters alongside the metrics.'],
            'do_not_infer': 'tuning_end completed is execution/analysis status; baseline_end incomplete and profile_end incomplete independently show that terminal evidence is missing.',
            'next_collection_gate': 'Read existing results before deciding whether syscall BPF or a new workload is justified.'}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=SOURCE)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    name = str(args.source.relative_to(ROOT)) if args.source.is_relative_to(ROOT) else str(args.source)
    result = analyze(args.source.read_bytes(), name)
    if args.check:
        if json.loads(EVIDENCE.read_text()) != result:
            raise SystemExit('saved evidence differs from terminal recomputation')
        print('verified N.1 capture and terminal gap; no workload executed')
    elif args.output:
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if not result['issues'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
