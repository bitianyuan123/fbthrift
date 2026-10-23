#!/usr/bin/env python3
"""Reproduce returned G1 resource observations; no target or saved-file rewrite."""
import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]

def generate():
    source = ROOT / 'tmp_log/20261023/1500-015'
    rows, identities, markers = [], [], []
    active = False
    parameters = {}
    for line, text in enumerate(source.read_text().splitlines(), 1):
        try: row = json.loads(text)
        except ValueError: continue
        event = row.get('event')
        if event == 'retirement_plan': active = True
        if event in ('overview_plan', 'overview_end', 'retirement_end'):
            markers.append({'line':line, **row})
        if active and event == 'identity_group': identities.append({'line':line, **row})
        if active and event == 'pool_run':
            parameters[row['run_id']] = {'line': line, 'parameters': row['parameters'],
                'execution_status':row['execution_status'], 'connections':row['connections'],
                'source_directory': row['source_directory']}
        if active and event == 'pool_counters':
            for pool in row['pools']:
                fields = pool['fields']
                metric_names = [name for name in fields if name.startswith(('retire_', 'quarantined_'))
                    or name in ('connections_active', 'imported_active_refs', 'receive_windows_in_use',
                                'tx_in_use', 'async_events', 'async_faults')]
                rows.append({'line':line, 'run_id':row['run_id'], 'role':pool['role'],
                    'process_instance':pool['process_instance'], 'pool_id':pool['pool_id'],
                    'snapshots':pool['snapshots'], 'fields':{name:fields[name] for name in metric_names},
                    'round_deltas':pool['round_deltas'], 'round_deltas_omitted':pool['round_deltas_omitted'],
                    'raw_snapshots_omitted':pool['raw_snapshots_omitted'],
                    'failed_observed':pool['failed_observed'], 'missing_counters':pool['missing_counters']})
        if event == 'retirement_end':active=False
    assert len(rows)==12 and len(parameters)==6 and len(identities)==2
    table=[]
    for row in rows:
        f=row['fields'];p=parameters[row['run_id']]['parameters']
        last=lambda key:f[key]['last']
        table.append({'line':row['line'],'mode':p['transfer_mode'],'pause_ms':p['connection_round_pause_ms'],
            'role':row['role'], 'retire_attempts':last('retire_attempts'),
            'retire_completions':last('retire_completions'),
            'wait_calls':last('retire_wait_calls'),'wait_events':last('retire_wait_events'),
            'fd_empty':last('retire_notify_fd_empty'),'fd_ready':last('retire_notify_fd_ready'),
            'connections_active':last('connections_active'),'windows_in_use':last('receive_windows_in_use'),
            'quarantined_windows':last('quarantined_receive_windows'),
            'import_refs':last('imported_active_refs'),
            'counter_window_seconds':(f['retire_attempts']['window_end_ns']-f['retire_attempts']['window_begin_ns'])/1e9})
    return {'source':str(source.relative_to(ROOT)),'sha256':hashlib.sha256(source.read_bytes()).hexdigest(),
        'markers':markers,'identities':identities,'runs':parameters,'endpoint_evidence':rows,'summary':table,
        'scope':'31 functional +6 retirement new executions; capture exit is distinct from resource acceptance. '
                'Server terminal gauges zero with20completions; client final per-round observation has no bounded '
                'retirement wait and is not full terminal proof. No inferred client leak or eventual success.'}

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();data=generate();args.output.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(data['summary'],ensure_ascii=False,indent=2))
