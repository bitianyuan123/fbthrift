#!/usr/bin/env python3
"""Read verified dispatch-limit evidence and apply the fixed, finite AA rule.

No capture, build, analysis regeneration, mutation or automatic retry. A scoped
candidate recommendation never implies strict performance-baseline acceptance.
"""
from __future__ import annotations

import argparse
import copy
import json
import math
from pathlib import Path
import statistics
import sys

sys.dont_write_bytecode = True
import convergence_workflow as workflow
from baseline_terminal import flag_values, window_values
from focused_workflow import workload_contract
from overview_report import local_path
from report_guidance import build_guidance, diagnostic_action, human_guidance

BASE = 'gather8-spin8us-turn1-evb'
CANDIDATE = BASE + '-dispatch1'
ARMS = ('tcp', 'gather8-spin8us-turn1', 'tcp-evb', BASE, CANDIDATE)
METRICS = ('qps', 'mean_us', 'cpu_us_per_rpc', 'p99_upper_us', 'max_ms')
THRESHOLDS = {'median_qps_gain_percent_min': 5, 'median_mean_rtt_change_percent_max': -5,
              'median_client_cpu_change_percent_max': 3, 'median_p99_change_percent_max': 5,
              'paired_qps_positive_count': 3, 'paired_mean_rtt_negative_count': 3,
              'paired_max_at_least_double_count_max': 1}


def positive(value):
    try:
        return type(value) in (int, float) and math.isfinite(value) and value > 0
    except OverflowError:
        return False


def require(condition, message):
    if not condition:
        raise ValueError(message)


def metrics(record):
    summaries = record['roles']['client'].get('summaries', [])
    require(len(summaries) == 1, 'exactly one client business window required')
    rpc, cpu, _ = window_values(summaries[0])
    require(rpc[0] == rpc[11] == cpu[0] == 'valid', 'invalid latency or resource window')
    require(type(rpc[4]) is int and rpc[4] > 0, 'latency sample count missing')
    values = dict(zip(METRICS, (rpc[3], rpc[5], cpu[2], rpc[6], rpc[7])))
    require(all(positive(v) for v in values.values()), 'missing/nonfinite/zero metric')
    return values


def mechanism(record, server_limit):
    result = {}
    for role, limit in (('server', server_limit), ('client', 16)):
        rows = record['roles'][role].get('application_profiles', {}).get('transport', [])
        require(len(rows) == 4, role + ': expected exactly four connection summaries')
        totals = {'dispatches': 0, 'first_owner_dispatches': 0}
        for row in rows:
            raw = row['raw_summary']
            require(type(raw.get('shared_timer_dispatch_limit')) is int and
                    raw['shared_timer_dispatch_limit'] == limit, role + ': effective dispatch limit differs')
            for source, target in (('poll_timer_dispatches', 'dispatches'),
                                   ('poll_timer_dispatch_clock_reuses', 'first_owner_dispatches')):
                value = raw.get(source)
                require(type(value) is int and value >= 0, role + ': incomplete dispatch counters')
                totals[target] += value
            require(raw.get('poll_timer_dispatch_clock_reuses', 0) <= raw.get('poll_timer_dispatches', 0),
                    role + ': first-owner count exceeds dispatches')
        require(totals['dispatches'] > 0 and totals['first_owner_dispatches'] > 0,
                role + ': no shared timer dispatch observed')
        if limit == 1:
            require(totals['dispatches'] == totals['first_owner_dispatches'],
                    'server budget1 mechanism did not hit')
        result[role] = {'effective_limit': limit, **totals}
    return result


def normalized_contract(plan, case):
    value = copy.deepcopy(workload_contract(plan, case))
    for role, expected in (('server', case['server_shared_timer_dispatch_limit']), ('client', 16)):
        argv = value[role]['start']['argv']
        require(flag_values(argv, 'urma_shared_timer_dispatch_limit') == [str(expected)],
                role + ': dispatch limit flag missing/ambiguous/different')
        if role == 'server':
            normalized, skip = [], False
            for arg in argv:
                if skip:
                    skip = False
                elif arg == '--urma_shared_timer_dispatch_limit':
                    normalized.append('--urma_shared_timer_dispatch_limit=<selected>')
                    skip = True
                elif arg.startswith('--urma_shared_timer_dispatch_limit='):
                    normalized.append('--urma_shared_timer_dispatch_limit=<selected>')
                else:
                    normalized.append(arg)
            value[role]['start']['argv'] = normalized
    return value


def selected_entry(index, suite):
    selected = [e for e in index['plans'] if e.get('selected') and e.get('suite') == suite]
    require(len(selected) == 1 and selected[0].get('status') == 'completed' and
            selected[0].get('analysis_status') == 'completed', 'missing completed ' + suite)
    return selected[0]


def records(root, entry):
    values = workflow.load(local_path(root, 'analysis/' + entry['id'] + '.json'))['runs']
    output = []
    for record in values:
        original = workflow.load(local_path(root, entry['result_relative']) / record['run_id'] / 'run.json')
        output.append((original, record))
    return output


def verify_control(root):
    plan, index = workflow.validated_reference(root)
    require(index.get('convergence_phase') == 'dispatch-limit', 'expected completed dispatch-limit workflow')
    workflow.assert_gate_unchanged(index['functional_gate'])
    require(index['functional_gate'].get('runs') == 31, '31 standard functional gate required')
    cases = plan.get('cases', [])
    require(plan.get('repeats') == 3 and not plan.get('randomize') and len(cases) == 5 and
            tuple(c.get('convergence_arm') for c in cases) == ARMS, 'fixed five-arm/three-repeat plan required')
    for i, case in enumerate(cases):
        require((case.get('payload_bytes'), case.get('connections'), case.get('inflight'), case.get('transfer_mode'),
                 case.get('method'), case.get('transport'), case.get('client_shared_timer_dispatch_limit'),
                 case.get('server_shared_timer_dispatch_limit')) ==
                (64, 4, 64, 'send', 'serialize_cpu' if i < 2 else 'serialize_evb',
                 'tcp' if i in (0, 2) else 'urma', 16, 1 if i == 4 else 16), 'unexpected closeout scope')
    require(normalized_contract(plan, cases[3]) == normalized_contract(plan, cases[4]),
            'EVB arms differ beyond server dispatch limit')
    entry = selected_entry(index, 'diagnostic-control')
    require(entry.get('process_pair_runs') == 15, '15 control runs required')
    data, memory = {}, None
    for original, record in records(root, entry):
        arm, repeat = record['parameters']['convergence_arm'], original['repeat_index']
        require(arm in ARMS and type(repeat) is int and repeat in range(3), 'invalid arm/repeat')
        require((arm, repeat) not in data, 'duplicate arm/repeat')
        row = {'run_id': record['run_id'], 'repeat': repeat, **metrics(record)}
        if record['parameters']['transport'] == 'urma':
            row['mechanism'] = mechanism(record, 1 if arm == CANDIDATE else 16)
            actual = record.get('comparison_parameters', {}).get('observed_arena_memory')
            require(isinstance(actual, dict) and set(actual) == {'client', 'server'} and
                    all(actual.values()), 'actual arena memory missing')
            if memory is None:
                memory = actual
            require(actual == memory, 'URMA actual arena profiles differ')
        data[arm, repeat] = row
    require(len(data) == 15, 'incomplete control population')
    return plan, index, data, memory


def six_server_stages(stages):
    """Validate actual stage_evidence.server_summary output, not its labels alone."""
    count = stages.get('valid_ordered_samples')
    require(stages.get('status') == 'valid' and type(count) is int and count > 0,
            'app ordered server stages missing')
    require(stages.get('raw_samples') == count and
            all(type(stages.get(k)) is int and stages[k] == 0 for k in
                ('invalid_timestamps', 'duplicate_or_invalid_ids', 'omitted_coverage_records')),
            'app raw server stage coverage differs')
    coverage = stages.get('coverage', [])
    require(len(coverage) == 1 and coverage[0].get('requested') is True and
            coverage[0].get('complete') is True, 'app server coverage missing')
    cov = coverage[0]
    require(all(type(cov.get(k)) is int and cov[k] == expected for k, expected in
                (('retained', count), ('sampled_calls', count), ('records_dropped', 0),
                 ('invalid_retained_timestamps', 0))) and
            type(cov.get('capacity')) is int and cov['capacity'] >= count,
            'app server coverage counts differ')

    def interval(values, summed=False):
        mean = values.get('mean_ns')
        require(type(mean) in (int, float) and math.isfinite(mean) and mean >= 0 and
                type(values.get('count')) is int and values['count'] == count,
                'app stage mean/count invalid')
        if summed:
            total = values.get('sum_ns')
            require(type(total) is int and total >= 0 and
                    math.isclose(mean, total / count, rel_tol=1e-12, abs_tol=1e-9),
                    'app stage sum/mean/count differs')
        return mean

    base = {name: interval(stages.get('stages', {}).get(name, {})) for name in
            ('read_end_to_process_begin', 'process_begin_to_process_end',
             'process_end_to_write_begin', 'write_begin_to_write_end', 'read_end_to_write_end')}
    means = {name: base[name] for name in ('read_end_to_process_begin', 'process_end_to_write_begin')}
    for key, names in (
            ('process_split', ('process_begin_to_reply_ready', 'reply_ready_to_process_end',
                               'process_begin_to_process_end')),
            ('write_split', ('write_begin_to_write_submitted', 'write_submitted_to_write_end',
                             'write_begin_to_write_end'))):
        split = stages.get(key, {})
        require(split.get('status') == 'valid' and split.get('partition_sum_check') == 'valid' and
                split.get('coverage_check') == 'valid' and split.get('retained_samples') == count and
                all(type(split.get('counts', {}).get(k)) is int and split['counts'][k] == expected
                    for k, expected in (('valid_samples', count), ('missing', 0), ('invalid', 0),
                                        ('excluded_invalid_base', 0))),
                'app split coverage incomplete')
        values = split.get('stages', {})
        observed = {name: interval(values.get(name, {}), summed=True) for name in names}
        require(values[names[0]]['sum_ns'] + values[names[1]]['sum_ns'] == values[names[2]]['sum_ns'] and
                math.isclose(observed[names[2]], base[names[2]], rel_tol=1e-12, abs_tol=1e-9),
                'app split partition differs from parent interval')
        means.update({name: observed[name] for name in names[:2]})
    require(math.isclose(sum(means.values()), base['read_end_to_write_end'], rel_tol=1e-12, abs_tol=1e-9),
            'app six-stage partition differs from server interval')
    return count, {name: value / 1000 for name, value in means.items()}


def verify_app(root, control_root, control_plan, control_index, memory):
    index = workflow.load(root / 'workflow-index.json')
    require(index.get('convergence_phase') == 'app' and index.get('capture_status') == 'completed',
            'paired app capture incomplete')
    require(Path(index.get('reference_control', '')).resolve() == control_root and
            index.get('functional_gate', {}).get('binary_requirements') ==
            control_index['functional_gate']['binary_requirements'], 'app reference/identity mismatch')
    entry = selected_entry(index, 'app')
    require(entry.get('process_pair_runs') == 2, 'exactly two app runs required')
    workflow.verify_saved_entry(root, entry, control_index['functional_gate']['binary_requirements'])
    app_plan = workflow.load(local_path(root, entry['result_relative']) / 'plan.json')
    result = {}
    for original, record in records(root, entry):
        case = record['parameters']
        arm = case.get('convergence_arm')
        require(arm in (BASE, CANDIDATE) and arm not in result and original['repeat_index'] == 0,
                'app arm/repeat population differs')
        source_case = next(c for c in control_plan['cases'] if c['convergence_arm'] == arm)
        require(case == source_case and normalized_contract(app_plan, case) ==
                normalized_contract(control_plan, source_case), 'app workload differs from control')
        require(record.get('comparison_parameters', {}).get('observed_arena_memory') == memory,
                'app actual memory differs from control')
        stages = record['roles']['server'].get('application_profiles', {}).get('server_local_stages', {})
        count, means = six_server_stages(stages)
        result[arm] = {'run_id': record['run_id'], 'samples': count, 'six_stage_mean_us': means,
                       'mechanism': mechanism(record, 1 if arm == CANDIDATE else 16)}
    require(set(result) == {BASE, CANDIDATE}, 'app arms incomplete')
    return result


def decide(data):
    base = [data[BASE, i] for i in range(3)]
    candidate = [data[CANDIDATE, i] for i in range(3)]
    require(all(positive(row[k]) for row in base + candidate for k in METRICS),
            'invalid decision metric')
    medians = {name: {'baseline': statistics.median(r[name] for r in base),
                      'candidate': statistics.median(r[name] for r in candidate)} for name in METRICS}
    for value in medians.values():
        value['ratio'] = value['candidate'] / value['baseline']
    paired = [{'repeat': i, **{k: candidate[i][k] / base[i][k] for k in METRICS}} for i in range(3)]
    require(all(positive(value['ratio']) for value in medians.values()) and
            all(positive(row[k]) for row in paired for k in METRICS), 'nonfinite/underflow decision ratio')
    checks = {'median_qps': medians['qps']['ratio'] >= 1.05,
              'median_mean_rtt': medians['mean_us']['ratio'] <= .95,
              'median_client_cpu': medians['cpu_us_per_rpc']['ratio'] <= 1.03,
              'median_p99': medians['p99_upper_us']['ratio'] <= 1.05,
              'all_paired_qps_improve': all(p['qps'] > 1 for p in paired),
              'all_paired_mean_improve': all(p['mean_us'] < 1 for p in paired),
              'repeated_max_doubling_absent': sum(p['max_ms'] >= 2 for p in paired) < 2}
    return {'control_passed': all(checks.values()), 'checks': checks, 'medians': medians,
            'paired_ratios': paired}


def evaluate(root, app_root=None):
    result = {'event': 'closeout_decision', 'schema_version': 1,
              'verdict': 'freeze_AA_known_defects', 'status': 'incomplete',
              'strict_performance_acceptance': 'not_met', 'thresholds': THRESHOLDS,
              'scope': 'Recommendation only for SEND64B totalC64 K4 serialize_evb; default16 unchanged. '
                       'CPU method and other loads are not certified for budget1. No RPC or files are modified.'}
    try:
        root = Path(root).resolve()
        result['workflow'] = str(root)
        result['app_reference'] = str(Path(app_root).resolve()) if app_root is not None else None
        plan, index, data, memory = verify_control(root)
        result.update(decide(data))
        result['binary_requirements'] = index['functional_gate']['binary_requirements']
        result['fallback_reference'] = {key: index.get('retest_reference', {}).get(key)
                                        for key in ('root', 'binary_requirements')}
        result['control_runs'] = [dict(arm=arm, **data[arm, i]) for arm in ARMS for i in range(3)]
        require(app_root is not None, 'two same-binary app runs not supplied; preserve AA fallback')
        result['app'] = verify_app(Path(app_root).resolve(), root, plan, index, memory)
        result['status'] = 'complete'
        if result['control_passed']:
            result['verdict'] = 'promote_for_EVB_scope'
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, StopIteration, OverflowError) as error:
        result['error'] = (type(error).__name__ + ': ' + str(error))[:700]
    result['next_action'] = ('Freeze the selected artifact with known defects; no further candidate or capture '
                             'is required by this decision. Incomplete evidence never establishes improvement.')
    return result


def explain(result, root, app_root=None):
    """Chinese stderr only; any recovery commands inspect saved files, never capture."""
    if result['status'] != 'complete':
        outcome = '证据不完整，保留 AA 带已知缺陷的基线；不采用本次候选。'
    elif result['verdict'] == 'promote_for_EVB_scope':
        outcome = '固定规则全部满足，仅建议在已测 SEND64B/C64/K4/EVB 范围采用 server 预算1；默认仍为16。'
    else:
        outcome = '完整证据未满足采用规则，保留 AA 带已知缺陷的基线。'
    print('# 判定：' + outcome, file=sys.stderr)
    print('# 原严格性能验收：未通过（not_met）。不再要求新增候选或补采。', file=sys.stderr)
    print('# 本工具只选择归档版本，不替换或回滚部署文件，不执行 RPC，也不修改原件。', file=sys.stderr)
    if result['status'] != 'complete':
        error = str(result.get('error', 'unknown')).replace('\n', ' ').replace('\r', ' ')[:700]
        actions, notes = [], ['不完整原因：' + error,
            '以下命令只读检查已保存目录。检查无法恢复缺失证据时仍保留 AA，不重跑已完成负载。']
        for label, path in (('control', root), ('app', app_root)):
            if path is None:
                continue
            try:
                actions.append(diagnostic_action(path, '检查 ' + label + ' 原件、索引和分析文件是否存在。'))
            except (OSError, ValueError, RuntimeError):
                notes.append(label + ' 路径无法安全生成诊断命令；未截断或执行命令。')
        human_guidance(build_guidance('closeout_decision', 'unknown',
            [{'section': '判定所需证据', 'summary_complete': False, 'evidence_errors': 1}],
            actions, notes))
    sys.stderr.flush()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workflow', type=Path)
    parser.add_argument('--app-reference', type=Path)
    args = parser.parse_args(argv)
    result = evaluate(args.workflow, args.app_reference)
    rendered = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    if len(rendered.encode()) > 32768:
        result = {'event': 'closeout_decision', 'status': 'incomplete', 'verdict': 'freeze_AA_known_defects',
                  'strict_performance_acceptance': 'not_met', 'error': 'decision exceeds32KiB; no promotion'}
        rendered = json.dumps(result)
    print(rendered, flush=True)
    explain(result, args.workflow, args.app_reference)
    return 0 if result['status'] == 'complete' else 2


if __name__ == '__main__':
    raise SystemExit(main())
