#!/usr/bin/env python3
import copy
import importlib.util
from pathlib import Path
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('l_analysis', HERE / 'analyze.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class LResultsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = module.analyze()
        cls.conditions = {c['c']: c for c in cls.result['conditions']}

    def test_exact_source_and_reprint_population(self):
        self.assertEqual(self.result['source_sha256'], 'fcd964f6fa62632abbe19d16e6b98b0081cdeff18a2745e83a15e4d6e115e50b')
        self.assertEqual((self.result['source_bytes'], self.result['source_lines']), (312193, 506))
        checks = self.result['checks']
        self.assertEqual((checks['runner_unique_runs'], checks['run_rows_before_dedup'], checks['unique_printed_runs']), (48, 90, 45))
        self.assertEqual(checks['runner_status_counts'], {'completed': 48})
        self.assertEqual(checks['complete_conditions'], 15)
        self.assertEqual([(b['source_line_begin'], b['source_line_end'], b['records']) for b in self.result['batches']],
                         [(307, 402, 96), (410, 505, 96)])
        self.assertEqual(len({b['canonical_records_sha256'] for b in self.result['batches']}), 1)

    def test_three_missing_runs_never_gain_performance_from_completion(self):
        missing = self.conditions[15]
        self.assertEqual(missing['parameters']['transfer_mode'], 'write_imm')
        self.assertEqual((missing['parameters']['payload_bytes'], missing['parameters']['inflight'], missing['parameters']['connections']), (64, 64, 4))
        self.assertEqual(missing['missing_run_ids'], ['0017-328d3f553c', '0025-9bd0d4d3c4', '0035-64eb801333'])
        self.assertEqual([r['source_line'] for r in missing['expected_runner_records']], [156, 196, 246])
        self.assertTrue(all(v['n'] == 0 and v['missing'] == 3 and v['median'] is None for v in missing['metrics'].values()))
        self.assertEqual(missing['printed_summary_source_lines'], [])
        contrast = next(v for v in self.result['same_batch_tcp_comparison'] if v['condition'] == 15)
        self.assertIsNone(contrast['metrics']['qps']['change_percent'])

    def test_every_printed_summary_recomputed_and_tcp_contrasts_preserved(self):
        self.assertTrue(all(c['printed_summary_matches_recomputed'] for c in self.result['conditions'] if c['c'] != 15))
        self.assertAlmostEqual(self.conditions[13]['metrics']['qps']['median'], 75303.53333333334)
        self.assertAlmostEqual(self.conditions[13]['metrics']['mean_us']['median'], 792.8124801900033)
        self.assertAlmostEqual(self.conditions[13]['metrics']['client_cpu_us_per_rpc']['median'], 5.130066276262502)
        contrasts = {r['condition']: r for r in self.result['same_batch_tcp_comparison']}
        self.assertAlmostEqual(contrasts[3]['metrics']['qps']['urma_over_tcp'], 7.356937455068297)
        self.assertLess(contrasts[13]['metrics']['qps']['change_percent'], -55)
        self.assertGreater(contrasts[1]['metrics']['client_cpu_us_per_rpc']['change_percent'], 190)
        self.assertGreater(contrasts[6]['metrics']['max_ms']['change_percent'], 230)

    def test_k_binary_identity_matches_but_timer_contract_does_not(self):
        reference = self.result['K_reference']
        self.assertEqual(reference['binary_sha256_same_by_role'], {'client': True, 'server': True})
        self.assertEqual(reference['L_server_checkout'], '26f85d7eeee3a2a40648ed526c7dccf0aebcb617')
        self.assertNotEqual(reference['L_server_checkout'], reference['K_server_checkout'])
        flags = reference['L_explicit_client_flags']
        self.assertEqual(flags['urma_idle_poll_max_ns'], '1000000')
        self.assertIsNone(flags['urma_shared_poll_timer'])
        self.assertTrue(all(p['idle_poll_max_ns'] == 10000 for p in reference['K_parameters_by_shared_mode'].values()))
        self.assertEqual(self.result['identities']['client']['value']['repositories'], [])

    def test_coverage_zero_and_resource_window_boundaries(self):
        checks = self.result['checks']
        self.assertEqual(checks['printed_business_errors'], {'error': 0, 'timeout': 0, 'cancelled': 0})
        self.assertEqual(checks['urma_printed_runs'], 33)
        self.assertTrue(checks['urma_transport_contributors_complete'])
        self.assertTrue(all(checks['urma_zero_counters'].values()))
        self.assertTrue(checks['due_continuations_all_zero'])
        self.assertTrue(checks['all_reported_urma_actual_memory_hugetlb'])
        self.assertEqual(checks['client_resource_begin_offset_ns']['min'], 13913)
        self.assertEqual(checks['client_resource_end_offset_ns']['max'], 61098)
        self.assertEqual(sorted(self.conditions[11]['metrics']['client_minor_faults']['values']), [766636, 819304, 823272])
        self.assertAlmostEqual(self.conditions[11]['metrics']['client_minor_faults_per_rpc']['median'], 3.922864698734901)
        self.assertAlmostEqual(self.conditions[1]['metrics']['client_cpu_cores_over_rpc_elapsed']['median'], 0.9958016)

    def test_changed_reprint_is_not_silently_deduplicated(self):
        records = module.json_records(module.SOURCE.read_text())
        changed = copy.deepcopy(records)
        next(row for line, row in changed if line == 505)['omitted_runs'] = 0
        with self.assertRaisesRegex(ValueError, 'reprints differ'):
            module.baseline_batches(changed)

    def test_qps_is_recomputed_not_trusted(self):
        first = module.baseline_batches(module.json_records(module.SOURCE.read_text()))[0]
        columns = first[0][1]['columns']
        line, row = next((n, copy.deepcopy(v)) for n, v in first if v.get('event') == 'run')
        row['windows'][0]['rpc'][columns['rpc'].index('qps')] = 0
        with self.assertRaisesRegex(ValueError, 'printed QPS disagrees'):
            module.decode_run(row, columns, [line])

    def test_missing_stats_stay_unknown(self):
        result = module.stats([None, True, float('nan')], expected=3)
        self.assertEqual(result['n'], 0)
        self.assertEqual(result['missing'], 3)
        self.assertIsNone(result['median'])


if __name__ == '__main__':
    unittest.main()
