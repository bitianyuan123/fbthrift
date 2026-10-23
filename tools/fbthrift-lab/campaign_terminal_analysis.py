#!/usr/bin/env python3
"""Read the 2026-10-23 two-host terminal evidence; never contact a target.

Column dictionaries and source line numbers are retained.  Repeated views are not
repeated experiments.  Control, app, PMU, BPF and OS windows stay separate.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import statistics

import os_record_analysis as os_analysis
import terminal_log_analysis as terminal


def terminal_objects(path):
    """Read JSON objects amid shell output, including smoke's pretty JSON.

    Only a bare opening brace starts a multiline object; malformed one-line
    records cannot swallow subsequent valid JSONL records.
    """
    records, issues, pending, first = [], [], [], None
    for number, raw in enumerate(Path(path).read_text(errors='replace').splitlines(), 1):
        line = terminal.ANSI.sub('', raw).strip()
        if pending:
            pending.append(line)
            try:
                value = terminal.strict_loads('\n'.join(pending))
            except ValueError:
                continue
            if isinstance(value, dict):
                records.append((first, value))
            pending, first = [], None
            continue
        if not line.startswith('{'):
            continue
        if line == '{':
            pending, first = [line], number
            continue
        try:
            value = terminal.strict_loads(line)
            if isinstance(value, dict):
                records.append((number, value))
        except ValueError:
            issues.append({'line': number, 'kind': 'invalid_json_object'})
    if pending:
        issues.append({'line': first, 'kind': 'unterminated_multiline_object'})
    return records, issues


def values(role, kind):
    return [x['values'] for x in role.get(kind, [])]


def first(role, kind):
    return next(iter(values(role, kind)), {})


def source_line(role, kind):
    rows = role.get(kind, [])
    return rows[0]['source_refs'][0]['line'] if rows else None


def parameter_key(parameters):
    # An absent optional field and its explicit null mean 'not printed', not 0.
    return terminal.canonical({k: v for k, v in parameters.items() if v is not None})


def focus(parameters):
    return (parameters.get('method') == 'serialize_cpu'
            and (parameters.get('transport') == 'tcp'
                 or (parameters.get('poll_mode') == 'adaptive'
                     and parameters.get('idle_fallback') == 'timer'))
            and (parameters.get('payload_bytes'), parameters.get('inflight'),
                 parameters.get('connections')) in
            ((64, 64, 4), (65536, 4, 1), (2097152, 1, 1)))


def matched_condition(parameters, conditions):
    matches = os_analysis.match_condition(parameters, conditions)
    if len(matches) != 1:
        raise ValueError('ambiguous/missing condition match: ' + str(matches))
    return matches[0]


def old_comparison(current, previous):
    indexed = {}
    for condition in previous['conditions']:
        key = parameter_key(condition['parameters'])
        if key in indexed:
            raise ValueError('ambiguous old condition')
        indexed[key] = condition
    rows = []
    for condition in current['conditions']:
        old = indexed.get(parameter_key(condition['parameters']))
        if old is None:
            continue
        old_runs = [r for r in old['runs'] if r['metadata']['plan'] == 'v2-diagnostic-control']
        new_runs = [r for r in condition['runs'] if r['metadata']['plan'] == 'v2-diagnostic-control']
        if len(old_runs) != 1 or len(new_runs) != 1:
            raise ValueError('comparison requires one control run per condition per campaign')
        a, b = old_runs[0], new_runs[0]
        oq, nq = first(a['roles']['client'], 'rpc'), first(b['roles']['client'], 'rpc')
        old_qps, new_qps = oq.get('successful_rpc_per_second'), nq.get('successful_rpc_per_second')
        rows.append([condition['id'], a['metadata']['run_id'], b['metadata']['run_id'],
                     old_qps, new_qps, 100 * (new_qps / old_qps - 1) if old_qps else None,
                     oq.get('mean_ns'), nq.get('mean_ns')])
    return rows


def summarize(execution_path, workflow_path, previous_paths):
    objects, object_issues = terminal_objects(execution_path)
    parsed = terminal.parse_logs([str(workflow_path)])
    os_parsed = os_analysis.parse_evidence(workflow_path, parsed)
    evidence = os_analysis.compact_summary(os_parsed)
    evidence['scope'] = (
        'New target campaign MKmv3gTz; control/app/stat/record binary hashes are checked. '
        'Both kernels and boot IDs differ from the old campaign, so cross-campaign changes '
        'are not an isolated code effect. BPF endpoints are valid but absent from the '
        'four-layer identity inventory. OS uses sampled host/process lifetime; profiles '
        'use separate nominal 10-second windows, not the 15-second RPC window. '
        'Self symbols are selected from printed top 3 per selected TID; percentages '
        'retain original perf event denominator. Unknown is null, not zero.')
    evidence['sources'] = [
        {'path': str(p), 'sha256': hashlib.sha256(Path(p).read_bytes()).hexdigest(),
         'bytes': Path(p).stat().st_size} for p in [execution_path, workflow_path]]
    evidence.pop('previous_sources', None)
    evidence['issues'] += object_issues + parsed['parse_issues'] + parsed['conflicts']
    events = os_parsed['events']
    evidence['identity'] = [dict(line=line, **row) for line, row in events
                            if row['event'] == 'identity_group']
    evidence['boots'] = {role: sorted({seg['identity']['metadata_boot_id']
                         for item in os_parsed['os'].values() for seg in item['segments']
                         if seg['identity']['role'] == role}) for role in ('server', 'client')}
    execution_runs = [(line, row) for line, row in objects
                      if 'run_id' in row and 'status' in row and 'event' not in row]
    overview = [dict(line=line, **row) for line, row in objects
                if row.get('event') in ('overview_scope', 'overview_plan', 'overview_end')]
    evidence['execution'] = {'run_records': len(execution_runs),
        'unique_run_ids': len({row['run_id'] for _, row in execution_runs}),
        'statuses': dict(Counter(row['status'] for _, row in execution_runs)),
        'overview': overview,
        'pretty_smoke_objects': [line for line, row in objects if 'checks' in row and 'artifacts' in row],
        'pool_numeric_records_printed': sum(row.get('record_type') in
            ('process_pool_snapshot', 'connection_setup', 'connection_close')
            for _, row in objects + events),
        'pool_scope': '54 run status records and overview only; no connection/pool numeric event printed'}
    evidence['print_completion'] = [dict(line=line, **row) for line, row in events
                                    if row['event'] == 'next_step_end']
    # Avoid duplicating long optional null parameters 78 times.
    evidence['conditions'] = [{'id': c['id'], 'parameters': {k: v for k, v in c['parameters'].items()
                                                           if v is not None}}
                              for c in parsed['conditions']]
    bpf_tables = [row for _, row in events if row['event'] == 'bpf_table']
    decodes = [row for _, row in events if row['event'] == 'profile_decode']
    pmu = [v for c in parsed['conditions'] for r in c['runs'] for role in r['roles'].values()
           for v in values(role, 'pmu')]
    evidence['coverage'].update({
        'unique_cpu_app_stat_runs': sum(len(c['runs']) for c in parsed['conditions']),
        'bpf_unique_runs_by_mode': dict(Counter(b['mode'] for b in parsed['bpf_runs'])),
        'profile_capture_statuses': dict(Counter(row['status'] for _, row in events
                                                if row['event'] == 'profile_capture')),
        'decode_statuses': dict(Counter(row['status'] for row in decodes)),
        'decode_elapsed_range_seconds': [min(x['elapsed_seconds'] for x in decodes),
                                         max(x['elapsed_seconds'] for x in decodes)],
        'bpf_table_statuses': dict(Counter(r['status'] for r in bpf_tables)),
        'bpf_table_truncations': sum(r['source_state'].get('truncated', False) for r in bpf_tables),
        'bpf_unrecognized_rows': sum(r.get('unrecognized_rows', 0) for r in bpf_tables),
        'pmu_event_statuses': dict(Counter(x['status'] for x in pmu)),
        'pmu_multiplexed_rows': sum(bool(x.get('multiplexed')) for x in pmu)})
    evidence['profiler_qps_change_percent'] = {}
    for layer in ('app', 'perf-stat', 'perf-record', 'bpf-syscalls', 'bpf-offcpu'):
        changes = [r['layers'][layer][1] for _, r in objects if r.get('event') == 'overview_condition']
        evidence['profiler_qps_change_percent'][layer] = {
            'min': min(changes), 'median': statistics.median(changes), 'max': max(changes),
            'conditions_down_over_10_percent': sum(x < -10 for x in changes),
            'scope': 'one distinct run per layer; includes run variability, not pure profiler overhead'}
    run_columns = ['condition_id', 'plan', 'run_id', 'qps', 'mean_ns', 'p99_upper_ns', 'rpc_line',
                   'client_cpu_us_per_rpc_approx', 'client_cpu_us_lower', 'client_cpu_us_upper',
                   'server_observation_seconds', 'server_average_cores', 'server_user_s', 'server_system_s',
                   'server_minor_faults', 'client_observation_seconds', 'client_average_cores',
                   'client_user_s', 'client_system_s', 'client_minor_faults', 'server_ipc', 'client_ipc']
    evidence['run_columns'], evidence['runs'] = run_columns, []
    stage_columns = ['condition_id', 'role', 'population', 'stage', 'count', 'mean_ns', 'p99_ns', 'line']
    evidence['app_stage_columns'], evidence['app_stages'] = stage_columns, []
    evidence['thread_columns'] = ['condition_id', 'role', 'tid', 'comm', 'cpu_seconds',
                                  'runqueue_wait_ns', 'timeslices', 'line']
    evidence['control_top_threads'] = []
    evidence['transport_columns'] = ['condition_id', 'role', 'line', 'post_calls', 'send_wrs',
        'send_cqes', 'poll_calls', 'empty_polls', 'cq_arm_calls', 'cq_event_calls',
        'copied_tx_bytes', 'copied_rx_bytes', 'pool_misses', 'remote_credit_stalls',
        'rx_scan_steps', 'write_successes', 'registration_calls', 'control_wrs', 'read_wrs', 'write_wrs']
    evidence['control_transport'] = []
    for condition in parsed['conditions']:
        cid = condition['id']
        for run in condition['runs']:
            client, server = run['roles']['client'], run['roles']['server']
            rpc, resource = first(client, 'rpc'), first(client, 'resource')
            cp, sp, cb = first(client, 'proc'), first(server, 'proc'), first(client, 'cpu_bounds')
            def micro(value):
                return value * 1e6 if value is not None else None
            evidence['runs'].append([cid, run['metadata']['plan'], run['metadata']['run_id'],
                rpc.get('successful_rpc_per_second'), rpc.get('mean_ns'), rpc.get('p99_ns'), source_line(client, 'rpc'),
                micro(resource.get('cpu_seconds_per_successful_rpc')),
                micro(cb.get('cpu_seconds_per_successful_rpc_lower')),
                micro(cb.get('cpu_seconds_per_successful_rpc_upper')),
                *[sp.get(k) for k in ('elapsed_seconds', 'average_cpu_cores', 'user_cpu_seconds', 'system_cpu_seconds', 'minor_faults')],
                *[cp.get(k) for k in ('elapsed_seconds', 'average_cpu_cores', 'user_cpu_seconds', 'system_cpu_seconds', 'minor_faults')],
                first(server, 'pmu_status').get('instructions_per_cycle_reported_ratio'),
                first(client, 'pmu_status').get('instructions_per_cycle_reported_ratio')])
            if not focus(condition['parameters']):
                continue
            for role, records in run['roles'].items():
                if run['metadata']['plan'] == 'v2-app':
                    for row in records.get('app_stage', []):
                        v = row['values']
                        if v.get('status') == 'valid':
                            evidence['app_stages'].append([cid, role, *[v.get(k) for k in
                                ('population', 'stage', 'count', 'mean_ns', 'p99_ns')], row['source_refs'][0]['line']])
                if run['metadata']['plan'] == 'v2-diagnostic-control':
                    threads = sorted(records.get('thread', []), key=lambda x: -(x['values'].get('cpu_seconds') or 0))
                    for row in threads[:4]:
                        v = row['values']
                        evidence['control_top_threads'].append([cid, role, *[v.get(k) for k in
                            ('tid', 'comm', 'cpu_seconds', 'runqueue_wait_ns', 'timeslices')], row['source_refs'][0]['line']])
                    tr = first(records, 'transport')
                    if tr:
                        evidence['control_transport'].append([cid, role, source_line(records, 'transport'),
                            *[tr.get(k) for k in evidence['transport_columns'][3:]]])
    evidence['bpf_focus'] = []
    for run in parsed['bpf_runs']:
        if not focus(run['run']['parameters']):
            continue
        cid = matched_condition(run['run']['parameters'], parsed['conditions'])
        out = {'condition_id': cid, 'mode': run['mode'], 'run_id': run['run']['run_id'], 'roles': {}}
        for role, records in run['roles'].items():
            aggregates = []
            for item in records.get('bpf_aggregate', []):
                value = dict(item['values'])
                value['line'] = item['source_refs'][0]['line']
                if run['mode'] == 'bpf-offcpu':
                    # One actual selected TID, not a cross-run thread-name guess.
                    selected = first(records, 'profile_thread_selection').get('tids', [])
                    if value.get('tid') != (selected[0] if selected else None):
                        continue
                    buckets = [x['values'] for x in records.get('bpf_bucket', [])
                               if x['values']['tid'] == value['tid']
                               and x['values']['aggregate_index'] == value['aggregate_index']]
                    value['buckets'] = [[x['bucket'], x['count']] for x in buckets]
                aggregates.append(value)
            out['roles'][role] = {'selection': first(records, 'profile_thread_selection'), 'aggregates': aggregates}
        evidence['bpf_focus'].append(out)
    if previous_paths:
        previous = terminal.parse_logs([str(x) for x in previous_paths])
        evidence['comparison_sources'] = previous['sources']
        evidence['comparison_columns'] = ['condition_id', 'old_control_run', 'new_control_run',
            'old_qps', 'new_qps', 'qps_change_percent', 'old_mean_ns', 'new_mean_ns']
        evidence['comparison'] = old_comparison(parsed, previous)
        evidence['comparison_scope'] = 'same printed business parameters; kernel/binary/boot changed; single-run association, not isolated causal improvement'
    return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('execution_log', type=Path)
    parser.add_argument('workflow_log', type=Path)
    parser.add_argument('--previous', nargs='+', type=Path, default=[])
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    evidence = summarize(args.execution_log, args.workflow_log, args.previous)
    with args.output.open('x') as stream:
        json.dump(evidence, stream, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        stream.write('\n')
    print(json.dumps({'output': str(args.output), 'issues': evidence['issues'],
                      'execution_runs': evidence['execution']['run_records'],
                      'conditions': len(evidence['conditions'])}))
    return bool(evidence['issues'])


if __name__ == '__main__':
    raise SystemExit(main())
