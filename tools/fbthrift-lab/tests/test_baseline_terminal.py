#!/usr/bin/env python3
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import baseline_terminal as baseline
from test_overview_report import run


class BaselineTerminalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'analysis').mkdir()
        self.plan = 'focus-diagnostic-control'

    def sample(self, name='case', transport='urma', payload=64, mode='send'):
        value = run(name=name, transport=transport)
        for p in ('parameters', 'comparison_parameters'):
            value[p].update(payload_bytes=payload, transfer_mode=mode, poll_mode='adaptive',
                            idle_fallback='timer', shared_poll_timer=1,
                            idle_poll_min_ns=10000, idle_poll_max_ns=10000)
        summary = value['roles']['client']['summaries'][0]
        summary['window'].update(begin_ns=100, end_ns=1000000100, error=0, timeout=0, cancelled=0)
        summary['success_latency'] = {'status': 'valid', 'count': 100, 'mean_ns': 1200, 'p99_ns': 2000, 'max_ns': 3000}
        summary['cohort'] = {'drain_ns': 17}
        summary['resource_window'] = {'status': 'valid', 'normalization_status': 'approximate_window',
            'user_cpu_ns': 300000, 'system_cpu_ns': 200000, 'voluntary_context_switches': 7,
            'involuntary_context_switches': 1, 'minor_faults': 2, 'major_faults': 0,
            'begin_monotonic_ns': 105, 'begin_read_end_ns': 106, 'end_monotonic_ns': 1000000107,
            'end_read_end_ns': 1000000108, 'begin_offset_from_application_window_ns': 5,
            'end_offset_from_application_window_ns': 7}
        for side in baseline.SIDES:
            counters = {key: 0 for key in baseline.METRICS}
            counters.update(post_calls=10, send_wrs=100, send_cqes=10, poll_calls=1000, empty_polls=990,
                            poll_timer_settime_calls=20, poll_timer_read_events=20,
                            poll_timer_due_continuations=2, poll_timer_dispatches=40)
            value['roles'].setdefault(side, {})['application_profiles'] = {'transport': [
                {'raw_summary': {'available': True, **counters}}]}
        value['effective_plan'] = {'hosts': {side: {'artifact_root': '/saved/' + side} for side in baseline.SIDES},
            **{side: {'host': side, 'cpu_set': '0-3', 'numa_node': 0,
                'env': {'SECRET': 'DO_NOT_PRINT_CONTRACT_ENV'},
                'argv': ['/test/bin/' + side, '--io_threads=1', '--cpu_threads=4',
                         '--urma_poll_mode={poll_mode}', '--urma_idle_fallback={idle_fallback}',
                         '--urma_shared_poll_timer={shared_poll_timer}', '--urma_batch_size=16',
                         '--urma_signal_every=16', '--output={artifact_dir}/' + side]}
                for side in baseline.SIDES}}
        return value

    def write(self, values, change_identity=None):
        entry = {'id': self.plan, 'suite': 'diagnostic-control', 'selected': True, 'status': 'passed',
                 'analysis_status': 'written', 'process_pair_runs': len(values),
                 'result_relative': 'saved/control'}
        (self.root / 'workflow-index.json').write_text(json.dumps({'schema_version': 1, 'status': 'completed', 'plans': [entry]}))
        (self.root / 'analysis' / (self.plan + '.json')).write_text(json.dumps({'schema_version': 1, 'runs': values}))
        for value in values:
            folder = self.root / 'saved/control' / value['run_id']
            folder.mkdir(parents=True, exist_ok=True)
            original = {key: value[key] for key in ('run_id', 'status', 'parameters', 'effective_plan',
                        'error', 'failure_stage', 'transport_validation', 'urma_feature_validation') if key in value}
            (folder / 'run.json').write_text(json.dumps(original))
            for side in baseline.SIDES:
                sha = 'a' * 64 if side == 'client' else 'b' * 64
                if change_identity == value['run_id'] and side == 'client':
                    sha = 'c' * 64
                metadata = {'hostname': side, 'kernel': 'kernel', 'machine': 'aarch64',
                    'binaries': {'/private/path/program': {'status': 'valid', 'sha256': sha}},
                    'repositories': {'/private/repository': {'head': {'status': 'valid', 'stdout': 'd' * 40},
                        'status': {'status': 'valid', 'stdout': ' M PRIVATE_FILE\n'},
                        'diff_sha256': {'status': 'valid', 'sha256': 'e' * 64}}},
                    'env': {'SECRET': 'do not print'}, 'files': {'/arbitrary': {'text': 'PRIVATE_CONTENT'}}}
                (folder / (side + '-host.json')).write_text(json.dumps({'metadata': metadata}))

    def report(self, **kwargs):
        lines = []
        code = baseline.print_report(self.root, output=lines.append, **kwargs)
        return code, [json.loads(line) for line in lines], '\n'.join(lines) + '\n'

    def test_instrumented_suite_prints_saved_metrics_without_becoming_control(self):
        self.plan = 'tuning-tcp-tx-pool-perf-record'
        values = []
        for slots in (0, 16):
            value = self.sample(name='pool-' + str(slots), transport='tcp', payload=65536)
            value['parameters'].update(tcp_tx_pool_slots=slots, tcp_tx_pool_bytes=131072 if slots else 0)
            value['comparison_parameters'].update(value['parameters'])
            value['effective_plan']['profile'] = {'mode': 'perf-record', 'frequency': 99}
            value['comparison_parameters']['measurement_profile']['layer'] = 'perf-record'
            value['comparison_parameters']['measurement_profile']['profile'] = {'mode': 'perf-record'}
            values.append(value)
        self.write(values)
        path = self.root / 'workflow-index.json'
        workflow = json.loads(path.read_text())
        workflow['plans'][0]['suite'] = 'perf-record'
        path.write_text(json.dumps(workflow))
        before = {str(p): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        code, rows, _ = self.report(max_bytes=65536)
        self.assertEqual(code, 2)
        self.assertEqual(rows[-1]['printed_runs'], 0)
        code, rows, text = self.report(suite='perf-record', max_bytes=65536)
        self.assertEqual(code, 0)
        self.assertEqual(rows[-1]['printed_runs'], 2)
        self.assertTrue(rows[-1]['complete'])
        self.assertEqual(rows[0]['selected_suite'], 'perf-record')
        self.assertIn('not an uninstrumented', rows[0]['measurement_scope'])
        conditions = [r for r in rows if r['event'] == 'condition']
        self.assertEqual({r['measurement_profile']['layer'] for r in conditions}, {'perf-record'})
        self.assertEqual({r['parameters']['tcp_tx_pool_slots'] for r in conditions}, {0, 16})
        self.assertEqual(before, {str(p): p.read_bytes() for p in self.root.rglob('*') if p.is_file()})
        self.assertLessEqual(len(text.encode()), 65536)

    def test_suite_mismatch_is_reported_and_not_eligible_for_summary(self):
        value = self.sample()
        value['effective_plan']['profile'] = {'mode': 'perf-record'}
        self.write([value])
        code, rows, _ = self.report()
        self.assertEqual(code, 2)
        self.assertIn('saved_profile_mode_does_not_match_selected_suite',
                      next(r for r in rows if r['event'] == 'run')['issues'])
        self.assertEqual(next(r for r in rows if r['event'] == 'summary')['eligible_runs'], 0)

    def test_actual_accepted_batching_counters_and_histograms_preserve_coverage(self):
        raw = {'available': True, 'accepted_batch_wrs': 12, 'accepted_batch_posts': 3,
               'accepted_write_parts': 8, 'accepted_write_operations': 2,
               'send_wrs': 99, 'post_calls': 20, 'send_gather_parts': 8,
               'gathered_send_wrs': 2, 'gathered_send_parts': 6, 'gathered_send_bytes': 384,
               'batch_histogram_upper_bounds': [1, 2, 4, 8, 16, 32, None],
               'write_parts_histogram': [0, 0, 2, 0, 0, 0, 0],
               'accepted_post_wrs_histogram': [0, 0, 3, 0, 0, 0, 0]}
        role = {'application_profiles': {'transport': [{'raw_summary': dict(raw)}, {'raw_summary': dict(raw)}]}}
        batch = baseline.transport_values(role, True)['batching']
        self.assertEqual(batch['accepted_WR_per_post'], 4)
        self.assertEqual(batch['parts_per_accepted_write'], 4)
        self.assertEqual(batch['accepted_post_wrs_histogram']['sum'], [0, 0, 6, 0, 0, 0, 0])
        self.assertEqual(batch['accepted_post_wrs_histogram']['status'], 'complete')
        self.assertEqual(batch['counters']['gathered_send_parts'], {'sum': 12, 'records': 2})
        self.assertEqual(batch['send_gather_parts'], {'8': 2})
        del role['application_profiles']['transport'][1]['raw_summary']['accepted_batch_posts']
        del role['application_profiles']['transport'][1]['raw_summary']['accepted_post_wrs_histogram']
        partial = baseline.transport_values(role, True)['batching']
        self.assertIsNone(partial['accepted_WR_per_post'])
        self.assertEqual(partial['accepted_post_wrs_histogram']['status'], 'missing_or_partial')
        self.assertEqual(partial['accepted_post_wrs_histogram']['records'], 1)
        old = {'application_profiles': {'transport': [{'raw_summary': {'available': True, 'send_wrs': 99, 'post_calls': 20}}]}}
        self.assertNotIn('batching', baseline.transport_values(old, True))

    def test_rx_yield_prints_actual_coverage_without_inventing_legacy_zeros(self):
        records = [{'yield_after_rx': True, 'rx_progress_yields': 3},
                   {'yield_after_rx': True, 'rx_progress_yields': 0}]
        role = {'application_profiles': {'transport': [{'raw_summary': r} for r in records]}}
        actual = baseline.transport_values(role, True)['rx_yield']
        self.assertEqual(actual['yield_after_rx'], {'true': 2})
        self.assertEqual(actual['rx_progress_yields'], {'sum': 3, 'records': 2})
        self.assertEqual(actual['status'], 'complete')
        self.assertTrue(actual['mechanism_observed'])
        records[0]['rx_progress_yields'] = 0
        self.assertFalse(baseline.transport_values(role, True)['rx_yield']['mechanism_observed'])
        records[0]['yield_after_rx'], records[1]['yield_after_rx'] = 0, 1
        integers = baseline.transport_values(role, True)['rx_yield']
        self.assertEqual(integers['status'], 'complete')
        self.assertEqual(integers['yield_after_rx'], {'false': 1, 'true': 1})
        for invalid in (0.0, '1', 2, None):
            records[0]['yield_after_rx'] = invalid
            self.assertEqual(baseline.transport_values(role, True)['rx_yield']['status'], 'missing_or_partial')
        records[0]['yield_after_rx'] = False
        del records[0]['rx_progress_yields']
        partial = baseline.transport_values(role, True)['rx_yield']
        self.assertEqual(partial['status'], 'missing_or_partial')
        self.assertIsNone(partial['mechanism_observed'])
        records[0]['rx_progress_yields'] = True
        self.assertEqual(baseline.transport_values(role, True)['rx_yield']['rx_progress_yields']['records'], 1)
        for record in records:
            record.clear()
        self.assertNotIn('rx_yield', baseline.transport_values(role, True))

    def test_different_profile_settings_never_become_repeats(self):
        values = [self.sample(name=str(hz), transport='tcp') for hz in (99, 199)]
        for hz, value in zip((99, 199), values):
            value['effective_plan']['profile'] = {'mode': 'perf-record', 'frequency': hz}
            value['comparison_parameters']['measurement_profile']['layer'] = 'perf-record'
            value['comparison_parameters']['measurement_profile']['profile'] = {'mode': 'perf-record', 'frequency': hz}
        self.write(values)
        path = self.root / 'workflow-index.json'
        workflow = json.loads(path.read_text())
        workflow['plans'][0]['suite'] = 'perf-record'
        path.write_text(json.dumps(workflow))
        code, rows, _ = self.report(suite='perf-record')
        self.assertEqual(code, 0)
        self.assertEqual(rows[-1]['conditions'], 2)
        self.assertTrue(all(r['runs'] == 1 for r in rows if r['event'] == 'summary'))

    def test_16_conditions_48_runs_fit_100KiB_with_all_ids_and_no_source_writes(self):
        from analyze import measurement_signature
        from focused_workflow import select
        from test_v2_plans import fixture
        from v2_plans import generate
        plan = generate(fixture(), 'terminal-size', diagnostic_points='overview')['diagnostic-control']
        values = []
        for i, case in enumerate(select(plan, ['hotpath', 'large'])):
            for repeat in range(3):
                value = self.sample(name=f'{i*3+repeat:04}-0123456789', transport=case['transport'],
                                    payload=case['payload_bytes'], mode=case['transfer_mode'])
                memory = value['comparison_parameters'].get('observed_arena_memory')
                value['parameters'] = dict(case)
                value['effective_plan'] = copy.deepcopy(plan)
                value['comparison_parameters'] = {**case, 'measurement_profile': measurement_signature(
                    {'parameters': case, 'effective_plan': plan})}
                if memory:
                    value['comparison_parameters']['observed_arena_memory'] = memory
                values.append(value)
        self.write(values)
        before = {str(p): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        code, rows, text = self.report()
        self.assertEqual(code, 0)
        self.assertLess(len(text.encode()), 102400)
        self.assertEqual(rows[-1]['conditions'], 16)
        self.assertEqual(rows[-1]['printed_runs'], 48)
        self.assertEqual(rows[-1]['omitted_records'], 0)
        self.assertEqual({r['run_id'] for r in rows if r['event'] == 'run'}, {r['run_id'] for r in values})
        self.assertEqual(len([r for r in rows if r['event'] == 'identity']), 2)
        self.assertEqual(len([r for r in rows if r['event'] == 'contract']), 16)
        self.assertTrue(all(r['contract_status'] == 'available' for r in rows if r['event'] == 'condition'))
        self.assertTrue(all(r['eligible_runs'] == 3 for r in rows if r['event'] == 'summary'))
        self.assertEqual(before, {str(p): p.read_bytes() for p in self.root.rglob('*') if p.is_file()})
        self.assertNotIn('SECRET', text)
        self.assertNotIn('PRIVATE_FILE', text)
        self.assertNotIn('PRIVATE_CONTENT', text)

    def test_new_actual_batch_policy_and_tcp_pool_keep_missing_distinct_from_zero(self):
        role = {'application_profiles': {'transport': [{'raw_summary': {'callback_batch_writes': True, 'callback_batched_writes': 4}}, {'raw_summary': {}}]}}
        observed = baseline.transport_values(role, True)
        self.assertEqual(observed['callback_batch_writes'], {'true': 1, 'missing': 1})
        self.assertIn('callback_batched_writes', observed['missing_or_partial'])
        self.assertEqual(baseline.tcp_pool_values({}), {'status': 'not_reported'})
        pool = baseline.tcp_pool_values({'raw_summary': {'tcp_tx_pool': {'status': 'available', 'enabled': True, 'misses': 0, 'live_slots': 0, 'private': 'secret'}}})
        self.assertEqual(pool['misses'], 0)
        self.assertIsNone(pool['retained_data_bytes'])
        self.assertNotIn('private', pool)
        value = self.sample(transport='tcp')
        value['parameters']['tcp_tx_pool_slots'] = 16
        value['roles']['client']['summaries'][0]['raw_summary'] = {'tcp_tx_pool': {'enabled': True, 'status': 'available', 'misses': 0}}
        self.write([value])
        code, rows, text = self.report()
        self.assertEqual(code, 0)
        self.assertTrue(next(r for r in rows if r['event'] == 'run')['tcp_tx_pool'][0]['enabled'])

    def assert_complete_blocks(self, rows):
        conditions = [r for r in rows if r['event'] == 'condition']
        for condition in conditions:
            block = [r for r in rows if r.get('c') == condition['c']]
            self.assertEqual([r['event'] for r in block],
                             ['condition'] + ['run'] * condition['runs'] + ['summary'])
        self.assertEqual(sum(c['runs'] for c in conditions), rows[-1]['printed_runs'])

    def test_subset_keeps_full_order_and_only_required_references(self):
        values = [self.sample(str(c) + '-' + str(r), payload=c + 1) for c in range(4) for r in range(3)]
        values[-1]['effective_plan']['client']['argv'][1] = '--io_threads=2'
        self.write(values, change_identity=values[-1]['run_id'])
        before = {str(p): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        code, all_rows, _ = self.report()
        self.assertEqual(code, 0)
        all_conditions = [r for r in all_rows if r['event'] == 'condition']
        selected_ids = [1, len(all_conditions) - 1]
        code, rows, text = self.report(condition_ids=[*selected_ids, 1], max_bytes=32768)
        self.assertEqual(code, 0)
        selected = [r for r in rows if r['event'] == 'condition']
        self.assertEqual(selected, [all_conditions[c] for c in selected_ids])
        self.assertEqual({r['id'] for r in rows if r['event'] == 'identity'},
                         {v for c in selected for v in c['identities'].values()})
        self.assertEqual({r['id'] for r in rows if r['event'] == 'contract'},
                         {c['contract'] for c in selected})
        end = rows[-1]
        self.assertEqual((end['conditions'], end['runs']), (5, 12))
        self.assertEqual((end['selected_conditions'], end['selected_runs']),
                         (2, sum(c['runs'] for c in selected)))
        self.assertEqual(end['population_unprinted_runs'], 12 - end['printed_runs'])
        self.assertEqual((end['remaining_conditions'], end['remaining_runs']), (0, 0))
        self.assertIsNone(end['next_condition'])
        self.assertTrue(end['complete'])
        self.assertTrue(end['selection_complete'])
        self.assertFalse(end['whole_population_printed'])
        self.assertEqual(rows[0]['selection']['condition_ids'], selected_ids)
        self.assertLess(len(text.encode()), 32768)
        self.assert_complete_blocks(rows)
        self.assertEqual(before, {str(p): p.read_bytes() for p in self.root.rglob('*') if p.is_file()})

    def test_long_identity_budget_is_atomic_and_start_condition_resumes(self):
        values = [self.sample(str(c) + '-' + str(r), payload=c + 1) for c in range(16) for r in range(3)]
        self.write(values)
        # Real hosts can identify multiple long-named binaries and libraries. This
        # synthetic fixture deliberately exceeds100KiB without changing defaults.
        for path in self.root.glob('saved/control/*/*-host.json'):
            host = json.loads(path.read_text())
            host['metadata']['binaries'].update({
                '/install/bin/' + str(i) + '-' + 'long-binary-name-' * 12:
                    {'status': 'valid', 'sha256': 'f' * 64} for i in range(80)})
            path.write_text(json.dumps(host))
        before = {str(p): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        code, first, text = self.report()
        self.assertEqual(code, 2)
        self.assertLessEqual(len(text.encode()), 102400)
        self.assertGreater(first[-1]['printed_conditions'], 0)
        self.assertGreater(first[-1]['remaining_conditions'], 0)
        self.assert_complete_blocks(first)
        cursor = first[-1]['next_condition']
        code, rest, _ = self.report(start_condition=cursor)
        self.assertEqual(code, 0)
        self.assert_complete_blocks(rest)
        self.assertEqual(rest[-1]['selection_mode'], 'from_condition')
        self.assertEqual(rest[-1]['selected_conditions'], 16 - cursor)
        self.assertEqual(first[-1]['printed_runs'] + rest[-1]['printed_runs'], 48)
        self.assertEqual([r['c'] for r in first + rest if r['event'] == 'condition'], list(range(16)))
        self.assertFalse(rest[-1]['whole_population_printed'])
        self.assertTrue(rest[-1]['selection_complete'])
        self.assertEqual(before, {str(p): p.read_bytes() for p in self.root.rglob('*') if p.is_file()})

    def test_real_1030_prefix_atomic_budget_and_unknown_tail_fixture(self):
        log = Path(__file__).resolve().parents[3] / 'tmp_log/20261026/1030-002'
        if not log.is_file():
            self.skipTest('private terminal evidence is not distributed with the repository')
        recorded = []
        for line in log.read_text().splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            if row.get('event') == 'scope' and 'contract_flags' in row.get('columns', {}):
                recorded = [row]
            elif recorded and row.get('event') in ('identity', 'contract', 'condition', 'run', 'summary', 'baseline_end'):
                recorded.append(row)
                if row['event'] == 'baseline_end':
                    break
        old_end = recorded.pop()
        self.assertEqual((old_end['conditions'], old_end['runs'], old_end['printed_runs']), (16, 48, 45))
        self.assertEqual(recorded[-1]['event'], 'condition')
        self.assertEqual(recorded[-1]['c'], 15)
        self.assertGreater(sum(len(baseline.encoded_row(r).encode()) + 1 for r in recorded), 99000)
        # The three unprinted measurements are unavailable. Add only synthetic
        # shape/length placeholders, with no latency/CPU/transport observations.
        # Their IDs deliberately cannot be confused with the actual missing IDs.
        reference_run = next(r for r in recorded if r['event'] == 'run' and r['c'] == 14)
        target_size = len(baseline.encoded_row(reference_run).encode())
        for i in range(3):
            row = {'event': 'run', 'c': 15, 'run_id': 'fixture-unprinted-' + str(i),
                   'status': ['unknown'] * 4, 'windows': [], 'transport': {}, 'fixture_padding': ''}
            row['fixture_padding'] = 'x' * max(0, target_size - len(baseline.encoded_row(row).encode()))
            recorded.append(row)
        recorded.append({'event': 'summary', 'c': 15, 'runs': 3, 'eligible_runs': 0,
                         'v': [[None, None, None, 0] for _ in baseline.SUMMARY],
                         'missing_metric_counts': [0] * len(baseline.SUMMARY)})
        original = copy.deepcopy(recorded)
        with mock.patch.object(baseline, 'build_rows', return_value=(recorded, [], 16, 48)):
            code, first, text = self.report()
            self.assertEqual(code, 2)
            self.assertLessEqual(len(text.encode()), 102400)
            self.assertEqual((first[-1]['printed_conditions'], first[-1]['printed_runs']), (15, 45))
            self.assertEqual(first[-1]['next_condition'], 15)
            self.assert_complete_blocks(first)
            code, last, text = self.report(condition_ids=[15], max_bytes=32768)
            self.assertEqual(code, 0)
            self.assertLess(len(text.encode()), 16384)
            self.assertEqual((last[-1]['selected_conditions'], last[-1]['selected_runs']), (1, 3))
            self.assertEqual((last[-1]['conditions'], last[-1]['runs']), (16, 48))
            self.assertFalse(last[-1]['whole_population_printed'])
            self.assertEqual(len([r for r in last if r['event'] == 'contract']), 1)
            self.assertEqual(len([r for r in last if r['event'] == 'identity']), 2)
            self.assertTrue(all(r['windows'] == [] for r in last if r['event'] == 'run'))
            self.assert_complete_blocks(last)
        self.assertEqual(recorded, original)

    def test_selected_condition_preserves_population_errors_and_failed_details(self):
        values = [self.sample('bad', payload=1), self.sample('missing', payload=2)]
        values[0].update(status='failed', failure_stage='profile_decode', error='saved failure')
        self.write(values)
        (self.root / 'saved/control/missing/client-host.json').unlink()
        _, all_rows, _ = self.report()
        selected = next(r['c'] for r in all_rows if r.get('run_id') == 'bad')
        code, rows, _ = self.report(condition_ids=[selected])
        self.assertEqual(code, 2)  # Unselected source validation must not disappear.
        self.assertTrue(rows[-1]['selection_complete'])
        self.assertFalse(rows[-1]['complete'])
        self.assertGreater(rows[-1]['population_error_count'], 0)
        bad = next(r for r in rows if r['event'] == 'run')
        self.assertEqual(bad['failure']['original']['stage']['text'], 'profile_decode')
        self.assertEqual(bad['failure']['original']['error']['text'], 'saved failure')
        self.assertEqual(next(r for r in rows if r['event'] == 'summary')['eligible_runs'], 0)

    def test_unknown_condition_is_explicit_not_empty_success(self):
        self.write([self.sample()])
        for kwargs in ({'condition_ids': [15]}, {'start_condition': 15}, {'condition_ids': [0, 15]}):
            with self.subTest(kwargs=kwargs):
                code, rows, _ = self.report(**kwargs)
                self.assertEqual(code, 2)
                self.assertFalse(rows[-1]['complete'])
                self.assertFalse(rows[-1]['selection_complete'])
                self.assertTrue(any('condition' in e['reason'] for e in rows[-1]['errors']))

    def test_budget_never_emits_condition_without_all_runs_and_summary(self):
        self.write([self.sample(str(i)) for i in range(3)])
        for budget in (4096, 8192, 12000, 16384):
            with self.subTest(budget=budget):
                _, rows, text = self.report(max_bytes=budget)
                self.assertLessEqual(len(text.encode()), budget)
                self.assert_complete_blocks(rows)
                if rows[-1]['printed_conditions'] == 0:
                    self.assertFalse(any(r['event'] in ('identity', 'contract', 'condition', 'run', 'summary') for r in rows))
                    self.assertEqual(rows[-1]['next_condition'], 0)

    def test_rejects_partial_condition_instead_of_claiming_printed(self):
        self.write([self.sample()])
        rows, errors, conditions, runs = baseline.build_rows(self.root)
        with mock.patch.object(baseline, 'build_rows', return_value=(rows[:-1], errors, conditions, runs)):
            code, printed, _ = self.report()
        self.assertEqual(code, 2)
        self.assertEqual(printed[-1]['printed_conditions'], 0)
        self.assertFalse(printed[-1]['complete'])

    def test_actual_threads_affinity_numa_and_environment_never_aggregate(self):
        values = [self.sample(name) for name in ('base', 'threads', 'affinity', 'numa', 'env')]
        values[1]['effective_plan']['client']['argv'][1] = '--io_threads=2'
        values[2]['effective_plan']['client']['cpu_set'] = '4-7'
        values[3]['effective_plan']['server']['numa_node'] = 1
        values[4]['effective_plan']['client']['env']['SECRET'] = 'DIFFERENT_PRIVATE_ENV'
        self.write(values)
        code, rows, text = self.report()
        self.assertEqual(code, 0)
        self.assertEqual(rows[-1]['conditions'], 5)
        self.assertEqual(len({r['contract'] for r in rows if r['event'] == 'condition'}), 5)
        self.assertTrue(all(r['eligible_runs'] == 1 for r in rows if r['event'] == 'summary'))
        contracts = {r['id']: r for r in rows if r['event'] == 'contract'}
        runs = {r['run_id']: r for r in rows if r['event'] == 'run'}
        self.assertEqual(contracts[runs['threads']['contract']]['client']['flags'][baseline.FLAGS.index('io_threads')], '2')
        self.assertEqual(contracts[runs['affinity']['contract']]['client']['placement']['cpu_set'], '4-7')
        self.assertEqual(contracts[runs['numa']['contract']]['server']['placement']['numa_node'], '1')
        self.assertIsNone(contracts[runs['base']['contract']]['client']['flags'][baseline.FLAGS.index('urma_polls_per_turn')])
        self.assertNotIn('SECRET', text)
        self.assertNotIn('DO_NOT_PRINT_CONTRACT_ENV', text)
        self.assertNotIn('DIFFERENT_PRIVATE_ENV', text)

    def test_missing_effective_plan_is_unknown_and_keeps_runs_separate(self):
        values = [self.sample(name) for name in ('one', 'two')]
        for value in values:
            value.pop('effective_plan')
        self.write(values)
        code, rows, _ = self.report()
        self.assertEqual(code, 2)
        self.assertEqual(rows[-1]['conditions'], 2)
        self.assertTrue(all(r['contract'] is None and r['contract_status'] == 'unknown'
                            for r in rows if r['event'] == 'condition'))
        self.assertTrue(all(r['eligible_runs'] == 0 for r in rows if r['event'] == 'summary'))

    def test_different_binary_fingerprint_never_aggregates(self):
        self.write([self.sample('one'), self.sample('two')], change_identity='two')
        code, rows, _ = self.report()
        self.assertEqual(code, 0)
        self.assertEqual(rows[-1]['conditions'], 2)
        self.assertEqual([r['eligible_runs'] for r in rows if r['event'] == 'summary'], [1, 1])

    def test_actual_memory_mode_and_sizes_split_conditions(self):
        a, b = self.sample('one'), self.sample('two')
        for role in baseline.SIDES:
            b['comparison_parameters']['observed_arena_memory'][role][0].update(memory_mode='system', hugepage_bytes=0)
        self.write([a, b])
        code, rows, _ = self.report()
        self.assertEqual(code, 0)
        self.assertEqual(rows[-1]['conditions'], 2)
        self.assertEqual({r['actual_memory']['client'][0]['memory_mode'] for r in rows if r['event'] == 'condition'}, {'system', 'hugetlb'})

    def test_missing_identity_exits_nonzero_and_does_not_claim_same_binary(self):
        self.write([self.sample('one'), self.sample('two')])
        for name in ('one', 'two'):
            (self.root / 'saved/control' / name / 'client-host.json').unlink()
        code, rows, _ = self.report()
        self.assertEqual(code, 2)
        self.assertEqual(rows[-1]['conditions'], 2)
        self.assertTrue(all(r['eligible_runs'] == 0 for r in rows if r['event'] == 'summary'))

    def test_old_metric_is_unknown_while_observed_zero_and_anomalies_remain(self):
        value = self.sample()
        counters = value['roles']['client']['application_profiles']['transport'][0]['raw_summary']
        counters.pop('poll_timer_due_continuations')
        counters['pool_misses'] = 5
        value['roles']['client']['application_profiles']['transport'].append({'raw_summary': {'send_wrs': 1}})
        self.write([value])
        code, rows, _ = self.report()
        self.assertEqual(code, 0)
        transport = next(r for r in rows if r['event'] == 'run')['transport']['client']
        missing = baseline.METRICS.index('poll_timer_due_continuations')
        self.assertIsNone(transport['v'][missing])
        self.assertIsNone(transport['n'][missing])
        self.assertEqual(transport['v'][baseline.METRICS.index('copied_tx_bytes')], 0)
        self.assertIn('pool_misses', transport['nonzero_counters'])
        self.assertIn('post_calls', transport['missing_or_partial'])
        self.assertNotIn('send_wrs', transport['missing_or_partial'])
        self.assertIsNone(transport['ratios'][0])

    def test_dispatch_clock_reuse_preserves_partial_transport_coverage(self):
        value = self.sample()
        records = value['roles']['client']['application_profiles']['transport']
        records[0]['raw_summary']['poll_timer_dispatch_clock_reuses'] = 5
        records.append({'raw_summary': {}})
        self.write([value])
        _, rows, _ = self.report()
        observed = next(r for r in rows if r['event'] == 'run')['transport']['client']
        column = baseline.METRICS.index('poll_timer_dispatch_clock_reuses')
        self.assertEqual(observed['v'][column], 5)
        self.assertEqual(observed['n'][column], 1)
        self.assertIn('poll_timer_dispatch_clock_reuses', observed['missing_or_partial'])
        records[1]['raw_summary']['poll_timer_dispatch_clock_reuses'] = 0
        self.write([value])
        _, rows, _ = self.report()
        observed = next(r for r in rows if r['event'] == 'run')['transport']['client']
        self.assertEqual(observed['v'][column], 5)
        self.assertEqual(observed['n'][column], 2)

    def test_window_boundaries_resource_scaling_and_failed_run_retention(self):
        good, bad = self.sample('good'), self.sample('bad')
        bad['status'] = 'failed'
        bad['roles']['client']['summaries'][0]['window']['error'] = 1
        self.write([good, bad])
        code, rows, _ = self.report()
        self.assertEqual(code, 0)
        self.assertEqual(rows[-1]['printed_runs'], 2)
        self.assertEqual(next(r for r in rows if r['event'] == 'summary')['eligible_runs'], 1)
        g = next(r for r in rows if r.get('run_id') == 'good')['windows'][0]
        self.assertEqual(g['rpc'][3], 100)
        self.assertEqual(g['cpu'][2:5], [5, 3, 2])
        self.assertEqual(g['time'], [100, 1000000100, 105, 106, 1000000107, 1000000108, 5, 7, 17])

    def test_failed_original_has_bounded_decode_failure_without_stderr(self):
        value = self.sample()
        value.update(status='failed', failure_stage='profile_decode', error='server: decode incomplete; ' + 'x' * 700)
        self.write([value])
        original_path = self.root / 'saved/control/case/run.json'
        original = json.loads(original_path.read_text())
        original['endpoint_stderr'] = {'server': 'PRIVATE_STDERR'}
        original_path.write_text(json.dumps(original))
        code, rows, text = self.report()
        self.assertEqual(code, 0)  # Evidence printed fully; workload is still failed.
        self.assertTrue(rows[-1]['complete'])
        row = next(r for r in rows if r['event'] == 'run')
        self.assertEqual(row['failure']['original']['stage']['text'], 'profile_decode')
        self.assertEqual(len(row['failure']['original']['error']['text']), 512)
        self.assertEqual(row['failure']['original']['error']['omitted_chars'], len(value['error']) - 512)
        self.assertEqual(next(r for r in rows if r['event'] == 'summary')['eligible_runs'], 0)
        self.assertNotIn('PRIVATE_STDERR', text)

    def test_unverified_original_preserves_bounded_validation_missing_fields(self):
        self.write([self.sample()])
        original_path = self.root / 'saved/control/case/run.json'
        original = json.loads(original_path.read_text())
        original['urma_feature_validation'] = {'status': 'unverified',
            'errors': ['e' * 300] * 5, 'errors_omitted': 2,
            'missing_evidence': ['m' * 300] * 4, 'missing_evidence_omitted': 7}
        original['error'] = ''
        original_path.write_text(json.dumps(original))
        code, rows, _ = self.report()
        self.assertEqual(code, 0)
        row = next(r for r in rows if r['event'] == 'run')
        self.assertEqual(row['failure']['original']['error']['status'], 'missing')
        self.assertEqual(row['failure']['original']['stage']['status'], 'missing')
        validation = row['failure']['original']['urma_feature_validation']
        self.assertEqual(validation['status'], 'unverified')
        self.assertEqual((validation['errors']['count'], validation['errors']['omitted_items'],
                          validation['errors']['source_omitted_items']), (5, 2, 2))
        self.assertEqual(len(validation['errors']['items'][0]['text']), 256)
        self.assertEqual(validation['errors']['items'][0]['omitted_chars'], 44)
        self.assertEqual((validation['missing_evidence']['count'], validation['missing_evidence']['omitted_items'],
                          validation['missing_evidence']['source_omitted_items']), (4, 1, 7))
        self.assertEqual(next(r for r in rows if r['event'] == 'summary')['eligible_runs'], 0)

    def test_analysis_revalidation_failure_keeps_both_validation_sources(self):
        value = self.sample()
        value['urma_feature_validation'] = {'status': 'invalid', 'errors': ['new metric required'],
            'missing_evidence': ['poll_timer_due_continuations']}
        self.write([value])
        original_path = self.root / 'saved/control/case/run.json'
        original = json.loads(original_path.read_text())
        original['urma_feature_validation'] = {'status': 'valid', 'errors': [], 'missing_evidence': []}
        original_path.write_text(json.dumps(original))
        code, rows, _ = self.report()
        self.assertEqual(code, 0)
        row = next(r for r in rows if r['event'] == 'run')
        self.assertEqual(row['failure']['original']['urma_feature_validation']['status'], 'valid')
        recheck = row['failure']['analysis']['urma_feature_validation']
        self.assertEqual(recheck['status'], 'invalid')
        self.assertEqual(recheck['errors']['items'][0]['text'], 'new metric required')
        self.assertEqual(recheck['missing_evidence']['items'][0]['text'], 'poll_timer_due_continuations')
        self.assertEqual(next(r for r in rows if r['event'] == 'summary')['eligible_runs'], 0)

    def test_invalid_resource_status_does_not_supply_cpu_summary(self):
        value = self.sample()
        value['roles']['client']['summaries'][0]['resource_window']['status'] = 'invalid'
        self.write([value])
        code, rows, _ = self.report()
        self.assertEqual(code, 0)
        summary = next(r for r in rows if r['event'] == 'summary')
        self.assertEqual(summary['v'][4], [None, None, None, 0])
        self.assertEqual(summary['missing_metric_counts'][4], 1)

    def test_budget_end_is_bounded_nonzero_and_reports_omissions(self):
        self.write([self.sample(str(i), payload=i+1) for i in range(8)])
        code, rows, text = self.report(max_bytes=4096)
        self.assertEqual(code, 2)
        self.assertLessEqual(len(text.encode()), 4096)
        self.assertGreater(rows[-1]['omitted_runs'], 0)
        self.assertGreater(rows[-1]['omitted_records'], 0)
        self.assertFalse(rows[-1]['complete'])

    def test_raw_source_mismatch_and_missing_analysis_runs_are_not_silent(self):
        self.write([self.sample()])
        path = self.root / 'saved/control/case/run.json'
        original = json.loads(path.read_text()); original['parameters']['payload_bytes'] = 999
        path.write_text(json.dumps(original))
        extra = self.root / 'saved/control/unanalysed'; extra.mkdir(); (extra / 'run.json').write_text('{}')
        code, rows, _ = self.report()
        self.assertEqual(code, 2)
        self.assertIn('unanalysed', rows[0]['plans'][0]['missing_analysis_runids'])
        self.assertEqual(next(r for r in rows if r['event'] == 'summary')['eligible_runs'], 0)

    def test_outside_workflow_path_is_not_followed(self):
        self.write([self.sample()])
        index = self.root / 'workflow-index.json'
        value = json.loads(index.read_text()); value['plans'][0]['result_relative'] = '../outside'
        index.write_text(json.dumps(value))
        code, rows, _ = self.report()
        self.assertEqual(code, 2)
        self.assertEqual(rows[-1]['printed_runs'], 0)

    def test_cli_prints_only_and_bad_budget_is_rejected(self):
        self.write([self.sample()])
        p = subprocess.run([sys.executable, str(Path(baseline.__file__)), str(self.root)], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(json.loads(p.stdout.splitlines()[-1])['complete'])
        p = subprocess.run([sys.executable, str(Path(baseline.__file__)), str(self.root),
                            '--condition', '0', '--condition', '0', '--max-bytes', '32768'], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout.splitlines()[-1])['selected_conditions'], 1)
        for selectors in (['--condition', '-1'], ['--start-condition', '-1'],
                          ['--condition', '0', '--start-condition', '0']):
            p = subprocess.run([sys.executable, str(Path(baseline.__file__)), str(self.root), *selectors],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 2)
            self.assertEqual(p.stdout, '')
        p = subprocess.run([sys.executable, str(Path(baseline.__file__)), str(self.root), '--max-bytes', '1'], capture_output=True, text=True)
        self.assertEqual(p.returncode, 2)


if __name__ == '__main__':
    unittest.main()
