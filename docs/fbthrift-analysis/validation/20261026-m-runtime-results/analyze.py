#!/usr/bin/env python3
"""Recompute M runtime A/B results from terminal evidence; never access hosts."""
import argparse
from collections import Counter
import copy
import hashlib
import importlib.util
import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
SOURCE = ROOT / 'tmp_log/20261026/1200-005'
OUTPUT = ROOT / 'docs/fbthrift-analysis/evidence/20261026-m-runtime-results.json'
HELPER = HERE.parent / '20261026-l-results/analyze.py'
spec = importlib.util.spec_from_file_location('l_evidence_helpers', HELPER)
l = importlib.util.module_from_spec(spec)
spec.loader.exec_module(l)
EVENTS = {'scope', 'identity', 'contract', 'condition', 'run', 'summary', 'baseline_end'}
ZERO_COUNTERS = l.ZERO_COUNTERS


def blocks(records):
    result, active = [], None
    for line, row in records:
        if row.get('event') == 'scope':
            if active is not None:
                raise ValueError('unterminated baseline block')
            active = []
        if active is not None and row.get('event') in EVENTS:
            active.append((line, row))
            if row['event'] == 'baseline_end':
                result.append(active)
                active = None
    if active is not None:
        raise ValueError('unterminated baseline block')
    if len({x[0][1]['workflow'] for x in result}) != len(result):
        raise ValueError('repeated workflow: explicit deduplication required')
    return result


def ratio(numerator, denominator):
    return numerator / denominator if l.finite(numerator) and l.finite(denominator) and denominator else None


def near(a, b):
    return a is None and b is None or l.finite(a) and l.finite(b) and math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-10)


def decode_run(line, row, columns):
    if len(row['windows']) != 1:
        raise ValueError('expected exactly one business window')
    raw = row['windows'][0]
    window = {key: l.vector(columns[key], raw[key]) for key in ('rpc', 'cpu', 'time')}
    rpc, cpu, time = (window[key] for key in ('rpc', 'cpu', 'time'))
    qps = ratio(rpc['success'] * 1e9, rpc['elapsed_ns'])
    if not near(qps, rpc['qps']):
        raise ValueError('QPS disagrees with count/window')
    if time['rpc_end_ns'] - time['rpc_begin_ns'] != rpc['elapsed_ns']:
        raise ValueError('RPC timestamp/window mismatch')
    for point in ('begin', 'end'):
        if time['resource_' + point + '_ns'] - time['rpc_' + point + '_ns'] != time[point + '_offset_ns']:
            raise ValueError('resource offset mismatch')
    metrics = dict(qps=qps, mean_us=rpc['mean_us'], p99_upper_us=rpc['p99_upper_us'], max_ms=rpc['max_ms'],
                   client_cpu_us_per_rpc=cpu['total_us_per_rpc'], client_user_us_per_rpc=cpu['user_us_per_rpc'],
                   client_system_us_per_rpc=cpu['system_us_per_rpc'])
    metrics.update({'client_' + name: cpu[name] for name in (
        'voluntary_context_switches', 'involuntary_context_switches', 'minor_faults', 'major_faults')})
    metrics['client_minor_faults_per_window_success'] = ratio(cpu['minor_faults'], rpc['success'])
    metrics['client_cpu_cores_over_rpc_elapsed_approx'] = (
        cpu['total_us_per_rpc'] * qps / 1e6 if l.finite(cpu['total_us_per_rpc']) else None)
    metrics['QPS_times_cohort_RTT_approx'] = qps * rpc['mean_us'] / 1e6
    transport = {}
    for role, raw_transport in row['transport'].items():
        if raw_transport.get('status') == 'not_applicable':
            transport[role] = copy.deepcopy(raw_transport)
            continue
        values = l.vector(columns['transport'], raw_transport['v'])
        contributors = l.vector(columns['transport'], raw_transport['n'])
        printed = l.vector(columns['transport_ratios'], raw_transport['ratios'])
        derived = {'WR/post': ratio(values['send_wrs'], values['post_calls']),
                   'WR/send_CQE': ratio(values['send_wrs'], values['send_cqes']),
                   'empty_polls/polls': ratio(values['empty_polls'], values['poll_calls'])}
        if any(not near(derived[key], printed[key]) for key in derived):
            raise ValueError('transport ratio mismatch')
        transport[role] = {key: value for key, value in raw_transport.items() if key not in ('v', 'n', 'ratios')}
        transport[role].update(counters=values, contributors=contributors, ratios=derived,
                              all_counter_contributors_complete=all(value == raw_transport['records'] for value in contributors.values()))
    return {key: copy.deepcopy(row[key]) for key in ('run_id', 'source', 'analysis', 'repeat_index', 'contract', 'status', 'parse_errors', 'issues', 'c')} | {
        'source_line': line, 'window': window, 'metrics': metrics, 'transport': transport,
        'tcp_tx_pool': copy.deepcopy(row.get('tcp_tx_pool'))}


def compare(off, on):
    return {'off_median': off['median'], 'on_median': on['median'],
            'on_over_off': ratio(on['median'], off['median']),
            'change_percent': (on['median'] / off['median'] - 1) * 100
                if l.finite(on['median']) and l.finite(off['median']) and off['median'] else None,
            'observed_ranges_overlap': not (off['max'] < on['min'] or on['max'] < off['min'])
                if off['n'] and on['n'] else None}


def parse_experiment(batch, runners):
    scope_line, scope = batch[0]
    columns = scope['columns']
    identity, contracts, conditions, summaries, runs = {}, {}, {}, {}, []
    for line, row in batch:
        event = row['event']
        if event == 'identity':
            if l.digest(l.canonical(row['value']).encode()) != row['id']:
                raise ValueError('identity fingerprint mismatch')
            identity[row['value']['role']] = {'source_line': line, **row}
        elif event == 'contract':
            contracts[row['id']] = {'source_line': line, **row,
                **{role: {**row[role], 'flags': l.vector(columns['contract_flags'], row[role]['flags'])}
                   for role in ('client', 'server')}}
        elif event == 'condition':
            conditions[row['c']] = {'source_line': line, **row}
        elif event == 'summary':
            summaries[row['c']] = {'source_line': line, **row}
        elif event == 'run':
            runs.append(decode_run(line, row, columns))
    if len({row['run_id'] for row in runs}) != len(runs):
        raise ValueError('duplicate run ID')
    end_line, end = batch[-1]
    if (not end['complete'] or not end['whole_population_printed'] or end['omitted_runs'] or
            end['error_count'] or end['runs'] != len(runs) or end['printed_runs'] != len(runs)):
        raise ValueError('incomplete terminal population')
    for row in runs:
        if row['run_id'] not in runners:
            raise ValueError('missing runner completion')
        runner_line, runner = runners[row['run_id']]
        if runner['parameters'] != conditions[row['c']]['parameters']:
            raise ValueError('runner/condition parameter mismatch')
        row['runner_source_line'] = runner_line
        row['runner_status'] = runner['status']
    for index, condition in conditions.items():
        selected = [row for row in runs if row['c'] == index]
        if len(selected) != 3 or {row['repeat_index'] for row in selected} != {0, 1, 2}:
            raise ValueError('not three distinct repetitions')
        if {row['contract'] for row in selected} != {condition['contract']}:
            raise ValueError('contract mixed within condition')
        if any(condition['identities'][role] != identity[role]['id'] for role in identity):
            raise ValueError('condition identity mismatch')
        condition['run_ids'] = [row['run_id'] for row in selected]
        condition['metrics'] = {key: l.stats([row['metrics'][key] for row in selected]) for key in selected[0]['metrics']}
        summary = summaries[index]
        for key, vector in zip(columns['summary'], summary['v']):
            expected = [condition['metrics'][key][stat] for stat in columns['summary_stat']]
            if any(not near(a, b) for a, b in zip(expected, vector)):
                raise ValueError('printed summary mismatch')
        condition['printed_summary_matches_recomputed'] = True
        condition['summary_source_line'] = summary['source_line']
        condition['transport_summary'] = {}
        for role in ('client', 'server'):
            if 'counters' not in selected[0]['transport'][role]:
                condition['transport_summary'][role] = {'status': 'not_applicable'}
                continue
            condition['transport_summary'][role] = {
                section: {key: l.stats([row['transport'][role][section][key] for row in selected])
                          for key in selected[0]['transport'][role][section]}
                for section in ('counters', 'ratios')}
        pools = [row['tcp_tx_pool'][0] for row in selected if row['tcp_tx_pool']]
        condition['tcp_tx_pool_summary'] = {
            'records': len(pools), 'missing_records': len(selected) - len(pools),
            'statuses': dict(Counter(pool.get('status', 'missing') for pool in pools)),
            'enabled_values': list(dict.fromkeys(pool.get('enabled') for pool in pools)),
            'metrics': {key: l.stats([pool.get(key) for pool in pools], expected=len(selected))
                        for key in pools[0] if type(pools[0][key]) in (int, float)} if pools else {}}
    if set(conditions) != {0, 1}:
        raise ValueError('unexpected A/B condition IDs')
    experiment = Path(scope['workflow']).name
    expected_parameters = ({'callback_batch_writes': (0, 1)} if experiment == 'callback'
                           else {'tcp_tx_pool_slots': (0, 16), 'tcp_tx_pool_bytes': (0, 131072)})
    if any(tuple(conditions[index]['parameters'][key] for index in (0, 1)) != expected
           for key, expected in expected_parameters.items()):
        raise ValueError('on/off parameter labels differ')
    flag_differences = {}
    off_contract, on_contract = (contracts[conditions[index]['contract']] for index in (0, 1))
    for role in ('client', 'server'):
        if off_contract[role]['placement'] != on_contract[role]['placement'] or off_contract['timing'] != on_contract['timing']:
            raise ValueError('placement or timing differs between arms')
        flag_differences[role] = {key: [off_contract[role]['flags'][key], on_contract[role]['flags'][key]]
                                 for key in columns['contract_flags']
                                 if off_contract[role]['flags'][key] != on_contract[role]['flags'][key]}
    result = {'workflow': scope['workflow'], 'source_lines': [scope_line, end_line], 'scope': scope,
              'identity': identity, 'contracts': contracts, 'conditions': list(conditions.values()), 'runs': runs,
              'print_end': {'source_line': end_line, **end},
              'explicit_contract_flag_differences': flag_differences,
              'on_vs_off': {key: compare(conditions[0]['metrics'][key], conditions[1]['metrics'][key])
                            for key in conditions[0]['metrics']}}
    result['transport_on_vs_off'] = {role: {
        section: {key: compare(conditions[0]['transport_summary'][role][section][key], conditions[1]['transport_summary'][role][section][key])
                  for key in conditions[0]['transport_summary'][role][section]}
        for section in ('counters', 'ratios')} for role in ('client', 'server')
        if 'counters' in conditions[0]['transport_summary'][role]}
    urma_transports = [row['transport'][role] for row in runs for role in ('client', 'server')
                       if 'counters' in row['transport'][role]]
    result['checks'] = {'runner_completed': sum(row['runner_status'] == 'completed' for row in runs),
        'run_statuses': dict(Counter('/'.join(row['status']) for row in runs)),
        'business_errors': {key: sum(row['window']['rpc'][key] for row in runs) for key in ('error', 'timeout', 'cancelled')},
        'parse_errors': sum(row['parse_errors'] for row in runs),
        'resource_begin_offset_ns': l.stats([row['window']['time']['begin_offset_ns'] for row in runs]),
        'resource_end_offset_ns': l.stats([row['window']['time']['end_offset_ns'] for row in runs]),
        'latency_count_minus_window_success': [row['window']['rpc']['latency_count'] - row['window']['rpc']['success'] for row in runs],
        'all_urma_counter_contributors_complete': all(row['all_counter_contributors_complete']
            for row in urma_transports) if urma_transports else None,
        'urma_zero_counters': {key: all(row['counters'][key] == 0 for row in urma_transports)
                              for key in ZERO_COUNTERS} if urma_transports else None}
    return result


def analyze(source=SOURCE):
    raw = source.read_bytes()
    records = l.json_records(raw.decode())
    runners = {row['run_id']: (line, row) for line, row in records if 'run_id' in row and 'event' not in row}
    experiments = {Path(batch[0][1]['workflow']).name: parse_experiment(batch, runners) for batch in blocks(records)}
    if set(experiments) != {'callback', 'tcp-pool'} or len(runners) != 12:
        raise ValueError('unexpected experiment population')
    identities = experiments['callback']['identity']
    if any(identities[role]['value'] != experiments['tcp-pool']['identity'][role]['value'] for role in identities):
        raise ValueError('different binary/host identities between A/B workflows')
    functional = [{'source_line': line, **row} for line, row in records if row.get('event') == 'overview_plan']
    sdk = [{'source_line': line, **row} for line, row in records if row.get('event', '').startswith('sdk')]
    historical = {}
    for name in ('k', 'l'):
        path = ROOT / ('docs/fbthrift-analysis/evidence/20261026-' + name + '-results.json')
        evidence = json.loads(path.read_text())
        old_identity = ({row['identity']['role']: row['identity'] for row in evidence['identity'] if 'identity' in row}
                        if name == 'k' else {role: row['value'] for role, row in evidence['identities'].items()})
        historical[name] = {'source': str(path.relative_to(ROOT)), 'sha256': l.digest(path.read_bytes()),
            'kernel_same_by_role': {role: old_identity[role]['kernel'] == identities[role]['value']['kernel'] for role in identities},
            'binary_sha256_same_by_role': {role: old_identity[role]['binaries'] == identities[role]['value']['binaries'] for role in identities},
            'boot_id_same_by_role': {role: old_identity[role].get('boot_id') == identities[role]['value']['boot_id']
                                    if old_identity[role].get('boot_id') else None for role in identities}}
    return {'schema_version': 1, 'date': '2026-10-26', 'source': str(source.relative_to(ROOT)),
        'source_bytes': len(raw), 'source_lines': len(raw.splitlines()), 'source_sha256': l.digest(raw),
        'json_record_count': len(records), 'event_counts': dict(Counter(row.get('event', 'runner' if 'run_id' in row else row.get('kind', 'unknown')) for _, row in records)),
        'record_index': [{'line': line, 'event': row.get('event', 'runner' if 'run_id' in row else row.get('kind', 'unknown')),
                          'run_id': row.get('run_id'), 'sha256': l.digest(l.canonical(row).encode())} for line, row in records],
        'functional': {'plans': functional, 'reported_completed': sum(row['run_statuses'].get('completed', 0) for row in functional),
            'scope': '31 runs reported passed by overview; no individual functional run IDs, counters or binary identities printed in this block.'},
        'sdk_context': {'records': sdk, 'unique_reported_process_pairs': sum(row['event'] == 'sdk_run' for row in sdk),
            'completed': 0, 'scope': 'Preserved failed M.0 output precedes M.1; no additional SDK run is inferred from duplicated shell instructions or this review. Not RPC baseline data. First M.1 block stops at SDK guard; later block omits guard and actually executes RPC.'},
        'historical_identity_comparison': historical,
        'experiments': experiments,
        'findings': [
            '31 functional runs reported passed; 12 independent control runs completed and printed without omission. QPS, cohort RTT and approximate client resource metrics are available; no new app, PMU, record, BPF, server CPU, per-thread or device counters.',
            'Callback0/1 has zero callback_batched_writes on every client/server connection aggregate with complete contributor coverage. No deferred write-path hit is demonstrated; near-equal QPS/CPU cannot validate the intended batching benefit. Larger max RTT observations need targeted tail analysis, not a causal verdict from three samples.',
            'TCP pool16 hits the factory with every successful buffer returned, peak5 slots of16, zero miss/oversize/metadata failure/live slots. Minor faults collapse, but QPS/RTT do not improve and median total/system CPU rise with overlapping ranges. This weakens minor faults as the dominant end-to-end bottleneck; no stack evidence locates remaining CPU cost.',
            'The TCP pool enabled first run has1421 involuntary switches versus5..21 in the other TCP runs. CPU/user/system and voluntary-switch differences must retain this outlier; host scheduling/IRQ/stack evidence is absent.',
            'K/L and M report the same running kernel; L and M also report identical boot IDs. New M binary hashes differ from K/L, so use the same-M A/B for attribution and do not confuse historical perf tool version with running kernel identity.'
        ],
        'limits': [
            'QPS uses completions within15s; RTT distribution is the cohort of requests started within15s. Some callback runs have different counts at boundaries. P99 is a histogram upper bound, and medians are computed independently per column.',
            'CPU/RPC is already normalized from client getrusage resource windows. Begin/end offsets and read brackets are preserved; no server CPU or additive complete RTT stage split can be reconstructed.',
            'Transport/pool counters include warmup/drain and teardown respectively; do not divide them by15s business counts to claim rates or per-RPC values. due_continuations are user-space continuation callbacks, not kernel IRQ/wakeup counts.',
            'Zero URMA staging counters do not prove whole-RPC no-copy or no-allocation. TCP ordinary-memory pool removes neither RX/application allocation nor kernel socket copies.',
            'Identity covers hashed benchmark executables only; SDK/shared-library content remains unhashed here. Contract hashes are printed, but full raw argv/env are unavailable for independent hash reconstruction.',
            'Three repeats and range overlap are descriptive; no formal statistical significance, hardware saturation, malloc/page-fault stack attribution or microarchitectural bottleneck is established.'
        ]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    value = analyze()
    if args.check:
        if json.loads(OUTPUT.read_text()) != value:
            raise SystemExit('saved evidence differs from recomputed source')
        print('M runtime evidence matches source')
    else:
        OUTPUT.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
        print(OUTPUT)


if __name__ == '__main__':
    main()
