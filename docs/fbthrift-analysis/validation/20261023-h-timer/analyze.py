#!/usr/bin/env python3
"""Reproduce H's six timer controls from saved terminal text; never run RPC."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import statistics

ROOT = Path(__file__).resolve().parents[4]
LOG = ROOT / 'tmp_log/20261023/1548-016'
OUTPUT = ROOT / 'docs/fbthrift-analysis/evidence/20261023-h-timer.json'
SECTIONS = ('identity', 'cpu', 'transport', 'threads')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def one(rows, description):
    require(len(rows) == 1, f'{description}: expected one record, got {len(rows)}')
    return rows[0]


def parse_text(text):
    """Discard shell echo/prompt text; retain exact original one-based lines."""
    raw, expanded, columns, section = [], [], {}, None
    active = False
    for line, text in enumerate(text.splitlines(), 1):
        if not text.startswith('{'):
            continue
        row = json.loads(text)
        require(isinstance(row, dict), f'line {line}: object required')
        if row.get('event') == 'focused_plan':
            require(not active, 'multiple focused experiments in one input')
            active = True
        if not active:
            continue
        raw.append({'line': line, 'data': row})
        event = row.get('event')
        if event == 'scope':
            columns, section = row['columns'], row['section']
        if event in columns and 'v' in row:
            require(len(columns[event]) == len(row['v']),
                    f'line {line}: {event} column/vector width differs')
            expanded.append({**{k: v for k, v in row.items() if k != 'v'},
                             'line': line, 'section': section,
                             'values': dict(zip(columns[event], row['v']))})
    require(active, 'focused experiment missing')
    return raw, expanded


def analyze_text(text):
    raw, rows = parse_text(text)

    def event(name):
        return [x for x in raw if x['data'].get('event') == name]

    plan = one(event('focused_plan'), 'focused_plan')
    expected_override = {'case_field': 'idle_poll_max_ns',
                         'endpoint_flag': 'urma_idle_poll_max_ns',
                         'source_value': 1000000, 'values': [1000000, 10000],
                         'unchanged_idle_poll_min_ns': 10000,
                         'transports': ['urma'], 'roles': ['server', 'client']}
    p = plan['data']
    require(p.get('focused_overrides') == [expected_override], 'unexpected parameter override')
    require(p.get('runs') == 6 and p.get('conditions') == 2 and p.get('execute') is True,
            'expected two conditions and six executions')
    require(p.get('layers') == ['diagnostic-control'] and p.get('groups') == ['multi']
            and p.get('variants') == ['send'] and p.get('print_sections') == list(SECTIONS),
            'unexpected workload/layer/printing scope')
    end = one(event('focused_end'), 'focused_end')
    require(end['data'].get('capture_status') == 'completed'
            and end['data'].get('print_returncode') == 0
            and end['data'].get('print_sections') == dict.fromkeys(SECTIONS, 0),
            'capture or printing did not complete')
    identity = event('identity_group')
    require(len(identity) == 2, 'expected one binary identity per endpoint')
    require({x['data']['identity']['role'] for x in identity} == {'server', 'client'},
            'endpoint identities missing')
    for entry in identity:
        d = entry['data']
        require(d.get('records') == 6 and d.get('layers') == {'focus-diagnostic-control': 6},
                'identity coverage is not six controls')
        binaries = d['identity']['binaries']
        require(len(binaries) == 1 and binaries[0].get('status') == 'valid'
                and len(binaries[0].get('sha256', '')) == 64, 'binary identity unavailable')
    identity_end = one(event('identity_end'), 'identity_end')
    d = identity_end['data']
    require(d.get('read_host_records') == d.get('expected_host_records') == 12
            and all(d.get(k) == 0 for k in ('omitted_groups', 'missing_host_records', 'read_errors')),
            'incomplete identity records')
    pages = event('end')
    require(len(pages) == 4 and all(x['data'].get('error_count') == 0
            and x['data'].get('omissions', {}).get('rpc_windows') == 0 for x in pages),
            'incomplete terminal pages')

    def find(kind, c, r=None, role=None, section=None):
        return one([x for x in rows if x['event'] == kind and x.get('c') == c
                    and (r is None or x.get('r') == r)
                    and (role is None or x.get('side') == role)
                    and (section is None or x['section'] == section)],
                   f'{section}/{kind}/{c}/{r}/{role}')

    conditions = [x for x in rows if x['event'] == 'condition' and x['section'] == 'cpu']
    require(len(conditions) == 2 and len({x['c'] for x in conditions}) == 2,
            'expected two distinct CPU conditions')
    expected_common = {'transport': 'urma', 'transfer_mode': 'send', 'method': 'serialize_cpu',
                       'payload_bytes': 64, 'inflight': 64, 'connections': 4,
                       'poll_mode': 'adaptive', 'idle_fallback': 'timer',
                       'iobuf_mode': 'serialize_copy', 'batch_size': 16, 'signal_every': 16,
                       'idle_poll_min_ns': 10000}
    for condition in conditions:
        require(not condition.get('pairing_issues'), 'condition pairing issue')
        require(all(condition['values'].get(k) == v for k, v in expected_common.items()),
                'unexpected common workload parameters')
    stripped = [{k: v for k, v in x['values'].items() if k != 'idle_poll_max_ns'}
                for x in conditions]
    require(stripped[0] == stripped[1], 'more than idle cap differs between conditions')
    require({x['values']['idle_poll_max_ns'] for x in conditions} == {10000, 1000000},
            'unexpected timer caps')
    execution = [x for x in raw if 'event' not in x['data'] and 'run_id' in x['data']]
    require(len(execution) == len({x['data']['run_id'] for x in execution}) == 6,
            'duplicate/missing execution summaries')
    execution_contracts = [{k: v for k, v in x['data']['parameters'].items()
                           if k != 'idle_poll_max_ns'} for x in execution]
    require(all(c == execution_contracts[0] for c in execution_contracts),
            'execution workload/resource parameters differ beyond idle cap')
    require(len([x for x in rows if x['event'] == 'run' and x['section'] == 'cpu']) == 6,
            'duplicate/missing printed runs')
    runs = []
    for condition in sorted(conditions, key=lambda x: x['values']['idle_poll_max_ns'], reverse=True):
        c = condition['c']
        maximum = condition['values']['idle_poll_max_ns']
        for r in range(3):
            run = find('run', c, r, section='cpu')
            run_id = run['values']['run_id']
            saved = one([x for x in execution if x['data']['run_id'] == run_id], 'execution')
            require(saved['data'].get('status') == 'completed' and saved['data'].get('error') is None,
                    'execution failed')
            require(saved['data']['parameters']['idle_poll_max_ns'] == maximum,
                    'execution/condition timer cap mismatch')
            require(run['values']['status'] == 'completed'
                    and run['values']['transport_validation'] == 'valid'
                    and run['values']['urma_feature_validation'] == 'valid'
                    and run['values']['proc_parse_errors'] == 0, 'run validation incomplete')
            item = {'idle_poll_max_ns': maximum, 'ordinal': r, 'run': run,
                    'condition': condition, 'execution': saved, 'roles': {}}
            for kind in ('rpc', 'cohort', 'arrival'):
                item[kind] = find(kind, c, r, 'client', 'cpu')
            for section in ('transport', 'threads'):
                require(find('condition', c, section=section)['values'] == condition['values'],
                        'reprinted condition changed')
                require(find('run', c, r, section=section)['values'] == run['values'],
                        'reprinted run changed')
                for kind in ('rpc', 'cohort', 'arrival'):
                    require(find(kind, c, r, 'client', section)['values'] == item[kind]['values'],
                            f'reprinted {kind} changed')
            rpc = item['rpc']['values']
            require(rpc['window_status'] == rpc['latency_status'] == 'valid'
                    and rpc['elapsed_ns'] == 15000000000
                    and rpc['end_ns'] - rpc['begin_ns'] == rpc['elapsed_ns']
                    and rpc['success'] > 0
                    and all(rpc[k] == 0 for k in ('error', 'timeout', 'cancelled')),
                    'invalid RPC window/errors')
            require(math.isclose(rpc['successful_rpc_per_second'], rpc['success'] / 15),
                    'QPS differs from success/window')
            cohort = item['cohort']['values']
            require(cohort['success'] == rpc['count'] and cohort['attempt'] == cohort['success']
                    and all(cohort[k] == 0 for k in ('error', 'timeout', 'cancelled'))
                    and cohort['drain_ns'] >= 0, 'cohort/latency population inconsistent')
            require(item['arrival']['values']['load_model'] == 'closed_loop', 'not closed loop')
            for side in ('client', 'server'):
                role = {kind: find(kind, c, r, side) for kind in
                        ('proc', 'cpu_bounds', 'transport', 'poll_policy',
                         'transport_population', 'thread_population')}
                role['resource'] = find('resource', c, r, side) if side == 'client' else None
                role['threads'] = [x for x in rows if x['event'] == 'thread'
                                   and x.get('c') == c and x.get('r') == r and x.get('side') == side]
                thread_population = role['thread_population']['values']
                require(len(role['threads']) == thread_population['records_total']
                        - thread_population['omitted_records'], 'thread print coverage differs')
                require(role['transport_population']['values']['records'] == 4,
                        'connection summary population differs')
                for kind in ('transport', 'poll_policy'):
                    require(len(role[kind]['n']) == len(role[kind]['values'])
                            and all(n == 4 for n in role[kind]['n']), 'counter contributor missing')
                    require(all(type(v) is int and v >= 0 for v in role[kind]['values'].values()),
                            'counter unavailable or invalid; missing is not zero')
                policy, transport = role['poll_policy']['values'], role['transport']['values']
                require(policy['timer_waits'] > 0 and transport['poll_timer_wake_count'] > 0,
                        'timer observation missing')
                require(10000 * policy['timer_waits'] <= policy['requested_timer_ns']
                        <= maximum * policy['timer_waits'], 'timer requests outside configured interval')
                if maximum == 10000:
                    require(policy['requested_timer_ns'] == policy['timer_waits'] * maximum,
                            'candidate timer request is not fixed10us')
                role['derived'] = {
                    'timer_request_mean_us': policy['requested_timer_ns'] / policy['timer_waits'] / 1000,
                    'timer_wake_lateness_mean_us': transport['poll_timer_wake_late_ns']
                        / transport['poll_timer_wake_count'] / 1000,
                    'progress_empty_fraction': policy['empty_polls'] / policy['poll_calls'],
                    'provider_polls_per_observed_cqe': transport['poll_calls']
                        / (transport['send_cqes'] + transport['receive_cqes']),
                    'send_wrs_per_post_call': transport['send_wrs'] / transport['post_calls'],
                }
                if side == 'client':
                    resource = role['resource']['values']
                    require(resource['status'] == 'valid', 'resource window invalid')
                    require(math.isclose(resource['cpu_seconds_per_successful_rpc'],
                            (resource['user_cpu_ns'] + resource['system_cpu_ns']) / 1e9 / rpc['success']),
                            'resource CPU normalization differs')
                    role['derived'].update({
                        'approximate_user_cpu_us_per_rpc': resource['user_cpu_ns'] / 1000 / rpc['success'],
                        'approximate_system_cpu_us_per_rpc': resource['system_cpu_ns'] / 1000 / rpc['success'],
                        'resource_begin_read_duration_ns': resource['begin_read_end_ns'] - resource['begin_monotonic_ns'],
                        'resource_end_read_duration_ns': resource['end_read_end_ns'] - resource['end_monotonic_ns'],
                    })
                item['roles'][side] = role
            runs.append(item)
    require({r['run']['values']['run_id'] for r in runs}
            == {r['data']['run_id'] for r in execution}, 'execution/printed run sets differ')
    summaries = {}
    for maximum in (1000000, 10000):
        group = [r for r in runs if r['idle_poll_max_ns'] == maximum]
        fields = {k: [r['rpc']['values'][k] for r in group]
                  for k in ('successful_rpc_per_second', 'mean_ns', 'p99_ns', 'max_ns')}
        fields['client_cpu_us_per_rpc'] = [r['roles']['client']['resource']['values']
                                           ['cpu_seconds_per_successful_rpc'] * 1e6 for r in group]
        for side in ('client', 'server'):
            for metric in ('average_cpu_cores', 'rss_peak_sampled_bytes', 'minor_faults', 'major_faults'):
                fields[side + '_lifetime_' + metric] = [r['roles'][side]['proc']['values'][metric] for r in group]
            for metric in ('poll_calls', 'poll_timer_wake_count', 'rx_release_wakeups'):
                fields[side + '_lifetime_' + metric] = [r['roles'][side]['transport']['values'][metric] for r in group]
            for metric in ('timer_request_mean_us', 'timer_wake_lateness_mean_us', 'send_wrs_per_post_call'):
                fields[side + '_' + metric] = [r['roles'][side]['derived'][metric] for r in group]
        for metric in ('approximate_user_cpu_us_per_rpc', 'approximate_system_cpu_us_per_rpc'):
            fields['client_' + metric] = [r['roles']['client']['derived'][metric] for r in group]
        for metric in ('user_cpu_ns', 'system_cpu_ns', 'voluntary_context_switches', 'involuntary_context_switches'):
            fields['client_resource_' + metric] = [r['roles']['client']['resource']['values'][metric] for r in group]
        summaries[str(maximum)] = {k: {'min': min(v), 'median': statistics.median(v), 'max': max(v)}
                                  for k, v in fields.items()}
    change = {k: 100 * (summaries['10000'][k]['median'] / value['median'] - 1)
              if value['median'] else None for k, value in summaries['1000000'].items()}
    return {'schema_version': 1, 'scope': 'H six new controls; repeated cpu/transport/thread RPC rows are one execution',
            'coverage': {'runs': len(runs), 'conditions': 2, 'endpoint_identities': 12,
                         'rpc_records_per_run_printed': 3,
                         'thread_rows_printed': sum(len(r['roles'][s]['threads']) for r in runs for s in ('client', 'server')),
                         'thread_rows_omitted': sum(r['roles'][s]['thread_population']['values']['omitted_records'] for r in runs for s in ('client', 'server')),
                         'new_app_record_bpf_or_os_evidence': False},
            'plan': plan, 'identity': identity, 'identity_end': identity_end, 'completion': end,
            'execution_order': [{'line': r['line'], 'run_id': r['data']['run_id'],
                                 'idle_poll_max_ns': r['data']['parameters']['idle_poll_max_ns']} for r in execution],
            'runs': runs, 'summary': summaries, 'candidate_change_percent_from_medians': change,
            'limits': [
                'Medians describe three independent windows, not a merged percentile or confidence interval.',
                'RPC QPS counts successes in15s; latency/cohort includes initiated requests completed during drain.',
                'Client resource window is approximate. Preserve boundary offsets/read durations and separate coarse proc CPU bounds.',
                'Server same-request-window CPU is unavailable; first/last proc and thread observations include different lifetime edges.',
                'Transport and policy counters sum four connection lifetimes including warmup/drain, not15s. Ratios here only use counters from the same lifetime population.',
                'Requested timers may overlap/cancel across connections. Mean request and mean wake lateness cannot be added to RPC RTT or summed as process sleep.',
                'No new app/PMU/record/BPF/OS section. Candidate max latency did not consistently improve; do not claim all tail latency improved.',
                'Zero adaptercopy/poolmiss counters do not establish application zero-copy, zero-allocation or absence of other resource pressure.',
                'H227250e binary hashes differ from G a759. Historical busy is not a same-binary candidate control. Server checkout HEAD is not an independently proven compiled commit; client has no repository record.',
                'This evidence is data-path control evidence. The separate H retirement cases establish their own resource acceptance.'
            ]}


def generate(log=LOG):
    data = log.read_bytes()
    result = analyze_text(data.decode('utf-8'))
    result.update(source=str(log.relative_to(ROOT)) if log.is_relative_to(ROOT) else str(log),
                  source_sha256=hashlib.sha256(data).hexdigest())
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, default=LOG)
    parser.add_argument('--output', type=Path, default=OUTPUT)
    args = parser.parse_args()
    result = generate(args.input.resolve())
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
    print(json.dumps({'output': str(args.output), 'coverage': result['coverage'],
                      'candidate_change_percent_from_medians': result['candidate_change_percent_from_medians']},
                     ensure_ascii=False))


if __name__ == '__main__':
    main()
