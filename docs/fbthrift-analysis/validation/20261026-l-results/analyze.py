#!/usr/bin/env python3
"""Recompute L baseline from terminal evidence; no host access or inferred samples."""
import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import statistics

ROOT = Path(__file__).resolve().parents[4]
SOURCE = ROOT / 'tmp_log/20261026/1030-002'
K_REFERENCE = ROOT / 'docs/fbthrift-analysis/evidence/20261026-k-results.json'
OUTPUT = ROOT / 'docs/fbthrift-analysis/evidence/20261026-l-results.json'
BASELINE_EVENTS = {'scope', 'identity', 'contract', 'condition', 'run', 'summary', 'baseline_end'}
ZERO_COUNTERS = ('copied_tx_bytes', 'copied_rx_bytes', 'pool_misses', 'remote_credit_stalls',
                 'uncertain_posts', 'protocol_errors', 'write_errors')
SIDES = ('client', 'server')


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def json_records(text):
    records = []
    for line, text_line in enumerate(text.splitlines(), 1):
        try:
            value = json.loads(text_line)
        except ValueError:
            continue
        if isinstance(value, dict):
            records.append((line, value))
    return records


def baseline_batches(records):
    batches, active = [], None
    for line, value in records:
        if value.get('event') == 'scope':
            if active is not None:
                raise ValueError('baseline block missing end')
            active = []
            batches.append(active)
        if active is not None and value.get('event') in BASELINE_EVENTS:
            active.append((line, value))
            if value['event'] == 'baseline_end':
                active = None
    if active is not None or not batches:
        raise ValueError('incomplete baseline block')
    first = [value for _, value in batches[0]]
    if any([value for _, value in batch] != first for batch in batches[1:]):
        raise ValueError('reprints differ; do not silently merge')
    return batches


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def stats(values, expected=None):
    available = [v for v in values if finite(v)]
    return {'values': values, 'n': len(available), 'missing': (len(values) if expected is None else expected) - len(available),
            'median': statistics.median(available) if available else None,
            'min': min(available) if available else None, 'max': max(available) if available else None}


def vector(columns, values):
    if len(columns) != len(values):
        raise ValueError('column/vector width mismatch')
    return dict(zip(columns, values))


def decode_run(row, columns, source_lines):
    if len(row['windows']) != 1:
        raise ValueError('not exactly one printed business window')
    window = {name: vector(columns[name], row['windows'][0][name]) for name in ('rpc', 'cpu', 'time')}
    rpc, cpu = window['rpc'], window['cpu']
    qps = rpc['success'] * 1e9 / rpc['elapsed_ns']
    if not math.isclose(qps, rpc['qps'], rel_tol=1e-12):
        raise ValueError('printed QPS disagrees with count/window')
    metrics = {'qps': qps, 'mean_us': rpc['mean_us'], 'p99_upper_us': rpc['p99_upper_us'],
               'max_ms': rpc['max_ms'], 'client_cpu_us_per_rpc': cpu['total_us_per_rpc'],
               'client_user_us_per_rpc': cpu['user_us_per_rpc'],
               'client_system_us_per_rpc': cpu['system_us_per_rpc']}
    # These are resource-window approximations, not a server/process/thread sample.
    metrics['client_cpu_cores_over_rpc_elapsed'] = cpu['total_us_per_rpc'] * qps / 1e6
    metrics['client_minor_faults_per_rpc'] = cpu['minor_faults'] / rpc['success']
    for name in ('voluntary_context_switches', 'involuntary_context_switches', 'minor_faults', 'major_faults'):
        metrics['client_' + name] = cpu[name]
    transport = {}
    for side in SIDES:
        raw = row['transport'][side]
        if raw.get('status') == 'not_applicable':
            transport[side] = dict(raw)
            continue
        counters = vector(columns['transport'], raw['v'])
        coverage = vector(columns['transport'], raw['n'])
        ratios = vector(columns['transport_ratios'], raw['ratios'])
        derived = {'WR/post': counters['send_wrs'] / counters['post_calls'],
                   'WR/send_CQE': counters['send_wrs'] / counters['send_cqes'],
                   'empty_polls/polls': counters['empty_polls'] / counters['poll_calls']}
        if any(not math.isclose(derived[k], ratios[k], rel_tol=1e-12) for k in derived):
            raise ValueError('printed transport ratio disagrees')
        transport[side] = {k: v for k, v in raw.items() if k not in ('v', 'n', 'ratios')}
        transport[side].update(counters=counters, contributors=coverage, ratios=derived)
    return {k: row[k] for k in ('run_id', 'source', 'analysis', 'repeat_index', 'contract', 'status', 'parse_errors', 'issues', 'c')} | {
        'source_lines': source_lines, 'window': window, 'metrics': metrics, 'transport': transport}


def metric_comparison(a, b):
    return {'tcp_median': a['median'], 'urma_median': b['median'],
            'urma_over_tcp': b['median'] / a['median'] if a['median'] and b['median'] is not None else None,
            'change_percent': (b['median'] / a['median'] - 1) * 100 if a['median'] and b['median'] is not None else None,
            'observed_ranges_overlap': not (a['max'] < b['min'] or b['max'] < a['min'])
            if a['n'] and b['n'] else None}


def analyze(source=SOURCE, k_reference=K_REFERENCE):
    data = source.read_bytes()
    byte_lines = data.splitlines(keepends=True)
    records = json_records(data.decode())
    batches = baseline_batches(records)
    first = batches[0]
    columns = first[0][1]['columns']
    def lines_for(index):
        return [batch[index][0] for batch in batches]
    identities, contracts, conditions, summaries, runs = {}, {}, {}, {}, []
    for index, (line, row) in enumerate(first):
        entry = {'source_lines': lines_for(index), **row}
        event = row['event']
        if event == 'identity':
            if digest(canonical(row['value']).encode()) != row['id']:
                raise ValueError('printed identity hash differs from contents')
            identities[row['value']['role']] = entry
        elif event == 'contract':
            contracts[row['id']] = entry
            for side in SIDES:
                contracts[row['id']][side] = {**row[side], 'flags': vector(columns['contract_flags'], row[side]['flags'])}
        elif event == 'condition':
            conditions[row['c']] = entry
        elif event == 'summary':
            summaries[row['c']] = entry
        elif event == 'run':
            runs.append(decode_run(row, columns, lines_for(index)))
    if len({r['run_id'] for r in runs}) != len(runs):
        raise ValueError('duplicate run within baseline')
    runner_records = [(line, value) for line, value in records if 'event' not in value and 'run_id' in value]
    if len({value['run_id'] for _, value in runner_records}) != len(runner_records):
        raise ValueError('duplicate runner result')
    runner_ids = {value['run_id'] for _, value in runner_records}
    result_conditions = []
    for c, condition in sorted(conditions.items()):
        selected = [r for r in runs if r['c'] == c]
        selected.sort(key=lambda r: r['repeat_index'])
        expected = [{'source_line': line, **value} for line, value in runner_records
                    if value['parameters'] == condition['parameters']]
        if len(expected) != condition['runs']:
            raise ValueError('runner/condition population differs')
        for row in selected:
            if row['run_id'] not in {e['run_id'] for e in expected} or row['contract'] != condition['contract']:
                raise ValueError('run/condition contract or identity mismatch')
        metrics = {name: stats([r['metrics'][name] for r in selected], condition['runs']) for name in
                   (*columns['summary'], 'client_cpu_cores_over_rpc_elapsed', 'client_minor_faults_per_rpc',
                    'client_voluntary_context_switches', 'client_involuntary_context_switches',
                    'client_minor_faults', 'client_major_faults')}
        printed_summary_matches = None
        if c in summaries:
            expected_stats = vector(columns['summary'], summaries[c]['v'])
            for name, values in expected_stats.items():
                actual = [metrics[name][k] for k in ('median', 'min', 'max', 'n')]
                if not all(math.isclose(a, b, rel_tol=1e-12) for a, b in zip(actual, values)):
                    raise ValueError('summary differs from per-run recomputation')
            printed_summary_matches = True
        tstats = {}
        if condition['parameters']['transport'] == 'urma':
            for side in SIDES:
                tstats[side] = {'counters': {name: stats([r['transport'][side]['counters'][name] for r in selected], condition['runs'])
                                           for name in columns['transport']},
                                'ratios': {name: stats([r['transport'][side]['ratios'][name] for r in selected], condition['runs'])
                                           for name in columns['transport_ratios']}}
        result_conditions.append({**condition, 'expected_runner_records': expected,
            'printed_run_ids': [r['run_id'] for r in selected],
            'missing_run_ids': sorted({e['run_id'] for e in expected} - {r['run_id'] for r in selected}),
            'performance_status': 'complete_three_repeats' if len(selected) == 3 else 'missing_printed_performance',
            'metrics': metrics, 'transport_summary': tstats,
            'printed_summary_source_lines': summaries.get(c, {}).get('source_lines', []),
            'printed_summary_matches_recomputed': printed_summary_matches})
    comparisons = []
    for condition in result_conditions:
        p = condition['parameters']
        if p['transport'] != 'urma':
            continue
        tcp = next(o for o in result_conditions if o['parameters']['transport'] == 'tcp' and
                   all(o['parameters'][k] == p[k] for k in ('payload_bytes', 'inflight', 'connections', 'method')))
        comparisons.append({'condition': condition['c'], 'tcp_condition': tcp['c'],
            'payload_bytes': p['payload_bytes'], 'inflight': p['inflight'], 'connections': p['connections'],
            'mode': p['transfer_mode'], 'status': condition['performance_status'],
            'metrics': {name: metric_comparison(tcp['metrics'][name], condition['metrics'][name]) for name in columns['summary']}})
    missing_ids = sorted(runner_ids - {r['run_id'] for r in runs})
    missing = [{'runner': {'source_line': line, **value},
                'retrieval': [{'source_line': n, **record} for n, record in records if
                    record.get('event') == 'diagnostic_phase' and record.get('run_id') == value['run_id'] and record.get('transition') == 'end'],
                'recoverable': ['parameters', 'runner_status', 'runner_error', 'retrieval_status/bytes/files'],
                'not_recoverable_from_runner': ['success/error/timeout/cancelled_counts', 'QPS', 'RTT', 'CPU', 'transport_counters']}
               for line, value in runner_records if value['run_id'] in missing_ids]
    urma_runs = [r for r in runs if conditions[r['c']]['parameters']['transport'] == 'urma']
    k = json.loads(k_reference.read_text())
    k_identities = {i['identity']['role']: i['identity'] for i in k['identity'] if i['event'] == 'identity_group'}
    baseline_send = next(c for c in result_conditions if c['parameters']['transport'] == 'urma' and
                        c['parameters']['transfer_mode'] == 'send' and c['parameters']['inflight'] == 64)
    aliases = {'qps': 'qps', 'mean_us': 'mean_rtt_us', 'p99_upper_us': 'p99_bucket_upper_us',
               'max_ms': 'max_rtt_ms', 'client_cpu_us_per_rpc': 'client_cpu_us_per_rpc',
               'client_user_us_per_rpc': 'client_user_cpu_us_per_rpc',
               'client_system_us_per_rpc': 'client_system_cpu_us_per_rpc'}
    cross = {name: {'L': baseline_send['metrics'][name]['median'],
                    'K_shared0': k['summary'][reference]['shared_0']['median'],
                    'K_shared1': k['summary'][reference]['shared_1']['median']} for name, reference in aliases.items()}
    return {'schema_version': 1, 'date': '2026-10-26', 'source': str(source.relative_to(ROOT)),
        'source_bytes': len(data), 'source_lines': len(data.splitlines()), 'source_sha256': digest(data),
        'scope': 'L saved terminal baseline; runner completion is separate from metric-print completeness. No host access.',
        'checks': {
            'runner_unique_runs': len(runner_ids), 'runner_status_counts': dict(Counter(v['status'] for _, v in runner_records)),
            'baseline_print_batches': len(batches), 'baseline_print_batches_identical': True,
            'baseline_source_blocks_byte_identical': len({b''.join(byte_lines[batch[0][0] - 1:batch[-1][0]]) for batch in batches}) == 1,
            'run_rows_before_dedup': sum(v.get('event') == 'run' for _, v in records),
            'unique_printed_runs': len(runs), 'unique_conditions': len(conditions),
            'complete_conditions': sum(c['performance_status'] == 'complete_three_repeats' for c in result_conditions),
            'missing_printed_run_ids': missing_ids, 'summary_rows_recomputed': len(summaries),
            'printed_status_counts': dict(Counter('/'.join(r['status']) for r in runs)),
            'printed_business_errors': {name: sum(r['window']['rpc'][name] for r in runs) for name in ('error', 'timeout', 'cancelled')},
            'printed_parse_errors': sum(r['parse_errors'] for r in runs),
            'all_printed_windows_15s': all(r['window']['rpc']['elapsed_ns'] == 15000000000 for r in runs),
            'client_resource_begin_offset_ns': stats([r['window']['time']['begin_offset_ns'] for r in runs]),
            'client_resource_end_offset_ns': stats([r['window']['time']['end_offset_ns'] for r in runs]),
            'urma_printed_runs': len(urma_runs),
            'urma_transport_contributors_complete': all(t['contributors'][name] == t['records']
                for r in urma_runs for t in r['transport'].values() for name in columns['transport']),
            'urma_zero_counters': {name: all(r['transport'][side]['counters'][name] == 0 for r in urma_runs for side in SIDES) for name in ZERO_COUNTERS},
            'due_continuations_all_zero': all(r['transport'][side]['counters']['poll_timer_due_continuations'] == 0 for r in urma_runs for side in SIDES),
            'all_reported_urma_actual_memory_hugetlb': all(p['memory_mode'] == 'hugetlb' for c in result_conditions
                if c['parameters']['transport'] == 'urma' for side in SIDES for p in c['actual_memory'][side]),
        },
        'batches': [{'source_line_begin': batch[0][0], 'source_line_end': batch[-1][0], 'records': len(batch),
                    'source_block_bytes': len(b''.join(byte_lines[batch[0][0] - 1:batch[-1][0]])),
                    'source_block_sha256': digest(b''.join(byte_lines[batch[0][0] - 1:batch[-1][0]])),
                    'canonical_records_sha256': digest(canonical([v for _, v in batch]).encode()), 'end': batch[-1][1]} for batch in batches],
        'focused_end': [{'source_line': n, **v} for n, v in records if v.get('event') == 'focused_end'],
        'identities': identities, 'contracts': list(contracts.values()), 'columns': columns,
        'conditions': result_conditions, 'runs': runs, 'missing_performance_runs': missing,
        'same_batch_tcp_comparison': comparisons,
        'K_reference': {'source': str(k_reference.relative_to(ROOT)), 'sha256': digest(k_reference.read_bytes()),
            'binary_sha256_same_by_role': {side: identities[side]['value']['binaries'] == k_identities[side]['binaries'] for side in SIDES},
            'L_server_checkout': identities['server']['value']['repositories'][0]['head'],
            'K_server_checkout': k_identities['server']['repositories'][0]['head'],
            'L_send64_C64_condition': baseline_send['c'], 'metrics': cross,
            'L_explicit_client_flags': contracts[baseline_send['contract']]['client']['flags'],
            'K_parameters_by_shared_mode': {str(r['shared_poll_timer']): r['condition'] for r in k['runs']},
            'scope': 'Same hashed executable bytes, different tests and explicit timer contracts. L cap1ms versus K fixed10us; L shared flag not explicit. Not a regression or isolated-patch experiment. No SDK/provider library content hashes.'},
        'limits': [
            '48 completed runner records do not recover the omitted three WRITE_IMM64B/C64/K4 metric rows. Their condition/actual-memory/contract are printed; per-run performance and validation counters remain unavailable.',
            'Two identical prints are one execution population: 45 measured rows, not90 repeats. The four omitted records are three runs and one summary; print_returncode2 is not RPC failure.',
            'Independent per-column medians must not be added. Three observed repeats/ranges are not a confidence interval; max is per-run maximum, not a percentile.',
            'QPS is recomputed from completion-window success/elapsed; latency is request-cohort distribution with histogram P99 upper bound. CPU/RPC is already normalized in the terminal; raw CPU ns are not printed, so only its repeated statistics are recomputed.',
            'Client CPU is approximate business-resource window; derived cores use RPC elapsed as denominator. No server CPU/RPC, per-thread CPU/runqueue, RSS, PMU, app spans, record, BPF or OS samples are printed here.',
            'Transport counters cover connection lifetime including warmup/drain. Ratios use identical counter scopes. Do not divide these totals by business successes or equate empty-poll percentage with CPU time.',
            'All reported URMA arena profiles are hugetlb, including missing condition15; arena bytes/connection-summary counts are not measured process RSS and must not be multiplied without establishing shared-pool ownership.',
            'Full workload contracts are represented by saved hashes and a safe whitelist. This terminal cannot independently rehash hidden argv/env; null flags mean not explicit, not zero/default. Binary identity covers executable SHA256 only, not unhashed SDK/provider/shared libraries.',
            'Same-batch TCP contrasts use identical business/load shape and hashed executable versions but transport/memory/arena modes differ as designed; they are not isolated memory-policy experiments.',
            'Minor faults do not imply storage I/O. Zero adapter copied counters establish no staging within that counter scope, not zero serialization writes or zero allocation across RPC.',
            'No additive RTT decomposition or wire/device latency can be recovered from these counters. Native capability inventory is not a performance baseline.',
        ]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    text = json.dumps(analyze(), indent=2, ensure_ascii=False) + '\n'
    if args.check:
        if OUTPUT.read_text() != text:
            raise SystemExit('L evidence differs from reproduced output')
        print('L results reproduced exactly')
    else:
        OUTPUT.write_text(text)
        print(OUTPUT.relative_to(ROOT))


if __name__ == '__main__':
    main()
