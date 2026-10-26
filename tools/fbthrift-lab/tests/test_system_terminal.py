#!/usr/bin/env python3
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from system_terminal import print_report
from test_overview_report import run


class SystemTerminalTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / 'analysis').mkdir()
        self.plans = []

    def add(self, suite, values):
        plan = 'v2-' + suite
        self.plans.append({'id': plan, 'suite': suite, 'selected': True})
        (self.root / 'analysis' / (plan + '.json')).write_text(json.dumps({'schema_version': 1, 'runs': values}))
        (self.root / 'workflow-index.json').write_text(json.dumps({'schema_version': 1, 'plans': self.plans}))

    def report(self, **kwargs):
        lines = []
        code = print_report(self.root, output=lines.append, **kwargs)
        return code, [json.loads(line) for line in lines], '\n'.join(lines) + '\n'

    @staticmethod
    def named(rows, event):
        columns = rows[0]['columns'][event]
        return [(row, dict(zip(columns, row['v']))) for row in rows if row['event'] == event]

    def test_78_conditions_page_without_repetition_and_keep_all_three_layers(self):
        for suite, layer in [('diagnostic-control', 'baseline'), ('app', 'app'), ('perf-stat', 'perf-stat')]:
            values = []
            for i in range(78):
                value = run(layer, name=str(i))
                value['parameters']['inflight'] = value['comparison_parameters']['inflight'] = i + 1
                values.append(value)
            self.add(suite, values)
        seen, offset, pages = [], 0, 0
        while offset is not None:
            code, rows, text = self.report(offset=offset)
            self.assertEqual(code, 0)
            self.assertLessEqual(len(text.encode()), 32768)
            conditions = [row for row in rows if row['event'] == 'condition']
            self.assertGreater(len(conditions), 0)
            self.assertLessEqual(len(conditions), 8)
            for condition in conditions:
                seen.append(condition['c'])
                runs = [row for row in rows if row['event'] == 'run' and row['c'] == condition['c']]
                self.assertEqual({r['v'][0] for r in runs}, {'v2-diagnostic-control', 'v2-app', 'v2-perf-stat'})
            offset = rows[-1]['next_offset']
            pages += 1
        self.assertEqual(seen, list(range(78)))
        self.assertGreaterEqual(pages, 10)

    def test_idle_timer_candidate_has_distinct_readable_condition_and_rpc(self):
        values = []
        for maximum, qps in ((1000000, 75), (10000, 90)):
            value = run('baseline', name=str(maximum), qps=qps, transport='urma')
            for field in ('parameters', 'comparison_parameters'):
                value[field].update(poll_mode='adaptive', idle_fallback='timer',
                                    idle_poll_min_ns=10000, idle_poll_max_ns=maximum)
            values.append(value)
        self.add('diagnostic-control', values)
        code, rows, _ = self.report(section='cpu', limit=8)
        self.assertEqual(code, 0)
        conditions = self.named(rows, 'condition')
        self.assertEqual(len(conditions), 2)
        actual = {}
        for row, condition in conditions:
            self.assertEqual(condition['idle_poll_min_ns'], 10000)
            self.assertEqual(condition['poll_mode'], 'adaptive')
            rpc = next(v for r, v in self.named(rows, 'rpc') if r['c'] == row['c'])
            actual[condition['idle_poll_max_ns']] = rpc['success']
        self.assertEqual(actual, {1000000: 75, 10000: 90})

    def test_shared_timer_conditions_and_owned_counters_survive_terminal_print(self):
        values = []
        names = ('poll_timer_settime_calls', 'poll_timer_disarm_calls', 'poll_timer_read_calls',
                 'poll_timer_read_events', 'poll_timer_stale_wakeups', 'poll_timer_dispatches',
                 'poll_timer_due_continuations', 'poll_timer_dispatch_clock_reuses')
        for enabled, qps in ((0, 75), (1, 90)):
            value = run('baseline', name=str(enabled), qps=qps, transport='urma')
            for field in ('parameters', 'comparison_parameters'):
                value[field].update(poll_mode='adaptive', idle_fallback='timer',
                    idle_poll_min_ns=10000, idle_poll_max_ns=10000, shared_poll_timer=enabled)
            # Shared owner and member contribute their own operations, not a
            # copied cumulative owner counter. Missing data remains missing.
            value['roles']['client']['application_profiles'] = {'transport': [
                {'raw_summary': {k: 7 for k in names}},
                {'raw_summary': {k: 3 for k in names}}, {'raw_summary': {}}]}
            values.append(value)
        self.add('diagnostic-control', values)
        code, rows, _ = self.report(section='transport', limit=8)
        self.assertEqual(code, 0)
        conditions = self.named(rows, 'condition')
        self.assertEqual({v['shared_poll_timer'] for _, v in conditions}, {0, 1})
        for row, counters in self.named(rows, 'transport'):
            if row['side'] != 'client':
                continue
            contributors = dict(zip(rows[0]['columns']['transport'], row['n']))
            for name in names:
                self.assertEqual(counters[name], 10)
                self.assertEqual(contributors[name], 2)

    def test_legacy_timer_summary_does_not_invent_continuations(self):
        value = run('baseline', transport='urma')
        value['roles']['client']['application_profiles'] = {'transport': [
            {'raw_summary': {'poll_timer_dispatches': 41, 'poll_timer_read_events': 41}},
            {'raw_summary': {'poll_timer_dispatches': 9}}]}
        value['roles']['server'] = {'application_profiles': {'transport': [
            {'raw_summary': {'poll_timer_due_continuations': 0}}]}}
        self.add('diagnostic-control', [value])
        code, rows, _ = self.report(section='transport')
        self.assertEqual(code, 0)
        column = rows[0]['columns']['transport'].index('poll_timer_due_continuations')
        client_row, client = next((r, v) for r, v in self.named(rows, 'transport') if r['side'] == 'client')
        server_row, server = next((r, v) for r, v in self.named(rows, 'transport') if r['side'] == 'server')
        self.assertEqual(client['poll_timer_dispatches'], 50)
        self.assertIsNone(client['poll_timer_due_continuations'])
        self.assertIsNone(client_row['n'][column])
        self.assertIsNone(client['poll_timer_dispatch_clock_reuses'])
        self.assertEqual(server['poll_timer_due_continuations'], 0)
        self.assertEqual(server_row['n'][column], 1)
        self.assertIn('userspace continuation batches', rows[0]['scope'])

    def test_cpu_pmu_original_root_and_reported_counts_units_windows_unchanged(self):
        value = run('perf-stat')
        value['roles']['client']['summaries'][0].update(
            resource_window={'status': 'valid', 'user_cpu_ns': 300, 'system_cpu_ns': 400,
                             'cpu_seconds_per_successful_rpc': .007, 'begin_offset_from_application_window_ns': -9},
            success_latency={'status': 'valid', 'count': 10, 'mean_ns': 100, 'p99_ns': 1000})
        value['roles']['client']['summaries'][0]['window']['successful_rpc_per_second'] = 100
        value['roles']['client']['summaries'][0]['window'].update(
            begin_ns=200, end_ns=1000000200, error=2, timeout=3, cancelled=4)
        value['roles']['client']['summaries'][0]['cohort'] = {
            'attempt': 121, 'success': 112, 'error': 2, 'timeout': 3, 'cancelled': 4, 'drain_ns': 50}
        value['roles']['client']['summaries'][0]['arrival'] = {
            'load_model': 'open_loop', 'scheduled': 123, 'dropped_inflight': 2, 'dropped_generator_late': 0}
        value['application_window_cpu_bounds'] = {'server': [{'status': 'not_computed', 'reason': 'different clock domains'}]}
        value['processes'] = {'server': {'status': 'valid', 'average_cpu_cores': 1.5, 'rss_peak_sampled_bytes': 4096}}
        self.add('perf-stat', [value])
        originals = self.root / 'original'
        for side in ('server', 'client'):
            path = originals / 'results/v2-perf-stat/case' / side / (side + '.perf-stat.txt')
            path.parent.mkdir(parents=True)
            path.write_text('100;;cycles;1000;50;;\n250;;instructions;1000;50;;\n3.5;msec;task-clock;1000;100;;\n')
        code, rows, _ = self.report(artifact_root=originals)
        self.assertEqual(code, 0)
        pmu = self.named(rows, 'pmu')
        self.assertEqual(len(pmu), 6)
        self.assertEqual(pmu[0][1]['count_as_reported'], 100)
        self.assertEqual(pmu[0][1]['running_percent'], 50)
        self.assertEqual(pmu[0][1]['event_runtime_ns'], 1000)
        self.assertEqual(pmu[2][1]['unit'], 'msec')
        self.assertEqual(self.named(rows, 'pmu_status')[0][1]['instructions_per_cycle_reported_ratio'], 2.5)
        resource = self.named(rows, 'resource')[0][1]
        self.assertEqual(resource['cpu_seconds_per_successful_rpc'], .007)
        self.assertEqual(resource['begin_offset_from_application_window_ns'], -9)
        self.assertIsNone(self.named(rows, 'cpu_bounds')[0][1]['cpu_seconds_per_successful_rpc_lower'])
        self.assertEqual(self.named(rows, 'cpu_bounds')[0][1]['reason'], 'different clock domains')
        self.assertEqual(self.named(rows, 'rpc')[0][1]['p99_ns'], 1000)
        self.assertEqual(self.named(rows, 'rpc')[0][1]['successful_rpc_per_second'], 100)
        self.assertEqual(self.named(rows, 'rpc')[0][1]['success'], 100)
        self.assertEqual(self.named(rows, 'rpc')[0][1]['begin_ns'], 200)
        self.assertEqual(self.named(rows, 'rpc')[0][1]['error'], 2)
        self.assertEqual(self.named(rows, 'rpc')[0][1]['timeout'], 3)
        self.assertEqual(self.named(rows, 'cohort')[0][1]['success'], 112)
        self.assertEqual(self.named(rows, 'cohort')[0][1]['drain_ns'], 50)
        self.assertEqual(self.named(rows, 'arrival')[0][1]['dropped_inflight'], 2)

    def test_missing_values_are_null_and_missing_raw_is_explicit(self):
        self.add('perf-stat', [run('perf-stat')])
        code, rows, text = self.report()
        self.assertEqual(code, 0)
        self.assertEqual(len(self.named(rows, 'pmu')), 0)
        for _, row in self.named(rows, 'pmu_status'):
            self.assertEqual(row['status'], 'missing')
            self.assertIsNone(row['instructions_per_cycle_reported_ratio'])
        for _, row in self.named(rows, 'proc'):
            self.assertIsNone(row['average_cpu_cores'])
            self.assertIsNone(row['rss_peak_sampled_bytes'])
        self.assertNotIn('cpu_percent', text)

    def test_app_stage_values_coverage_and_populations_remain_separate(self):
        value = run('app')
        hist = {'status': 'valid', 'count': 3, 'mean_ns': 123, 'p99_ns': 456}
        value['roles']['server'] = {'application_profiles': {
            'processor': [{'stages': {'decode': hist}, 'raw_summary': {'records_dropped': 2}}],
            'executor': [{'wait': hist, 'run_wall': hist, 'raw_summary': {'tasks_processed': 9}}],
            'eventbase': [{'busy_wall': hist, 'idle_wall': hist, 'input_resolution_ns': 1000}]}}
        self.add('app', [value])
        code, rows, _ = self.report(section='app')
        self.assertEqual(code, 0)
        stages = [row for _, row in self.named(rows, 'app_stage')]
        self.assertEqual({row['stage'] for row in stages}, {'decode', 'wait', 'run_wall', 'busy_wall', 'idle_wall'})
        self.assertTrue(all(row['count'] == 3 and row['mean_ns'] == 123 and row['p99_ns'] == 456 for row in stages))
        coverage = [r for r in rows if r['event'] == 'app_coverage']
        self.assertTrue(any(r['fields'].get('records_dropped') == 2 for r in coverage))
        self.assertEqual(self.named(rows, 'app_resolution')[0][1]['input_resolution_ns'], 1000)

    def test_threads_preserve_identity_order_and_omissions(self):
        value = run('app')
        value['processes'] = {'server': {'threads': {
            '40:100': {'start_ticks': 100, 'comm': 'ThriftIO0', 'user_cpu_seconds': 1, 'system_cpu_seconds': 2,
                       'runqueue_wait_ns': 7, 'voluntary_ctxt_switches': 11},
            '40:200': {'start_ticks': 200, 'comm': 'reused', 'user_cpu_seconds': 4, 'system_cpu_seconds': 1},
            '50:100': {'start_ticks': 100, 'comm': 'missing', 'user_cpu_seconds': 90}}}}
        self.add('app', [value])
        code, rows, _ = self.report(section='threads', thread_limit=2)
        self.assertEqual(code, 0)
        threads = [row for _, row in self.named(rows, 'thread')]
        self.assertEqual([r['identity'] for r in threads], ['40:200', '40:100'])
        self.assertEqual(threads[1]['runqueue_wait_ns'], 7)
        self.assertEqual(threads[1]['voluntary_ctxt_switches'], 11)
        self.assertEqual(rows[-1]['omissions']['threads'], 1)

    def test_transport_counter_populations_not_zero_filled_or_rpc_normalized(self):
        value = run('app')
        value['roles']['server'] = {'application_profiles': {'transport': [
            {'raw_summary': {'send_wrs': 10, 'receive_cqes': 9, 'poll_policy': {'poll_calls': 14}}},
            {'raw_summary': {'send_wrs': 2, 'copied_tx_bytes': 0}}]}}
        self.add('app', [value])
        code, rows, _ = self.report(section='transport')
        self.assertEqual(code, 0)
        row, values = next((r, v) for r, v in self.named(rows, 'transport') if r['side'] == 'server')
        columns = rows[0]['columns']['transport']
        self.assertEqual(values['send_wrs'], 12)
        self.assertEqual(row['n'][columns.index('send_wrs')], 2)
        self.assertEqual(values['copied_tx_bytes'], 0)
        self.assertIsNone(values['write_errors'])
        self.assertIsNone(values['poll_calls'])

    def test_budget_is_atomic_and_exact_offset_retries_unprinted_condition(self):
        values = []
        for i in range(3):
            value = run('app', name=str(i))
            value['parameters']['inflight'] = value['comparison_parameters']['inflight'] = i + 1
            values.append(value)
        self.add('app', values)
        _, one, one_text = self.report(limit=1)
        budget = max(4096, len(one_text.encode()) + 500)
        _, rows, text = self.report(max_bytes=budget)
        self.assertLessEqual(len(text.encode()), budget)
        printed = rows[-1]['printed_conditions']
        self.assertLess(printed, 3)
        self.assertEqual(rows[-1]['next_offset'], printed)
        self.assertEqual([r['c'] for r in rows if r['event'] == 'condition'], list(range(printed)))
        _, rest, _ = self.report(offset=printed)
        self.assertEqual(next(r['c'] for r in rest if r['event'] == 'condition'), printed)

    def test_bad_condition_and_missing_analysis_expose_errors_without_skip(self):
        value = run('app')
        value['processes'] = {'server': {'threads': {'bad': None}}}
        self.add('app', [value])
        code, rows, _ = self.report(section='threads')
        self.assertEqual(code, 2)
        self.assertEqual(rows[-1]['next_offset'], 0)
        self.assertEqual(rows[-1]['printed_conditions'], 0)
        self.assertEqual(rows[-1]['stop_reason'], 'condition_read_error')
        self.assertEqual([r['event'] for r in rows], ['scope', 'end'])
        (self.root / 'analysis/v2-app.json').unlink()
        code, rows, _ = self.report()
        self.assertEqual(code, 2)
        self.assertGreater(rows[-1]['error_count'], 0)

    def test_cli_default_and_reads_only_without_creating_files(self):
        self.add('app', [run('app')])
        before = {str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        script = Path(__file__).resolve().parents[1] / 'system_terminal.py'
        result = subprocess.run([sys.executable, '-B', str(script), str(self.root), '--limit', '1'],
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(rows[0]['section'], 'cpu')
        self.assertEqual(rows[-1]['printed_conditions'], 1)
        self.assertEqual(before, {str(p.relative_to(self.root)): p.read_bytes()
                                  for p in self.root.rglob('*') if p.is_file()})


if __name__ == '__main__':
    unittest.main()
