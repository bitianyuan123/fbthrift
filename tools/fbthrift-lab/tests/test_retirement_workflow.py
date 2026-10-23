import copy
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_v2_plans import fixture
import connection_pool_lab
import retirement_workflow as retire


class RetirementWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        # This module tests workflow plumbing; real terminal proof is tested
        # independently with endpoint JSONL in test_retirement_acceptance.
        assessment = patch.object(retire, 'assess_run', return_value={
            'event': 'retirement_acceptance', 'status': 'passed'})
        self.assessment = assessment.start()
        self.addCleanup(assessment.stop)
        self.source, self.output = self.root / 'source', self.root / 'output'
        self.plans = connection_pool_lab.generate_plans(fixture(), 'old', rounds=5)
        entries = []
        for name in ('churn', 'churn-pause'):
            directory = self.source / 'results' / ('v3-' + name)
            directory.mkdir(parents=True)
            (directory / 'plan.json').write_text(json.dumps(self.plans[name]))
            entries.append({'id': 'v3-' + name, 'suite': 'pool', 'selected': True,
                            'result_relative': 'results/v3-' + name})
        (self.source / 'workflow-index.json').write_text(json.dumps({'schema_version': 1, 'plans': entries}))

    def test_inherits_six_exact_workloads_and_isolates_artifacts(self):
        index = retire.prepare(self.source, self.output)
        self.assertEqual(index['process_pair_runs'], 6)
        self.assertEqual(index['workload_seconds_lower_bound'], 3)
        for entry in index['plans']:
            plan = json.loads((self.output / entry['plan_relative']).read_text())
            source = self.plans[entry['id'][3:]]
            for key in ('server', 'collector', 'profile'):
                self.assertEqual(plan[key], source[key])
            self.assertEqual(len(plan['cases']), 3)
            self.assertEqual(plan['client']['argv'][:-1], source['client']['argv'])
            self.assertEqual(plan['client']['argv'][-1], '--urma_retirement_wait_ms={retirement_wait_ms}')
            self.assertEqual(plan['timeout_seconds'], source['timeout_seconds'] + 5)
            self.assertTrue(all(c['retirement_wait_ms'] == 5000 for c in plan['cases']))
            self.assertTrue(all({k:v for k,v in c.items() if k != 'retirement_wait_ms'} in source['cases'] for c in plan['cases']))
            for host in source['hosts']:
                self.assertTrue(plan['hosts'][host]['artifact_root'].startswith(source['hosts'][host]['artifact_root'] + '/retirement-'))

    def test_missing_duplicate_and_escaped_sources_refused(self):
        path = self.source / 'results/v3-churn/plan.json'
        original = json.loads(path.read_text())
        selected = [c for c in original['cases'] if c['connections'] == 4 and c['pool_mode'] == 'process'][0]
        for cases in ([c for c in original['cases'] if c != selected], original['cases'] + [selected]):
            path.write_text(json.dumps({**original, 'cases': cases}))
            with self.assertRaisesRegex(ValueError, 'missing or ambiguous'):
                retire.prepare(self.source, self.output)
            self.assertFalse(self.output.exists())
        path.unlink()
        outside = self.root / 'outside.json'
        outside.write_text(json.dumps(original))
        path.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, 'escapes'):
            retire.prepare(self.source, self.output)

    def test_no_write_into_source_or_reuse_existing_output(self):
        for output in (self.source / 'nested', self.root):
            with self.assertRaisesRegex(ValueError, 'new directory outside'):
                retire.prepare(self.source, output)

    def test_generate_only_and_stop_after_failed_runner(self):
        with patch.object(retire, 'execute') as execute, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(retire.main([str(self.source), '--output', str(self.output)]), 0)
            execute.assert_not_called()
        index = json.loads((self.output / 'workflow-index.json').read_text())
        calls = []
        def command(argv):
            calls.append(argv)
            return 1 if argv[1].endswith('/run.py') else 0
        with patch.object(retire, 'active_runners', return_value=[]), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(retire.execute(self.output, index, command), 2)
        self.assertEqual(len(calls), 1)
        self.assertEqual(index['plans'][0]['status'], 'failed')
        self.assertEqual(index['plans'][1]['status'], 'not_executed')
        with patch.object(retire, 'active_runners', return_value=['active']):
            with self.assertRaisesRegex(ValueError, 'active'):
                retire.execute(self.output, index, command)

    def save_runs(self, index, entries=None, count=3):
        paths = []
        for entry in entries or index['plans']:
            for number in range(count):
                directory = self.output / entry['result_relative'] / f'{number:04d}-example'
                directory.mkdir(parents=True)
                (directory / 'run.json').write_text('{}')
                for role in ('server', 'client'):
                    metadata = {'metadata': {'hostname': role, 'kernel': 'test-kernel', 'machine': 'aarch64',
                        'binaries': {'/test/bin/' + role: {'status': 'valid', 'sha256': 'a' * 64}},
                        'repositories': {'/test/src': {'head': {'status': 'valid', 'stdout': 'test-commit'},
                            'status': {'status': 'valid', 'stdout': ''},
                            'diff_sha256': {'status': 'valid', 'sha256': 'b' * 64}}}}}
                    (directory / (role + '-host.json')).write_text(json.dumps(metadata))
                paths.append(directory)
        return paths

    def print_saved(self, index, **kwargs):
        output = io.StringIO()
        with patch.object(retire, 'active_runners', return_value=[]), contextlib.redirect_stdout(output):
            result = retire.print_saved(self.output, index, **kwargs)
        return result, [json.loads(line) for line in output.getvalue().splitlines()]

    def test_pool_identity_reads_all_twelve_real_metadata_files(self):
        index = retire.prepare(self.source, self.output)
        self.save_runs(index)
        with patch.object(retire, 'print_pool_run', return_value=True) as pool:
            result, rows = self.print_saved(index)
        self.assertEqual(result, 0)
        self.assertEqual(pool.call_count, 6)
        identity = next(row for row in rows if row['event'] == 'identity_end')
        self.assertEqual(identity['expected_host_records'], 12)
        self.assertEqual(identity['read_host_records'], 12)
        groups = [row for row in rows if row['event'] == 'identity_group']
        self.assertEqual(sum(row['records'] for row in groups), 12)
        self.assertEqual({layer for row in groups for layer in row['layers']}, {'v3-churn', 'v3-churn-pause'})
        self.assertEqual(rows[-1]['event'], 'retirement_end')

    def test_missing_plan_does_not_hide_completed_saved_runs(self):
        index = retire.prepare(self.source, self.output)
        self.save_runs(index, entries=index['plans'][:1])
        with patch.object(retire, 'print_pool_run', return_value=True) as pool:
            result, rows = self.print_saved(index, capture_rc=2)
        self.assertEqual(result, 2)
        self.assertEqual(pool.call_count, 3)
        self.assertEqual(next(row for row in rows if row['event'] == 'identity_end')['read_host_records'], 6)
        self.assertTrue(any(row['event'] == 'retirement_plan_incomplete' for row in rows))
        self.assertEqual(rows[-1]['event'], 'retirement_end')
        self.assertEqual(rows[-1]['saved_runs'], 3)

    def test_failed_run_and_missing_identity_still_print_later_runs(self):
        index = retire.prepare(self.source, self.output)
        paths = self.save_runs(index)
        (paths[0] / 'client-host.json').unlink()
        with patch.object(retire, 'print_pool_run', side_effect=[ValueError('bad saved JSON'), *[True] * 5]) as pool:
            result, rows = self.print_saved(index)
        self.assertEqual(result, 2)
        self.assertEqual(pool.call_count, 6)
        self.assertEqual(next(row for row in rows if row['event'] == 'identity_end')['missing_host_records'], 1)
        self.assertEqual(next(row for row in rows if row['event'] == 'pool_end')['invalid_runs'], 1)
        self.assertEqual(rows[-1]['event'], 'retirement_end')

    def test_interruption_persists_status_prints_partial_and_stops(self):
        index = retire.prepare(self.source, self.output)
        self.save_runs(index, entries=index['plans'][:1], count=1)
        output = io.StringIO()
        with patch.object(retire, 'active_runners', return_value=[]), \
             patch.object(retire, 'print_pool_run', return_value=True) as pool, \
             contextlib.redirect_stdout(output):
            with self.assertRaises(KeyboardInterrupt):
                retire.execute(self.output, index, lambda _: (_ for _ in ()).throw(KeyboardInterrupt()))
        saved = json.loads((self.output / 'workflow-index.json').read_text())
        self.assertEqual(saved['plans'][0]['status'], 'interrupted_or_failed')
        self.assertEqual(saved['plans'][1]['status'], 'not_executed')
        self.assertEqual(pool.call_count, 1)
        self.assertEqual(json.loads(output.getvalue().splitlines()[-1])['event'], 'retirement_end')

    def test_still_active_after_cleanup_skips_reads_and_retains_end(self):
        index = retire.prepare(self.source, self.output)
        output = io.StringIO()
        with patch.object(retire, 'active_runners', side_effect=[[], ['possibly-active']]), \
             patch.object(retire, 'print_pool_run') as pool, contextlib.redirect_stdout(output):
            with self.assertRaises(KeyboardInterrupt):
                retire.execute(self.output, index, lambda _: (_ for _ in ()).throw(KeyboardInterrupt()))
        pool.assert_not_called()
        rows = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(rows[-1]['event'], 'retirement_end')
        self.assertEqual(rows[-1]['pool_print_returncode'], 2)
        self.assertTrue(any(row['event'] == 'retirement_print_error' for row in rows))

    def test_rejects_actual_flags_that_disagree_with_case_or_timing(self):
        path = self.source / 'results/v3-churn/plan.json'
        original = json.loads(path.read_text())
        for role, flag, value in (
                ('client', 'connections', '1'), ('server', 'urma_process_pool', 'false'),
                ('client', 'connection_rounds', '100'), ('client', 'duration_ms', '9000'),
                ('client', 'warmup_ms', '2000'), ('client', 'timeout_ms', '100'),
                ('client', 'connection_round_pause_ms', '1000'), ('client', 'request_bytes', '4096'),
                ('client', 'load_model', 'open_loop'), ('server', 'urma_transfer_mode', 'read')):
            with self.subTest(role=role, flag=flag):
                plan = copy.deepcopy(original)
                plan[role]['argv'] = [f'--{flag}={value}' if arg.startswith('--' + flag + '=') else arg
                                      for arg in plan[role]['argv']]
                path.write_text(json.dumps(plan))
                with self.assertRaisesRegex(ValueError, 'differs from saved workload'):
                    retire.prepare(self.source, self.output)
                self.assertFalse(self.output.exists())

    def test_rejects_sampling_profiler_and_duplicate_override(self):
        path = self.source / 'results/v3-churn/plan.json'
        original = json.loads(path.read_text())
        plans = []
        for role, flag in (('client', 'sample_every'), ('server', 'sample_every'),
                           ('server', 'scheduler_sample_every'), ('server', 'profile_every')):
            plan = copy.deepcopy(original)
            plan[role]['argv'] = ['--' + flag + '=1' if arg.startswith('--' + flag + '=') else arg
                                  for arg in plan[role]['argv']]
            plans.append(plan)
        plan = copy.deepcopy(original); plan['profile']['mode'] = 'perf-record'; plans.append(plan)
        for arg in ('--connections=1', '--nourma_process_pool'):
            plan = copy.deepcopy(original); plan['client']['argv'].append(arg); plans.append(plan)
        for plan in plans:
            path.write_text(json.dumps(plan))
            with self.assertRaises(ValueError):
                retire.prepare(self.source, self.output)
            self.assertFalse(self.output.exists())

    def test_resource_failure_cannot_pass_capture_zero_and_summary_avoids_full_pool(self):
        index = retire.prepare(self.source, self.output)
        self.save_runs(index)
        for status in ('failed', 'not_observed'):
            self.assessment.return_value = {'event': 'retirement_acceptance', 'status': status}
            with patch.object(retire, 'print_pool_run') as full:
                result, rows = self.print_saved(index, summary_only=True)
            self.assertEqual(result, 2)
            full.assert_not_called()
            self.assertEqual(rows[-1]['capture_returncode'], 0)
            self.assertEqual(rows[-1]['resource_returncode'], 2)
            self.assertEqual(rows[-1]['resource_status_counts'], {status: 6})

    def test_readonly_terminal_check_never_prepares_or_executes(self):
        index = retire.prepare(self.source, self.output)
        self.save_runs(index)
        with patch.object(retire, 'active_runners', return_value=[]), \
             patch.object(retire, 'prepare') as prepare, patch.object(retire, 'execute') as execute, \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(retire.main([str(self.output), '--print-existing', '--summary-only']), 0)
            prepare.assert_not_called(); execute.assert_not_called()
            self.assertEqual(retire.main([str(self.output), '--print-existing', '--execute']), 2)

    def test_wait_budget_is_explicit_and_invalid_or_existing_override_refused(self):
        for value in (0, -1, True, 60001):
            with self.assertRaisesRegex(ValueError, 'retirement-wait-ms'):
                retire.prepare(self.source, self.output, value)
        path = self.source / 'results/v3-churn/plan.json'
        source = json.loads(path.read_text())
        source['client']['argv'].append('--urma_retirement_wait_ms=1')
        path.write_text(json.dumps(source))
        with self.assertRaisesRegex(ValueError, 'already overrides'):
            retire.prepare(self.source, self.output)
        self.assertFalse(self.output.exists())
