import contextlib
import copy
import hashlib
import io
import json
from pathlib import Path
import shlex
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import closeout_decision as decision
import convergence_workflow as workflow
from analyze import application_profiles
import test_convergence_workflow as fixtures


def rows():
    data = {}
    for arm in decision.ARMS:
        for i in range(3):
            candidate = arm == decision.CANDIDATE
            data[arm, i] = dict(qps=110 if candidate else 100, mean_us=90 if candidate else 100,
                cpu_us_per_rpc=1.01 if candidate else 1, p99_upper_us=200, max_ms=1)
    return data


def transport(limit=1):
    return {'roles': {role: {'application_profiles': {'transport': [
        {'raw_summary': {'shared_timer_dispatch_limit': limit if role == 'server' else 16,
                         'poll_timer_dispatches': 10, 'poll_timer_dispatch_clock_reuses': 10}}
        for _ in range(4)]}} for role in ('server', 'client')}}


def timestamp_records():
    # Emitted keys/coverage are from transport_lab/server.cpp Observer::write
    # and ServerStageProfile::writeCoverage, not an invented analyzed-stage schema.
    records = []
    for i in range(1, 11):
        begin = 100000 * i
        records.append({'schema_version': 1, 'record_type': 'server_stage_sample',
            'run_id': 'fixture', 'phase': 'server_lifetime', 'sample_id': i, 'completed_tid': 99,
            'read_end_ns': begin + 1, 'process_begin_ns': begin + 11,
            'reply_ready_ns': begin + 31 + i, 'process_end_ns': begin + 61 + i,
            'write_begin_ns': begin + 101 + i, 'write_submitted_ns': begin + 171 + 2 * i,
            'write_end_ns': begin + 251 + 3 * i, 'ordered_complete': True})
    split_counts = dict(valid_samples=10, missing=0, invalid=0, excluded_invalid_base=0)
    records.append({'schema_version': 1, 'record_type': 'server_summary', 'run_id': 'fixture',
        'phase': 'server_lifetime', 'stage_samples': {'requested': True, 'capacity': 4096,
            'sampled_calls': 10, 'retained': 10, 'records_dropped': 0,
            'invalid_retained_timestamps': 0, 'complete': True,
            'reply_ready': split_counts.copy(), 'write_submitted': split_counts.copy()}})
    return records


def analyzed_stages():
    # Exercise the same analyzer entry point used to produce role profiles.
    return application_profiles(timestamp_records())['server_local_stages']


class SourceBackedStages(unittest.TestCase):
    def test_actual_analyzer_schema_partitions_variable_samples(self):
        count, means = decision.six_server_stages(analyzed_stages())
        self.assertEqual(count, 10)
        self.assertEqual(len(means), 6)
        self.assertAlmostEqual(sum(means.values()), .2665)
        self.assertEqual(means['process_begin_to_reply_ready'], .0255)

    def test_claimed_valid_but_numeric_partition_corrupt_rejected(self):
        for field in ('mean', 'sum', 'parent', 'total'):
            bad = analyzed_stages()
            part = bad['process_split']['stages']['process_begin_to_reply_ready']
            if field == 'mean': part['mean_ns'] += 1
            elif field == 'sum': part['sum_ns'] += 1
            elif field == 'parent':
                parent = bad['process_split']['stages']['process_begin_to_process_end']
                parent['sum_ns'] += 10
                parent['mean_ns'] += 1
            else: bad['stages']['read_end_to_write_end']['mean_ns'] += 1
            with self.subTest(field=field), self.assertRaises(ValueError):
                decision.six_server_stages(bad)

    def test_claimed_valid_but_coverage_corrupt_rejected(self):
        for field in ('retained', 'dropped', 'split_missing', 'split_coverage'):
            bad = analyzed_stages()
            if field == 'retained': bad['coverage'][0]['retained'] = 9
            elif field == 'dropped': bad['coverage'][0]['records_dropped'] = 1
            elif field == 'split_missing': bad['write_split']['counts']['missing'] = 1
            else: bad['write_split']['coverage_check'] = 'mismatch'
            with self.subTest(field=field), self.assertRaises(ValueError):
                decision.six_server_stages(bad)

    def test_zero_split_interval_is_valid_when_source_timestamps_match(self):
        raw = timestamp_records()
        for record in raw[:-1]: record['reply_ready_ns'] = record['process_begin_ns']
        count, means = decision.six_server_stages(application_profiles(raw)['server_local_stages'])
        self.assertEqual(count, 10)
        self.assertEqual(means['process_begin_to_reply_ready'], 0)


class DecisionRules(unittest.TestCase):
    def test_valid_paired_candidate(self):
        self.assertTrue(decision.decide(rows())['control_passed'])

    def test_every_median_guard_can_reject(self):
        for key, value in [('qps', 104.99), ('mean_us', 95.01), ('cpu_us_per_rpc', 1.0301),
                           ('p99_upper_us', 210.01)]:
            data = rows()
            for i in range(3): data[decision.CANDIDATE, i][key] = value
            with self.subTest(key=key): self.assertFalse(decision.decide(data)['control_passed'])

    def test_exact_inclusive_boundaries(self):
        data = rows()
        for i in range(3):
            data[decision.CANDIDATE, i].update(qps=105, mean_us=95, cpu_us_per_rpc=1.03, p99_upper_us=210)
        self.assertTrue(decision.decide(data)['control_passed'])

    def test_one_pair_tie_cannot_hide_behind_median(self):
        for key, value in [('qps', 100), ('mean_us', 100)]:
            data = rows(); data[decision.CANDIDATE, 2][key] = value
            with self.subTest(key=key): self.assertFalse(decision.decide(data)['control_passed'])

    def test_overflow_metric_or_ratio_rejected_without_nonfinite_json(self):
        self.assertFalse(decision.positive(10 ** 1000))
        data = rows()
        for i in range(3):
            data[decision.BASE, i]['qps'] = 1e-300
            data[decision.CANDIDATE, i]['qps'] = 1e300
        with self.assertRaisesRegex(ValueError, 'decision ratio'):
            decision.decide(data)

    def test_max_double_in_two_pairs_rejected_one_retained(self):
        data = rows(); data[decision.CANDIDATE, 0]['max_ms'] = 2
        self.assertTrue(decision.decide(data)['control_passed'])
        data[decision.CANDIDATE, 1]['max_ms'] = 2
        self.assertFalse(decision.decide(data)['control_passed'])

    def test_effective_budget_and_observed_hit_required(self):
        good = transport(); decision.mechanism(good, 1)
        for role, field, value in [('server', 'shared_timer_dispatch_limit', 16),
                                    ('client', 'shared_timer_dispatch_limit', 1),
                                    ('server', 'poll_timer_dispatch_clock_reuses', 9),
                                    ('server', 'poll_timer_dispatch_clock_reuses', 11),
                                    ('server', 'poll_timer_dispatches', True)]:
            bad = copy.deepcopy(good)
            bad['roles'][role]['application_profiles']['transport'][0]['raw_summary'][field] = value
            with self.subTest(role=role, field=field, value=value), self.assertRaises(ValueError):
                decision.mechanism(bad, 1)

    def test_zero_or_missing_connection_coverage_rejected(self):
        for missing in (False, True):
            bad = transport()
            if missing: bad['roles']['server']['application_profiles']['transport'].pop()
            else:
                for role in bad['roles'].values():
                    for row in role['application_profiles']['transport']:
                        row['raw_summary'].update(poll_timer_dispatches=0, poll_timer_dispatch_clock_reuses=0)
            with self.subTest(missing=missing), self.assertRaises(ValueError): decision.mechanism(bad, 1)

    def test_missing_nonfinite_or_zero_metrics_rejected(self):
        for value in (None, float('nan'), float('inf'), -1, 0, True):
            record = {'roles': {'client': {'summaries': [{'window': {'status': 'valid', 'success': 100,
                'elapsed_ns': 1000000000}, 'success_latency': {'status': 'valid', 'count': 100, 'mean_ns': value,
                'p99_ns': 200000, 'max_ns': 1000000}, 'resource_window': {'status': 'valid',
                'user_cpu_ns': 100000, 'system_cpu_ns': 100000}}]}}}
            with self.subTest(value=value), self.assertRaises(ValueError): decision.metrics(record)

    def test_failed_or_missing_app_cannot_promote_good_controls(self):
        with mock.patch.object(decision, 'verify_control', return_value=({}, {'functional_gate':
                {'binary_requirements': {}}}, rows(), {})):
            self.assertEqual(decision.evaluate('/tmp/missing-app')['verdict'], 'freeze_AA_known_defects')
            with mock.patch.object(decision, 'verify_app', side_effect=ValueError('app incomplete')):
                result = decision.evaluate('/tmp/control', '/tmp/app')
                self.assertEqual(result['status'], 'incomplete')
                self.assertTrue(result['control_passed'])
                self.assertEqual(result['verdict'], 'freeze_AA_known_defects')

    def test_completed_verdict_explanation_does_not_claim_deployment_or_acceptance(self):
        for verdict in ('promote_for_EVB_scope', 'freeze_AA_known_defects'):
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.object(decision, 'evaluate', return_value={'status': 'complete', 'verdict': verdict}), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(decision.main(['/tmp/saved']), 0)
            self.assertEqual(json.loads(out.getvalue())['verdict'], verdict)
            self.assertIn('not_met', err.getvalue())
            self.assertIn('不替换或回滚部署文件', err.getvalue())
            self.assertIn('不再要求新增候选或补采', err.getvalue())
            self.assertNotIn('--inspect', err.getvalue())


class SavedEvidenceDecision(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ConvergenceTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root
        reference, _, _ = self.fixture.complete_reply_dispatch()
        self.control = self.root / 'dispatch-limit'
        with contextlib.redirect_stdout(io.StringIO()):
            _, index = workflow.prepare(None, self.control, 'dispatch-limit', self.fixture.gate,
                                       reference=reference, point='capacity-c64')
        self.complete(self.control, index)
        self.app = self.root / 'dispatch-app'
        with contextlib.redirect_stdout(io.StringIO()):
            _, index = workflow.prepare(None, self.app, 'app', reference=self.control,
                point='capacity-c64', arms=[decision.BASE, decision.CANDIDATE])
        self.complete(self.app, index)

    def complete(self, root, index):
        for entry in index['plans']:
            plan = workflow.load(root / entry['plan_relative'])
            self.fixture.save_runs(root, entry, plan)
            path = root / 'analysis' / (entry['id'] + '.json')
            payload = json.loads(path.read_text())
            for record in payload['runs']:
                case = record['parameters']; candidate = case['convergence_arm'] == decision.CANDIDATE
                summary = record['roles']['client']['summaries'][0]
                summary['window'].update(success=110 if candidate else 100, elapsed_ns=1000000000)
                summary['success_latency'] = {'status': 'valid', 'count': 100,
                    'mean_ns': 90000 if candidate else 100000, 'p99_ns': 200000, 'max_ns': 1000000}
                summary['resource_window'] = {'status': 'valid',
                    'user_cpu_ns': 111100 if candidate else 100000, 'system_cpu_ns': 0}
                if case['transport'] == 'urma':
                    for role, profile in transport(1 if candidate else 16)['roles'].items():
                        record['roles'].setdefault(role, {}).update(profile)
                if entry['suite'] == 'app':
                    record['roles']['server']['application_profiles']['server_local_stages'] = analyzed_stages()
            path.write_text(json.dumps(payload))
            entry.update(status='completed', analysis_status='completed')
        index['capture_status'] = 'completed'
        (root / 'workflow-index.json').write_text(json.dumps(index))

    def test_real_saved_gate_and_arms_promote_without_mutating_files(self):
        def hashes():
            return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in self.root.rglob('*') if p.is_file()}
        before = hashes(); result = decision.evaluate(self.control, self.app)
        self.assertEqual(result.get('error'), None)
        self.assertEqual(result['verdict'], 'promote_for_EVB_scope')
        self.assertEqual(result['strict_performance_acceptance'], 'not_met')
        self.assertEqual(before, hashes())
        self.assertLess(len(json.dumps(result).encode()), 32768)

    def test_changed_binary_metadata_blocks_promotion(self):
        path = next((self.control / 'results').glob('*/*/server-host.json'))
        value = json.loads(path.read_text())
        next(iter(value['metadata']['binaries'].values()))['sha256'] = 'f' * 64
        path.write_text(json.dumps(value))
        self.assertEqual(decision.evaluate(self.control, self.app)['status'], 'incomplete')

    def test_missing_original_blocks_promotion(self):
        next((self.control / 'results').glob('*/*/run.json')).unlink()
        self.assertEqual(decision.evaluate(self.control, self.app)['status'], 'incomplete')

    def test_app_different_reference_or_identity_rejected(self):
        path = self.app / 'workflow-index.json'
        original = json.loads(path.read_text())
        for key in ('reference_control', 'identity'):
            changed = copy.deepcopy(original)
            if key == 'reference_control': changed[key] = str(self.root / 'other-control')
            else: changed['functional_gate']['binary_requirements']['server'] = {'/other': 'c' * 64}
            path.write_text(json.dumps(changed))
            with self.subTest(key=key):
                self.assertEqual(decision.evaluate(self.control, self.app)['status'], 'incomplete')

    def test_app_missing_same_sample_stage_cannot_promote(self):
        path = self.app / 'analysis' / 'convergence-app.json'
        payload = json.loads(path.read_text())
        stages = payload['runs'][0]['roles']['server']['application_profiles']['server_local_stages']
        stages['write_split']['counts']['valid_samples'] = 9
        path.write_text(json.dumps(payload))
        result = decision.evaluate(self.control, self.app)
        self.assertTrue(result['control_passed'])
        self.assertEqual(result['verdict'], 'freeze_AA_known_defects')
        self.assertEqual(result['status'], 'incomplete')

    def test_app_claimed_valid_but_nonpartitioning_means_cannot_promote(self):
        path = self.app / 'analysis' / 'convergence-app.json'
        payload = json.loads(path.read_text())
        stages = payload['runs'][0]['roles']['server']['application_profiles']['server_local_stages']
        stages['process_split']['stages']['reply_ready_to_process_end']['mean_ns'] += 1
        path.write_text(json.dumps(payload))
        result = decision.evaluate(self.control, self.app)
        self.assertTrue(result['control_passed'])
        self.assertEqual(result['verdict'], 'freeze_AA_known_defects')
        self.assertEqual(result['status'], 'incomplete')
        self.assertIn('sum/mean/count', result['error'])

    def test_control_effective_role_limit_and_memory_mismatch_rejected(self):
        path = self.control / 'analysis' / 'convergence-diagnostic-control.json'
        original = json.loads(path.read_text())
        for kind in ('limit', 'memory'):
            payload = copy.deepcopy(original)
            row = next(r for r in payload['runs'] if r['parameters']['convergence_arm'] == decision.CANDIDATE)
            if kind == 'limit':
                row['roles']['client']['application_profiles']['transport'][0]['raw_summary']['shared_timer_dispatch_limit'] = 1
            else:
                row['comparison_parameters']['observed_arena_memory']['server'][0]['arena_mapped_bytes'] *= 2
            path.write_text(json.dumps(payload))
            with self.subTest(kind=kind):
                self.assertEqual(decision.evaluate(self.control, self.app)['status'], 'incomplete')

    def test_failed_control_not_rescued_by_complete_app(self):
        path = self.control / 'analysis' / 'convergence-diagnostic-control.json'
        value = json.loads(path.read_text())
        for record in value['runs']:
            if record['parameters']['convergence_arm'] == decision.CANDIDATE:
                record['roles']['client']['summaries'][0]['window']['success'] = 100
        path.write_text(json.dumps(value))
        # App retains source-independent contract validation; changed snapshots
        # never manufacture promotion even when a gate rejects earlier.
        result = decision.evaluate(self.control, self.app)
        self.assertEqual(result['verdict'], 'freeze_AA_known_defects')

    def test_unknown_or_absent_workflow_prints_bounded_incomplete(self):
        output, explanation = io.StringIO(), io.StringIO()
        paths = [self.root / 'absent control; literal', self.root / 'absent app $(literal)']
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(explanation):
            code = decision.main([str(paths[0]), '--app-reference', str(paths[1])])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(output.getvalue())['verdict'], 'freeze_AA_known_defects')
        commands = [shlex.split(line) for line in explanation.getvalue().splitlines()
                    if line and not line.startswith('#')]
        self.assertEqual(len(commands), 2)
        for command, path in zip(commands, paths):
            self.assertEqual(command, [sys.executable, '-B',
                str(Path(decision.__file__).with_name('report_guidance.py')), '--inspect', str(path)])
        self.assertIn('证据不完整', explanation.getvalue())
        self.assertIn('不再要求新增候选或补采', explanation.getvalue())
        self.assertLess(len(output.getvalue().encode()), 32768)
        self.assertLess(len(explanation.getvalue().encode()), 32768)

    def test_unsafe_path_omits_whole_diagnostic_command_without_capture(self):
        output, explanation = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(explanation):
            code = decision.main([str(self.root / 'absent\nunsafe')])
        self.assertEqual(code, 2)
        self.assertIn('无法安全生成诊断命令', explanation.getvalue())
        self.assertNotIn('--inspect', explanation.getvalue())


if __name__ == '__main__':
    unittest.main()
