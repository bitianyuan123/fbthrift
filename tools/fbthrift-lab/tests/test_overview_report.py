#!/usr/bin/env python3
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from overview_report import overview, print_report, reason_code


def run(layer='baseline', name='case', qps=100, status='completed', transport='tcp', memory='hugetlb'):
    parameters = {'transport': transport, 'payload_bytes': 65536, 'inflight': 4, 'connections': 1,
                  'method': 'serialize_cpu', 'transfer_mode': 'send'}
    comparison = {**parameters, 'measurement_profile': {
        'layer': layer, 'application': {'sample_every': 1000 if layer == 'app' else 0},
        'profile': {'mode': layer}, 'workload_window': {'warmup_ms': 2000, 'duration_ms': 15000},
        'collector': {'enabled': True, 'interval_ms': 1000}}}
    if transport == 'urma':
        profile = {'memory_mode': memory, 'arena_logical_bytes': 4096, 'arena_mapped_bytes': 2097152,
                   'hugepage_bytes': 2097152 if memory == 'hugetlb' else 0, 'connection_summary_records': 1}
        comparison['observed_arena_memory'] = {'client': [profile], 'server': [copy.deepcopy(profile)]}
    hist = {'count': qps, 'sum': qps * 1000, 'buckets': [{'upper_bound': 2000, 'count': qps}]}
    return {'schema_version': 1, 'run_id': name, 'parameters': parameters, 'comparison_parameters': comparison,
            'status': status, 'execution_status': status,
            'transport_validation': {'status': 'valid'}, 'urma_feature_validation': {'status': 'valid'},
            'roles': {'client': {'summaries': [{'window': {'status': 'valid', 'elapsed_ns': 1000000000,
                                                         'success': qps},
                                               'raw_summary': {'latency_ns': hist}}]}}}


class OverviewReportTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / 'analysis').mkdir()
        self.plans = []

    def add(self, suite, runs=None, status='passed', **extra):
        ident = 'v2-' + suite
        if suite != 'diagnostic-control' and runs is not None and 'capture' not in extra:
            extra['capture'] = {'status': 'recorded', 'runs': [
                {'run_id': r['run_id'], 'roles': {side: {'status': 'recorded'} for side in ('client', 'server')}} for r in runs]}
        self.plans.append({'id': ident, 'suite': suite, 'selected': True, 'status': status,
                           'process_pair_runs': len(runs) if runs is not None else 1,
                           'analysis_status': 'written', **extra})
        if runs is not None:
            (self.root / 'analysis' / (ident + '.json')).write_text(json.dumps(
                {'schema_version': 1, 'runs': runs, 'aggregate': []}))
        (self.root / 'workflow-index.json').write_text(json.dumps(
            {'schema_version': 1, 'status': 'failed' if status == 'failed' else 'completed', 'plans': self.plans}))

    def test_pair_separate_measurement_profiles_with_matching_business(self):
        self.add('diagnostic-control', [run()])
        self.add('app', [run('app', qps=80)])
        _, _, conditions, issues = overview(self.root)
        self.assertEqual(issues, [])
        self.assertEqual(len(conditions), 1)
        c = conditions[0]
        self.assertEqual(c['control']['qps'], 100)
        self.assertEqual(c['control']['avg_us'], 1)
        self.assertEqual(c['control']['p99_upper_us'], 2)
        self.assertAlmostEqual(c['layers']['app']['qps_change_percent_vs_control'], -20)

    def test_different_actual_memory_never_paired(self):
        self.add('diagnostic-control', [run(transport='urma')])
        self.add('perf-stat', [run('perf-stat', transport='urma', memory='system')])
        _, _, conditions, _ = overview(self.root)
        self.assertEqual(len(conditions), 2)
        self.assertTrue(all(c['actual_memory_variants_for_same_business'] == 2 for c in conditions))
        layer = next(c for c in conditions if 'perf-stat' in c['layers'])['layers']['perf-stat']
        self.assertIsNone(layer['qps_change_percent_vs_control'])
        self.assertEqual(layer['comparison_status'], 'no_matching_control')

    def test_missing_actual_memory_is_explicit(self):
        missing = run('app', transport='urma')
        del missing['comparison_parameters']['observed_arena_memory']
        self.add('app', [missing])
        _, _, conditions, issues = overview(self.root)
        self.assertEqual(issues[0]['reason'], 'actual_memory_missing')
        self.assertEqual(conditions[0]['pairing_status'], 'unpaired_incomplete_identity')

    def test_failed_case_never_promoted_by_valid_transport_or_samples(self):
        self.add('diagnostic-control', [run()])
        self.add('app', [run('app', status='failed')], status='failed')
        workflow, plans, conditions, _ = overview(self.root)
        self.assertEqual(workflow['status'], 'failed')
        self.assertEqual(plans[1]['status'], 'failed')
        row = conditions[0]['layers']['app']
        self.assertIsNone(row['qps'])
        self.assertEqual(row['run_statuses'], {'failed': 1})
        self.assertIsNone(row['qps_change_percent_vs_control'])

    def test_missing_analysis_skips_and_capture_gaps_preserved(self):
        self.add('app', None, status='blocked', reason='prior_selected_plan_failed')
        self.add('perf-stat', [], status='diagnostic_incomplete', skipped_cases=[{'reason': 'capacity'}],
                 planned_process_pair_runs=2, capture={'status': 'incomplete',
                     'runs': [{'roles': {'client': {'status': 'recorded'}, 'server': {'status': 'incomplete',
                                   'profiler': {'stderr': 'SECRET', 'env': 'SECRET'}}}}]})
        output = []
        self.assertEqual(print_report(self.root, output=output.append), 2)
        rows = list(map(json.loads, output))
        p = [v for v in rows if v['event'] == 'overview_plan']
        self.assertEqual(p[0]['analysis_file'], 'missing')
        self.assertEqual(p[0]['reason_code'], 'prior_selected_plan_failed')
        self.assertEqual(p[1]['status'], 'diagnostic_incomplete')
        self.assertEqual(p[1]['skipped_cases'], 1)
        self.assertEqual(p[1]['capture']['missing_or_incomplete_roles'], 1)
        self.assertNotIn('SECRET', '\n'.join(output))

    def test_no_control_and_window_differences_are_not_matched(self):
        self.add('diagnostic-control', [run()])
        different = run('app')
        different['comparison_parameters']['measurement_profile']['workload_window']['duration_ms'] = 3000
        self.add('app', [different])
        _, _, conditions, _ = overview(self.root)
        self.assertEqual(len(conditions), 2)
        row = next(c['layers']['app'] for c in conditions if 'app' in c['layers'])
        self.assertEqual(row['comparison_status'], 'no_matching_control')

    def test_duplicate_and_unknown_schema_are_explicit(self):
        self.add('app', [run('app'), run('app')])
        _, _, _, issues = overview(self.root)
        self.assertEqual(issues[0]['reason'], 'duplicate_run_id')
        (self.root / 'analysis/v2-app.json').write_text('{"schema_version":77,"runs":[]}')
        _, plans, _, issues = overview(self.root)
        self.assertEqual(plans[0]['analysis_file'], 'unknown_schema')
        self.assertEqual(issues[0]['reason'], 'unknown_analysis_schema')

    def test_budget_and_condition_limit_always_emit_omission_count(self):
        many = []
        for i in range(30):
            r = run(name=str(i))
            r['parameters']['inflight'] = r['comparison_parameters']['inflight'] = i + 1
            many.append(r)
        self.add('diagnostic-control', many)
        for limit, budget in ((100, 2048), (1, 65536)):
            lines = []
            print_report(self.root, limit=limit, max_bytes=budget, output=lines.append)
            self.assertLessEqual(len(('\n'.join(lines) + '\n').encode()), budget)
            end = json.loads(lines[-1])
            self.assertGreater(end['omitted_records'], 0)
            self.assertEqual(end['conditions'], 30)
            self.assertFalse(end['complete'])

    def test_incomplete_capture_preserves_qps_but_blocks_perturbation_claim(self):
        self.add('diagnostic-control', [run()])
        self.add('perf-stat', [run('perf-stat')], status='diagnostic_incomplete',
                 capture={'status': 'incomplete', 'runs': []})
        _, _, conditions, _ = overview(self.root)
        row = conditions[0]['layers']['perf-stat']
        self.assertEqual(row['qps'], 100)
        self.assertIsNone(row['qps_change_percent_vs_control'])
        self.assertEqual(row['comparison_status'], 'capture_missing_or_incomplete')

    def test_full_78_condition_six_layer_overview_fits_default_budget(self):
        from v2_plans import overview_cases
        cases = overview_cases({'tcp': 19390, 'urma': 19391})
        self.assertEqual(len(cases), 78)
        for layer in ('diagnostic-control', 'app', 'perf-stat', 'perf-record', 'bpf-syscalls', 'bpf-offcpu'):
            rows = []
            for index, case in enumerate(cases):
                r = run('baseline' if layer == 'diagnostic-control' else layer,
                        name=str(index), transport=case['transport'], qps=100 + index)
                signature = r['comparison_parameters']['measurement_profile']
                memory = r['comparison_parameters'].get('observed_arena_memory')
                r['parameters'] = copy.deepcopy(case)
                r['comparison_parameters'] = {**case, 'measurement_profile': signature}
                if memory is not None:
                    r['comparison_parameters']['observed_arena_memory'] = memory
                rows.append(r)
            self.add(layer, rows)
        for name in ('functional', 'functional-extra', 'functional-send-large'):
            self.add(name, [run()])
        lines = []
        self.assertEqual(print_report(self.root, output=lines.append), 0)
        report = list(map(json.loads, lines))
        self.assertLessEqual(len(('\n'.join(lines) + '\n').encode()), 65536)
        self.assertEqual(report[0]['format'], 'compact_columns')
        self.assertEqual(report[-1]['printed_conditions'], 78)
        self.assertEqual(report[-1]['printed_plans'], 9)
        self.assertEqual(report[-1]['omitted_records'], 0)
        self.assertTrue(report[-1]['complete'])
        conditions = [v for v in report if v['event'] == 'overview_condition']
        self.assertTrue(all(len(v['layers']) == 5 for v in conditions))
        self.assertTrue(all(v['layers']['app'][2] == 'paired' for v in conditions))

    def test_detail_mode_preserves_full_record_and_capacity_reason_is_clear(self):
        self.add('diagnostic-control', [run()])
        lines = []
        print_report(self.root, output=lines.append, detail=True)
        report = list(map(json.loads, lines))
        condition = next(v for v in report if v['event'] == 'overview_condition')
        self.assertEqual(condition['control']['qps'], 100)
        self.assertEqual(reason_code('device_capacity_unavailable_or_insufficient'),
                         'device_capacity_unavailable_or_insufficient')

    def test_missing_workflow_fails_readonly(self):
        lines = []
        self.assertEqual(print_report(self.root, output=lines.append), 2)
        self.assertEqual(json.loads(lines[0])['event'], 'overview_error')
        self.assertFalse((self.root / 'workflow-index.json').exists())


if __name__ == '__main__':
    unittest.main()
