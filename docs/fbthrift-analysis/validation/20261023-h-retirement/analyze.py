#!/usr/bin/env python3
"""Recheck printed H retirement evidence without accessing either target host."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SOURCE = ROOT / 'tmp_log/20261023/1548-016'
DEST = ROOT / 'docs/fbthrift-analysis/evidence/20261023-h-retirement.json'
rows = []
for line, text in enumerate(SOURCE.read_text().splitlines(), 1):
    try:
        value = json.loads(text)
    except ValueError:
        continue
    if isinstance(value, dict):
        rows.append((line, value))
proof = [(line, row) for line, row in rows if row.get('event') == 'retirement_acceptance']
assert len(proof) == 6
zero = ('connections_active', 'imported_active_refs', 'tx_in_use', 'receive_windows_in_use',
        'quarantined_tx_slots', 'quarantined_receive_windows')
errors = ('retire_wait_errors', 'retire_notify_fd_errors', 'async_faults')
checks, results, observations = [], [], []
for line, row in proof:
    assert row['status'] == 'passed' and row['execution_status'] == 'completed' and not row['errors']
    expected = row['parameters']['connections'] * row['parameters']['connection_rounds']
    assert expected == 20 and {e['role'] for e in row['endpoints']} == {'server', 'client'}
    result = {'source_line': line, **row, 'derived': []}
    for endpoint in row['endpoints']:
        role = endpoint['role']
        assert endpoint['status'] == 'passed' and not endpoint['errors'] and not endpoint['missing']
        assert endpoint['observed_stage'] == ('after_serve' if role == 'server' else 'after_retirement_wait')
        assert all(endpoint['gauges'][k] == 0 for k in zero) and not endpoint['pending']
        counters = endpoint['counters']
        assert counters['retire_completions'] == expected
        assert all(counters[k] == 0 for k in errors)
        assert counters['retire_wait_calls'] == counters['retire_wait_events']
        assert counters['retire_notify_fd_empty'] == expected
        assert counters['retire_notify_fd_ready'] == counters['retire_attempts'] - expected
        derived = {'role': role, 'sdk_events_per_wait': counters['retire_wait_events'] / counters['retire_wait_calls'],
                   'wait_calls_per_provider_attempt': counters['retire_wait_calls'] / counters['retire_attempts'],
                   'notification_records_per_completed_connection': counters['retire_wait_events'] / expected,
                   'mean_quota_round_sleep_model_ms': counters['retire_wait_events'] / expected / 16 * 2,
                   'model_scope': 'analytical only: average events per connection / 16 records per retry * old 2 ms sleep; excludes staggered submissions, SDK time and scheduling'}
        if role == 'client':
            wait = endpoint['wait']
            assert wait['status'] == 'complete' and wait['budget_ms'] == 5000 and wait['samples'] > 0
            assert wait['end_ns'] - wait['begin_ns'] == wait['elapsed_ns']
            assert endpoint['monotonic_ns'] >= wait['end_ns']
            assert all(wait['metrics'][k] == 0 for k in (*zero, *errors, 'pending_retirements', 'retire_pending_total'))
            assert wait['metrics']['failed'] is False and wait['metrics']['async_consumer_dead'] is False
            assert wait['metrics']['retire_completions'] == expected
            derived['final_wait_ms'] = wait['elapsed_ns'] / 1e6
            observations.append(derived['final_wait_ms'])
        result['derived'].append(derived)
        checks.append({'line': line, 'role': role, 'result': 'passed'})
    results.append(result)
end = [(line, row) for line, row in rows if row.get('event') == 'retirement_end']
assert len(end) == 1 and end[0][1]['resource_acceptance'] == 'passed'
assert all(end[0][1][k] == 0 for k in ('capture_returncode', 'identity_returncode', 'pool_print_returncode', 'resource_returncode'))
assert end[0][1]['saved_runs'] == end[0][1]['planned_runs'] == 6
identities = [{'source_line': line, **row} for line, row in rows if row.get('event') == 'identity_group' and line < proof[0][0]]
output = {'schema_version': 1, 'source': str(SOURCE.relative_to(ROOT)),
          'source_sha256': hashlib.sha256(SOURCE.read_bytes()).hexdigest(), 'identity': identities,
          'runs': results, 'end': {'source_line': end[0][0], **end[0][1]}, 'checks': checks,
          'summary': {'paired_runs_passed': 6, 'endpoints_passed': 12, 'connections_retired_per_endpoint': 20,
                      'client_final_wait_ms_min': min(observations), 'client_final_wait_ms_max': max(observations)},
          'boundaries': ['Printed endpoint acceptance objects were rechecked; target raw JSONL files are not present locally.',
                         'Server failed/async_consumer_dead booleans and all per-stage zeros were validated by the producer; the compact terminal report exposes errors/missing/pending rather than every original zero field.',
                         'Final wait is a process-wide post-worker observation, not per-RPC latency, individual connection deletion time, or exclusive retirement CPU time.',
                         'Each case has 20 connections across five rounds; this is not sustained short-connection admission/soak validation.',
                         'Local kernel/SDK source mechanisms are not proof of deployed module settings or exact source identity.',
                         'Progress-aware retry introduced after this log has only local software validation.']}
DEST.write_text(json.dumps(output, ensure_ascii=False, indent=2) + '\n')
print(json.dumps({'status': 'passed', 'endpoints': len(checks), 'output': str(DEST.relative_to(ROOT)), **output['summary']}))
