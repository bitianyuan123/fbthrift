#!/usr/bin/env python3
"""Reproduce the versioned L RPC baseline from saved terminal evidence, offline.

No arguments (or --check) verifies the committed artifact. --write regenerates
it after validating every pinned input. No processes, network or workloads are
started. This is a measured reference, not certification of the latest build.
"""
import argparse
import hashlib
import importlib.util
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / 'docs/fbthrift-analysis/baselines/fbthrift-urma-rpc-v1.json'
INITIAL = 'tmp_log/20261026/1030-002'
COMPLETE = 'tmp_log/20261026/1040-003'
K = 'docs/fbthrift-analysis/evidence/20261026-k-results.json'
SDK = 'docs/fbthrift-analysis/evidence/20261026-n-sdk-results.json'
PINNED = {
    INITIAL: 'fcd964f6fa62632abbe19d16e6b98b0081cdeff18a2745e83a15e4d6e115e50b',
    COMPLETE: '4864dbcd860f11b169dad36a3c1306cbe69564ca49d18a2409652a86a050ea9d',
    'docs/fbthrift-analysis/evidence/20261026-l-results.json':
        '734517bc65bab96e0d00d46452cd1516947f67e1963df2fdf357d400750eb89b',
    'docs/fbthrift-analysis/evidence/20261026-l-complete.json':
        'c5ae3f6c74b9621cd24a0b354e851178861ee7a91fe31a23b44e44b51db19b9f',
    K: '21003e65d457547366232850fd7ad0ccffa9ef920b0d44fa35d7ec691514d980',
    SDK: 'f7711f5ac3528bb00fb454690b170d8f10a435a683af25eb9601c300c3a09a75',
}
ANALYZERS = (
    'docs/fbthrift-analysis/validation/20261026-l-results/analyze.py',
    'docs/fbthrift-analysis/validation/20261026-l-complete/analyze.py',
)
BINARY_SHA256 = {
    'server': '354ef35236910143432c350b33374f7ee7cd27d195f465d410818d846ef4368d',
    'client': 'a1ad5cdb5cf864e3b3dda55d9cbdd02ce6b04f908bb666efde9055febea3b04e',
}
SHAPES = {(64, 1, 1), (64, 64, 4), (65536, 4, 1), (2097152, 1, 1)}
TIMING = {'warmup_ms': 2000, 'duration_ms': 15000, 'drain_ms': 5000}
POLL_FLAGS = {
    'urma_poll_mode': 'adaptive', 'urma_idle_fallback': 'timer',
    'urma_spin_ns': '50000', 'urma_min_spin_ns': '8000',
    'urma_polls_per_turn': '8', 'urma_poll_turn_ns': '25000',
    'urma_idle_poll_min_ns': '10000', 'urma_idle_poll_max_ns': '1000000',
    'urma_shared_poll_timer': None, 'urma_batch_size': '16',
    'urma_signal_every': '16', 'urma_cq_moderation_count': '-1',
    'urma_cq_moderation_period_us': '-1',
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def serialized(value):
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n'


def file_record(path):
    data = (ROOT / path).read_bytes()
    return {'path': path, 'bytes': len(data), 'sha256': sha256(data)}


def verify_sources(root=ROOT):
    for path, expected in PINNED.items():
        require(sha256((root / path).read_bytes()) == expected,
                'pinned source changed: ' + path)


def load_analyzer(path, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read_batch(l):
    batches = l.baseline_batches(l.json_records((ROOT / COMPLETE).read_text()))
    require(len(batches) == 1, 'expected one complete saved reprint')
    return batches[0]


def validate_batch(batch, l):
    """Reject missing/mixed/failed measurements before calculating summaries."""
    entries = {}
    for line, row in batch:
        kind = row['event']
        key = (kind, row.get('run_id') if kind == 'run' else
               row.get('id') if kind in ('identity', 'contract') else row.get('c'))
        require(key not in entries, 'duplicate baseline record')
        entries[key] = (line, row)
    scope = entries['scope', None][1]
    columns = scope['columns']
    plans = scope['plans']
    require(len(plans) == 1 and plans[0]['plan'] == 'focus-diagnostic-control'
            and plans[0]['expected_runs'] == plans[0]['analysis_runs'] ==
            plans[0]['original_run_files'] == 48
            and plans[0]['status'] == 'passed'
            and not plans[0]['missing_original_runids']
            and not plans[0]['missing_analysis_runids'], 'incomplete control plan')
    end = entries['baseline_end', None][1]
    require(end['complete'] is True and end['printed_runs'] == 48
            and end['omitted_records'] == 0 and not end['errors']
            and end['error_count'] == end['omitted_errors'] == 0,
            'incomplete terminal print')
    identities, contracts, conditions, runs = {}, {}, {}, []
    for (kind, key), (line, row) in entries.items():
        if kind == 'identity':
            value = row['value']
            role = value['role']
            require(role in BINARY_SHA256 and role not in identities,
                    'mixed endpoint identities')
            require(sha256(l.canonical(value).encode()) == key,
                    'identity hash differs from printed value')
            require(value['binaries'] == [{'name': 'fbthrift_transport_lab_' + role,
                    'status': 'valid', 'sha256': BINARY_SHA256[role]}]
                    and row['records'] == 48, 'measured binary identity changed')
            identities[role] = {'source_line': line, **row}
        elif kind == 'contract':
            require(row['timing'] == TIMING, 'timing contract changed')
            decoded = {'source_line': line, **row}
            for role in ('client', 'server'):
                flags = l.vector(columns['contract_flags'], row[role]['flags'])
                require(not row[role]['ambiguous_flags'], 'ambiguous workload flags')
                require(flags['io_threads'] == '1'
                        and all(flags[name] == expected for name, expected in POLL_FLAGS.items()),
                        'polling or IO thread flags changed')
                if role == 'client':
                    require(flags['load_model'] == 'closed_loop', 'load model changed')
                    placement = {'host': 'agent1', 'cpu_set': '0-3', 'numa_node': '0'}
                else:
                    require(flags['cpu_threads'] == '3', 'CPU thread flags changed')
                    placement = {'host': 'server1', 'cpu_set': '48-51', 'numa_node': '1'}
                require(row[role]['placement'] == placement, 'placement contract changed')
                decoded[role] = {**row[role], 'flags': flags}
            contracts[key] = decoded
        elif kind == 'condition':
            conditions[key] = {'source_line': line, **row}
        elif kind == 'run':
            runs.append(l.decode_run(row, columns, [line]))
    require(set(identities) == {'client', 'server'}, 'missing endpoint identity')
    require(set(conditions) == set(range(16)) and len(contracts) == 16
            and len(runs) == 48, 'expected 16 conditions and 48 unique runs')
    require(sum(k[0] == 'summary' for k in entries) == 16, 'missing summary')
    expected_shapes = {(shape, transport, mode) for shape in SHAPES
                       for transport, mode in [('tcp', 'send'), ('urma', 'send'),
                                               ('urma', 'write_imm'), ('urma', 'read')]}
    observed_shapes = set()
    profile = None
    for c, condition in sorted(conditions.items()):
        p = condition['parameters']
        shape = tuple(p[k] for k in ('payload_bytes', 'inflight', 'connections'))
        observed_shapes.add((shape, p['transport'], p['transfer_mode']))
        require(p['method'] == 'serialize_cpu' and p['iobuf_mode'] == 'serialize_copy',
                'application workload changed')
        require(condition['contract_status'] == 'available' and condition['contract'] in contracts,
                'missing workload contract')
        contract = contracts[condition['contract']]
        require(contract['client']['flags']['connections'] == str(p['connections'])
                and contract['client']['flags']['inflight'] == str(p['inflight']),
                'load parameters disagree with contract')
        require(condition['identities'] == {role: identities[role]['id'] for role in identities},
                'condition endpoint identity mismatch')
        actual_profile = condition['measurement_profile']
        require(actual_profile['layer'] == 'baseline'
                and actual_profile['profile'] == {'mode': 'none'}, 'mixed profiling layer')
        application = actual_profile['application']
        require(application['server']['enable_observer'] is False
                and all(application['server'][k] == 0 for k in
                        ('sample_every', 'profile_every', 'scheduler_sample_every'))
                and application['client']['sample_every'] == 0, 'application profiling enabled')
        if profile is None:
            profile = actual_profile
        require(actual_profile == profile, 'mixed measurement profiles')
        selected = sorted((r for r in runs if r['c'] == c), key=lambda r: r['repeat_index'])
        require(condition['runs'] == 3 and [r['repeat_index'] for r in selected] == [0, 1, 2],
                'missing or duplicate repeat')
        expected_status = ['completed', 'completed', 'valid',
                           'valid' if p['transport'] == 'urma' else 'not_requested']
        for run in selected:
            require(run['contract'] == condition['contract'], 'run contract mismatch')
            require(run['source'] == 'results/focus-diagnostic-control/' + run['run_id']
                    and run['analysis'] == 'analysis/focus-diagnostic-control.json',
                    'run belongs to another profiling layer')
            require(run['status'] == expected_status and run['parse_errors'] == 0
                    and not run['issues'], 'failed or malformed run')
            rpc, cpu, timing = (run['window'][k] for k in ('rpc', 'cpu', 'time'))
            require(rpc['window_status'] == rpc['latency_status'] == cpu['status'] == 'valid'
                    and rpc['elapsed_ns'] == 15_000_000_000 and rpc['success'] > 0
                    and all(rpc[k] == 0 for k in ('error', 'timeout', 'cancelled')),
                    'invalid business window or nonzero business errors')
            require(timing['rpc_end_ns'] - timing['rpc_begin_ns'] == rpc['elapsed_ns']
                    and timing['resource_begin_ns'] - timing['rpc_begin_ns'] == timing['begin_offset_ns']
                    and timing['resource_end_ns'] - timing['rpc_end_ns'] == timing['end_offset_ns'],
                    'resource window boundaries disagree')
            require(all(l.finite(v) and v >= 0 for v in run['metrics'].values()),
                    'missing or invalid metric')
            if p['transport'] == 'urma':
                require(condition['memory_status'] == 'observed'
                        and all(condition['actual_memory'][role]
                                and all(m['memory_mode'] == 'hugetlb' for m in condition['actual_memory'][role])
                                for role in ('client', 'server')), 'actual memory profile differs')
                for role in ('client', 'server'):
                    t = run['transport'][role]
                    require(t['records'] == p['connections']
                            and all(n == t['records'] for n in t['contributors'].values()),
                            'incomplete transport counter coverage')
                    require(all(t['counters'][name] == 0 for name in l.ZERO_COUNTERS),
                            'nonzero baseline staging/resource/error counter')
        metrics = {name: l.stats([r['metrics'][name] for r in selected]) for name in selected[0]['metrics']}
        printed = l.vector(columns['summary'], entries['summary', c][1]['v'])
        require(all(all(math.isclose(a, b, rel_tol=1e-12) for a, b in zip(values,
                    [metrics[name][k] for k in ('median', 'min', 'max', 'n')]))
                    for name, values in printed.items()), 'summary differs from per-run values')
        condition.update(run_ids=[r['run_id'] for r in selected], metrics=metrics,
                         summary_source_line=entries['summary', c][0])
        if p['transport'] == 'urma':
            condition['transport_summary'] = {role: {
                group: {name: l.stats([r['transport'][role][group][name] for r in selected])
                        for name in selected[0]['transport'][role][group]}
                for group in ('counters', 'ratios')} for role in ('client', 'server')}
    require(observed_shapes == expected_shapes, 'workload matrix differs')
    return {'scope': scope, 'identities': identities, 'contracts': list(contracts.values()),
            'conditions': list(conditions.values()), 'runs': runs, 'print_end': end}


def build():
    verify_sources()
    l = load_analyzer(ANALYZERS[0], 'baseline_v1_l_initial')
    complete = load_analyzer(ANALYZERS[1], 'baseline_v1_l_complete')
    for module in (l, complete):
        require(module.analyze() == json.loads(module.OUTPUT.read_text()),
                'previous L evidence does not reproduce: ' + str(module.OUTPUT))
    data = validate_batch(read_batch(l), l)
    comparisons = []
    for condition in data['conditions']:
        p = condition['parameters']
        if p['transport'] == 'tcp':
            continue
        tcp = next(c for c in data['conditions'] if c['parameters']['transport'] == 'tcp'
                   and all(c['parameters'][k] == p[k] for k in
                           ('method', 'payload_bytes', 'inflight', 'connections', 'iobuf_mode')))
        # Pair only within this verified population; never merge the K tuned point.
        comparisons.append({'condition': condition['c'], 'tcp_condition': tcp['c'],
                            'metrics': {name: l.metric_comparison(tcp['metrics'][name], condition['metrics'][name])
                                        for name in data['scope']['columns']['summary']}})
    k, sdk = (json.loads((ROOT / path).read_text()) for path in (K, SDK))
    ancillary = []
    for path, expected in [(k['source'], k['source_sha256']),
                           (sdk['source']['path'], sdk['source']['sha256'])]:
        require(sha256((ROOT / path).read_bytes()) == expected, 'attachment raw source changed: ' + path)
        ancillary.append(file_record(path))
    k_identities = {x['identity']['role']: x['identity'] for x in k['identity'] if x['event'] == 'identity_group'}
    require(all(k_identities[role]['binaries'] == data['identities'][role]['value']['binaries']
                for role in BINARY_SHA256), 'K functional attachment uses different binaries')
    require(k['checks']['functional_completed'] == k['checks']['functional_transport_valid'] == 31
            and k['checks']['functional_missing'] == 0, 'incomplete K functional attachment')
    return {
        'schema_version': 1, 'baseline_id': 'fbthrift-urma-rpc-v1',
        'status': 'frozen_measured_reference', 'date': '2026-10-26',
        'baseline_scope': 'L two-host serialize_cpu RPC control matrix; 16 conditions x 3 repeats. '
                 'Versioned measured executable/contract reference, not the latest source or a production release.',
        'provenance': {'inputs': [file_record(p) for p in PINNED],
                       'attachment_raw_sources': ancillary,
                       'generators': [file_record(p) for p in ANALYZERS] +
                                     [file_record(str(Path(__file__).resolve().relative_to(ROOT)))],
                       'method': 'Reproduce both existing L analyzers, verify full 1040 reprint and exact overlap, '
                                 'then validate all 48 rows and recompute statistics. No target execution.'},
        'acceptance': {'conditions': 16, 'unique_control_runs': 48, 'repeats_per_condition': 3,
                       'urma_runs': 36, 'tcp_runs': 12, 'functional_attachment_count': 31,
                       'business_error_timeout_cancelled': 0, 'parse_errors': 0,
                       'metric_print_complete': True, 'all_counter_contributors_complete': True,
                       'performance_thresholds': None,
                       'note': 'Evidence completeness and identity gates only; slower URMA cells and tail outliers remain.'},
        **data, 'same_batch_tcp_comparison': comparisons,
        'separate_attachments': {
            'K_functional_and_shared_timer': {'evidence': K, 'sha256': PINNED[K],
                'functional': k['functional'], 'summary': k['summary'],
                'run_ids': [r['run']['value']['run_id'] for r in k['runs']],
                'parameters_by_shared_mode': {str(r['shared_poll_timer']): r['condition'] for r in k['runs']},
                'scope': 'Same binary hashes; K fixed10us/shared0-or1 differs from L cap1ms. '
                         'Keep as a separate tuning point; do not average with L or replace a L cell.'},
            'N_sdk': {'evidence': SDK, 'sha256': PINNED[SDK],
                'scope': '18 primitive runs under tool-default order; SEND64 bandwidth varied10.71x. '
                         'No stable small-message capacity baseline; actual default order unknown. '
                         'SDK numbers are not RPC RTT and do not gate this RPC-only reference.'},
            'Core': {'status': 'two_host_benchmark_not_delivered',
                     'scope': 'No adapter-only latency/capacity claim. A separate future deliverable; '
                              'not silently filled using SDK or RPC numbers.'},
        },
        'limits': [
            'L server checkout26f85d7 is tooling state. Executable hashes match K6dec; no build provenance assertion from checkout alone. M84c is a different binary, without a full48-cell matrix.',
            'Only executable SHA256 is measured; target SDK/provider/shared-library content identity is not complete. This is a workload reference, not a reproducible machine image.',
            'Full contract hashes and whitelisted flags are preserved; hidden argv/env cannot be independently rehashed from terminal text. Null sharedtimer means not explicit; known6dec defaultfalse is not a measured flag.',
            'QPS uses completion window; RTT uses request cohort; P99 is histogram bucket upper bound. Three observed repeats/ranges are not a confidence interval.',
            'Client CPU/RPC is an approximate resource window with offsets retained; raw CPU nanoseconds and same-window server CPU are absent. Independent metric medians cannot be added.',
            'Transport counters include warmup/drain. Empty-poll fraction is not CPU utilization. Zero adapter copies/pool misses do not prove whole-RPC zero allocation or serialization copy.',
            'Actual hugetlb profiles and arena capacities are preserved; they are not process RSS. TCP/URMA contrasts compare complete transport/memory configurations, not an isolated memory policy.',
            'No additive RTT decomposition, device latency or current OS-wide bottleneck attribution follows from the L control matrix. K tuning, N SDK and later TCP profiles remain separately versioned.',
        ],
    }


def check_artifact(result, output=OUTPUT):
    require(output.read_text() == serialized(result), 'frozen baseline differs from recomputation')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true', help='verify committed baseline (default)')
    mode.add_argument('--write', action='store_true', help='regenerate the local artifact after input validation')
    args = parser.parse_args()
    try:
        result = build()
        if args.write:
            OUTPUT.parent.mkdir(parents=True, exist_ok=True)
            OUTPUT.write_text(serialized(result))
        else:
            check_artifact(result)
    except (ValueError, KeyError, OSError) as exc:
        parser.exit(2, 'baseline validation failed: ' + str(exc) + '\n')
    print(json.dumps({'event': 'baseline_v1', 'status': 'written' if args.write else 'verified',
                      'baseline': str(OUTPUT.relative_to(ROOT)), 'runs': 48, 'conditions': 16,
                      'sha256': sha256(OUTPUT.read_bytes()), 'new_target_runs': 0}))


if __name__ == '__main__':
    main()
