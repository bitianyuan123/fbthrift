#!/usr/bin/env python3
"""Check saved pool terminal states, independently of RPC/capture success."""
from __future__ import annotations
import json
from pathlib import Path

from connection_pool_lab import POOL_COUNTERS, connections
from profile_recovery import load

ZERO_GAUGES = ('connections_active', 'imported_active_refs', 'tx_in_use',
               'receive_windows_in_use', 'quarantined_tx_slots', 'quarantined_receive_windows')
PENDING = tuple(sorted('retire_pending_' + name[len('retire_blocked_'):]
                       for name in POOL_COUNTERS if name.startswith('retire_blocked_')))
COUNTERS = ('retire_attempts', 'retire_completions', 'retire_wait_calls',
            'retire_wait_events', 'retire_wait_empty', 'retire_wait_again',
            'retire_wait_interrupted', 'retire_wait_errors', 'retire_notify_fd_empty',
            'retire_notify_fd_ready', 'retire_notify_fd_errors', 'async_faults')


def read_records(path, role, run_id):
    records = []
    total = 0
    with path.open('rb') as stream:
        for number, line in enumerate(iter(lambda: stream.readline(1024 * 1024 + 1), b''), 1):
            total += len(line)
            if total > 64 * 1024 * 1024 or len(line) > 1024 * 1024:
                raise ValueError('endpoint evidence exceeds read bound: ' + str(path))
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError(f'{path}:{number}: expected object')
            if row.get('record_type') not in ('process_pool_snapshot', 'retirement_wait',
                                              'connection_sample', 'connection_coverage'):
                continue
            if row.get('role', role) != role or row.get('run_id') != run_id:
                raise ValueError(f'{path}:{number}: mismatched endpoint/run identity')
            records.append({'role': role, **row, '_source_line': number})
    return records


def endpoint_result(records, role, expected):
    stage = 'after_serve' if role == 'server' else 'after_retirement_wait'
    snapshots = [r for r in records if r.get('record_type') == 'process_pool_snapshot'
                 and r.get('enabled') is True]
    finals = [r for r in snapshots if r.get('stage') == stage]
    latest = max(snapshots, key=lambda r: r.get('monotonic_ns', -1), default={})
    chosen = finals[0] if len(finals) == 1 else latest
    metrics = chosen.get('metrics', {})
    result = {'role': role, 'status': 'not_observed', 'required_stage': stage,
              'observed_stage': chosen.get('stage'), 'source_line': chosen.get('_source_line'),
              'process_instance': chosen.get('process_instance'), 'pool_id': chosen.get('pool_id'),
              'monotonic_ns': chosen.get('monotonic_ns'), 'expected_connections': expected,
              'gauges': {k: metrics.get(k) for k in ZERO_GAUGES},
              'counters': {k: metrics.get(k) for k in COUNTERS},
              'pending': {k: v for k, v in metrics.items() if k in PENDING and v != 0},
              'missing': [], 'errors': []}
    if len(finals) != 1:
        result['missing'].append('one unambiguous ' + stage + ' snapshot')
        return result
    if (not chosen.get('process_instance') or not chosen.get('pool_id') or
            type(chosen.get('monotonic_ns')) is not int):
        result['missing'].append('final process/pool/time identity')
    identities = {(r.get('process_instance'), str(r.get('pool_id'))) for r in snapshots}
    if len(identities) != 1:
        result['missing'].append('one process and pool identity')
    for name in (*ZERO_GAUGES, *PENDING, 'retire_completions', 'async_faults', 'retire_wait_errors', 'retire_notify_fd_errors'):
        value = metrics.get(name)
        if type(value) is not int or value < 0:
            result['missing'].append(name)
        elif name == 'retire_completions':
            if expected is None or value < expected:
                result['errors'].append('retire_completions below expected connections')
        elif value != 0:
            result['errors'].append(name + ' is nonzero')
    for name in ('failed', 'async_consumer_dead'):
        if type(metrics.get(name)) is not bool:
            result['missing'].append(name)
        elif metrics[name]:
            result['errors'].append(name + ' is true')
    if role == 'client':
        waits = [r for r in records if r.get('record_type') == 'retirement_wait']
        if len(waits) != 1:
            result['missing'].append('one retirement_wait result')
        else:
            wait = waits[0]
            result['wait'] = {k: wait.get(k) for k in ('status', 'budget_ms', 'begin_ns',
                        'end_ns', 'elapsed_ns', 'samples', 'metrics')}
            if wait.get('process_instance') != chosen.get('process_instance'):
                result['missing'].append('retirement_wait process identity')
            if wait.get('status') in ('timeout', 'failed'):
                result['errors'].append('retirement_wait ' + wait['status'])
            elif wait.get('status') != 'complete':
                result['missing'].append('retirement_wait status')
            if wait.get('stage') != 'after_retirement_wait':
                result['missing'].append('retirement_wait stage')
            wait_metrics = wait.get('metrics', {})
            completed = wait_metrics.get('retire_completions')
            if type(completed) is not int:
                result['missing'].append('retirement_wait.metrics.retire_completions')
            elif expected is None or completed < expected:
                result['errors'].append('retirement_wait completions below expected connections')
            if type(wait_metrics.get('pending_retirements')) is not int:
                result['missing'].append('pending_retirements')
            elif wait_metrics['pending_retirements'] != 0:
                result['errors'].append('pending_retirements is nonzero')
            for name in (*ZERO_GAUGES, 'retire_pending_total', 'async_faults', 'retire_wait_errors', 'retire_notify_fd_errors'):
                if type(wait_metrics.get(name)) is not int:
                    result['missing'].append('retirement_wait.metrics.' + name)
                elif wait_metrics[name] != 0:
                    result['errors'].append('retirement_wait.metrics.' + name + ' is nonzero')
            for name in ('failed', 'async_consumer_dead'):
                if wait_metrics.get(name) is not False:
                    result['errors'].append('retirement_wait.metrics.' + name + ' is not false')
            if (type(wait.get('budget_ms')) is not int or wait['budget_ms'] <= 0 or
                    any(type(wait.get(k)) is not int or wait[k] < 0 for k in
                        ('begin_ns', 'end_ns', 'elapsed_ns', 'samples'))):
                result['missing'].append('retirement_wait observation window')
            elif (wait['end_ns'] < wait['begin_ns'] or wait['samples'] == 0 or
                  wait['elapsed_ns'] != wait['end_ns'] - wait['begin_ns'] or
                  type(chosen.get('monotonic_ns')) is not int or chosen['monotonic_ns'] < wait['end_ns']):
                result['errors'].append('invalid retirement_wait observation window')
    result['status'] = 'failed' if result['errors'] else 'not_observed' if result['missing'] else 'passed'
    return result


def assess_run(directory):
    directory = directory.resolve()
    run = load(directory / 'run.json')
    params = run.get('parameters', {})
    expected = None
    if all(type(params.get(k)) is int and params[k] > 0 for k in ('connections', 'connection_rounds')):
        expected = params['connections'] * params['connection_rounds']
    result = {'event': 'retirement_acceptance', 'run_id': run.get('run_id'),
              'source_directory': str(directory),
              'parameters': {k: params.get(k) for k in ('transfer_mode', 'connections',
                    'connection_rounds', 'connection_round_pause_ms', 'retirement_wait_ms')},
              'execution_status': run.get('status'), 'endpoints': [], 'errors': []}
    for role in ('server', 'client'):
        path = directory / role / (role + '.jsonl')
        if not path.resolve().is_relative_to(directory):
            raise ValueError('endpoint evidence path escapes run directory')
        records = read_records(path, role, run.get('run_id'))
        result['endpoints'].append(endpoint_result(records, role, expected))
        if role == 'client':
            connection_result = connections(records, expected)
            if (connection_result['status'] != 'observed' or connection_result.get('errors') or
                    any(s['connect_status_counts'] != {'success': s['records']} or
                        s['close_status_counts'] != {'success': s['records']}
                        for s in connection_result['processes'])):
                result['errors'].append('connection coverage/close evidence incomplete')
    for name in ('transport_validation', 'urma_feature_validation'):
        if run.get(name, {}).get('status') != 'valid':
            result['errors'].append(name + ' not valid')
    if run.get('status') != 'completed' or expected is None:
        result['errors'].append('workload not completed or expected connection count unknown')
    statuses = {e['status'] for e in result['endpoints']}
    result['status'] = ('failed' if result['errors'] or 'failed' in statuses else
                        'not_observed' if 'not_observed' in statuses else 'passed')
    result['scope'] = ('Saved terminal resource proof, distinct from capture/RPC exit. '
                       'Missing terminal snapshots are not proof of a leak or successful retirement. '
                       'Imported cache entries may remain; active refs and reserved windows must return.')
    return result
