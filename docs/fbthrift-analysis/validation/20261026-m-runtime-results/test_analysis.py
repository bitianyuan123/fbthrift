#!/usr/bin/env python3
import copy
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('m_runtime_analysis', Path(__file__).with_name('analyze.py'))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class EvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.value = m.analyze()
        cls.records = m.l.json_records(m.SOURCE.read_text())
        cls.blocks = m.blocks(cls.records)

    def test_complete_population_and_failed_sdk_separation(self):
        self.assertEqual(self.value['functional']['reported_completed'], 31)
        self.assertEqual(self.value['event_counts']['runner'], 12)
        self.assertEqual(self.value['sdk_context']['unique_reported_process_pairs'], 1)
        self.assertEqual(self.value['sdk_context']['completed'], 0)
        for experiment in self.value['experiments'].values():
            self.assertEqual(len(experiment['runs']), 6)
            self.assertEqual(experiment['checks']['business_errors'], dict(error=0, timeout=0, cancelled=0))
            self.assertTrue(experiment['print_end']['whole_population_printed'])
            self.assertEqual(experiment['print_end']['omitted_runs'], 0)

    def test_actual_medians_recomputed(self):
        callback = self.value['experiments']['callback']['on_vs_off']
        tcp = self.value['experiments']['tcp-pool']['on_vs_off']
        self.assertAlmostEqual(callback['qps']['off_median'], 121436.26666666666)
        self.assertAlmostEqual(callback['qps']['change_percent'], -0.49644697026258733)
        self.assertAlmostEqual(callback['max_ms']['on_median'], 9.522583)
        self.assertAlmostEqual(tcp['qps']['change_percent'], 0.017659159137650704)
        self.assertAlmostEqual(tcp['client_cpu_us_per_rpc']['change_percent'], 5.521965480422453)
        self.assertAlmostEqual(tcp['client_minor_faults']['change_percent'], -99.90856316049928)
        self.assertFalse(tcp['client_minor_faults']['observed_ranges_overlap'])
        self.assertTrue(tcp['client_cpu_us_per_rpc']['observed_ranges_overlap'])

    def test_callback_path_did_not_hit_with_full_coverage(self):
        experiment = self.value['experiments']['callback']
        self.assertTrue(experiment['checks']['all_urma_counter_contributors_complete'])
        self.assertEqual(experiment['explicit_contract_flag_differences'], {
            'client': {'urma_callback_batch_writes': ['0', '1']},
            'server': {'urma_callback_batch_writes': ['0', '1']}})
        for run in experiment['runs']:
            for role in ('client', 'server'):
                data = run['transport'][role]
                self.assertEqual(data['counters']['callback_batched_writes'], 0)
                self.assertEqual(data['contributors']['callback_batched_writes'], 4)
                self.assertEqual(data['counters']['registration_calls'], 4)
                self.assertGreater(data['counters']['poll_timer_due_continuations'], 0)

    def test_pool_hit_and_full_last_reference_return(self):
        experiment = self.value['experiments']['tcp-pool']
        self.assertIsNone(experiment['checks']['urma_zero_counters'])
        self.assertEqual(experiment['explicit_contract_flag_differences']['server'], {})
        for run in experiment['runs']:
            pool = run['tcp_tx_pool'][0]
            if run['c'] == 1:
                self.assertTrue(pool['enabled'])
                self.assertEqual(pool['slots_per_worker'], 16)
                self.assertEqual(pool['peak_live_slots_sum'], 5)
                self.assertEqual(pool['retained_data_bytes'], 2097152)
                self.assertEqual(pool['retained_metadata_bytes'], 8192)
                self.assertEqual(pool['successful_buffers'], pool['returned_slots'])
                for key in ('misses', 'oversized_requests', 'metadata_failures', 'live_slots'):
                    self.assertEqual(pool[key], 0)
            else:
                self.assertFalse(pool['enabled'])

    def test_window_population_and_outlier_preserved(self):
        callback = self.value['experiments']['callback']['checks']
        self.assertEqual(callback['latency_count_minus_window_success'], [0, -12, 16, 22, 0, -2])
        self.assertEqual(callback['resource_begin_offset_ns']['min'], 12206)
        tcp = self.value['experiments']['tcp-pool']['conditions'][1]
        self.assertEqual(tcp['metrics']['client_involuntary_context_switches']['values'], [1421, 10, 5])
        self.assertAlmostEqual(tcp['metrics']['client_minor_faults_per_window_success']['median'], 0.0034739454094292804)

    def test_identity_matches_current_kernel_but_not_old_binaries(self):
        for value in self.value['historical_identity_comparison'].values():
            self.assertEqual(value['kernel_same_by_role'], dict(client=True, server=True))
            self.assertEqual(value['binary_sha256_same_by_role'], dict(client=False, server=False))
        self.assertEqual(self.value['historical_identity_comparison']['l']['boot_id_same_by_role'], dict(client=True, server=True))
        identity = self.value['experiments']['callback']['identity']
        self.assertEqual(identity['client']['value']['repositories'], [])
        self.assertEqual(identity['server']['value']['repositories'][0]['head'], '84c0d0c80ecd1a4ac5966e8d05b394dfd42dbb3e')

    def test_changed_qps_is_not_trusted(self):
        columns = self.blocks[0][0][1]['columns']
        line, row = next((line, copy.deepcopy(row)) for line, row in self.blocks[0] if row['event'] == 'run')
        row['windows'][0]['rpc'][columns['rpc'].index('qps')] = 0
        with self.assertRaisesRegex(ValueError, 'QPS disagrees'):
            m.decode_run(line, row, columns)

    def test_missing_callback_counter_is_unknown_not_zero(self):
        columns = self.blocks[0][0][1]['columns']
        line, row = next((line, copy.deepcopy(row)) for line, row in self.blocks[0] if row['event'] == 'run')
        index = columns['transport'].index('callback_batched_writes')
        row['transport']['client']['v'][index] = None
        row['transport']['client']['n'][index] = 0
        result = m.decode_run(line, row, columns)['transport']['client']
        self.assertIsNone(result['counters']['callback_batched_writes'])
        self.assertFalse(result['all_counter_contributors_complete'])
        stats = m.l.stats([result['counters']['callback_batched_writes']])
        self.assertIsNone(stats['median'])
        self.assertEqual(stats['missing'], 1)

    def test_duplicate_workflow_is_not_added_as_extra_runs(self):
        duplicate = self.records + self.blocks[0]
        with self.assertRaisesRegex(ValueError, 'explicit deduplication'):
            m.blocks(duplicate)

    def test_truncated_block_is_not_accepted_as_complete(self):
        with self.assertRaisesRegex(ValueError, 'unterminated'):
            m.blocks(self.records[:-3])


if __name__ == '__main__':
    unittest.main()
