#!/usr/bin/env python3
import copy
import importlib.util
import json
from pathlib import Path
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('l_complete_analysis', HERE / 'analyze.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class LCompleteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = module.analyze()

    def test_exact_source_and_complete_same_population(self):
        self.assertEqual(self.data['source_sha256'], '4864dbcd860f11b169dad36a3c1306cbe69564ca49d18a2409652a86a050ea9d')
        self.assertEqual((self.data['source_bytes'], self.data['source_lines']), (105059, 103))
        self.assertEqual(self.data['diff']['unchanged_record_counts'],
            {'scope': 1, 'identity': 2, 'contract': 16, 'condition': 16, 'run': 45, 'summary': 15})
        self.assertEqual(self.data['diff']['newly_executed_runs'], 0)
        self.assertEqual(self.data['diff']['newly_printed_runs'], 3)
        end = self.data['diff']['new_print_end']
        self.assertEqual((end['source_line'], end['max_bytes'], end['printed_runs'], end['omitted_records']), (102, 204800, 48, 0))
        self.assertTrue(end['complete'])

    def test_only_missing_ids_are_added_and_each_has_source_line(self):
        self.assertEqual({r['run_id']: r['source_lines'] for r in self.data['added_runs']},
            {'0017-328d3f553c': [98], '0025-9bd0d4d3c4': [99], '0035-64eb801333': [100]})
        self.assertEqual([r['repeat_index'] for r in self.data['added_runs']], [0, 1, 2])
        self.assertEqual(self.data['condition']['c'], 15)
        self.assertEqual(self.data['summary_source_line'], 101)

    def test_metrics_recomputed_and_unfavorable_tcp_comparison_retained(self):
        metrics = self.data['metrics']
        self.assertAlmostEqual(metrics['qps']['median'], 121484.66666666667)
        self.assertAlmostEqual(metrics['mean_us']['median'], 460.31887023657305)
        self.assertEqual(metrics['p99_upper_us']['min'], 704.511)
        self.assertEqual(metrics['p99_upper_us']['max'], 704.511)
        self.assertEqual(metrics['max_ms']['median'], 2.738564)
        self.assertAlmostEqual(metrics['client_cpu_us_per_rpc']['median'], 7.131646079077294)
        self.assertAlmostEqual(metrics['client_user_us_per_rpc']['median'], 5.48971893831363)
        self.assertAlmostEqual(metrics['client_system_us_per_rpc']['median'], 1.6362938891919065)
        self.assertAlmostEqual(self.data['same_batch_tcp_condition12']['metrics']['qps']['change_percent'], -27.553067863811986)
        self.assertAlmostEqual(self.data['same_batch_tcp_condition12']['metrics']['client_cpu_us_per_rpc']['change_percent'], 240.97602959369718)

    def test_full_population_errors_zero_and_transport_scope(self):
        checks = self.data['complete_population_checks']
        self.assertEqual((checks['conditions'], checks['runs'], checks['summaries'], checks['urma_runs']), (16, 48, 16, 36))
        self.assertEqual(checks['business_errors'], {'error': 0, 'timeout': 0, 'cancelled': 0})
        self.assertTrue(checks['all_urma_counter_contributors_complete'])
        self.assertTrue(all(checks['urma_zero_counters'].values()))
        self.assertTrue(checks['due_continuations_all_zero'])
        self.assertEqual(checks['minor_faults_added_runs'], [2, 2, 2])
        self.assertEqual(checks['major_faults_all_runs'], [0])
        for side in module.l.SIDES:
            self.assertEqual(self.data['transport_summary'][side]['counters']['registration_calls']['values'], [8, 8, 8])
        self.assertAlmostEqual(self.data['transport_summary']['client']['ratios']['WR/post']['median'], 5.226739289511108)

    def test_saved_identity_memory_and_implicit_flag_preserved(self):
        self.assertEqual(self.data['identity']['server']['value']['repositories'][0]['head'], '26f85d7eeee3a2a40648ed526c7dccf0aebcb617')
        for side in module.l.SIDES:
            memory = self.data['condition']['actual_memory'][side][0]
            self.assertEqual((memory['memory_mode'], memory['arena_mapped_bytes'], memory['connection_summary_records']), ('hugetlb', 6291456, 4))
            self.assertIsNone(self.data['contract'][side]['flags']['urma_shared_poll_timer'])
            self.assertEqual(self.data['contract'][side]['flags']['urma_idle_poll_max_ns'], '1000000')

    def test_conflicting_old_observation_cannot_pass_as_reprint(self):
        previous = {('run', 'old'): (1, {'event': 'run', 'run_id': 'old', 'value': 1})}
        current = copy.deepcopy(previous)
        current['run', 'old'][1]['value'] = 2
        with self.assertRaisesRegex(ValueError, 'old observation missing or changed'):
            module.unchanged_overlap(previous, current)

    def test_prior_partial_evidence_is_unchanged(self):
        before = module.REFERENCE_EVIDENCE.read_bytes()
        module.analyze()
        self.assertEqual(module.REFERENCE_EVIDENCE.read_bytes(), before)
        prior = json.loads(before)
        self.assertEqual(prior['checks']['unique_printed_runs'], 45)
        self.assertEqual(len(prior['checks']['missing_printed_run_ids']), 3)


if __name__ == '__main__':
    unittest.main()
