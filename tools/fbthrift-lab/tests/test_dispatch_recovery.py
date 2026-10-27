"""Specialized recovery uses actual raw JSONL and real analyzer subprocesses."""
import contextlib
import copy
import io
import json
from pathlib import Path
import unittest
from unittest import mock

import analyze
import dispatch_recovery as recovery
import convergence_workflow as w
import run
import test_dispatch_limit as fixtures


class DispatchRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.DispatchLimitTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.output, self.plan, self.index, hashes = self.fixture.prepare_candidate()
        self.fixture.hashes = hashes
        self.byte, self.control = self.index['plans']
        byte_plan = w.load(self.output / self.byte['plan_relative'])
        self.fixture.save_runs(self.output, self.byte, byte_plan)
        directory = self.output / self.byte['result_relative']
        for path in sorted(directory.glob('*/run.json')):
            original = w.load(path); case = original['parameters']
            expected = case['transport']
            req = run.expand(byte_plan['urma_requirements'], {**byte_plan.get('variables', {}), **case})
            for role in ('server', 'client'):
                records = []
                if expected == 'urma':
                    for _ in range(4):
                        record = dict(record_type='transport_summary', transport='urma',
                            transfer_mode='send', poll_mode='adaptive', poll_idle_fallback='timer',
                            strict_zero_copy=True, shared_poll_timer=True, callback_batch_writes=False,
                            yield_after_rx=False, rx_progress_yields=0, uncertain_posts=0,
                            protocol_errors=0, write_errors=0, copied_tx_bytes=0, copied_rx_bytes=0,
                            cq_arm_calls=0, shared_timer_dispatch_limit=case[role + '_shared_timer_dispatch_limit'],
                            memory_mode='system' if case['memory_mode'] == 'system' else 'hugetlb',
                            requested_memory_mode=case['memory_mode'],
                            arena_logical_bytes=case['estimated_logical_arena_bytes_per_connection'],
                            arena_mapped_bytes=case['estimated_mapped_arena_bytes_per_connection'],
                            hugepage_bytes=case['hugepage_bytes'], requested_hugepage_bytes=case['hugepage_bytes'],
                            memory_fallback_reason=None, memory_fallback_errno=0)
                        for field in ('send_gather_parts', 'active_spin_ns', 'min_spin_ns', 'polls_per_turn', 'poll_turn_ns'):
                            record[field] = int(req[field])
                        records.append(record)
                if role == 'client':
                    records.insert(0, dict(record_type='summary', phase='measure', transport=expected,
                        window=dict(begin_ns=100, end_ns=1100, success=10, error=0, timeout=0, cancelled=0),
                        latency_ns=dict(count=10, sum=1000, min=100, max=100,
                                        buckets=[dict(upper_bound=100, count=10)])))
                else:
                    records[:0] = [dict(record_type='server_summary', transport=expected,
                        observed_transports={expected:4}), dict(record_type='transport_coverage', complete=True)]
                folder = path.parent / role; folder.mkdir(exist_ok=True)
                (folder / (role + '.jsonl')).write_text(''.join(json.dumps(r) + '\n' for r in records))
            (path.parent / 'proc.jsonl').write_text('')
            run.check_run_evidence(original, path.parent, expected, req)
            self.assertEqual(original['status'], 'completed', original.get('urma_feature_validation'))
            path.write_text(json.dumps(original))
        # Reproduce the exact old offline shallow-expansion failure from raw
        # records. No mock labels are used for the saved failed analysis.
        expand = run.expand
        def shallow(value, variables):
            if isinstance(value, dict):
                return {k: v.format_map(variables) if isinstance(v, str) else v for k, v in value.items()}
            return expand(value, variables)
        with mock.patch.object(run, 'expand', side_effect=shallow):
            old = analyze.analyze_matrix(directory)
        self.assertEqual([r['status'] for r in old['runs']], ['completed', 'invalid', 'completed', 'invalid', 'invalid'])
        self.analysis = self.output / 'analysis' / (self.byte['id'] + '.json')
        self.analysis.write_text(json.dumps(old))
        (directory / 'analysis.json').write_text(json.dumps(old)) # runner-owned derived file is immutable too
        self.byte.update(status='interrupted_or_failed', runner_returncode=0, analyzer_returncode=0,
            analysis_status='completed', error='ValueError: saved run not validated: 0001-fixture')
        self.control.update(status='blocked', analysis_status='not_executed')
        self.index['capture_status'] = 'interrupted_or_failed'
        self.save_index()
        self.original_index = (self.output / 'workflow-index.json').read_bytes()
        self.original_analysis = self.analysis.read_bytes()
        self.raw = recovery.raw_hashes(self.output, self.byte)

    def save_index(self):
        (self.output / 'workflow-index.json').write_text(json.dumps(self.index))

    def repair(self):
        with mock.patch.object(w, 'active_runners', return_value=[]), contextlib.redirect_stdout(io.StringIO()):
            return recovery.repair(self.output, wall_budget=30)

    def test_actual_reanalysis_preserves_raw_and_archives_exact_old_bytes(self):
        _, index, pending = self.repair()
        self.assertTrue(pending)
        self.assertEqual(index['capture_status'], 'analysis_repaired_control_pending')
        archive = self.output / recovery.ARCHIVE
        self.assertEqual((archive / 'original-workflow-index.json').read_bytes(), self.original_index)
        self.assertEqual((archive / 'original-analysis.json').read_bytes(), self.original_analysis)
        self.assertEqual(self.analysis.read_bytes(), (archive / 'reanalyzed-functional.json').read_bytes())
        self.assertEqual(recovery.raw_hashes(self.output, self.byte), self.raw)
        rows = w.load(self.analysis)['runs']
        self.assertTrue(all(w.valid_analysis(r) for r in rows))
        self.assertEqual(rows[-1]['urma_feature_validation']['requirements']['shared_timer_dispatch_limit_by_role'],
                         {'server':'1', 'client':'16'})
        self.assertFalse((self.output / self.control['result_relative']).exists())

    def test_repair_only_is_idempotent_and_never_runs_capture(self):
        self.repair()
        before = self.analysis.read_bytes()
        with mock.patch.object(w, 'bounded_command') as runner:
            self.repair()
        runner.assert_not_called()
        self.assertEqual(self.analysis.read_bytes(), before)

    def test_true_raw_feature_error_rejected_before_derived_replacement(self):
        path = self.output / self.byte['result_relative'] / '0004-fixture/server/server.jsonl'
        records = [json.loads(l) for l in path.read_text().splitlines()]
        records[-1]['shared_timer_dispatch_limit'] = 16
        path.write_text(''.join(json.dumps(r)+'\n' for r in records))
        with self.assertRaisesRegex(ValueError, 'saved run not validated'):
            self.repair()
        self.assertEqual(self.analysis.read_bytes(), self.original_analysis)
        self.assertEqual((self.output / 'workflow-index.json').read_bytes(), self.original_index)
        self.assertFalse((self.output / self.control['result_relative']).exists())

    def test_old_unrelated_analysis_error_rejected_without_archive(self):
        old = w.load(self.analysis)
        old['runs'][1]['urma_feature_validation']['errors'].append('client[0]: protocol_errors must be zero')
        self.analysis.write_text(json.dumps(old))
        with self.assertRaisesRegex(ValueError, 'not exclusively'):
            self.repair()
        self.assertFalse((self.output / recovery.ARCHIVE).exists())

    def test_byte_execution_failure_never_repaired(self):
        path = self.output / self.byte['result_relative'] / '0001-fixture/run.json'
        original = w.load(path); original['status'] = 'failed'; path.write_text(json.dumps(original))
        with self.assertRaisesRegex(ValueError, 'raw byte execution failed'):
            self.repair()

    def test_any_control_trace_prevents_retry(self):
        traces = [self.output / self.control['result_relative'],
                  self.output / (self.control['id'] + '-runner.log'),
                  self.output / 'analysis' / (self.control['id'] + '.json')]
        for path in traces:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path == traces[0]: path.mkdir()
            else: path.write_text('preserve')
            with self.subTest(path=str(path)), self.assertRaisesRegex(ValueError, 'never rerun'):
                self.repair()
            if path.is_dir(): path.rmdir()
            else: path.unlink()
        self.control['runner_returncode'] = 0; self.save_index()
        with self.assertRaisesRegex(ValueError, 'execution evidence'):
            self.repair()

    def test_control_plan_change_before_and_after_repair_rejected(self):
        path = self.output / 'plan.json'; original = path.read_bytes()
        changed = w.load(path); changed['cases'][-1]['inflight'] = 32; path.write_text(json.dumps(changed))
        with self.assertRaisesRegex(ValueError, 'scope changed'):
            self.repair()
        path.write_bytes(original)
        self.repair()
        path.write_text(path.read_text() + '\n')
        with self.assertRaisesRegex(ValueError, 'evidence changed'):
            self.repair()

    def test_gate_or_reference_change_blocks_repair(self):
        path = Path(self.index['functional_gate']['root']) / 'workflow-index.json'
        path.write_text(path.read_text() + '\n')
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.repair()
        self.assertFalse((self.output / recovery.ARCHIVE).exists())

    def test_control_result_redirection_rejected_after_repair(self):
        _, index, _ = self.repair()
        index['plans'][1]['result_relative'] = 'results/other-control'
        with self.assertRaisesRegex(ValueError, 'control entry changed'):
            recovery.verify_repaired(self.output, index, require_pending=True)

    def test_inspection_unreadable_or_unknown_run_returns_failure(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(recovery.main([str(self.output), '--inspect-records', '--run-id', 'missing']), 2)
            (self.output / 'workflow-index.json').write_text('{invalid')
            self.assertEqual(recovery.main([str(self.output), '--inspect-records']), 2)

    def test_missing_and_parse_omissions_have_readonly_continuation(self):
        old = w.load(self.analysis)
        old['runs'][0]['transport_validation']['missing_evidence'] = ['field' + str(i) for i in range(5)]
        old['runs'][0]['roles']['client']['parse_errors'] = ['parse' + str(i) for i in range(5)]
        self.analysis.write_text(json.dumps(old))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(recovery.main([str(self.output), '--inspect-records']), 0)
        rows = [json.loads(l) for l in out.getvalue().splitlines() if l.startswith('{')]
        evidence = next(r for r in rows if r['event'] == 'dispatch_recovery_records')['records'][0]['analysis']['old']
        self.assertEqual(evidence['transport_validation']['missing_evidence']['omitted'], 2)
        self.assertEqual(evidence['parse_errors']['client']['omitted'], 2)
        self.assertIn('--inspect-records', out.getvalue())
        self.assertIn('--detail-limit 32', out.getvalue())

    def test_verified_resume_skips_byte_and_runs_only_original_fifteen(self):
        plan, index, _ = self.repair()
        calls = []
        def command(argv, timeout, log):
            calls.append(argv)
            if str(w.HERE / 'run.py') in argv:
                selected_plan = w.load(argv[3])
                self.fixture.save_runs(self.output, self.control, selected_plan)
                self.assertEqual(len(run.matrix(selected_plan)), 15)
            return 0
        with mock.patch.object(w, 'active_runners', return_value=[]), mock.patch.object(w, 'print_results', return_value=0), \
                contextlib.redirect_stdout(io.StringIO()):
            result = w.execute(self.output, plan, index, command_runner=command,
                               _reuse_validated_entries=(self.byte['id'],))
        self.assertEqual(result, 0)
        self.assertEqual(len(calls), 2)
        self.assertIn(str(self.output / self.control['result_relative']), calls[0])
        self.assertNotIn(str(self.output / self.byte['result_relative']), calls[0])
        self.assertEqual(recovery.raw_hashes(self.output, self.byte), self.raw)
        with mock.patch.object(w, 'bounded_command') as runner:
            _, _, pending = self.repair()
        self.assertFalse(pending); runner.assert_not_called()

    def test_resume_requires_manifest_not_bare_skip_flag(self):
        with mock.patch.object(w, 'active_runners', return_value=[]), mock.patch.object(w, 'bounded_command') as runner:
            with self.assertRaises((ValueError, FileNotFoundError)):
                w.execute(self.output, self.plan, self.index, _reuse_validated_entries=(self.byte['id'],))
        runner.assert_not_called()

    def test_failure_prints_actual_errors_and_safe_detail_command(self):
        old = w.load(self.analysis)
        old['runs'][1]['urma_feature_validation']['errors'].append('true additional failure')
        self.analysis.write_text(json.dumps(old))
        with mock.patch.object(w, 'active_runners', return_value=[]), contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()):
            code = recovery.main([str(self.output), '--repair-only'])
        self.assertEqual(code, 2)
        rows = [json.loads(l) for l in out.getvalue().splitlines() if l.startswith('{')]
        evidence = next(r for r in rows if r['event'] == 'dispatch_recovery_records')
        self.assertEqual(evidence['printed_runs'], 5)
        self.assertIn('invalid requested shared_timer_dispatch_limit', out.getvalue())
        self.assertIn('--inspect-records', out.getvalue())
        self.assertNotIn('"kind": "execute_capture"', out.getvalue())


if __name__ == '__main__':
    unittest.main()
