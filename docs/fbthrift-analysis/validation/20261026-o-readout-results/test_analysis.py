import importlib.util
import json
from pathlib import Path
import unittest

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location('o_readout_analysis', HERE / 'analyze.py')
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class ReadoutEvidenceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw, cls.previous, cls.control = [
            (MODULE.ROOT / p).read_bytes() for p in
            (MODULE.SOURCE, MODULE.PREVIOUS, MODULE.CONTROL)]
        cls.result = MODULE.analyze(cls.raw, cls.previous, cls.control)

    def changed(self, event, change):
        lines = self.raw.decode().splitlines()
        for index, line in enumerate(lines):
            if not line.startswith('{'):
                continue
            row = json.loads(line)
            if row.get('event') == event:
                change(row)
                lines[index] = json.dumps(row)
                break
        return MODULE.analyze(('\n'.join(lines) + '\n').encode(), self.previous, self.control)

    def test_replay_complete_and_no_new_execution(self):
        self.assertEqual(self.result['issues'], [])
        self.assertEqual(self.result['json_records'], 149)
        self.assertEqual(self.result['execution_accounting']['new_workloads'], 0)
        self.assertEqual(self.result['execution_accounting']['new_decodes'], 0)

    def test_sdk_configuration_is_same_not_effective_core_proof(self):
        sdk = self.result['sdk']
        self.assertTrue(all(sdk['argv_identical_except_control_port_by_role'].values()))
        self.assertTrue(all(sdk['printed_configuration_identical_by_role'].values()))
        self.assertEqual(sdk['client_message_rate_Mpps']['values'], [0.698149, 7.475691, 3.244699])
        self.assertGreater(sdk['client_message_rate_Mpps']['max_over_min'], 10.7)

    def test_stdout_corruption_is_rejected(self):
        def corrupt(row):
            row['endpoints']['client']['stdout']['text'] = row['endpoints']['client']['stdout']['text'].replace('JFS depth', 'XXX depth')
        result = self.changed('sdk_context_run', corrupt)
        self.assertIn('sdk_stdout_mismatch:client', result['issues'])
        self.assertIn('sdk_configuration_drift', result['issues'])

    def test_requested_argv_change_is_not_treated_as_identical(self):
        def modify(row):
            argv = row['endpoints']['server']['recorded_argv']
            argv[argv.index('-T') + 1] = '128'
        result = self.changed('sdk_context_run', modify)
        self.assertIn('sdk_argv_mismatch:server', result['issues'])
        self.assertIn('sdk_configuration_drift', result['issues'])

    def test_source_binary_and_boot_match_m(self):
        for role in ('client', 'server'):
            self.assertTrue(all(self.result['M_uninstrumented_comparison']['identity'][role].values()))
        server = self.result['tcp_runs'][0]['identities']['server']['value']
        self.assertEqual(server['repositories'][0]['head'], '2363d10da0e930b2a5d3747c1fa622e7f10911d1')
        self.assertEqual(server['binaries'][0]['sha256'], '99d196e7c26d57d1d1520e985224a0083fba2b8947d06ba98c6e1a3dc65dba95')

    def test_minor_fault_normalization_uses_measure_success(self):
        runs = self.result['tcp_runs']
        self.assertEqual(runs[0]['derived']['minor_faults_per_rpc'], 806022 / 209349)
        self.assertEqual(runs[1]['derived']['minor_faults_per_rpc'], 1262 / 207268)
        self.assertEqual(runs[1]['pool']['successful_buffers'], 234414)
        self.assertNotEqual(runs[1]['pool']['successful_buffers'], runs[1]['metrics']['rpc']['success'])
        self.assertAlmostEqual(self.result['pool_pair_changes']['minor_faults_per_rpc']['change_percent'], -99.84185659221731)

    def test_pool_performance_not_claimed_to_improve(self):
        changes = self.result['pool_pair_changes']
        self.assertLess(changes['qps']['change_percent'], 0)
        self.assertGreater(changes['total_us_per_rpc']['change_percent'], 0)
        self.assertEqual(len(self.result['M_uninstrumented_comparison']['arms']['on']['run_ids']), 3)

    def test_leaf_lower_bounds_do_not_sum_children(self):
        off, on = self.result['tcp_runs']
        self.assertAlmostEqual(off['profiles']['client']['observed_self_weight_lower_bounds']['named_copy_functions_self_percent'], 39.13)
        self.assertAlmostEqual(on['profiles']['client']['observed_self_weight_lower_bounds']['named_copy_functions_self_percent'], 31.25)
        self.assertAlmostEqual(off['profiles']['server']['observed_self_weight_lower_bounds']['named_copy_check_datagram_functions_self_percent'], 39.31)
        self.assertAlmostEqual(on['profiles']['server']['observed_self_weight_lower_bounds']['named_copy_check_datagram_functions_self_percent'], 38.67)
        self.assertEqual(on['profiles']['client']['observed_self_weight_lower_bounds']['named_symbol_self_percent']['[k] __check_object_size.part.0'], 0)
        self.assertIn('Not a full category total', on['profiles']['client']['observed_self_weight_lower_bounds']['scope'])

    def test_omissions_are_explicit(self):
        omitted = self.result['terminal_completeness']['omissions']
        self.assertEqual(omitted['source_table_rows'], 3472)
        self.assertEqual(omitted['printed_symbol_rows'], 197)
        self.assertEqual(omitted['unprinted_table_rows'], 3275)
        self.assertEqual(omitted['unselected_tid_endpoints'], 22)
        self.assertEqual(omitted['printed_symbols_truncated_to_160_chars'], 11)

    def test_partial_business_readout_is_rejected(self):
        result = self.changed('baseline_end', lambda row: row.update(complete=False, whole_population_printed=False))
        self.assertIn('incomplete_rpc_print', result['issues'])

    def test_partial_profile_page_is_rejected(self):
        result = self.changed('profile_end', lambda row: row.update(status='incomplete'))
        self.assertIn('incomplete_profile_print', result['issues'])

    def test_truncated_source_table_is_rejected(self):
        result = self.changed('perf_table', lambda row: row['source_state'].update(truncated=True))
        self.assertTrue(any(i.startswith('invalid_or_truncated_perf_tables:') for i in result['issues']))

    def test_capture_mismatch_is_rejected(self):
        result = self.changed('profile_decode', lambda row: row['raw_data'].update(bytes=0))
        self.assertTrue(any(i.startswith('profile_capture_identity_mismatch:') for i in result['issues']))


if __name__ == '__main__':
    unittest.main()
