#!/usr/bin/env python3
"""Recompute the N.2 readout, retaining sample denominators and execution identity."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import statistics

ROOT = Path(__file__).resolve().parents[4]
SOURCE = 'tmp_log/20261026/1421-008'
PREVIOUS = 'tmp_log/20261026/1403-007'
CONTROL = 'tmp_log/20261026/1200-005'
OUTPUT = ROOT / 'docs/fbthrift-analysis/evidence/20261026-o-readout-results.json'


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def parse(raw):
    records = []
    for line, text in enumerate(raw.decode().splitlines(), 1):
        if text.startswith('{'):
            records.append((line, json.loads(text), sha(text.encode())))
    return records


def describe(values):
    return {'values': values, 'median': statistics.median(values),
            'minimum': min(values), 'maximum': max(values)}


def change(before, after):
    return {'off': before, 'on': after, 'change_percent': 100 * (after / before - 1)}


def without_control_port(argv):
    result = list(argv)
    index = result.index('-P')
    result[index + 1] = '<control-port>'
    return result


def expand_symbols(record):
    expanded = []
    for values in record['rows']:
        row = dict(zip(record['columns'], values))
        row['comm'] = record['comms'][row.pop('comm_index')]
        row['dso'] = record['dsos'][row.pop('dso_index')]
        expanded.append(row)
    return expanded


def analyze(raw, prior_raw, control_raw):
    records, prior, control = parse(raw), parse(prior_raw), parse(control_raw)
    issues = []
    events = {}
    for line, row, _ in records:
        events.setdefault(row.get('event'), []).append({'source_line': line, **row})

    def require(value, name):
        if not value:
            issues.append(name)

    def only(event):
        values = events.get(event, [])
        require(len(values) == 1, 'expected_one:' + event)
        return values[0] if values else {}

    scope = only('scope')
    baseline_end = only('baseline_end')
    sdk_begin, sdk_end = only('sdk_context_begin'), only('sdk_context_end')
    require(baseline_end.get('complete') and baseline_end.get('whole_population_printed') and
            baseline_end.get('printed_runs') == 2 and baseline_end.get('omitted_records') == 0 and
            baseline_end.get('error_count') == 0, 'incomplete_rpc_print')
    require(sdk_end.get('status') == 'complete' and sdk_end.get('printed_runs') == 3 and
            sdk_end.get('remaining_runs') == 0, 'incomplete_sdk_print')
    require('N_READOUT_EXIT=0' in raw.decode(), 'nonzero_or_missing_shell_exit')
    require(not any(r.get('event') in ('sdk_begin', 'sdk_run', 'runner', 'diagnostic_phase')
                    for _, r, _ in records), 'unexpected_new_execution_record')
    profile_ends = events.get('profile_end', [])
    require(len(profile_ends) == 2 and [r.get('next_offset') for r in profile_ends] == [1, None]
            and all(r.get('status') == 'page_complete' and r.get('completed_run_records') == 1
                    and r.get('read_errors') == 0 for r in profile_ends), 'incomplete_profile_print')

    old_sdk = {r['index']: r for _, r, _ in prior if r.get('event') == 'sdk_run'}
    old_profiles = {r['run_id']: r for _, r, _ in prior if 'profile_decode' in r and 'run_id' in r}
    sdk_runs, normalized_argv, configurations = [], {'server': [], 'client': []}, {'server': [], 'client': []}
    for run in events.get('sdk_context_run', []):
        original = old_sdk.get(run['index'], {})
        require(run.get('status') == 'complete' and run.get('issues') == [] and
                run.get('planned_identity') == run.get('recorded_identity'), 'sdk_run_incomplete:' + str(run['index']))
        endpoints = {}
        for role, endpoint in run['endpoints'].items():
            out = endpoint['stdout']
            previous = original.get('endpoints', {}).get(role, {})
            require(endpoint.get('planned_argv') == endpoint.get('recorded_argv'), 'sdk_argv_mismatch:' + role)
            require(out.get('omitted_bytes') == 0 and out.get('evidence_status') == 'complete_and_matches_record'
                    and sha(out['text'].encode()) == out.get('sha256') == out.get('recorded_sha256') ==
                    previous.get('stdout_sha256'), 'sdk_stdout_mismatch:' + role)
            require(endpoint.get('exit_recorded') == previous.get('exit') and
                    endpoint.get('binary_sha256_recorded') == previous.get('binary_sha256'),
                    'sdk_historical_identity_mismatch:' + role)
            config = [s.strip() for s in out['text'].splitlines()
                      if ':' in s and not s.startswith('Warning:')]
            normalized = without_control_port(endpoint['recorded_argv'])
            normalized_argv[role].append(normalized)
            configurations[role].append(config)
            values = previous.get('table', {}).get('tables', [{}])[0].get('values', [])
            printed_numeric = [line.split() for line in out['text'].splitlines()
                               if line.strip().startswith('64 ')][-1]
            require([float(v) for v in printed_numeric] == values, 'sdk_numeric_mismatch:' + role)
            endpoints[role] = {'binary_sha256': endpoint['binary_sha256_recorded'],
                'exit': endpoint['exit_recorded'], 'argv': endpoint['recorded_argv'],
                'configuration_lines': config, 'stdout_sha256': out['sha256'],
                'stdout_bytes': out['bytes'], 'table_original_columns': values,
                'original_1403_stdout_and_exit_match': out.get('sha256') == previous.get('stdout_sha256') and
                    endpoint.get('exit_recorded') == previous.get('exit')}
        sdk_runs.append({'source_line': run['source_line'], 'index': run['index'],
                         'repeat': run['repeat'], 'identity': run['recorded_identity'], 'endpoints': endpoints})
    argv_same = {role: len(values) == 3 and all(v == values[0] for v in values) for role, values in normalized_argv.items()}
    config_same = {role: len(values) == 3 and all(v == values[0] for v in values) for role, values in configurations.items()}
    require(all(argv_same.values()) and all(config_same.values()), 'sdk_configuration_drift')
    rates = [r['endpoints']['client']['table_original_columns'][-1] for r in sdk_runs]

    conditions = {r['c']: r for r in events.get('condition', [])}
    identities = {r['id']: r for r in events.get('identity', [])}
    contracts = {r['id']: r for r in events.get('contract', [])}
    runs = []
    for run in events.get('run', []):
        rid = run['run_id']
        condition = conditions[run['c']]
        require(rid in old_profiles, 'new_rpc_run_identity:' + rid)
        require(run.get('status') == ['completed', 'completed', 'valid', 'not_requested'] and
                run.get('issues') == [] and run.get('parse_errors') == 0, 'invalid_rpc_run:' + rid)
        require(len(run['windows']) == 1, 'unexpected_rpc_windows:' + rid)
        window = run['windows'][0]
        metrics = {key: dict(zip(scope['columns'][key], window[key])) for key in ('rpc', 'cpu', 'time')}
        r, c, t = metrics['rpc'], metrics['cpu'], metrics['time']
        require(r['error'] == r['timeout'] == r['cancelled'] == 0, 'business_errors:' + rid)
        derived = {'minor_faults_per_rpc': c['minor_faults'] / r['success'],
                   'client_cpu_average_cores_approximate': c['total_us_per_rpc'] * r['qps'] / 1e6,
                   'client_system_cpu_fraction_percent': 100 * c['system_us_per_rpc'] / c['total_us_per_rpc'],
                   'qps_times_mean_rtt_seconds': r['qps'] * r['mean_us'] / 1e6,
                   'resource_begin_read_ns': t['resource_begin_read_end_ns'] - t['resource_begin_ns'],
                   'resource_end_read_ns': t['resource_end_read_end_ns'] - t['resource_end_ns']}
        endpoint_profiles = {}
        for role in ('server', 'client'):
            select = lambda event: [x for x in events.get(event, []) if x.get('run_id') == rid and x.get('role') == role]
            decode = select('profile_decode')[0]
            require(decode['status'] == 'valid' and decode['thread_coverage']['status'] == 'valid',
                    'invalid_profile_decode:' + rid + ':' + role)
            require(decode['raw_data']['bytes'] == old_profiles[rid]['profile_decode'][role]['input_bytes'] and
                    decode['thread_coverage']['sample_count'] == old_profiles[rid]['profile_decode'][role]['thread_coverage']['sample_count'],
                    'profile_capture_identity_mismatch:' + rid + ':' + role)
            tables = select('perf_table')
            require(len(tables) == 2 and all(x['status'] == 'parsed' and not x['source_state']['truncated'] and
                    x['invalid_rows'] == 0 for x in tables), 'invalid_or_truncated_perf_tables:' + rid + ':' + role)
            symbols = [{**{k: x[k] for k in ('source_line', 'report', 'tid', 'event_name')},
                        'rows': expand_symbols(x)} for x in select('perf_symbols')]
            self_rows = [row for table in symbols if table['report'] == 'self' for row in table['rows']]
            copy_names = {'[k] __arch_copy_to_user', '[k] __arch_copy_from_user_opt'}
            copy_receive = copy_names | {'[k] __check_object_size.part.0', '[k] __skb_datagram_iter'}
            weights = lambda pred: sum(x['percent_by_original_column']['Overhead'] for x in self_rows if pred(x))
            bounds = {
                'named_copy_functions_self_percent': weights(lambda x: x['symbol'] in copy_names),
                'named_copy_check_datagram_functions_self_percent': weights(lambda x: x['symbol'] in copy_receive),
                'printed_kernel_self_percent': weights(lambda x: x['dso'] == '[kernel.kallsyms]'),
                'printed_unresolved_self_percent': weights(lambda x: x['unresolved_address']),
                'printed_self_percent': weights(lambda x: True),
                'named_symbol_self_percent': {name: weights(lambda x, name=name: x['symbol'] == name)
                                              for name in sorted(copy_receive)},
                'scope': 'Observed rounded self event weights across printed rows only. Nonoverlapping leaf rows may be added within this endpoint/event. Not a full category total, CPU utilization, RTT share, or exact timing; unprinted rows and unresolved symbols remain unclassified.'}
            endpoint_profiles[role] = {'decode': decode, 'tables': tables,
                'thread_selection': select('profile_thread_selection')[0],
                'tid_shares': select('perf_tid_share'), 'thread_rows': select('perf_thread'),
                'symbols': symbols, 'observed_self_weight_lower_bounds': bounds}
        runs.append({'source_line': run['source_line'], 'run_id': rid, 'parameters': condition['parameters'],
                     'measurement_profile': condition['measurement_profile'], 'contract': contracts[condition['contract']],
                     'identities': {role: identities[key] for role, key in condition['identities'].items()},
                     'metrics': metrics, 'derived': derived, 'pool': run['tcp_tx_pool'][0],
                     'profiles': endpoint_profiles})
    require(len(runs) == 2 and [r['parameters']['tcp_tx_pool_slots'] for r in runs] == [0, 16], 'unexpected_rpc_pair')

    def metric(run, key):
        return run['metrics']['rpc'].get(key, run['metrics']['cpu'].get(key, run['derived'].get(key)))

    keys = ('qps', 'mean_us', 'p99_upper_us', 'max_ms', 'total_us_per_rpc', 'user_us_per_rpc',
            'system_us_per_rpc', 'minor_faults', 'minor_faults_per_rpc')
    comparisons = {key: change(metric(runs[0], key), metric(runs[1], key)) for key in keys}
    old_tcp = [r for _, r, _ in control if r.get('event') == 'run' and 'tcp_tx_pool' in r]
    historical = {}
    for enabled in (False, True):
        arm = 'on' if enabled else 'off'
        old = [r for r in old_tcp if r['tcp_tx_pool'][0]['enabled'] == enabled]
        values = {}
        for key in keys:
            vals = []
            for run in old:
                w = run['windows'][0]
                mapped = {k: dict(zip(scope['columns'][k], w[k])) for k in ('rpc', 'cpu')}
                vals.append(mapped['rpc'].get(key, mapped['cpu'].get(key,
                    mapped['cpu']['minor_faults'] / mapped['rpc']['success'] if key == 'minor_faults_per_rpc' else None)))
            values[key] = describe(vals)
        historical[arm] = {'run_ids': [r['run_id'] for r in old], 'metrics': values}
    old_identities = [r['value'] for _, r, _ in control if r.get('event') == 'identity']
    identity_compare = {}
    for role in ('client', 'server'):
        current = runs[0]['identities'][role]['value']
        previous = [r for r in old_identities if r['role'] == role]
        identity_compare[role] = {'same_binary_sha256_as_M': all(r['binaries'] == current['binaries'] for r in previous),
            'same_boot_as_M': all(r['boot_id'] == current['boot_id'] for r in previous),
            'same_kernel_as_M': all(r['kernel'] == current['kernel'] for r in previous)}
    all_tables = events.get('perf_table', [])
    all_symbols = [x for run in runs for p in run['profiles'].values() for x in p['symbols']]
    total_rows = sum(len(x['rows']) for x in all_symbols)
    omissions = {
        'source_table_rows': sum(r['rows_read'] for r in all_tables),
        'printed_symbol_rows': total_rows,
        'unprinted_table_rows': sum(r['rows_read'] for r in all_tables) - total_rows,
        'unprinted_symbols_in_selected_threads': sum(r['omitted_symbols'] for r in events.get('perf_thread', [])),
        'unselected_tid_endpoints': sum(r['omitted_tids'] for r in events.get('profile_thread_selection', [])),
        'unresolved_address_rows_in_all_source_tables': sum(r['unresolved_address_rows'] for r in all_tables),
        'printed_symbols_truncated_to_160_chars': sum(r['symbol_truncated'] for x in all_symbols for r in x['rows']),
        'scope': 'Counts are table rows, not distinct functions or samples; self/children rows overlap semantically.'}
    return {'schema_version': 1, 'status': 'readout_complete_with_attribution_limits' if not issues else 'audit_incomplete',
        'issues': issues, 'sources': [{'path': path, 'sha256': sha(data), 'bytes': len(data),
              'lines': len(data.decode().splitlines())} for path, data in
              ((SOURCE, raw), (PREVIOUS, prior_raw), (CONTROL, control_raw))],
        'json_records': len(records), 'event_counts': dict(Counter(r.get('event') for _, r, _ in records)),
        'record_index': [{'line': n, 'event': r.get('event'), 'run_id': r.get('run_id'),
                          'sha256_without_line_ending': h} for n, r, h in records],
        'execution_accounting': {'new_workloads': 0, 'new_captures': 0, 'new_decodes': 0,
                                'previous_sdk_runs_reprinted': 3, 'previous_profiled_rpc_runs_reprinted': 2,
                                'reason': 'Read-only N.2 command; SDK index, exits and stdout SHA match 1403; RPC run IDs, raw bytes and samples match 1403.'},
        'terminal_completeness': {'sdk': sdk_end, 'rpc': baseline_end, 'profiles': profile_ends,
                                  'shell_exit': 0, 'omissions': omissions},
        'sdk': {'plan': sdk_begin, 'runs': sdk_runs, 'argv_identical_except_control_port_by_role': argv_same,
                'printed_configuration_identical_by_role': config_same,
                'client_message_rate_Mpps': {**describe(rates), 'max_over_min': max(rates) / min(rates)},
                'limits': ['Same saved argv/configuration does not establish actual CPU placement, frequency, NUMA residency or interference.',
                           'No new SDK CPU, scheduling or device counters; configured affinity is a four-CPU set, not one pinned core.',
                           'Default order remains unknown; no equivalence with RPC explicit OL is inferred.',
                           'No stable SEND capacity baseline from the 10.71-fold run range.']},
        'tcp_runs': runs, 'pool_pair_changes': comparisons,
        'M_uninstrumented_comparison': {'identity': identity_compare, 'arms': historical,
            'limit': 'M has three uninstrumented runs per arm; N has one perf-record run per arm. Same binaries/boot do not equal simultaneous environmental state. Do not average these populations or identify profiler overhead by subtraction.'},
        'interpretation': [
            'Client TX pool eliminates most observed minor faults but does not establish an end-to-end QPS or CPU gain; keep optional.',
            'Named kernel copy/check/datagram leaf costs remain large in both arms. Reducing client encoding allocation does not remove TCP socket copies.',
            'The server IO thread accounts for about 80% of this process event weight; its CPU workers are not shown to saturate.',
            'Client active EventBase thread accounts for about 100% of this process event weight, not 100% of a physical core.',
            'Unresolved libc addresses are not labeled memcpy; children EventBase/CPU executor frames contain descendants and are not additive self hotspots.',
            'No app phase spans, raw callchains, same-window server CPU or device/DRAM counters returned; additive RTT decomposition and network/DRAM saturation are not established.'],
        'measurement_boundaries': scope}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    result = analyze(*((ROOT / p).read_bytes() for p in (SOURCE, PREVIOUS, CONTROL)))
    text = json.dumps(result, indent=2, ensure_ascii=False) + '\n'
    if args.check:
        if OUTPUT.read_text() != text:
            raise SystemExit('Evidence differs from replay')
    else:
        OUTPUT.write_text(text)
    print(json.dumps({'status': result['status'], 'issues': result['issues'],
                      'output': str(OUTPUT.relative_to(ROOT))}))
    if result['issues']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
