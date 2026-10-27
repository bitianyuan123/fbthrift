#!/usr/bin/env python3
"""Real-terminal recomputation and falsified-evidence rejection tests."""
import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('ab_analysis', HERE / 'analyze.py')
a = importlib.util.module_from_spec(spec)
spec.loader.exec_module(a)


class EvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = a.SOURCE.read_text()
        cls.result = a.analyze()

    def altered(self, line, mutate):
        lines = self.text.splitlines()
        value = json.loads(lines[line-1])
        result = mutate(value)
        lines[line-1] = '' if result is False else json.dumps(value, ensure_ascii=False)
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'terminal.txt'
            path.write_text('\n'.join(lines)+'\n')
            return a.analyze(path)

    def rejects(self, line, mutate, message=None):
        with self.assertRaisesRegex(ValueError, message or '.'):
            self.altered(line, mutate)

    def test_saved_evidence_is_deterministic(self):
        self.assertEqual(a.OUTPUT.read_text(), a.dump(self.result))

    def test_manifest_input_and_output_hashes(self):
        manifest = json.loads((HERE / 'manifest.json').read_text())
        self.assertEqual(manifest['verdict'], 'freeze_AA_known_defects')
        for item in manifest['files']:
            path = a.ROOT / item['path']
            self.assertEqual(path.stat().st_size, item['bytes'])
            self.assertEqual(a.digest(path), item['sha256'])

    def test_actual_populations(self):
        self.assertEqual(self.result['coverage']['control_runs'], 15)
        self.assertEqual(self.result['coverage']['app_runs'], 2)
        for group in self.result['control'].values():
            self.assertEqual([r['repeat_index'] for r in group['runs']], [0, 1, 2])
            self.assertEqual(group['process_lifetime']['client']['average_cpu_cores']['n'], 3)
        for group in self.result['app'].values():
            self.assertEqual(len(group['result']['runs']), 1)
            self.assertEqual(group['result']['process_lifetime']['client']['average_cpu_cores']['n'], 1)

    def test_tcp_evb_slow_repeat_retained(self):
        g = self.result['control']['tcp-evb']
        self.assertEqual(g['runs'][0]['run_id'], '0002-ca83ce9795')
        self.assertEqual(g['runs'][0]['metrics']['qps'], 227042.8)
        self.assertEqual(g['metrics']['qps']['n'], 3)
        self.assertAlmostEqual(g['metrics']['qps']['median'], 341688.06666666665)

    def test_fixed_decision(self):
        d = self.result['decision']
        self.assertEqual(d['failed_checks'], ['median_p99'])
        self.assertEqual(d['verdict'], 'freeze_AA_known_defects')
        self.assertFalse(d['strict_performance_accepted'])
        changes = self.result['candidate_vs_limit16']['medians']
        self.assertAlmostEqual(changes['qps']['change_percent'], 16.40198679666696)
        self.assertAlmostEqual(changes['p99_upper_us']['change_percent'], 22.36849290865577)
        self.assertTrue(all(x['p99_upper_us']['change_percent'] > 20 for x in self.result['candidate_vs_limit16']['paired']))

    def test_app_is_separate_and_six_stages_partition(self):
        for arm, n in ((a.BASE, 4369), (a.CANDIDATE, 5195)):
            result = self.result['app'][arm]
            self.assertEqual(result['samples'], n)
            self.assertAlmostEqual(sum(result['six_stage_mean_us'].values()), result['read_end_to_write_end_mean_us'])
        self.assertAlmostEqual(self.result['app'][a.BASE]['six_stage_mean_us']['write_begin_to_write_submitted'], 56.544149004348824)
        self.assertAlmostEqual(self.result['app'][a.CANDIDATE]['six_stage_mean_us']['write_submitted_to_write_end'], 29.989426948989415)

    def test_missing_not_zero(self):
        self.assertEqual(a.stats([0, None]), {'median': 0, 'min': 0, 'max': 0, 'n': 1, 'missing': 1})
        for group in self.result['control'].values():
            self.assertIsNone(group['server_business_cpu_per_rpc'])
            self.assertEqual(group['client_approximate_business_resource']['major_faults']['median'], 0)
            for run in group['runs']:
                server = next(x for x in run['system']['rows']['cpu_bounds'] if x['side'] == 'server')
                self.assertIsNone(server['cpu_seconds_per_successful_rpc_upper'])

    def test_current_executables_not_AA(self):
        self.assertEqual(self.result['frozen_AA_reference']['sha256'], a.AA_SHA)
        self.assertFalse(self.result['frozen_AA_reference']['modified'])
        self.assertEqual({v['value']['binaries'][0]['sha256'] for v in self.result['binary_identity'].values()}, set(a.SHA.values()))

    def test_missing_final_decision_rejected(self):
        self.rejects(369, lambda _: False, 'final decision')

    def test_missing_continuation_run_rejected(self):
        self.rejects(65, lambda _: False, 'join mismatch|population')

    def test_missing_control_cpu_rejected(self):
        self.rejects(227, lambda _: False, 'end missing')

    def test_missing_app_supplement_end_rejected(self):
        self.rejects(364, lambda _: False, 'completion missing')

    def test_different_condition_order_cannot_cross_join(self):
        self.rejects(73, lambda v: v['v'].__setitem__(1, '0002-ca83ce9795'), 'join mismatch')

    def test_wrong_binary_rejected(self):
        self.rejects(34, lambda v: v['value']['binaries'][0].__setitem__('sha256', '0'*64), 'identity')

    def test_changed_fixed_threshold_rejected(self):
        self.rejects(369, lambda v: v['thresholds'].__setitem__('median_p99_change_percent_max', 25), 'threshold')

    def test_false_promotion_rejected(self):
        self.rejects(369, lambda v: v.__setitem__('verdict', 'promote_for_EVB_scope'), 'decision differs')

    def test_changed_decision_metric_rejected(self):
        self.rejects(369, lambda v: v['medians']['p99_upper_us'].__setitem__('candidate', 300), 'median mismatch')

    def test_decision_mechanism_cannot_override_counts(self):
        self.rejects(369, lambda v: v['control_runs'][13]['mechanism']['server'].__setitem__('effective_limit', 16), 'mechanism differs')

    def test_printed_summary_recomputed(self):
        self.rejects(52, lambda v: v['v'][0].__setitem__(0, 999999), 'summary mismatch')

    def test_rpc_rate_denominator_recomputed(self):
        self.rejects(49, lambda v: v['windows'][0]['rpc'].__setitem__(3, 999999), 'QPS denominator')

    def test_transport_missing_coverage_is_not_zero(self):
        self.rejects(49, lambda v: v['transport']['server']['n'].__setitem__(0, 3), 'transport coverage')

    def test_actual_budget_not_just_requested(self):
        self.rejects(49, lambda v: v['transport']['server']['shared_timer_dispatch'].__setitem__('observed_limits', {'16': 4}), 'actual dispatch')

    def test_transport_anomaly_rejected(self):
        self.rejects(49, lambda v: v['transport']['server']['v'].__setitem__(11, 1), 'transport anomaly')

    def test_app_integer_partition_recomputed(self):
        self.rejects(244, lambda v: v['application_stages']['server_local']['write_split']['stages']['write_begin_to_write_submitted'].__setitem__('sum_ns', 1), 'sum/count/mean')

    def test_app_coverage_dropped_record_rejected(self):
        self.rejects(244, lambda v: v['application_stages']['server_local']['coverage'][0].__setitem__('records_dropped', 1), 'coverage')

    def test_wrong_actual_arena_rejected(self):
        self.rejects(48, lambda v: v['actual_memory']['server'][0].__setitem__('arena_mapped_bytes', 0), 'actual arena')

    def test_app_cannot_be_promoted_to_control(self):
        self.rejects(48, lambda v: v['measurement_profile'].__setitem__('layer', 'app'), 'instrumentation mixed')

    def test_AA_snapshot_checksum_required(self):
        with patch.object(a, 'AA_SHA', '0'*64):
            with self.assertRaisesRegex(ValueError, 'AA snapshot changed'):
                a.analyze()

    def test_schema_width_checked(self):
        self.rejects(140, lambda v: v['v'].pop(), 'schema/value width')

    def test_unknown_stage_remains_unavailable(self):
        stage_rows = self.result['app'][a.BASE]['independent_observers']['rows']['app_stage']
        unavailable = [x for x in stage_rows if x['status'] == 'not_collected']
        self.assertTrue(unavailable)
        self.assertTrue(all(x['mean_ns'] is None for x in unavailable))


if __name__ == '__main__':
    unittest.main()
