#!/usr/bin/env python3
"""Verify L's full reprint and retain only the previously omitted observations."""
import argparse
from collections import Counter
import importlib.util
import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('l_initial_analysis', HERE.parent / '20261026-l-results/analyze.py')
l = importlib.util.module_from_spec(spec)
spec.loader.exec_module(l)
ROOT = l.ROOT
SOURCE = ROOT / 'tmp_log/20261026/1040-003'
REFERENCE = ROOT / 'tmp_log/20261026/1030-002'
REFERENCE_EVIDENCE = ROOT / 'docs/fbthrift-analysis/evidence/20261026-l-results.json'
OUTPUT = ROOT / 'docs/fbthrift-analysis/evidence/20261026-l-complete.json'


def key(row):
    event = row['event']
    return event, row.get('run_id') if event == 'run' else row.get('id') if event in ('identity', 'contract') else row.get('c')


def indexed(batch):
    result = {}
    for line, row in batch:
        if row['event'] == 'baseline_end':
            continue
        ident = key(row)
        if ident in result:
            raise ValueError('duplicate baseline record')
        result[ident] = (line, row)
    return result


def unchanged_overlap(previous, current):
    missing = sorted(set(previous) - set(current))
    changed = [ident for ident in previous.keys() & current.keys() if previous[ident][1] != current[ident][1]]
    if missing or changed:
        raise ValueError('old observation missing or changed: ' + repr(missing + changed))
    return dict(Counter(ident[0] for ident in previous))


def analyze():
    data = SOURCE.read_bytes()
    old_batches = l.baseline_batches(l.json_records(REFERENCE.read_text()))
    new_batches = l.baseline_batches(l.json_records(data.decode()))
    if len(new_batches) != 1:
        raise ValueError('expected one complete reprint')
    old, new = indexed(old_batches[0]), indexed(new_batches[0])
    unchanged = unchanged_overlap(old, new)
    new_keys = sorted(set(new) - set(old))
    expected_ids = {'0017-328d3f553c', '0025-9bd0d4d3c4', '0035-64eb801333'}
    if set(new_keys) != {('run', run_id) for run_id in expected_ids} | {('summary', 15)}:
        raise ValueError('unexpected new observations')
    scope = new[('scope', None)][1]
    columns = scope['columns']
    all_runs = [l.decode_run(row, columns, [line]) for (event, _), (line, row) in new.items() if event == 'run']
    added = sorted([r for r in all_runs if r['run_id'] in expected_ids], key=lambda r: r['repeat_index'])
    condition_line, condition = new['condition', 15]
    summary_line, summary = new['summary', 15]
    metrics = {name: l.stats([r['metrics'][name] for r in added]) for name in added[0]['metrics']}
    printed_metrics = l.vector(columns['summary'], summary['v'])
    for name, values in printed_metrics.items():
        if not all(math.isclose(a, b, rel_tol=1e-12) for a, b in zip(values, [metrics[name][k] for k in ('median', 'min', 'max', 'n')])):
            raise ValueError('new summary differs from individual observations')
    counter_summary = {side: {
        'counters': {name: l.stats([r['transport'][side]['counters'][name] for r in added]) for name in columns['transport']},
        'ratios': {name: l.stats([r['transport'][side]['ratios'][name] for r in added]) for name in columns['transport_ratios']}}
        for side in l.SIDES}
    tcp_summary = new['summary', 12][1]
    tcp_metrics = {name: dict(zip(('median', 'min', 'max', 'n'), values))
                   for name, values in zip(columns['summary'], tcp_summary['v'])}
    contrast = {name: l.metric_comparison(tcp_metrics[name], metrics[name]) for name in columns['summary']}
    end_line, end = new_batches[0][-1]
    if end['complete'] is not True or end['printed_runs'] != 48 or end['omitted_records'] or end['errors']:
        raise ValueError('new reprint not complete')
    urma_runs = [r for r in all_runs if new['condition', r['c']][1]['parameters']['transport'] == 'urma']
    identity = {row['value']['role']: {'source_line': line, 'id': row['id'], 'value': row['value']}
                for (event, _), (line, row) in new.items() if event == 'identity'}
    contract_line, contract = new['contract', condition['contract']]
    old_evidence = json.loads(REFERENCE_EVIDENCE.read_text())
    return {'schema_version': 1, 'date': '2026-10-26', 'source': str(SOURCE.relative_to(ROOT)),
        'source_bytes': len(data), 'source_lines': len(data.splitlines()), 'source_sha256': l.digest(data),
        'reference': {'source': str(REFERENCE.relative_to(ROOT)), 'source_sha256': l.digest(REFERENCE.read_bytes()),
            'evidence': str(REFERENCE_EVIDENCE.relative_to(ROOT)), 'evidence_sha256': l.digest(REFERENCE_EVIDENCE.read_bytes()),
            'scope': 'Original partial evidence is immutable. This supplement closes its printing gap; not a new experiment.'},
        'diff': {'unchanged_record_counts': unchanged, 'all_overlapping_values_exactly_equal': True,
            'new_record_keys': [list(k) for k in new_keys], 'changed_metric_records': [],
            'old_print_end': old_batches[0][-1][1], 'new_print_end': {'source_line': end_line, **end},
            'newly_executed_runs': 0, 'newly_printed_runs': 3, 'complete_population_runs': 48,
            'note': 'Scope, endpoint identity, all16 contracts/conditions, all45 known runs and15 summaries match field-for-field. Only three known run IDs gain metric rows, one summary is added, and print budget/completeness changes.'},
        'identity': identity,
        'condition': {'source_line': condition_line, 'old_source_lines': next(c['source_lines'] for c in old_evidence['conditions'] if c['c'] == 15), **condition},
        'contract': {'source_line': contract_line, **contract,
            **{side: {**contract[side], 'flags': l.vector(columns['contract_flags'], contract[side]['flags'])} for side in l.SIDES}},
        'added_runs': added, 'summary_source_line': summary_line, 'summary_matches_recomputed': True,
        'metrics': metrics, 'transport_summary': counter_summary,
        'same_batch_tcp_condition12': {'summary_source_line': new['summary', 12][0], 'metrics': contrast,
            'scope': 'Same L cohort and business load shape; transport/memory/arena combinations differ. Independent per-column medians.'},
        'complete_population_checks': {
            'conditions': sum(k[0] == 'condition' for k in new), 'runs': len(all_runs), 'summaries': sum(k[0] == 'summary' for k in new),
            'run_statuses': dict(Counter('/'.join(r['status']) for r in all_runs)),
            'business_errors': {name: sum(r['window']['rpc'][name] for r in all_runs) for name in ('error', 'timeout', 'cancelled')},
            'parse_errors': sum(r['parse_errors'] for r in all_runs),
            'urma_runs': len(urma_runs), 'all_urma_counter_contributors_complete': all(
                r['transport'][side]['contributors'][name] == r['transport'][side]['records']
                for r in urma_runs for side in l.SIDES for name in columns['transport']),
            'urma_zero_counters': {name: all(r['transport'][side]['counters'][name] == 0 for r in urma_runs for side in l.SIDES) for name in l.ZERO_COUNTERS},
            'due_continuations_all_zero': all(r['transport'][side]['counters']['poll_timer_due_continuations'] == 0 for r in urma_runs for side in l.SIDES),
            'minor_faults_added_runs': [r['window']['cpu']['minor_faults'] for r in added],
            'major_faults_all_runs': sorted({r['window']['cpu']['major_faults'] for r in all_runs}),
            'new_urma_capability_or_performance_probe_records': 0,
        },
        'limits': [
            'Only terminal printing is new. Execution timestamps, saved contracts and executable identities are unchanged; no additional RPC run or hardware performance experiment is implied.',
            'QPS is recomputed from success/elapsed. Latency is cohort-based; P99 is bucket upper bound. CPU/RPC arrives normalized; raw resource CPU ns are not printed. Metrics and medians cannot be added across differing scopes.',
            'Transport counters include warmup/drain; do not divide by business RPC success. Zero staging/pool/error counters do not prove whole-RPC zero allocation/copy.',
            '48-run completeness does not supply server CPU, per-thread/OS/app/PMU/record/BPF or device latency. Earlier bottleneck hypotheses retain their stated limits.',
            'Saved server checkout remains26f85d7 and executable hashes match K; repository receipt/merge revision is not the target runtime revision. Unhashed SDK/provider identity remains unknown.',
        ]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    text = json.dumps(analyze(), indent=2, ensure_ascii=False) + '\n'
    if args.check:
        if OUTPUT.read_text() != text:
            raise SystemExit('complete L supplement differs from recomputation')
        print('L completeness supplement reproduced exactly')
    else:
        OUTPUT.write_text(text)
        print(OUTPUT.relative_to(ROOT))


if __name__ == '__main__':
    main()
