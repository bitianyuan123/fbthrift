#!/usr/bin/env python3
"""Replay SDK evidence from the 1403 terminal log; never execute a workload."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import statistics

ROOT = Path(__file__).resolve().parents[4]
SOURCE = ROOT / 'tmp_log/20261026/1403-007'
EVIDENCE = ROOT / 'docs/fbthrift-analysis/evidence/20261026-n-sdk-results.json'
BINARY = '3bafd1548899a3e9fc2d8d5de85ef131945811bac3f8f072bc2e7558a8f67724'
SIZES = {'send_lat': 64, 'send_bw': 64, 'read_lat': 65536,
         'write_lat': 65536, 'read_bw': 2097152, 'write_bw': 2097152}
LAT_HEADER = ('bytes   iterations  t_min[us]  t_max[us]  t_median[us]  t_avg[us]  '
              't_stdev[us]  99%[us]  99.9%[us]  99.99%[us]  99.999%[us]')
BW_HEADER = 'bytes   iterations  BW peak[MB/sec]  BW average[MB/sec]  MsgRate[Mpps]'
LAT_NAMES = ['bytes', 'iterations', 'minimum_us', 'maximum_us', 'median_us',
             'average_us', 'stdev_us', 'p99_us', 'p999_us', 'p9999_us', 'p99999_us']
BW_NAMES = ['bytes', 'iterations', 'peak_tool_MB_per_sec', 'average_tool_MB_per_sec', 'message_rate_Mpps']


def describe(values):
    mid = statistics.median(values)
    return {'values': values, 'median': mid, 'minimum': min(values), 'maximum': max(values),
            'max_over_min': max(values) / min(values) if min(values) else None,
            'range_over_median_percent': 100 * (max(values) - min(values)) / mid if mid else None}


def analyze(raw, source_name='tmp_log/20261026/1403-007'):
    parsed, issues, index = [], [], []
    for number, line in enumerate(raw.decode().splitlines(), 1):
        if not line.startswith('{'):
            continue
        try:
            row = json.loads(line)
        except ValueError:
            issues.append('invalid_json:' + str(number))
            continue
        if isinstance(row, dict) and str(row.get('event', '')).startswith('sdk_'):
            parsed.append((number, row))
            index.append({'line': number, 'event': row['event'],
                          'json_line_sha256': hashlib.sha256(line.encode()).hexdigest()})
    plans = [(n, r) for n, r in parsed if r['event'] == 'sdk_plan']
    runs = [(n, r) for n, r in parsed if r['event'] == 'sdk_run']
    begins = [r for _, r in parsed if r['event'] == 'sdk_begin']
    summaries = [(n, r) for n, r in parsed if r['event'] == 'sdk_summary']
    ends = [(n, r) for n, r in parsed if r['event'] == 'sdk_end']
    if (len(plans), len(runs), len(begins), len(summaries), len(ends)) != (1, 18, 18, 6, 1):
        issues.append('unexpected_event_counts')
    plan = plans[0][1] if plans else {}
    end = ends[0][1] if ends else {}
    if (plan.get('order_policy') != 'tool-default' or plan.get('cases') != 6 or
            plan.get('process_pairs') != 18 or plan.get('execute') is not True):
        issues.append('plan_contract_mismatch')
    if (end.get('order_policy') != 'tool-default' or end.get('status') != 'completed' or
            any(end.get(k) != 18 for k in ('started', 'completed', 'expected')) or end.get('summary_issues') != []):
        issues.append('end_not_complete')
    expected_keys = Counter((case, rep) for case in SIZES for rep in range(3))
    if Counter((r.get('case'), r.get('repeat')) for _, r in runs) != expected_keys:
        issues.append('duplicate_or_missing_case_repeat')
    if sorted(r.get('index', -1) for _, r in runs) != list(range(18)):
        issues.append('duplicate_or_missing_run_index')
    if [(r.get('index'), r.get('case'), r.get('repeat'), r.get('port')) for r in begins] != [
            (r.get('index'), r.get('case'), r.get('repeat'), r.get('port')) for _, r in runs]:
        issues.append('begin_run_identity_mismatch')
    observations, by_case = [], {}
    for line, row in runs:
        case, rep = row.get('case'), row.get('repeat')
        label = str(row.get('index'))
        if row.get('status') != 'completed' or row.get('failure_stage') is not None:
            issues.append(label + ':run_not_completed')
        if row.get('order_policy') != 'tool-default':
            issues.append(label + ':mixed_order_policy')
        if row.get('bytes') != SIZES.get(case):
            issues.append(label + ':unexpected_payload')
        endpoint_rows = {}
        for role in ('server', 'client'):
            endpoint = row.get('endpoints', {}).get(role, {})
            prefix = label + ':' + role
            if endpoint.get('binary_sha256') != BINARY:
                issues.append(prefix + ':binary_mismatch')
            exit_record = endpoint.get('exit', {})
            if (exit_record.get('returncode') != 0 or
                    any(exit_record.get('termination', {}).get(k) is not False
                        for k in ('forced_kill', 'grace_expired'))):
                issues.append(prefix + ':unclean_exit')
            required_text = ('configuration_excerpt', 'stderr') if rep == 0 else ('stderr',)
            for key in required_text:
                if endpoint.get(key, {}).get('omitted_bytes') != 0:
                    issues.append(prefix + ':' + key + '_incomplete')
            if endpoint.get('omitted_stdout_notices') != 0:
                issues.append(prefix + ':notices_incomplete')
            tables = endpoint.get('table', {}).get('tables', [])
            expected_table = not (role == 'server' and case == 'read_lat')
            if not expected_table and tables:
                issues.append(prefix + ':unexpected_passive_read_table')
            numeric = None
            if expected_table:
                names = BW_NAMES if str(case).endswith('_bw') else LAT_NAMES
                header = BW_HEADER if str(case).endswith('_bw') else LAT_HEADER
                values = tables[0].get('values', []) if len(tables) == 1 else []
                good = (len(tables) == 1 and tables[0].get('header') == header and
                        endpoint.get('table', {}).get('status') == 'valid' and len(values) == len(names) and
                        all(type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in values) and
                        values[0] == SIZES.get(case) and values[1] > 0 and float(values[1]).is_integer() and
                        (str(case).endswith('_bw') or values[1] == 10000))
                if not good:
                    issues.append(prefix + ':invalid_table')
                else:
                    numeric = dict(zip(names, values))
            endpoint_rows[role] = {**endpoint, 'numeric_original_units': numeric,
                'table_requirement': 'passive READ_LAT server has no measured table' if not expected_table
                                     else 'one complete original tool table'}
        observations.append({'source_line': line, **row, 'endpoints': endpoint_rows})
        client = endpoint_rows['client']['numeric_original_units']
        if client is not None:
            by_case.setdefault(case, []).append((rep, client))
    aggregate = {}
    for case in SIZES:
        points = sorted(by_case.get(case, []), key=lambda item: item[0])
        if len(points) != 3:
            continue
        columns = {key: describe([point[key] for _, point in points]) for key in points[0][1]}
        matching = [r for _, r in summaries if r.get('case') == case]
        original = matching[0] if len(matching) == 1 else {}
        computed = [[v['median'], v['minimum'], v['maximum']] for v in columns.values()]
        if (original.get('columns_median_min_max') != computed or original.get('status') != 'valid' or
                original.get('completed') != 3 or original.get('expected') != 3 or
                original.get('observed_order_policies') != ['tool-default'] or
                original.get('order_policy') != 'tool-default' or original.get('planned_order_policy') != 'tool-default'):
            issues.append(case + ':summary_mismatch')
        aggregate[case] = {'client_columns': columns,
            'aggregation': 'Each column independently aggregated across three runs, not a pooled latency distribution.'}
        if case.endswith('_bw'):
            aggregate[case]['unit_consistency'] = {
                'formula': 'bytes * printed_Mpps * 1e6 / 2^20; compare with printed BW average[MB/sec]',
                'scope': 'Arithmetic consistency with a binary-MB denominator; not target source identity or a new measured metric.',
                'binary_MB_residual': [p['bytes'] * p['message_rate_Mpps'] * 1e6 / (2**20) -
                                       p['average_tool_MB_per_sec'] for _, p in points]}
    return {'schema_version': 1, 'event': 'urma_sdk_n_results_review',
        'status': 'complete_with_send_bw_instability' if not issues else 'incomplete', 'issues': issues,
        'source': {'path': source_name, 'bytes': len(raw), 'lines': len(raw.decode().splitlines()),
                   'sha256': hashlib.sha256(raw).hexdigest()},
        'scope': 'Offline SDK section only; no direct target access, workload or reconstruction of missing argv.',
        'sdk_json_index': index, 'plan': plan, 'execution': end,
        'coverage': {'completed_process_pairs': sum(r.get('status') == 'completed' for _, r in runs),
                     'endpoint_records': sum(len(r.get('endpoints', {})) for _, r in runs),
                     'client_result_tables': sum(x['endpoints']['client']['numeric_original_units'] is not None for x in observations),
                     'passive_read_latency_servers_without_table': sum(
                         r.get('case') == 'read_lat' and not r.get('endpoints', {}).get('server', {}).get('table', {}).get('tables')
                         for _, r in runs),
                     'endpoint_configuration_excerpts_printed': sum(
                         'configuration_excerpt' in e for _, r in runs for e in r.get('endpoints', {}).values()),
                     'endpoint_configuration_excerpts_not_printed': sum(
                         'configuration_excerpt' not in e for _, r in runs for e in r.get('endpoints', {}).values()),
                     'sdk_json_records': len(parsed)},
        'runs': observations, 'conditions': aggregate,
        'reference_source_semantics': {
            'umdk_commit': 'adcf6e5c624a633aeff9df423c3458c822a55e28', 'target_source_match': 'unknown',
            'latency': {'path': 'umdk/src/urma/tools/urma_perftest/perftest_run_test.c:646',
                        'description': 'Reference print_lat_report divides SEND/WRITE deltas by2 and READ by1; trims extreme values. Preserve raw target columns, not RPC RTT or guaranteed absolute maximum.'},
            'bandwidth': {'path': 'umdk/src/urma/tools/urma_perftest/perftest_parameters.h:100',
                          'description': 'Reference MB label uses2^20; target numeric BW/Mpps pairs agree within printed precision. Keep original label and separately state interpretation.'},
            'duration': {'path': 'umdk/src/urma/tools/urma_perftest/perftest_run_test.c:77',
                         'description': 'Reference D10 has2s warmup/5s measure/2s finish; reported BW uses actual cycle interval. Do not divide target iterations by10 or process lifetime.'}},
        'established': [
            'All six original SDK conditions completed three times under explicit tool-default order policy, including inline0/explicit-queue first gate.',
            'Latency averages and large READ/WRITE bandwidth have bounded observed ranges across these three repeats; no statistical confidence or platform limit is inferred.',
            'SEND64 bandwidth differs by over10x across repeats under one planned condition and binary SHA; only repeat0 configuration is printed, so its median is descriptive, not a stable capacity baseline.',
            'Both endpoints exit0; READ_LAT passive server omits a measurement table by design and is not a missing client result.'],
        'limits': [
            'Full argv, current checkout identity and current affinity were not printed; plan source describes the requested settings but is not a fresh runtime affinity measurement.',
            'Actual configuration excerpts are printed only for repeat0 of each condition; repeat1/2 stdout remains on target, with hashes but without the configuration text in this terminal log.',
            'Kernel/device/EID capabilities in sdk_plan are carried from saved probes, not freshly collected for each run; binary SHA is rechecked per endpoint.',
            'Actual default order, SDK/library/source match, detailed CPU/NUMA placement, frequency, contention and device counters remain unknown.',
            'No per-run CPU, scheduler, post/CQE counters or device telemetry supports attribution of SEND_BW spread.',
            'These are SDK tool operations, not RPC request/reply, application data-integrity certification, Core credit/ownership costs or an additive RPC RTT decomposition.',
            'A reported peak0 in these no-peak cases is not zero traffic; use average and message rate.',
            'Do not sum client/server BW or treat the same data copied into two endpoint tables as independent repetitions.'],
        'next_question': 'First read back SEND64_BW saved argv and configuration for all three runs; then investigate only its instability with bounded per-endpoint CPU/scheduler evidence. Do not repeat all18 solely to increase sample count.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=SOURCE)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    result = analyze(args.source.read_bytes(), str(args.source.relative_to(ROOT))
                     if args.source.is_relative_to(ROOT) else str(args.source))
    if args.check:
        if json.loads(EVIDENCE.read_text()) != result:
            raise SystemExit('saved evidence differs from terminal recomputation')
        print('SDK evidence verified against terminal; no workload executed')
    elif args.output:
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if not result['issues'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
