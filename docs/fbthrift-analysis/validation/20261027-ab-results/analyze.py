#!/usr/bin/env python3
"""Recompute the final dispatch-budget experiment from returned terminal JSON.

No target access, capture, production-module imports, or mutation of the AA snapshot.
Every condition index belongs to its own scope; joins use run_id and arm.
"""
import argparse
from collections import defaultdict
import hashlib
import json
import math
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[4]
SOURCE = ROOT / 'tmp_log/20261027/1325-007'
OUTPUT = ROOT / 'docs/fbthrift-analysis/evidence/20261027-ab-closeout-results.json'
AA = ROOT / 'docs/fbthrift-analysis/baselines/fbthrift-urma-rpc-v1-known-defects.json'
ARMS = ('tcp', 'gather8-spin8us-turn1', 'tcp-evb',
        'gather8-spin8us-turn1-evb', 'gather8-spin8us-turn1-evb-dispatch1')
BASE, CANDIDATE = ARMS[-2:]
ROLES = ('client', 'server')
SHA = {'server': 'a81ac92245cba813f8d9c5de58ed6555cd422c02af15b92989620a39b90e05a0',
       'client': '47bfa860461046f23119d8932474c94c9ff54d91fdf6220e795ead782c091e9d'}
AA_SHA = 'b67935f6abe377f6c97321d4dc2608936efd8148f6a2f3eace76dce578d0dc29'
THRESHOLDS = {'median_qps_gain_percent_min': 5,
    'median_mean_rtt_change_percent_max': -5, 'median_client_cpu_change_percent_max': 3,
    'median_p99_change_percent_max': 5, 'paired_qps_positive_count': 3,
    'paired_mean_rtt_negative_count': 3, 'paired_max_at_least_double_count_max': 1}
METRICS = ('qps', 'mean_us', 'p99_upper_us', 'max_ms', 'client_cpu_us_per_rpc',
           'client_user_us_per_rpc', 'client_system_us_per_rpc')
ANOMALIES = ('copied_tx_bytes', 'copied_rx_bytes', 'pool_misses',
             'remote_credit_stalls', 'uncertain_posts', 'protocol_errors', 'write_errors')
SIX = ('read_end_to_process_begin', 'process_begin_to_reply_ready',
       'reply_ready_to_process_end', 'process_end_to_write_begin',
       'write_begin_to_write_submitted', 'write_submitted_to_write_end')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def near(actual, expected, message='numeric mismatch'):
    require(isinstance(actual, (int, float)) and isinstance(expected, (int, float)) and
            math.isfinite(actual) and math.isfinite(expected) and
            math.isclose(actual, expected, rel_tol=1e-11, abs_tol=1e-9), message)


def row(names, values):
    require(len(names) == len(values), 'schema/value width mismatch')
    return dict(zip(names, values))


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def stats(values):
    values = list(values)
    known = [v for v in values if v is not None]
    return {'median': median(known) if known else None, 'min': min(known) if known else None,
            'max': max(known) if known else None, 'n': len(known), 'missing': len(values)-len(known)}


def change(before, after):
    return {'before': before, 'after': after, 'difference': after-before,
            'ratio': after/before if before else None,
            'change_percent': (after/before-1)*100 if before else None}


def records(path):
    for line, text in enumerate(Path(path).read_text().splitlines(), 1):
        if text.startswith('{'):
            yield line, json.loads(text)


def detail(line, value, condition, columns):
    p = condition['parameters']
    require(value['status'] == ['completed', 'completed', 'valid',
            'valid' if p['transport'] == 'urma' else 'not_requested'], 'invalid detailed run')
    require(value['parse_errors'] == 0 and not value['issues'], 'run parse/validation issue')
    require(value['contract'] == condition['contract'] and len(value['windows']) == 1,
            'contract or RPC window mismatch')
    window = {k: row(columns[k], value['windows'][0][k]) for k in ('rpc', 'cpu', 'time')}
    rpc, cpu = window['rpc'], window['cpu']
    require(rpc['window_status'] == rpc['latency_status'] == cpu['status'] == 'valid', 'invalid metric window')
    require(all(rpc[k] == 0 for k in ('error', 'timeout', 'cancelled')), 'RPC failure')
    near(rpc['qps'], rpc['success']*1e9/rpc['elapsed_ns'], 'QPS denominator')
    near(cpu['total_us_per_rpc'], cpu['user_us_per_rpc']+cpu['system_us_per_rpc'], 'CPU partition')
    values = {k: rpc[k] for k in METRICS[:4]}
    values.update({f'client_{k}_us_per_rpc': cpu[k+'_us_per_rpc'] for k in ('user', 'system')})
    values['client_cpu_us_per_rpc'] = cpu['total_us_per_rpc']
    transports = {}
    for role, raw in value.get('transport', {}).items():
        if p['transport'] != 'urma':
            require(raw == {'status': 'not_applicable'}, 'TCP unexpectedly has URMA counter records')
            continue
        counters = row(columns['transport'], raw['v'])
        coverage = row(columns['transport'], raw['n'])
        require(raw['records'] == 4 and all(n == 4 for n in coverage.values()) and
                not raw['missing_or_partial'] and not raw['nonzero_counters'], 'transport coverage/error')
        require(all(counters[k] == 0 for k in ANOMALIES), 'transport anomaly')
        dispatch = raw['shared_timer_dispatch']
        expected = p[role+'_shared_timer_dispatch_limit']
        require(dispatch['status'] == 'complete' and dispatch['observed_limits'] == {str(expected): 4},
                'actual dispatch budget differs')
        ratio = counters['poll_timer_dispatches']/counters['poll_timer_dispatch_clock_reuses']
        near(dispatch['owners_per_nonempty_dispatch'], ratio, 'dispatch count ratio')
        if expected == 1:
            require(counters['poll_timer_dispatches'] == counters['poll_timer_dispatch_clock_reuses'],
                    'budget1 owner mechanism not observed')
        require(counters['registration_calls'] == 4, 'registration lifetime count changed')
        batching = raw['batching']
        require(batching['send_gather_parts'] == {'8': 4}, 'gather configuration differs')
        c = {k: v['sum'] for k, v in batching['counters'].items()}
        require(all(v['records'] == 4 for v in batching['counters'].values()), 'batch counter coverage')
        near(batching['accepted_WR_per_post'], c['accepted_batch_wrs']/c['accepted_batch_posts'])
        near(batching['parts_per_accepted_write'], c['accepted_write_parts']/c['accepted_write_operations'])
        transports[role] = {'lifetime_counters': counters, 'coverage': coverage,
            'shared_timer_dispatch': dispatch, 'batching': batching, 'rx_yield': raw['rx_yield'],
            'ratios': row(columns['transport_ratios'], raw['ratios'])}
    require(set(transports) == (set(ROLES) if p['transport'] == 'urma' else set()), 'transport population')
    return {'source_line': line, 'run_id': value['run_id'], 'repeat_index': value['repeat_index'],
            'arm': p['convergence_arm'], 'source': value['source'], 'contract': value['contract'],
            'condition_source_line': condition['source_line'], 'metrics': values,
            'window': window, 'transport_lifetime': transports,
            'application_stages': value.get('application_stages')}


def six_stages(app):
    local = app['server_local']
    n = local['valid_ordered_samples']
    require(local['status'] == 'valid' and n > 0 and local['raw_samples'] == n and
            local['invalid_timestamps'] == local['duplicate_or_invalid_ids'] == local['omitted_coverage_records'] == 0,
            'server sample population invalid')
    require(len(local['coverage']) == 1, 'server coverage record count')
    c = local['coverage'][0]
    require(c['requested'] and c['complete'] and c['sampled_calls'] == c['retained'] == n and
            c['records_dropped'] == c['invalid_retained_timestamps'] == 0, 'server retained coverage')
    means = {}
    for key in ('read_end_to_process_begin', 'process_end_to_write_begin'):
        require(local['stages'][key]['count'] == n, 'base count mismatch')
        means[key] = local['stages'][key]['mean_ns']/1000
    for split, parent, children in (
            ('process_split', 'process_begin_to_process_end', SIX[1:3]),
            ('write_split', 'write_begin_to_write_end', SIX[4:6])):
        s = local[split]
        require(s['status'] == s['coverage_check'] == s['partition_sum_check'] == 'valid' and
                s['retained_samples'] == s['counts']['valid_samples'] == n and
                all(s['counts'][k] == 0 for k in ('missing', 'invalid', 'excluded_invalid_base')),
                'split sample population invalid')
        for key, stage in s['stages'].items():
            require(stage['count'] == n and type(stage['sum_ns']) is int and stage['sum_ns'] >= 0,
                    'split sum/count invalid')
            near(stage['mean_ns'], stage['sum_ns']/n, 'split sum/count/mean mismatch')
        require(sum(s['stages'][k]['sum_ns'] for k in children) == s['stages'][parent]['sum_ns'],
                'split parent sum mismatch')
        require(local['stages'][parent]['count'] == n, 'parent count mismatch')
        near(s['stages'][parent]['mean_ns'], local['stages'][parent]['mean_ns'])
        means.update({k: s['stages'][k]['mean_ns']/1000 for k in children})
    require(local['stages']['read_end_to_write_end']['count'] == n, 'total population mismatch')
    near(sum(means.values()), local['stages']['read_end_to_write_end']['mean_ns']/1000,
         'six stages do not partition server elapsed')
    return {'samples': n, 'six_stage_mean_us': {k: means[k] for k in SIX},
            'read_end_to_write_end_mean_us': sum(means.values())}


def mechanism_matches(printed, detailed):
    require(set(printed) == set(ROLES), 'decision mechanism roles')
    for role in ROLES:
        raw = detailed['transport_lifetime'][role]
        counters = raw['lifetime_counters']
        require(printed[role] == {
            'effective_limit': int(next(iter(raw['shared_timer_dispatch']['observed_limits']))),
            'dispatches': counters['poll_timer_dispatches'],
            'first_owner_dispatches': counters['poll_timer_dispatch_clock_reuses']},
            'decision mechanism differs from detailed counters')


def analyze(source=SOURCE):
    scopes, pages, executions, contracts, identities = [], [], [], {}, {}
    groups = {'control': {}, 'app': {}}
    runs = {'control': {}, 'app': {}}
    systems, observations, summaries = {}, {}, {}
    mode = None
    context = 'control'
    columns, conditions, system_keys = {}, {}, {}
    decision = None
    for line, v in records(source):
        event = v.get('event')
        if event == 'scope':
            columns, conditions, system_keys = v['columns'], {}, {}
            if 'selected_suite' in v:
                context = 'control' if v['selected_suite'] == 'diagnostic-control' else 'app'
                require(v['selected_suite'] in ('diagnostic-control', 'app'), 'unexpected suite')
                mode = 'metrics'
                expected = 15 if context == 'control' else 2
                require(len(v['plans']) == 1, 'plan count')
                plan = v['plans'][0]
                require(plan['expected_runs'] == plan['analysis_runs'] == plan['original_run_files'] == expected and
                        not plan['missing_original_runids'] and not plan['missing_analysis_runids'], 'saved population incomplete')
            else:
                mode = v['section']
                require(mode in ('cpu', 'app'), 'unexpected section')
            scopes.append({'source_line': line, 'context': context, 'section': mode, **v})
        elif event == 'condition':
            if mode == 'metrics':
                c = {'source_line': line, **v}
                arm = c['parameters']['convergence_arm']
                require(arm not in groups[context], 'duplicate detailed condition')
                groups[context][arm] = c
            else:
                require(not v['pairing_issues'], 'supplement pairing issue')
                c = {'source_line': line, **row(columns['condition'], v['v'])}
            require(v['c'] not in conditions, 'duplicate scope condition index')
            conditions[v['c']] = c
        elif event == 'contract':
            mapped = {'timing': v['timing'], **{r: {**v[r], 'flags': row(columns['contract_flags'], v[r]['flags'])} for r in ROLES}}
            if v['id'] in contracts:
                require(contracts[v['id']]['value'] == mapped, 'duplicate contract differs')
                contracts[v['id']]['source_lines'].append(line)
            else:
                contracts[v['id']] = {'source_lines': [line], 'value': mapped}
        elif event == 'identity':
            if v['id'] in identities:
                require(identities[v['id']]['value'] == v['value'], 'identity changed across pages')
                identities[v['id']]['source_lines'].append(line)
            else:
                identities[v['id']] = {'source_lines': [line], 'value': v['value']}
        elif event == 'run' and 'windows' in v:
            d = detail(line, v, conditions[v['c']], columns)
            require(d['run_id'] not in runs[context], 'duplicate detailed run')
            runs[context][d['run_id']] = d
        elif event == 'summary':
            arm = conditions[v['c']]['parameters']['convergence_arm']
            require(v['eligible_runs'] == v['runs'] and not any(v['missing_metric_counts']), 'summary missing/invalid metric')
            summaries[context, arm] = {'source_line': line,
                'statistics': {name: row(columns['summary_stat'], values) for name, values in zip(columns['summary'], v['v'])}}
        elif event == 'run' and 'v' in v:
            meta = row(columns['run'], v['v'])
            require(meta['status'] == 'completed' and meta['transport_validation'] == 'valid' and
                    meta['proc_parse_errors'] == 0, 'supplement run invalid')
            run_id = meta['run_id']
            condition = conditions[v['c']]
            require(run_id in runs[context] and runs[context][run_id]['arm'] == condition['convergence_arm'],
                    'scope condition/run_id join mismatch')
            key = (v['c'], v['r'])
            require(key not in system_keys, 'duplicate supplement ordinal')
            system_keys[key] = run_id
            dest = systems if mode == 'cpu' else observations
            require(run_id not in dest, 'duplicate supplement run_id')
            dest[run_id] = {'source_line': line, 'context': context, 'condition': condition, 'rows': defaultdict(list)}
        elif event in ('rpc', 'cohort', 'arrival', 'proc', 'resource', 'cpu_bounds', 'cpu_population',
                       'app_samples', 'app_population', 'app_stage', 'app_coverage', 'app_resolution'):
            run_id = system_keys[(v['c'], v['r'])]
            dest = systems if mode == 'cpu' else observations
            d = row(columns[event], v['v']) if 'v' in v else {k: x for k, x in v.items() if k not in ('event', 'c', 'r', 'side')}
            if 'fields' in v:
                d['fields'] = v['fields']
            dest[run_id]['rows'][event].append({'source_line': line, 'side': v['side'], **d})
        elif event in ('baseline_end', 'end', 'convergence_print_end', 'supplement_section_end', 'supplement_end'):
            pages.append({'source_line': line, 'context': context, 'section': mode, **v})
        elif event == 'closeout_decision':
            require(decision is None, 'duplicate final decision')
            decision = {'source_line': line, **v}
        elif event in ('dispatch_recovery_original', 'dispatch_recovery', 'convergence_plan_reused',
                       'convergence_plan_end', 'convergence_end', 'convergence_prepared'):
            executions.append({'source_line': line, **v})

    require(set(groups['control']) == set(ARMS) and set(groups['app']) == {BASE, CANDIDATE}, 'condition population incomplete')
    require(len(runs['control']) == 15 and len(runs['app']) == 2 and
            set(systems) == set(runs['control']) | set(runs['app']) and set(observations) == set(runs['app']),
            'run/CPU/app population incomplete')
    require(decision and decision['status'] == 'complete' and decision['thresholds'] == THRESHOLDS,
            'final decision missing/threshold changed')
    require(digest(AA) == AA_SHA, 'fixed AA snapshot changed')
    require(len(identities) == 2, 'identity inventory differs')
    for identity in identities.values():
        value = identity['value']; role = value['role']
        require(len(value['binaries']) == 1 and value['binaries'][0]['status'] == 'valid' and
                value['binaries'][0]['sha256'] == SHA[role], 'binary identity differs')
        require(list(decision['binary_requirements'][role].values()) == [SHA[role]], 'decision binary differs')
    for p in pages:
        if p['event'] == 'baseline_end':
            require(p['population_error_count'] == p['omitted_errors'] == 0, 'metric population errors')
            if p['error_count']:
                require(p['context'] == 'control' and p['next_condition'] == 4 and p['error_count'] == 1 and
                        p['errors'][0]['reason'] == 'stdout_budget_exhausted', 'unexpected metric page error')
        elif p['event'] == 'end':
            require(p['next_offset'] is None and p['remaining_conditions'] == p['error_count'] == 0 and
                    not any(p['omissions'].values()), 'supplement incomplete')
        else:
            require(p['status'] == 'complete', 'printing incomplete')
    control_pages = [p for p in pages if p['event'] == 'baseline_end' and p['context'] == 'control']
    require([p['printed_runs'] for p in control_pages] == [12, 3] and
            control_pages[0]['next_condition'] == 4 and control_pages[-1]['next_condition'] is None,
            'control metric pagination gap')
    require(len([p for p in pages if p['event'] == 'end']) == 3, 'CPU/app supplement end missing')
    require(len([p for p in pages if p['event'] == 'convergence_print_end']) == 2 and
            len([p for p in pages if p['event'] == 'supplement_end']) == 1, 'print completion missing')
    recovery = next(e for e in executions if e['event'] == 'dispatch_recovery')
    require(recovery['status'] == 'repaired' and recovery['corrected_analysis_valid'] == recovery['raw_runs_completed'] == 5 and
            recovery['repeated_byte_runs'] == recovery['evidence_errors'] == recovery['omitted_runs'] == 0,
            'five-run recovery not validated')
    require([(e['suite'], e['process_pair_runs'], e['status']) for e in executions if e['event'] == 'convergence_plan_end'] ==
            [('diagnostic-control', 15, 'validated'), ('app', 2, 'validated')], 'new execution population differs')

    # Compare each independently printed CPU row to the corresponding detailed run by run_id.
    for context, population in runs.items():
        for run_id, d in population.items():
            rows = systems[run_id]['rows']
            for name in ('rpc', 'cohort', 'arrival', 'resource'):
                require(len(rows[name]) == 1 and rows[name][0]['side'] == 'client', 'resource window population')
            rr, res = rows['rpc'][0], rows['resource'][0]
            near(rr['successful_rpc_per_second'], d['metrics']['qps'], 'RPC supplement QPS')
            near(rr['mean_ns']/1000, d['metrics']['mean_us'], 'RPC supplement RTT')
            near(res['cpu_seconds_per_successful_rpc']*1e6, d['metrics']['client_cpu_us_per_rpc'], 'CPU supplement mismatch')
            near((res['user_cpu_ns']+res['system_cpu_ns'])/rr['success']/1000, d['metrics']['client_cpu_us_per_rpc'])
            for name in ('minor_faults', 'major_faults', 'voluntary_context_switches', 'involuntary_context_switches'):
                require(res[name] == d['window']['cpu'][name], 'resource window counter mismatch')
            require(len(rows['proc']) == 2 and {p['side'] for p in rows['proc']} == set(ROLES) and
                    all(p['status'] == 'valid' for p in rows['proc']), 'process snapshot coverage')
            require(len(rows['cpu_bounds']) == 2, 'CPU bounds coverage')
            d['system'] = systems[run_id]

    results = {}
    for context, population in runs.items():
        for arm, condition in groups[context].items():
            selected = sorted((d for d in population.values() if d['arm'] == arm), key=lambda d: d['repeat_index'])
            require([d['repeat_index'] for d in selected] == (list(range(3)) if context == 'control' else [0]), 'repeat population differs')
            p = condition['parameters']
            require((p['payload_bytes'], p['connections'], p['inflight'], p['transfer_mode']) == (64, 4, 64, 'send'), 'unexpected workload')
            require(p['client_shared_timer_dispatch_limit'] == 16 and p['server_shared_timer_dispatch_limit'] ==
                    (1 if arm == CANDIDATE else 16), 'budget scope differs')
            require(p['method'] == ('serialize_cpu' if arm in ARMS[:2] else 'serialize_evb') and
                    p['transport'] == ('tcp' if arm in (ARMS[0], ARMS[2]) else 'urma'), 'arm workload association')
            profile = condition['measurement_profile']
            sampling = profile['application']
            require(profile['layer'] == ('baseline' if context == 'control' else 'app') and
                    profile['profile'] == {'mode': 'none'} and
                    sampling['server']['enable_observer'] == (context == 'app') and
                    sampling['client']['sample_every'] == sampling['server']['sample_every'] ==
                    sampling['server']['profile_every'] == sampling['server']['scheduler_sample_every'] ==
                    (1000 if context == 'app' else 0), 'control/app instrumentation mixed')
            require(condition['contract_status'] == 'available' and set(condition['identities']) == set(ROLES), 'condition dependency')
            contract = contracts[condition['contract']]['value']
            require(contract['timing'] == {'warmup_ms': 2000, 'duration_ms': 15000, 'drain_ms': 5000}, 'timing contract')
            for role in ROLES:
                require(identities[condition['identities'][role]]['value']['role'] == role, 'role identity binding')
                require(contract[role]['flags']['io_threads'] == '1' and not contract[role]['ambiguous_flags'], 'IO/ambiguous contract')
            require(contract['client']['flags']['load_model'] == 'closed_loop' and
                    contract['client']['flags']['connections'] == '4' and contract['client']['flags']['inflight'] == '64' and
                    contract['server']['flags']['cpu_threads'] == '3', 'load/thread contract')
            if p['transport'] == 'urma':
                require(condition['memory_status'] == 'observed', 'actual arena missing')
                for role in ROLES:
                    require(condition['actual_memory'][role] == [{'arena_logical_bytes': 12979200,
                        'arena_mapped_bytes': 14680064, 'hugepage_bytes': 2097152,
                        'memory_mode': 'hugetlb', 'connection_summary_records': 4}], 'actual arena changed')
            summary = {k: stats(d['metrics'][k] for d in selected) for k in METRICS}
            printed = summaries[context, arm]
            for k in METRICS:
                for name in ('median', 'min', 'max', 'n'):
                    near(summary[k][name], printed['statistics'][k][name], 'printed summary mismatch')
            process = {}
            for role in ROLES:
                procs = [next(p for p in d['system']['rows']['proc'] if p['side'] == role) for d in selected]
                process[role] = {k: stats(p[k] for p in procs) for k in ('rss_peak_sampled_bytes', 'average_cpu_cores',
                    'elapsed_seconds', 'user_cpu_seconds', 'system_cpu_seconds', 'minor_faults', 'major_faults')}
            resource = {k: stats(d['system']['rows']['resource'][0][k] for d in selected) for k in
                ('voluntary_context_switches', 'involuntary_context_switches', 'minor_faults', 'major_faults',
                 'begin_offset_from_application_window_ns', 'end_offset_from_application_window_ns')}
            resource['average_cpu_cores'] = stats((d['system']['rows']['resource'][0]['user_cpu_ns']+
                d['system']['rows']['resource'][0]['system_cpu_ns'])/d['window']['rpc']['elapsed_ns'] for d in selected)
            transport = {}
            if p['transport'] == 'urma':
                for role in ROLES:
                    transport[role] = {k: stats(d['transport_lifetime'][role]['lifetime_counters'][k] for d in selected)
                                      for k in selected[0]['transport_lifetime'][role]['lifetime_counters']}
                    transport[role]['owners_per_nonempty_dispatch'] = stats(d['transport_lifetime'][role]['shared_timer_dispatch']['owners_per_nonempty_dispatch'] for d in selected)
                    for k in ('accepted_WR_per_post', 'parts_per_accepted_write'):
                        transport[role][k] = stats(d['transport_lifetime'][role]['batching'][k] for d in selected)
            results[context, arm] = {'condition': condition, 'metrics': summary, 'printed_summary_line': printed['source_line'],
                'process_lifetime': process, 'client_approximate_business_resource': resource,
                'server_business_cpu_per_rpc': None, 'transport_lifetime': transport, 'runs': selected}

    base = results['control', BASE]; candidate = results['control', CANDIDATE]
    compared = {k: change(base['metrics'][k]['median'], candidate['metrics'][k]['median']) for k in METRICS}
    paired = [{'repeat': a['repeat_index'], 'base_run_id': a['run_id'], 'candidate_run_id': b['run_id'],
               **{k: change(a['metrics'][k], b['metrics'][k]) for k in METRICS}}
              for a, b in zip(base['runs'], candidate['runs'])]
    checks = {'median_qps': compared['qps']['change_percent'] >= 5,
        'median_mean_rtt': compared['mean_us']['change_percent'] <= -5,
        'median_client_cpu': compared['client_cpu_us_per_rpc']['change_percent'] <= 3,
        'median_p99': compared['p99_upper_us']['change_percent'] <= 5,
        'all_paired_qps_improve': all(p['qps']['ratio'] > 1 for p in paired),
        'all_paired_mean_improve': all(p['mean_us']['ratio'] < 1 for p in paired),
        'repeated_max_doubling_absent': sum(p['max_ms']['ratio'] >= 2 for p in paired) <= 1}
    verdict = 'promote_for_EVB_scope' if all(checks.values()) else 'freeze_AA_known_defects'
    require(decision['checks'] == checks and decision['control_passed'] == all(checks.values()) and decision['verdict'] == verdict and
            decision['strict_performance_acceptance'] == 'not_met', 'printed decision differs from independent calculation')
    aliases = {'cpu_us_per_rpc': 'client_cpu_us_per_rpc'}
    for k, v in decision['medians'].items():
        ours = compared[aliases.get(k, k)]
        for theirs, own in (('baseline', 'before'), ('candidate', 'after'), ('ratio', 'ratio')):
            near(v[theirs], ours[own], 'decision median mismatch')
    require(len(decision['paired_ratios']) == 3 and len(decision['control_runs']) == 15, 'decision population incomplete')
    for printed, ours in zip(decision['paired_ratios'], paired):
        require(printed['repeat'] == ours['repeat'], 'decision repeat mismatch')
        for k in ('qps', 'mean_us', 'cpu_us_per_rpc', 'p99_upper_us', 'max_ms'):
            near(printed[k], ours[aliases.get(k, k)]['ratio'], 'decision paired mismatch')
    for printed in decision['control_runs']:
        ours = runs['control'][printed['run_id']]
        require(printed['arm'] == ours['arm'] and printed['repeat'] == ours['repeat_index'], 'decision run association')
        for k in ('qps', 'mean_us', 'cpu_us_per_rpc', 'p99_upper_us', 'max_ms'):
            near(printed[k], ours['metrics'][aliases.get(k, k)], 'decision run metric')
        if ours['transport_lifetime']:
            mechanism_matches(printed['mechanism'], ours)

    app = {}
    for arm in (BASE, CANDIDATE):
        d = results['app', arm]['runs'][0]
        require(d['contract'] == groups['control'][arm]['contract'], 'app/control contract differs')
        stages = six_stages(d['application_stages'])
        printed = decision['app'][arm]
        require(printed['run_id'] == d['run_id'] and printed['samples'] == stages['samples'], 'decision app sample association')
        for k, value in stages['six_stage_mean_us'].items():
            near(value, printed['six_stage_mean_us'][k], 'decision stage differs')
        mechanism_matches(printed['mechanism'], d)
        clients = d['application_stages']['client']
        require(len(clients) == 1 and clients[0]['status'] == 'valid' and
                clients[0]['partition_sum_check']['status'] == 'valid' and
                clients[0]['counts']['valid_samples'] > 0 and
                clients[0]['counts']['valid_samples'] == clients[0]['counts']['retained_samples'] and
                clients[0]['sample_policy']['samples_dropped'] == 0, 'client stage coverage')
        for item in observations[d['run_id']]['rows']['app_stage']:
            if item['population'] == 'server_summaries':
                raw = d['application_stages']['server_local']['stages'][item['stage']]
                require(item['count'] == raw['count'], 'supplement app sample mismatch')
                near(item['mean_ns'], raw['mean_ns'], 'supplement app stage mismatch')
        app[arm] = {**stages, 'run_id': d['run_id'], 'source_line': d['source_line'],
                    'result': results['app', arm], 'independent_observers': observations[d['run_id']]}
    app_change = {k: change(app[BASE]['six_stage_mean_us'][k], app[CANDIDATE]['six_stage_mean_us'][k]) for k in SIX}
    app_change['read_end_to_write_end'] = change(app[BASE]['read_end_to_write_end_mean_us'], app[CANDIDATE]['read_end_to_write_end_mean_us'])
    vs_tcp = {}
    for name, tcp, urma in (('cpu', ARMS[0], ARMS[1]), ('evb_limit16', ARMS[2], BASE), ('evb_limit1', ARMS[2], CANDIDATE)):
        vs_tcp[name] = {k: change(results['control', tcp]['metrics'][k]['median'], results['control', urma]['metrics'][k]['median']) for k in METRICS}
    source_path = Path(source)
    return {'schema_version': 1, 'evidence_id': '20261027-ab-closeout',
        'source': {'path': 'tmp_log/20261027/1325-007', 'sha256': digest(source_path),
                   'bytes': source_path.stat().st_size, 'lines': len(source_path.read_text().splitlines())},
        'frozen_AA_reference': {'path': str(AA.relative_to(ROOT)), 'sha256': AA_SHA, 'modified': False},
        'scope': 'Same final experiment: 5 saved byte checks revalidated without rerun; 15 new control plus2 new instrumented app. No new candidate/capture requested.',
        'binary_identity': identities, 'contracts': contracts, 'execution': executions,
        'coverage': {'control_conditions': 5, 'control_runs': 15, 'control_cpu_runs': 15,
            'app_conditions': 2, 'app_runs': 2, 'app_cpu_runs': 2, 'pages': pages,
            'missing_selected_metrics': 0, 'scopes': scopes},
        'control': {arm: results['control', arm] for arm in ARMS},
        'candidate_vs_limit16': {'medians': compared, 'paired': paired},
        'current_binary_vs_tcp': vs_tcp, 'app': app, 'app_stage_changes': app_change,
        'decision': {'source_line': decision['source_line'], 'thresholds': THRESHOLDS, 'checks': checks,
            'verdict': verdict, 'strict_performance_accepted': False,
            'failed_checks': [k for k, v in checks.items() if not v],
            'action': 'Freeze AA known-defect version; dispatch1 is not adopted; no new experiment required.',
            'fallback_reference': decision['fallback_reference']},
        'limitations': [
            'TCP EVB repeat0 QPS227042.8 is retained, including its CPU/RSS/latency; no outlier deletion.',
            'Three fixed-order repeats are short-run paired observations, not randomized confidence intervals or long-tail guarantees.',
            'QPS is a completion window; RTT is the initiated cohort including drain; P99 is a histogram upper bound, not exact percentile.',
            'Client CPU/RPC uses approximate resource boundaries; offsets and partial bounds are retained. Server business CPU/RPC is unavailable.',
            'Process CPU/RSS/faults are sampled lifetime edges, include startup/warmup/drain, and are not the client business window. RSS excludes separate HugeTLB accounting.',
            'Transport counters include warmup/drain. Registration_calls4 is a lifetime observation, not proof of no later registration. Adapter copy counters do not prove whole-RPC zero copy.',
            'App is instrumented, one run per arm. Server six stages partition the same local samples; client callbacks and independent processor/executor/EventBase populations cannot be joined to server or added to RTT.',
            'Client requestSent may be synthesized during onResponse; its tiny callback gap is not network or peer latency.',
            'No new record/PMU/BPF/thread scheduler/OS/device counters in this terminal. Historical diagnostics are not new-timing evidence; no device-only latency or IRQ diagnosis is established.',
            'Identity SHA covers the two explicitly hashed executables, not un-hashed SDK libraries; captured checkout HEAD is not a build provenance proof.',
            'This decision does not deploy or roll back binaries. Candidate executables may remain installed; the frozen delivery selection is old AA.',
            'C1, bulk, mesh/short-connection, SDK/device extreme throughput and equal-throughput dual-endpoint cost remain outside this final measured scope.'
        ]}


def dump(value):
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)+'\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=SOURCE)
    parser.add_argument('--output', type=Path, default=OUTPUT)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    text = dump(analyze(args.source))
    if args.check:
        require(args.output.read_text() == text, 'saved evidence differs from recomputation')
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text)
    print(json.dumps({'status': 'valid', 'control_runs': 15, 'app_runs': 2,
                      'verdict': 'freeze_AA_known_defects', 'sha256': hashlib.sha256(text.encode()).hexdigest()}))


if __name__ == '__main__':
    main()
