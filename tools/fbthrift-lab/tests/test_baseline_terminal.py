#!/usr/bin/env python3
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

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
        p = subprocess.run([sys.executable, str(Path(baseline.__file__)), str(self.root), '--max-bytes', '1'], capture_output=True, text=True)
        self.assertEqual(p.returncode, 2)


if __name__ == '__main__':
    unittest.main()
