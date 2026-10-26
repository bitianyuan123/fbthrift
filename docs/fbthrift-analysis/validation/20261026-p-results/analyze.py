#!/usr/bin/env python3
"""Recompute P terminal evidence. No hidden target files or historical metrics."""
import argparse
from collections import Counter
import copy
import hashlib
import json
import math
from pathlib import Path
import statistics

ROOT = Path(__file__).resolve().parents[4]
SOURCE = ROOT / 'tmp_log/20261026/1621-009'
OUTPUT = ROOT / 'docs/fbthrift-analysis/evidence/20261026-p-results.json'
ROLES = ('client', 'server')


def require(test, message):
    if not test:
        raise ValueError(message)


def close(a, b):
    return math.isclose(a, b, rel_tol=1e-10, abs_tol=1e-8)


def stats(values):
    return {'n': len(values), 'values': values, 'median': statistics.median(values),
            'min': min(values), 'max': max(values)} if values else {
                'n': 0, 'values': [], 'median': None, 'min': None, 'max': None}


def compare(before, after):
    a, b = before['median'], after['median']
    return {'before': before, 'after': after,
            'change_percent': (b / a - 1) * 100 if a not in (None, 0) and b is not None else None,
            'range_separation': 'after_above_before' if before['n'] and after['n'] and after['min'] > before['max']
                else 'after_below_before' if before['n'] and after['n'] and after['max'] < before['min'] else 'overlap_or_missing'}


def decode(text):
    records = []
    for number, line in enumerate(text.splitlines(), 1):
        try:
            record = json.loads(line)
        except ValueError:
            require(not line.lstrip().startswith('{'), 'malformed JSON at line ' + str(number))
            continue
        require(isinstance(record, dict), 'non-object JSON at line ' + str(number))
        records.append((number, record))
    return records


def row(columns, values):
    require(len(columns) == len(values), 'column/value length mismatch')
    return dict(zip(columns, values))


def histogram_check(hist, count, weighted, bounds):
    require(hist['status'] == 'complete', 'incomplete batching histogram')
    bins = hist['sum']
    require(len(bins) == len(bounds), 'histogram length')
    require(sum(bins) == count, 'histogram population differs from counter')
    lower = sum(n * (1 if i == 0 else bounds[i - 1] + 1) for i, n in enumerate(bins))
    upper = sum(n * bound for n, bound in zip(bins, bounds) if bound is not None)
    require(weighted >= lower and (bins[-1] or weighted <= upper), 'histogram weighted count out of bounds')
    return {'status': 'valid', 'count': count, 'weighted_counter': weighted,
            'weighted_lower_bound': lower, 'weighted_upper_bound': None if bins[-1] else upper}


def transport(value, columns, connections):
    if value.get('status') == 'not_applicable':
        return copy.deepcopy(value)
    require(value['records'] == connections, 'missing connection summary')
    counts = row(columns, value['v'])
    require(all(n == connections for n in value['n']), 'partial transport counter')
    require(not value['missing_or_partial'], 'missing transport fields')
    batch = value['batching']
    require(all(v['records'] == connections for v in batch['counters'].values()), 'partial batching counter')
    counters = {k: v['sum'] for k, v in batch['counters'].items()}
    posts, wrs, operations, parts = [counters[k] for k in (
        'accepted_batch_posts', 'accepted_batch_wrs', 'accepted_write_operations', 'accepted_write_parts')]
    require(close(batch['accepted_WR_per_post'], wrs / posts), 'accepted WR/post denominator')
    require(close(batch['parts_per_accepted_write'], parts / operations), 'parts/write denominator')
    for actual, expected in zip(value['ratios'], (counts['send_wrs'] / counts['post_calls'],
            counts['send_wrs'] / counts['send_cqes'], counts['empty_polls'] / counts['poll_calls'])):
        require(close(actual, expected), 'transport ratio denominator')
    bounds = batch['histogram_upper_bounds']
    checks = {
        'write_parts': histogram_check(batch['write_parts_histogram'], operations, parts, bounds),
        'post_wrs': histogram_check(batch['accepted_post_wrs_histogram'], posts, wrs, bounds)}
    gathered_wrs, gathered_parts = counters['gathered_send_wrs'], counters['gathered_send_parts']
    require(gathered_parts >= 2 * gathered_wrs and gathered_parts <= parts,
            'gathered part/WR population impossible')
    ratios = {
        'accepted_WR_per_post': wrs / posts,
        'parts_per_accepted_write': parts / operations,
        'accepted_WR_per_accepted_write': wrs / operations,
        'accepted_posts_per_accepted_write': posts / operations,
        'accepted_WR_per_accepted_part': wrs / parts,
        'accepted_posts_per_accepted_part': posts / parts,
        'send_WR_per_send_CQE': counts['send_wrs'] / counts['send_cqes'],
        'empty_poll_fraction': counts['empty_polls'] / counts['poll_calls'],
        'gathered_parts_per_gathered_WR': gathered_parts / gathered_wrs if gathered_wrs else None,
        'gathered_parts_fraction_of_accepted_parts': gathered_parts / parts,
        'gathered_source_spans_minus_gather_WR': gathered_parts - gathered_wrs}
    return {'counts': counts, 'batching_counters': counters, 'ratios': ratios,
            'histogram_checks': checks, 'batching': copy.deepcopy(batch),
            'scope': 'connection lifetime including warmup/drain; no division by business successes; '
                     'SEND_FIN accounting differs from accepted batch counters'}


def stages(application):
    result = copy.deepcopy(application)
    checks = []
    for client in application['client']:
        require(client['status'] == 'valid', 'client stage status')
        counts = client['counts']
        n = counts['valid_samples']
        require(counts['retained_samples'] == counts['successful_samples'] + counts['excluded_unsuccessful'],
                'client retained population')
        require(counts['successful_samples'] == n + sum(counts[k] for k in
                ('missing_request_sent', 'missing_reply_received', 'invalid_order')), 'client exclusive population')
        keys = ('start_to_request_sent', 'request_sent_to_reply_received', 'reply_received_to_complete', 'start_to_complete')
        data = [client['stages'][key] for key in keys]
        require(all(d['count'] == n for d in data), 'client stage populations differ')
        require(sum(d['sum_ns'] for d in data[:3]) == data[-1]['sum_ns'], 'client stage sums differ')
        require(all(close(d['mean_ns'], d['sum_ns'] / n) for d in data), 'client stage mean denominator')
        checks.append({'status': 'arithmetic_valid', 'same_sample_count': n,
            'partition_sum_ns': data[-1]['sum_ns'],
            'request_sent_to_reply_mean_ns': data[1]['mean_ns'],
            'start_to_request_sent_fraction': data[0]['sum_ns'] / data[-1]['sum_ns'],
            'interpretation': 'RequestCallback::onResponse calls requestSentHelper then replyReceived: '
                              'these are response-delivery callback boundaries, not a physical send boundary; '
                              'start-to-requestSent already contains the RPC round trip; do not label pre-send queue/network time'})
    server = application['server_local']
    require(server['status'] == 'valid' and len(server['coverage']) == 1, 'server stage coverage')
    coverage = server['coverage'][0]
    n = server['valid_ordered_samples']
    require(coverage['complete'] and coverage['sampled_calls'] == coverage['retained'] == server['raw_samples'] == n
        and coverage['records_dropped'] == coverage['invalid_retained_timestamps'] == server['invalid_timestamps'] ==
        server['duplicate_or_invalid_ids'] == 0, 'server stage population')
    keys = ('read_end_to_process_begin', 'process_begin_to_process_end', 'process_end_to_write_begin',
            'write_begin_to_write_end', 'read_end_to_write_end')
    data = [server['stages'][key] for key in keys]
    require(all(d['count'] == n for d in data), 'server different stage populations')
    require(close(sum(d['mean_ns'] for d in data[:4]), data[-1]['mean_ns']), 'server means do not partition')
    result['independent_recalculation'] = {'client': checks,
        'server': {'status': 'arithmetic_and_printed_coverage_valid', 'same_sample_count': n,
                   'component_fraction': {key: d['mean_ns'] / data[-1]['mean_ns'] for key, d in zip(keys[:4], data[:4])},
                   'raw_sample_records_available_in_terminal': False}}
    return result


def normalize(number, value, condition, contract, columns):
    p = condition['parameters']
    require(value['contract'] == condition['contract'], 'run/condition contract mismatch')
    require(value['status'][:3] == ['completed', 'completed', 'valid'], 'failed run')
    require(value['status'][3] == ('valid' if p['transport'] == 'urma' else 'not_requested'), 'feature validity')
    require(value['parse_errors'] == 0 and not value['issues'], 'run parse/analysis issue')
    require(len(value['windows']) == 1, 'unexpected measurement windows')
    window = value['windows'][0]
    rpc, cpu, timing = [row(columns[k], window[k]) for k in ('rpc', 'cpu', 'time')]
    require(rpc['window_status'] == rpc['latency_status'] == cpu['status'] == 'valid', 'invalid observation window')
    require(rpc['elapsed_ns'] == 15_000_000_000 and rpc['success'] > 0, 'unexpected RPC duration/population')
    require(rpc['error'] == rpc['timeout'] == rpc['cancelled'] == 0, 'business failure')
    require(close(rpc['qps'], rpc['success'] * 1e9 / rpc['elapsed_ns']), 'QPS denominator')
    require(close(cpu['total_us_per_rpc'], cpu['user_us_per_rpc'] + cpu['system_us_per_rpc']), 'CPU partition')
    require(timing['rpc_end_ns'] - timing['rpc_begin_ns'] == rpc['elapsed_ns'], 'RPC clock difference')
    require(timing['begin_offset_ns'] == timing['resource_begin_ns'] - timing['rpc_begin_ns'], 'begin offset')
    require(timing['end_offset_ns'] == timing['resource_end_ns'] - timing['rpc_end_ns'], 'end offset')
    flags = {role: row(columns['contract_flags'], contract[role]['flags']) for role in ROLES}
    for role in ROLES:
        require(not contract[role]['ambiguous_flags'], 'ambiguous flags')
        require(flags[role]['io_threads'] == '1', 'unexpected IO count')
        for key in ('poll_mode', 'idle_fallback', 'idle_poll_min_ns', 'idle_poll_max_ns', 'shared_poll_timer', 'send_gather_parts'):
            require(flags[role]['urma_' + key] == str(p[key]), 'parameter/endpoint flag mismatch: ' + key)
    require(flags['server']['cpu_threads'] == '3', 'unexpected CPU thread count')
    require(flags['client']['load_model'] == 'closed_loop', 'unexpected load model')
    require(flags['client']['inflight'] == str(p['inflight']) and flags['client']['connections'] == str(p['connections']),
            'load parameter mismatch')
    require(contract['timing'] == {'warmup_ms': 2000, 'duration_ms': 15000, 'drain_ms': 5000}, 'timing contract')
    if p['transport'] == 'urma':
        for role in ROLES:
            memory = condition['actual_memory'][role]
            require(sum(a['connection_summary_records'] for a in memory) == p['connections'], 'actual arena coverage')
            require(all(a['memory_mode'] == 'hugetlb' and a['hugepage_bytes'] == 2097152 for a in memory), 'unexpected actual memory')
    metrics = {k: rpc[k] for k in ('qps', 'mean_us', 'p99_upper_us', 'max_ms')}
    metrics.update({'client_' + k: cpu[k] for k in ('total_us_per_rpc', 'user_us_per_rpc', 'system_us_per_rpc',
        'voluntary_context_switches', 'involuntary_context_switches', 'minor_faults', 'major_faults')})
    metrics['client_approximate_business_average_cores'] = cpu['total_us_per_rpc'] * rpc['qps'] / 1e6
    normalized_transport = {role: transport(value['transport'][role], columns['transport'], p['connections']) for role in ROLES}
    for role, detail in normalized_transport.items():
        for section in ('counts', 'batching_counters', 'ratios'):
            metrics.update({role + '_' + name: val for name, val in detail.get(section, {}).items()})
    result = {'source_line': number, 'run_id': value['run_id'], 'repeat_index': value['repeat_index'],
        'source': value['source'], 'condition_id': value['c'], 'point': p['convergence_point'],
        'arm': p['convergence_arm'], 'contract': value['contract'], 'identities': condition['identities'],
        'parameters': copy.deepcopy(p), 'rpc': rpc, 'client_resource': cpu, 'timing': timing,
        'transport': normalized_transport, 'metrics': metrics}
    if 'application_stages' in value:
        result['application_stages'] = stages(value['application_stages'])
    return result


def analyze(source=SOURCE):
    source = Path(source)
    raw = source.read_bytes()
    records = decode(raw.decode())
    phases, phase, columns = {}, None, None
    functional = []
    for number, record in records:
        event = record.get('event')
        wrapped = {'source_line': number, **copy.deepcopy(record)}
        if event == 'overview_plan':
            functional.append(wrapped)
        elif event == 'convergence_prepared':
            phase = record['phase']
            require(phase not in phases, 'duplicate phase')
            phases[phase] = {'prepared': wrapped, 'contracts': {}, 'identities': {}, 'conditions': {},
                'runs': [], 'reported_completions': [], 'print_ends': [], 'scopes': []}
        elif phase:
            current = phases[phase]
            if event == 'scope':
                current['scopes'].append(wrapped)
                columns = record['columns']
            elif event == 'contract':
                existing = current['contracts'].get(record['id'])
                require(existing is None or {k:v for k,v in existing.items() if k!='source_line'} == record,
                        'contract redefinition')
                current['contracts'][record['id']] = wrapped
            elif event == 'identity':
                existing = current['identities'].get(record['id'])
                require(existing is None or existing['value'] == record['value'], 'identity redefinition')
                current['identities'][record['id']] = wrapped
            elif event == 'condition':
                require(str(record['c']) not in current['conditions'], 'duplicate condition print')
                current['conditions'][str(record['c'])] = wrapped
            elif event == 'run':
                condition = current['conditions'][str(record['c'])]
                current['runs'].append(normalize(number, record, condition,
                    current['contracts'][condition['contract']], columns))
            elif event in ('baseline_end', 'convergence_print_end'):
                current['print_ends'].append(wrapped)
            elif event == 'convergence_end':
                current['end'] = wrapped
            elif event is None and 'run_id' in record:
                current['reported_completions'].append(wrapped)
    require(set(phases) == {'control', 'gather', 'app'}, 'phase population changed')
    require(len(functional) == 3 and sum(r['planned_runs'] for r in functional) == 31,
            'functional overview population')
    require(all(r['status'] == 'passed' and r['run_statuses'] == {'completed': r['planned_runs']}
                and r['transport_validation'] == {'valid': r['planned_runs']} and r['missing_runs'] == 0
                for r in functional), 'functional overview failure')
    groups, binary_requirements = {}, None
    for name, p in phases.items():
        require(p['end']['capture_status'] == 'completed', 'phase capture incomplete')
        require('pending' in p['end']['performance_acceptance'], 'unexpected acceptance claim')
        expected_population = {'control': 30, 'gather': 12, 'app': 2}[name]
        expected_reporting = 'incomplete' if name == 'control' else 'complete'
        require(p['end']['reporting_status'] == expected_reporting, 'unexpected reporting status')
        require(bool(p['scopes']), 'no saved population evidence')
        for scope in p['scopes']:
            plans = scope['plans']
            require(len(plans) == 1, 'unexpected selected plan count')
            saved = plans[0]
            require(saved['expected_runs'] == saved['analysis_runs'] == saved['original_run_files'] == expected_population
                    and not saved['missing_original_runids'] and not saved['missing_analysis_runids']
                    and saved['status'] == saved['analysis_status'] == 'completed', 'saved population incomplete')
        required = p['prepared']['binary_requirements']
        require(binary_requirements is None or binary_requirements == required, 'different executable across phases')
        binary_requirements = required
        for identity in p['identities'].values():
            value = identity['value']
            expected = {Path(path).name: sha for path, sha in required[value['role']].items()}
            require({b['name']: b['sha256'] for b in value['binaries'] if b['status'] == 'valid'} == expected,
                    'identity differs from phase binary requirements')
        ids = [r['run_id'] for r in p['runs']]
        require(len(ids) == len(set(ids)), 'duplicate run identity in phase')
        for r in p['runs']:
            require(all(identity in p['identities'] for identity in r['identities'].values()), 'unknown endpoint identity')
            key = '/'.join((name, r['point'], r['arm']))
            group = groups.setdefault(key, {'phase': name, 'point': r['point'], 'arm': r['arm'], 'runs': []})
            group['runs'].append(r)
        for r in p['reported_completions']:
            require(r['status'] == 'completed' and r['error'] is None, 'reported process pair failure')
        completion_ids = [r['run_id'] for r in p['reported_completions']]
        require(len(completion_ids) == len(set(completion_ids)) == {'control': 30, 'gather': 4, 'app': 2}[name],
                'reported completion population')
        if name != 'gather':
            require(set(ids) <= set(completion_ids), 'metrics/completion identity mismatch')
        else:
            require(not set(ids) & set(completion_ids), 'functional/control identities overlap')
        p['printed_metric_runs'] = len(p['runs'])
        p['saved_population'] = p['scopes'][-1]['plans']
        del p['runs']
    for key, group in groups.items():
        group['runs'].sort(key=lambda r: r['repeat_index'])
        expected = [0] if group['phase'] == 'app' else [0, 1, 2]
        require([r['repeat_index'] for r in group['runs']] == expected, 'missing/duplicate repeat: ' + key)
        require(len({r['contract'] for r in group['runs']}) == 1, 'contract changed between repeats')
        keys = sorted(set().union(*(r['metrics'] for r in group['runs'])))
        group['metrics'] = {k: stats([r['metrics'][k] for r in group['runs'] if r['metrics'].get(k) is not None]) for k in keys}
    planned_control = {('small', arm) for arm in ('tcp', 'timer', 'fixed', 'shared', 'busy')} | {
        ('multi', arm) for arm in ('tcp', 'timer', 'fixed', 'shared', 'busy')}
    present = {(g['point'], g['arm']) for g in groups.values() if g['phase'] == 'control'}
    missing = sorted(planned_control - present)
    require(missing == [('multi', 'timer')], 'unexpected control metric population')
    missing_completions = [r for r in phases['control']['reported_completions']
        if (r['parameters']['convergence_point'], r['parameters']['convergence_arm']) in missing]
    require(len(missing_completions) == 3, 'missing-control completion coverage')
    comparisons = {}
    def pair(label, a, b, scope):
        ga, gb = groups[a], groups[b]
        keys = sorted(set(ga['metrics']) & set(gb['metrics']))
        comparisons[label] = {'before': a, 'after': b, 'scope': scope,
            'metrics': {key: compare(ga['metrics'][key], gb['metrics'][key]) for key in keys}}
    for point in ('small', 'multi'):
        for arm in ('timer', 'fixed', 'shared', 'busy'):
            if 'control/' + point + '/' + arm in groups:
                pair(point + '_tcp_to_' + arm, 'control/' + point + '/tcp', 'control/' + point + '/' + arm,
                     'P0 same executable/placement/thread budget and interleaved repeats; actual CPU differs')
        for before, after in (('timer', 'fixed'), ('fixed', 'shared'), ('shared', 'busy')):
            if 'control/' + point + '/' + before in groups:
                pair(point + '_' + before + '_to_' + after, 'control/' + point + '/' + before,
                     'control/' + point + '/' + after, 'P0 same phase; shared-to-busy changes shared timer and polling policy')
        pair(point + '_gather1_to_8', 'gather/' + point + '/gather1', 'gather/' + point + '/gather8',
             'P1 same phase, alternating1/8, all fixed10us/shared1; mechanism counters required')
        pair(point + '_P0shared_to_P1gather1', 'control/' + point + '/shared', 'gather/' + point + '/gather1',
             'same executable/settings but different phases; drift check, not extra repeats')
        pair(point + '_P0tcp_to_P1gather8', 'control/' + point + '/tcp', 'gather/' + point + '/gather8',
             'same executable/placement/load but different phases; no interleaved TCP with P1, possible temporal drift')
    for arm in ('tcp', 'shared'):
        a, b = 'control/multi/' + arm, 'app/multi/' + arm
        require(groups[a]['runs'][0]['contract'] == groups[b]['runs'][0]['contract'], 'app/control workload differs')
        pair('app_perturbation_' + arm, a, b, 'P2 one instrumented run vs P0 three controls; observed change, not isolated overhead estimate')
    client_stage_compare = {}
    server_stage_compare = {}
    for name, target in (('client', client_stage_compare), ('server', server_stage_compare)):
        def get(arm):
            a = groups['app/multi/' + arm]['runs'][0]['application_stages']
            return a['client'][0]['stages'] if name == 'client' else a['server_local']['stages']
        before, after = get('tcp'), get('shared')
        for key in before:
            target[key] = {m: {'tcp': before[key][m], 'shared': after[key][m],
                'difference_ns': after[key][m] - before[key][m],
                'change_percent': (after[key][m] / before[key][m] - 1) * 100}
                for m in ('mean_ns', 'max_ns')}
    hashes = {name: p['prepared']['binary_requirements'] for name, p in phases.items()}
    checks = {'functional_overview_passed_runs': 31, 'P0_saved_completed_runs': 30,
        'P0_printed_metric_runs': phases['control']['printed_metric_runs'],
        'P0_missing_metric_conditions': [{'point': a, 'arm': b, 'repeats': [0, 1, 2]} for a, b in missing],
        'P0_missing_metrics_completion_records': missing_completions,
        'P1_functional_reported_completed_runs': len(phases['gather']['reported_completions']),
        'P1_control_printed_metric_runs': phases['gather']['printed_metric_runs'],
        'P2_app_printed_metric_runs': phases['app']['printed_metric_runs'],
        'all_printed_metric_runs': sum(p['printed_metric_runs'] for p in phases.values()),
        'all_printed_business_errors_timeouts_cancelled': {k: sum(r['rpc'][k] for g in groups.values() for r in g['runs'])
             for k in ('error', 'timeout', 'cancelled')},
        'same_executable_requirements_all_phases': hashes['control'] == hashes['gather'] == hashes['app'],
        'all_numerical_and_population_checks_passed': True,
        'new_process_pair_runs_reported': 31 + 30 + 4 + 12 + 2,
        'no_target_raw_files_accessed': True,
        'performance_acceptance': 'not_established'}
    return {'schema_version': 1, 'date': '2026-10-26',
        'source': str(source.relative_to(ROOT)), 'source_sha256': hashlib.sha256(raw).hexdigest(),
        'source_bytes': len(raw), 'source_lines': len(raw.splitlines()),
        'scope': 'P terminal-only reproducible measurements; missing control multi/timer metrics remain missing; no historical L metrics reused',
        'checks': checks, 'functional_overview': functional, 'phases': phases, 'groups': groups,
        'comparisons': comparisons,
        'app_stage_comparison': {'client': client_stage_compare, 'server_local': server_stage_compare,
            'scope': 'independent sampled populations on each endpoint; server lifetime vs client business cohort; '
                     'no cross-host joins, subtraction from RTT, or percentile addition',
            'client_callback_source_audit': {'source': 'thrift/lib/cpp2/async/RequestCallback.h',
                'symbol': 'RequestCallback::onResponse', 'observed_sequence': ['requestSentHelper()', 'replyReceived(std::move(state))'],
                'conclusion': 'requestSent is synthesized during response delivery on this path; numeric partition is valid but cannot decompose transmission/peer wait'}},
        'limits': [
            'P0 condition9 multi/timer three metrics not printed; completion/status does not provide QPS/CPU/stages. Resume print, not workload.',
            'Source audit confirms RequestCallback::onResponse invokes requestSentHelper before replyReceived. The45-46ns middle interval is callback delivery overhead, not network or peer processing; start-to-requestSent contains almost all RTT.',
            'Same-sample mean/sum partitions are valid; percentile columns are not additive. Printed server coverage is validated, original raw records not available here.',
            'CPU/RPC is client approximate resource window; capture offsets retained. CPU read totals not printed, so only ratio partition and window consistency are independently checked. No server same-business-window CPU/RPC.',
            'Transport and batching counts include warmup/drain, and cannot be divided by business RPC successes. Multiple source Parts/WR reduce WR/post even when SG improves throughput.',
            'Client latency count is cohort count and QPS is completion-window count; equal values here do not make their boundary definitions identical.',
            'Three repeats give observed ranges, not confidence intervals or stable extreme-tail guarantees. P2 has only one run per transport.',
            'P0 and P1 executable hashes match, but their TCP/gather8 comparison is not temporally interleaved. Do not pool P0shared and P1gather1 as six repeats.',
            'No new PMU/perf-record/BPF/device/IRQ/NUMA/network bandwidth evidence is printed. Full CPU attribution and hardware capacity are not established.',
            'No per-thread/OS profiler rows are included in this bounded output. New app output does not yet identify all process/IO/worker CPU costs.',
            'Adapter copy/miss/stall/error counters are only their stated scope, not proof of whole-RPC zero-copy or zero allocation.',
            'Executable hashes, kernel and boot evidence are printed; dynamic library/SDK content identity and binary-to-source build provenance are not proven by HEAD alone.',
            'Saved functional overview and convergence gating are observed statuses, not a local rerun of target functionality.',
        ]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    rendered = json.dumps(analyze(), indent=2, ensure_ascii=False, allow_nan=False) + '\n'
    if args.check:
        require(OUTPUT.read_text() == rendered, 'P evidence differs from reproduced output')
        print('P terminal evidence reproduced exactly')
    else:
        OUTPUT.write_text(rendered)
        print(OUTPUT.relative_to(ROOT))


if __name__ == '__main__':
    main()
