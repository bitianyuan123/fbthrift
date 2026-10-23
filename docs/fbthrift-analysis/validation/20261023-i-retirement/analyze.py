#!/usr/bin/env python3
"""Recheck H/I printed retirement proofs and pair identical saved conditions."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
DEST = ROOT / 'docs/fbthrift-analysis/evidence/20261023-i-retirement.json'
ZERO = ('connections_active', 'imported_active_refs', 'tx_in_use',
        'receive_windows_in_use', 'quarantined_tx_slots',
        'quarantined_receive_windows')
ERROR = ('retire_wait_errors', 'retire_notify_fd_errors', 'async_faults')


def load(name):
    path = ROOT / 'tmp_log/20261023' / name
    rows = []
    for line, text in enumerate(path.read_text().splitlines(), 1):
        try:
            value = json.loads(text)
        except ValueError:
            continue
        if isinstance(value, dict):
            rows.append((line, value))
    return path, rows


def key(row):
    p = row['parameters']
    return p['transfer_mode'], p['connection_round_pause_ms']


def validate(rows):
    proofs = [(line, row) for line, row in rows
              if row.get('event') == 'retirement_acceptance']
    assert len(proofs) == 6 and len({key(row) for _, row in proofs}) == 6
    raw = {row['run_id']: (line, row) for line, row in rows
           if row.get('run_id') and 'parameters' in row
           and row.get('event') != 'retirement_acceptance'
           and row['parameters'].get('connection_rounds') == 5}
    result = {}
    for line, row in proofs:
        assert row['status'] == 'passed' and row['execution_status'] == 'completed'
        assert not row['errors']
        expected = row['parameters']['connections'] * row['parameters']['connection_rounds']
        assert expected == 20
        assert {e['role'] for e in row['endpoints']} == {'server', 'client'}
        raw_line, raw_row = raw[row['run_id']]
        assert raw_row['status'] == 'completed' and not raw_row['error']
        for endpoint in row['endpoints']:
            role = endpoint['role']
            assert endpoint['status'] == 'passed'
            assert not endpoint['missing'] and not endpoint['errors'] and not endpoint['pending']
            assert endpoint['observed_stage'] == ('after_serve' if role == 'server' else 'after_retirement_wait')
            assert endpoint['expected_connections'] == expected
            assert all(endpoint['gauges'][k] == 0 for k in ZERO)
            c = endpoint['counters']
            assert c['retire_completions'] == expected
            assert all(c[k] == 0 for k in ERROR)
            assert c['retire_wait_calls'] == c['retire_wait_events'] > 0
            assert all(c[k] == 0 for k in ('retire_wait_empty', 'retire_wait_again', 'retire_wait_interrupted'))
            assert c['retire_notify_fd_empty'] == expected
            assert c['retire_notify_fd_ready'] == c['retire_attempts'] - expected
            if role == 'client':
                w = endpoint['wait']
                assert w['status'] == 'complete' and w['budget_ms'] == 5000 and w['samples'] > 0
                assert w['end_ns'] - w['begin_ns'] == w['elapsed_ns']
                assert 0 <= w['elapsed_ns'] <= w['budget_ms'] * 1_000_000
                assert endpoint['monotonic_ns'] >= w['end_ns']
                m = w['metrics']
                assert all(m[k] == 0 for k in (*ZERO, *ERROR, 'pending_retirements', 'retire_pending_total'))
                assert m['failed'] is False and m['async_consumer_dead'] is False
                assert m['retire_completions'] == expected
        result[key(row)] = {'source_line': line, 'run': row,
                            'execution_source_line': raw_line,
                            'execution_parameters': raw_row['parameters']}
    ends = [(line, row) for line, row in rows if row.get('event') == 'retirement_end']
    assert len(ends) == 1
    line, end = ends[0]
    assert end['resource_acceptance'] == 'passed' and end['resource_status_counts'] == {'passed': 6}
    assert end['saved_runs'] == end['planned_runs'] == 6
    assert all(end[k] == 0 for k in ('capture_returncode', 'identity_returncode',
                                    'pool_print_returncode', 'resource_returncode'))
    identities = [{'source_line': line, **row} for line, row in rows
                  if row.get('event') == 'identity_group' and line < proofs[0][0]]
    assert len(identities) == 2 and {r['identity']['role'] for r in identities} == {'server', 'client'}
    return result, {'source_line': line, **end}, identities


hpath, hrows = load('1548-016')
ipath, irows = load('1619-017')
h, hend, hidentity = validate(hrows)
i, iend, iidentity = validate(irows)
assert h.keys() == i.keys()
comparisons = []
for condition, current in i.items():
    previous = h[condition]
    assert previous['execution_parameters'] == current['execution_parameters']
    hrun, irun = previous['run'], current['run']
    endpoints = []
    for role in ('server', 'client'):
        before = next(e for e in hrun['endpoints'] if e['role'] == role)
        after = next(e for e in irun['endpoints'] if e['role'] == role)
        old, new = before['counters']['retire_wait_events'], after['counters']['retire_wait_events']
        endpoint = {'role': role, 'H_wait_calls_and_events': old,
                    'I_wait_calls_and_events': new, 'event_delta': new - old,
                    'event_change_percent': (new - old) / old * 100,
                    'I_events_per_wait': new / after['counters']['retire_wait_calls'],
                    'I_events_per_completed_connection': new / 20,
                    'I_calls_per_provider_attempt': new / after['counters']['retire_attempts']}
        if role == 'client':
            old_ns, new_ns = before['wait']['elapsed_ns'], after['wait']['elapsed_ns']
            endpoint['final_wait'] = {
                'H_ns': old_ns, 'I_ns': new_ns, 'H_ms': old_ns / 1e6, 'I_ms': new_ns / 1e6,
                'saved_ns': old_ns - new_ns,
                'reduction_percent': (old_ns - new_ns) / old_ns * 100,
                'H_over_I_ratio': old_ns / new_ns}
        endpoints.append(endpoint)
    comparisons.append({'condition': {'transfer_mode': condition[0], 'pause_ms': condition[1]},
                        'H_run_id': hrun['run_id'], 'I_run_id': irun['run_id'],
                        'H_source_line': previous['source_line'], 'I_source_line': current['source_line'],
                        'all_printed_execution_parameters_equal': True, 'endpoints': endpoints})

probes = [{'source_line': line, **row} for line, row in irows
          if row.get('event') == 'urma_notification_runtime']
assert len(probes) == 2 and {p['hostname'] for p in probes} == {'server1', 'agent1'}
for p in probes:
    assert p['parameter_files'] == 2 and p['omitted_modules'] == 0
    assert {m['module'] for m in p['modules']} == {'cdma', 'udma'}
    assert all(m['jfc_arm_mode'] == {'status': 'available', 'value': '0'} for m in p['modules'])
for name in ('cdma', 'udma'):
    a, b = [next(m for m in p['modules'] if m['module'] == name) for p in probes]
    for field in ('srcversion', 'loaded_build_id_note', 'version', 'taint'):
        assert a[field] == b[field]

waits = [e['final_wait'] for c in comparisons for e in c['endpoints'] if e['role'] == 'client']
event_changes = [e['event_change_percent'] for c in comparisons for e in c['endpoints']]
output = {
    'schema_version': 1,
    'sources': {label: {'file': str(path.relative_to(ROOT)), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
                for label, path in (('H', hpath), ('I', ipath))},
    'identity': {'H': hidentity, 'I': iidentity}, 'runtime_notification_probes': probes,
    'runs': list(i.values()), 'comparison': comparisons, 'retirement_end': iend,
    'summary': {'I_paired_runs_passed': 6, 'I_endpoints_passed': 12,
                'connections_retired_per_endpoint': 20,
                'I_client_final_wait_ms_min': min(w['I_ms'] for w in waits),
                'I_client_final_wait_ms_max': max(w['I_ms'] for w in waits),
                'reduction_percent_min': min(w['reduction_percent'] for w in waits),
                'reduction_percent_max': max(w['reduction_percent'] for w in waits),
                'event_change_percent_min': min(event_changes),
                'event_change_percent_max': max(event_changes)},
    'boundaries': [
        'Rechecks compact printed acceptance objects; raw target JSONL files are not available locally.',
        'All printed execution parameters match H/I per condition, including analytical capacity models; elapsed work and RPC success totals are not in these compact retirement proofs.',
        'Final wait is the client process-wide post-worker observation, not per-RPC or per-connection latency, total retirement service time, or exclusive CPU time.',
        'Six paired conditions have one execution each; reductions describe these executions, not repeatability or sustained connection churn capacity.',
        'Both binaries changed, including timer timestamp reuse; data support the progress-retry mechanism but do not isolate it from all simultaneous changes.',
        'Events are SDK wait notification records, not CQEs or physical IRQ counts; notification totals have not been normalized per successful RPC.',
        'I sysfs proves loaded module parameters and pairwise note/srcversion identity only, not equivalence to local kernel source or that both modules carry this device path.',
        'H did not include this sysfs probe; I settings must not be retroactively claimed as H measurements.'
    ]}
DEST.write_text(json.dumps(output, ensure_ascii=False, indent=2) + '\n')
print(json.dumps({'status': 'passed', 'output': str(DEST.relative_to(ROOT)), **output['summary']}))
