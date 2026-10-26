#!/usr/bin/env python3
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import system_report
from system_report import app_evidence, export_report, print_report, process_evidence, stat_evidence, transport_evidence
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

    def test_due_continuations_preserve_partial_coverage_and_reject_invalid_counts(self):
        metric = 'poll_timer_due_continuations'
        values = [0, 7, None, True, -1, float('nan')]
        records = [{'raw_summary': {metric: value}} for value in values]
        records.append({'raw_summary': {'poll_timer_dispatches': 21}})
        result = transport_evidence({'application_profiles': {'transport': records}})
        self.assertEqual(result['records'], 7)
        self.assertEqual(result['counters'][metric], {'sum': 7, 'records': 2})
        self.assertEqual(result['counters']['poll_timer_dispatches'], {'sum': 21, 'records': 1})
        self.assertIn('not kernel wakeups', result['scope'])
        legacy = transport_evidence({'application_profiles': {'transport': [
            {'raw_summary': {'poll_timer_dispatches': 21}}]}})
        self.assertNotIn(metric, legacy['counters'])

    def test_thread_records_preserve_lifetimes_and_sort_cpu_without_normalization(self):
        result = process_evidence({'threads': {
            '40:100': {'start_ticks': 100, 'comm': 'ThriftIO0', 'samples': 20,
                       'user_cpu_seconds': 2, 'system_cpu_seconds': 1, 'runqueue_wait_ns': 30},
            '40:200': {'start_ticks': 200, 'comm': 'ThriftSrv.N0', 'samples': 3,
                       'user_cpu_seconds': 5, 'system_cpu_seconds': 2},
            '50:100': {'start_ticks': 100, 'comm': 'other',
                       'user_cpu_seconds': 0, 'system_cpu_seconds': 0}}}, thread_limit=2)
        threads = result['threads']
        self.assertEqual([r['identity'] for r in threads['records']], ['40:200', '40:100'])
        self.assertEqual([r['tid'] for r in threads['records']], [40, 40])
        self.assertEqual(threads['records'][0]['cpu_seconds'], 7)
        self.assertEqual(threads['records'][0]['comm'], 'ThriftSrv.N0')
        self.assertEqual(threads['records'][1]['runqueue_wait_ns'], 30)
        self.assertEqual((threads['records_total'], threads['omitted_records']), (3, 1))
        self.assertEqual(threads['counters']['user_cpu_seconds'], {'sum': 7, 'records': 3})
        self.assertNotIn('average_cpu_cores', threads['records'][0])
        self.assertNotIn('cpu_percent', threads['records'][0])

    def test_thread_missing_cpu_stays_missing_and_identity_mismatch_is_explicit(self):
        result = process_evidence({'threads': {
            '2:10': {'start_ticks': 10, 'user_cpu_seconds': 99},
            '3:10': {'start_ticks': 10, 'user_cpu_seconds': 0, 'system_cpu_seconds': 0},
            '4:20': {'start_ticks': 21, 'comm': 'mismatched', 'runqueue_wait_ns': 12}}})['threads']
        self.assertEqual([r['identity'] for r in result['records']], ['3:10', '2:10', '4:20'])
        partial = result['records'][1]
        self.assertNotIn('cpu_seconds', partial)
        self.assertNotIn('system_cpu_seconds', partial)
        self.assertEqual(partial['cpu_time_status'], 'missing_or_invalid_components')
        self.assertEqual(result['cpu_time_available_lifetimes'], 1)
        self.assertNotIn('tid', result['records'][2])
        self.assertEqual(result['records'][2]['identity_status'], 'unverified_source_key')

    def test_default_thread_limit_and_invalid_limits(self):
        source = {'threads': {f'{i+1}:1': {'start_ticks': 1, 'user_cpu_seconds': i,
                                         'system_cpu_seconds': 0} for i in range(20)}}
        value = process_evidence(source)['threads']
        self.assertEqual(len(value['records']), 16)
        self.assertEqual(value['omitted_records'], 4)
        self.assertEqual(value['records'][0]['tid'], 20)
        for limit in (0, 129, True):
            with self.assertRaises(ValueError):
                process_evidence(source, limit)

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

    def test_raw_perf_path_uses_nonstandard_result_relative(self):
        self.add('perf-stat', [run('perf-stat')])
        self.plans[0]['result_relative'] = 'saved/custom-stat'
        (self.root / 'workflow-index.json').write_text(json.dumps({'schema_version':1,'plans':self.plans}))
        for side in ('server', 'client'):
            path = self.root / 'saved/custom-stat/case' / side / (side + '.perf-stat.txt')
            path.parent.mkdir(parents=True)
            path.write_text('1;msec;task-clock;1000000;100;;\n')
        code, rows, _ = self.report(section='cpu')
        self.assertEqual(code, 0)
        for side in ('server', 'client'):
            value = rows[1]['runs'][0]['roles'][side]['perf_stat']
            self.assertEqual(value['status'], 'parsed')
            self.assertIn('/saved/custom-stat/', value['source'])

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

    def test_export_all_78_conditions_groups_once_and_preserves_thread_limits(self):
        values = []
        for i in range(78):
            value = run('app', name=str(i))
            value['parameters']['inflight'] = value['comparison_parameters']['inflight'] = i + 1
            value['processes'] = {'server': {'threads': {
                '2:1': {'start_ticks': 1, 'comm': 'ThriftIO0', 'user_cpu_seconds': 1, 'system_cpu_seconds': 0},
                '3:1': {'start_ticks': 1, 'comm': 'ThriftSrv.N0', 'user_cpu_seconds': 2, 'system_cpu_seconds': 0}}}}
            values.append(value)
        self.add('app', values)
        path = self.root / 'all.jsonl'
        with mock.patch.object(system_report, 'grouped_runs', wraps=system_report.grouped_runs) as grouped:
            code, summary = export_report(self.root, path, thread_limit=1)
        self.assertEqual(grouped.call_count, 1)
        self.assertEqual(code, 0)
        self.assertTrue(summary['export_complete'])
        self.assertEqual(summary['printed_conditions'], 78)
        self.assertEqual(summary['omitted_conditions'], 0)
        self.assertEqual(summary['bytes'], path.stat().st_size)
        self.assertGreater(path.stat().st_size, 65536)
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        self.assertEqual(len(rows), 80)
        self.assertEqual(len({r['condition_id'] for r in rows[1:-1]}), 78)
        for row in rows[1:-1]:
            threads = row['runs'][0]['roles']['server']['process']['threads']
            self.assertEqual(threads['omitted_records'], 1)
            self.assertEqual(threads['records'][0]['tid'], 3)

    def test_export_refuses_existing_and_dangling_symlink_without_writes(self):
        self.add('app', [run('app')])
        path = self.root / 'existing.jsonl'
        path.write_text('untouched')
        with self.assertRaises(FileExistsError):
            export_report(self.root, path)
        self.assertEqual(path.read_text(), 'untouched')
        link = self.root / 'link.jsonl'
        link.symlink_to(self.root / 'absent.jsonl')
        with self.assertRaises(FileExistsError):
            export_report(self.root, link)
        self.assertFalse((self.root / 'absent.jsonl').exists())

    def test_export_preserves_partial_evidence_and_nonzero_exit_for_missing_analysis(self):
        self.add('app', [run('app')])
        self.add('perf-stat', [run('perf-stat')])
        (self.root / 'analysis/v2-perf-stat.json').unlink()
        path = self.root / 'partial.jsonl'
        code, summary = export_report(self.root, path)
        self.assertEqual(code, 2)
        self.assertFalse(summary['export_complete'])
        self.assertEqual(summary['printed_conditions'], 1)
        self.assertEqual(summary['read_errors'], 1)
        self.assertIn('analysis_FileNotFoundError', summary['errors'])
        self.assertEqual(json.loads(path.read_text().splitlines()[1])['event'], 'system_condition')
        code, missing = export_report(self.root / 'missing', self.root / 'missing.jsonl')
        self.assertEqual(code, 2)
        self.assertFalse(missing['export_complete'])
        self.assertEqual(missing['printed_conditions'], 0)

    def test_export_record_size_limit_reports_failure_without_silent_skips(self):
        self.add('app', [run('app')])
        huge = {'marker': 'x' * 1048576}
        with mock.patch.object(system_report, 'run_evidence', return_value=huge):
            code, summary = export_report(self.root, self.root / 'large.jsonl')
        self.assertEqual(code, 2)
        self.assertFalse(summary['export_complete'])
        self.assertEqual(summary['printed_conditions'], 0)
        self.assertEqual(summary['omitted_conditions'], 1)
        self.assertIn('1MiB', summary['errors'][0])

    def test_export_oversized_first_condition_keeps_later_valid_condition_and_original_indices(self):
        self._check_export_continues_after_condition_error(oversized=True)

    def test_export_unreadable_first_condition_keeps_later_valid_condition_and_original_indices(self):
        self._check_export_continues_after_condition_error(oversized=False)

    def _check_export_continues_after_condition_error(self, oversized):
        bad, good = run('app', name='bad'), run('app', name='good')
        for i, value in enumerate((bad, good), 1):
            value['parameters']['inflight'] = value['comparison_parameters']['inflight'] = i
        self.add('app', [bad, good])
        original = system_report.run_evidence
        def evidence(root, plan, value, *args):
            if value['run_id'] == 'bad':
                if oversized:
                    return {'marker': 'x' * 1048576}
                raise ValueError('fixture cannot decode the first condition')
            return original(root, plan, value, *args)
        path = self.root / 'continued.jsonl'
        with mock.patch.object(system_report, 'run_evidence', side_effect=evidence):
            code, summary = export_report(self.root, path)
        self.assertEqual(code, 2)
        self.assertFalse(summary['export_complete'])
        self.assertEqual(summary['processed_conditions'], 2)
        self.assertEqual(summary['printed_conditions'], 1)
        self.assertEqual(summary['failed_conditions'], 1)
        self.assertEqual(summary['omitted_conditions'], 1)
        self.assertEqual(summary['remaining_unvisited_conditions'], 0)
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        self.assertEqual([row['event'] for row in rows],
                         ['system_scope', 'system_condition_error', 'system_condition', 'system_end'])
        self.assertEqual([row['index'] for row in rows[1:-1]], [0, 1])
        self.assertNotEqual(rows[1]['condition_id'], rows[2]['condition_id'])
        self.assertEqual(rows[2]['runs'][0]['run_id'], 'good')
        self.assertIsNone(rows[-1]['next_offset'])
        self.assertEqual(rows[-1]['remaining_conditions'], 0)

    def test_export_cli_bounded_stdout_and_refuses_paging_options(self):
        self.add('app', [run('app')])
        script = Path(__file__).resolve().parents[1] / 'system_report.py'
        base = [sys.executable, '-B', str(script), str(self.root), '--output']
        path = self.root / 'cli.jsonl'
        result = subprocess.run(base + [str(path), '--thread-limit', '1'], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 1)
        self.assertTrue(json.loads(result.stdout)['export_complete'])
        self.assertEqual(json.loads(path.read_text().splitlines()[0])['thread_limit_per_role_run'], 1)
        for flag, number in [('--offset', '1'), ('--limit', '2'), ('--max-bytes', '4096')]:
            result = subprocess.run(base + [str(self.root / 'rejected'), flag, number],
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 2)
            self.assertFalse((self.root / 'rejected').exists())


if __name__ == '__main__':
    unittest.main()
