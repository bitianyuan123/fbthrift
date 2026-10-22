#!/usr/bin/env python3
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from system_report import app_evidence, print_report, process_evidence, stat_evidence, transport_evidence
from test_overview_report import run


class SystemReportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / 'analysis').mkdir()
        self.plans = []

    def add(self, suite, runs):
        plan = 'v2-' + suite
        self.plans.append({'id': plan, 'suite': suite, 'selected': True})
        (self.root / 'analysis' / (plan + '.json')).write_text(json.dumps({'schema_version': 1, 'runs': runs}))
        (self.root / 'workflow-index.json').write_text(json.dumps(
            {'schema_version': 1, 'status': 'failed', 'plans': self.plans}))

    def report(self, **kwargs):
        rows = []
        code = print_report(self.root, output=rows.append, **kwargs)
        return code, [json.loads(line) for line in rows], '\n'.join(rows) + '\n'

    def test_pagination_preserves_conditions_and_pairs_all_three_layers(self):
        for suite, layer in [('diagnostic-control', 'baseline'), ('app', 'app'), ('perf-stat', 'perf-stat')]:
            rows = []
            for i in range(5):
                value = run(layer, name=str(i))
                value['parameters']['inflight'] = value['comparison_parameters']['inflight'] = i + 1
                rows.append(value)
            self.add(suite, rows)
        offset, seen = 0, []
        while offset is not None:
            code, rows, _ = self.report(offset=offset, limit=2, section='transport')
            self.assertEqual(code, 0)
            for row in rows[1:-1]:
                seen.append(row['condition_id'])
                self.assertEqual(len(row['runs']), 3)
            offset = rows[-1]['next_offset']
        self.assertEqual(len(seen), 5)
        self.assertEqual(len(set(seen)), 5)

    def test_missing_memory_and_changed_memory_never_merge(self):
        self.add('diagnostic-control', [run(transport='urma')])
        app = run('app', transport='urma', memory='system')
        self.add('app', [app])
        missing = run('perf-stat', transport='urma')
        del missing['comparison_parameters']['observed_arena_memory']
        self.add('perf-stat', [missing])
        code, rows, _ = self.report(limit=10, section='transport')
        self.assertEqual(code, 0)
        self.assertEqual(rows[-1]['conditions'], 3)
        self.assertEqual(sum(bool(r['pairing_issues']) for r in rows[1:-1]), 1)

    def test_failed_status_and_missing_measurements_not_promoted(self):
        failed = run('app', status='failed')
        self.add('app', [failed])
        code, rows, text = self.report()
        self.assertEqual(code, 0)  # Read status, not benchmark status.
        observed = rows[1]['runs'][0]
        self.assertEqual(observed['status'], 'failed')
        self.assertEqual(observed['roles']['server']['process']['threads']['observed_lifetimes'], 0)
        self.assertNotIn('rss_peak_sampled_bytes', observed['roles']['server']['process'])
        self.assertNotIn('cpu_seconds_per_rpc', text)

    def test_window_normalization_is_taken_only_from_existing_analysis(self):
        value = run('app')
        value['roles']['client']['summaries'][0]['resource_window'] = {
            'status': 'valid', 'user_cpu_ns': 300, 'system_cpu_ns': 200,
            'cpu_seconds_per_successful_rpc': 0.0003,
            'normalization_status': 'approximate_window',
            'begin_offset_from_application_window_ns': -20, 'end_offset_from_application_window_ns': 30,
            'env': 'SECRET'}
        value['processes'] = {'server': {'user_cpu_seconds': 5, 'threads': {}}}
        self.add('app', [value])
        _, rows, text = self.report(section='cpu')
        r = rows[1]['runs'][0]['roles']
        window = r['client']['resource_windows']['records'][0]
        self.assertEqual(window['cpu_seconds_per_successful_rpc'], 0.0003)
        self.assertEqual(window['begin_offset_from_application_window_ns'], -20)
        self.assertNotIn('cpu_seconds_per_successful_rpc', r['server']['process'])
        self.assertNotIn('SECRET', text)

    def test_app_reports_histograms_and_bounded_population_coverage(self):
        h = {'status': 'valid', 'count': 2, 'mean_ns': 10, 'p99_ns': 20}
        result = app_evidence({'application_profiles': {
            'processor': [{'stages': {'decode': h}, 'raw_summary': {
                'context_pool_misses': 3, 'invalid_timestamps': 1, 'env': 'SECRET'}}] * 10,
            'executor': [{'wait': h, 'run_wall': h, 'raw_summary': {'records_dropped': 4}}]}})
        self.assertEqual(result['processor']['omitted_records'], 2)
        self.assertEqual(result['processor']['records'][0]['stages']['decode']['mean_ns'], 10)
        self.assertEqual(result['processor']['records'][0]['coverage']['context_pool_misses'], 3)
        self.assertEqual(result['executor']['records'][0]['coverage']['records_dropped'], 4)
        self.assertNotIn('SECRET', json.dumps(result))

    def test_transport_and_process_partial_fields_never_turn_missing_into_zero(self):
        result = transport_evidence({'application_profiles': {'transport': [
            {'raw_summary': {'send_wrs': 7, 'registered_arena_bytes': 1000, 'poll_policy': {'poll_calls': 2}}},
            {'raw_summary': {'app_tx_bytes': 100, 'poll_policy': {'poll_calls': 3}}}]}})
        self.assertEqual(result['counters']['send_wrs'], {'sum': 7, 'records': 1})
        self.assertNotIn('registered_arena_bytes', result['counters'])
        self.assertNotIn('write_errors', result['counters'])
        self.assertEqual(result['poll_policy']['poll_calls']['sum'], 5)
        self.assertNotIn('poll_calls', result['counters'])
        p = process_evidence({'threads': {'x': {'user_cpu_seconds': 1}, 'y': {'runqueue_wait_ns': 10}}})
        self.assertEqual(p['threads']['counters']['user_cpu_seconds'], {'sum': 1, 'records': 1})

    def test_perf_ratio_requires_same_nonzero_runtime_fraction_and_unit(self):
        path = self.root / 'stat'
        self.assertEqual(stat_evidence(path)['status'], 'missing')
        path.write_text('100;;cycles;1000;100;;\n200;;instructions;1000;100;;\n')
        value = stat_evidence(path)
        self.assertEqual(value['instructions_per_cycle_reported_ratio'], 2)
        for rows in ('100;;cycles;1000;50;;\n200;;instructions;1000;100;;\n',
                     '100;;cycles;1000;100;;\n200;;instructions;999;100;;\n',
                     '<not counted>;;cycles;0;0;;\n200;;instructions;1000;100;;\n',
                     '100;msec;cycles;1000;100;;\n200;msec;instructions;1000;100;;\n'):
            path.write_text(rows)
            self.assertIsNone(stat_evidence(path)['instructions_per_cycle_reported_ratio'])
        self.assertNotIn('per_rpc', json.dumps(value))

    def test_raw_perf_path_uses_workflow_not_stale_source_directory(self):
        value = run('perf-stat')
        value['source_directory'] = '/some/old/target/path'
        self.add('perf-stat', [value])
        for side in ('server', 'client'):
            p = self.root / 'results/v2-perf-stat/case' / side / (side + '.perf-stat.txt')
            p.parent.mkdir(parents=True)
            p.write_text('1;msec;task-clock;1000000;100;;\n')
        _, rows, _ = self.report(section='cpu')
        value = rows[1]['runs'][0]['roles']['server']['perf_stat']
        self.assertEqual(value['status'], 'parsed')
        self.assertNotIn('/some/old', value['source'])

    def test_explicit_artifact_root_reads_old_raw_with_new_analysis(self):
        value = run('perf-stat', status='failed')
        value['source_directory'] = '/untrusted/embedded/path'
        self.add('perf-stat', [value])
        original = self.root / 'original'
        for side in ('server', 'client'):
            path = original / 'results/v2-perf-stat/case' / side / (side + '.perf-stat.txt')
            path.parent.mkdir(parents=True)
            path.write_text('100;;cycles;1000;100;;\n200;;instructions;1000;100;;\n')
        # The supplied root need not contain a workflow or readable analysis.
        (original / 'analysis').mkdir()
        (original / 'analysis/v2-perf-stat.json').write_text('not analysis')
        code, rows, _ = self.report(section='cpu', artifact_root=original)
        self.assertEqual(code, 0)
        self.assertEqual(rows[0]['workflow'], str(self.root))
        self.assertEqual(rows[0]['artifact_root'], str(original))
        observed = rows[1]['runs'][0]
        self.assertEqual(observed['status'], 'failed')
        for side in ('server', 'client'):
            stat = observed['roles'][side]['perf_stat']
            self.assertEqual(stat['status'], 'parsed')
            self.assertEqual(stat['instructions_per_cycle_reported_ratio'], 2)
            self.assertTrue(Path(stat['source']).is_relative_to(original))
        # Exercise the documented CLI as well as the report API.
        command = [sys.executable, '-B', str(Path(__file__).resolve().parents[1] / 'system_report.py'),
                   str(self.root), '--artifact-root', str(original), '--section', 'cpu']
        result = subprocess.run(command, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout.splitlines()[0])['artifact_root'], str(original))

    def test_wrong_explicit_artifact_root_stays_missing_without_fallback(self):
        self.add('perf-stat', [run('perf-stat')])
        for side in ('server', 'client'):
            path = self.root / 'results/v2-perf-stat/case' / side / (side + '.perf-stat.txt')
            path.parent.mkdir(parents=True)
            path.write_text('100;;cycles;1000;100;;\n200;;instructions;1000;100;;\n')
        wrong = self.root / 'missing-originals'
        code, rows, _ = self.report(section='cpu', artifact_root=wrong)
        self.assertEqual(code, 0)  # Reading evidence is distinct from benchmark acceptance.
        for side in ('server', 'client'):
            stat = rows[1]['runs'][0]['roles'][side]['perf_stat']
            self.assertEqual(stat['status'], 'missing')
            self.assertNotIn('instructions_per_cycle_reported_ratio', stat)
            self.assertTrue(Path(stat['source']).is_relative_to(wrong))

    def test_explicit_artifact_root_rejects_escaping_raw_symlink(self):
        self.add('perf-stat', [run('perf-stat')])
        original = self.root / 'original'
        original.mkdir()
        with tempfile.TemporaryDirectory() as other:
            outside = Path(other)
            secret = outside / 'v2-perf-stat/case/client/client.perf-stat.txt'
            secret.parent.mkdir(parents=True)
            secret.write_text('SECRET')
            (original / 'results').symlink_to(outside, target_is_directory=True)
            code, rows, text = self.report(section='cpu', artifact_root=original)
            self.assertEqual(code, 2)
            self.assertGreater(rows[-1]['read_errors'], 0)
            self.assertNotIn('SECRET', text)

    def test_output_budget_stops_before_whole_condition_and_exposes_cursor(self):
        self.add('app', [run('app')])
        code, rows, text = self.report(max_bytes=2048)
        self.assertEqual(code, 2)
        self.assertLessEqual(len(text.encode()), 2048)
        self.assertEqual(rows[-1]['next_offset'], 0)
        self.assertEqual(rows[-1]['printed_conditions'], 0)
        self.assertIn('budget', rows[-1]['errors'][0])

    def test_bad_schema_and_outside_analysis_symlink_do_not_read(self):
        self.add('app', [run('app')])
        p = self.root / 'analysis/v2-app.json'
        p.write_text('{"schema_version":77,"runs":[]}')
        code, rows, _ = self.report()
        self.assertEqual(code, 2)
        self.assertGreater(rows[-1]['read_errors'], 0)
        with tempfile.TemporaryDirectory() as other:
            outside = Path(other) / 'secret'
            outside.write_text('SECRET')
            p.unlink(); p.symlink_to(outside)
            code, _, text = self.report()
            self.assertEqual(code, 2)
            self.assertNotIn('SECRET', text)


if __name__ == '__main__':
    unittest.main()
