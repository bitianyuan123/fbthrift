import importlib.util
import json
from pathlib import Path
import unittest

SPEC = importlib.util.spec_from_file_location('n_profile_analysis', Path(__file__).with_name('analyze.py'))
analysis = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(analysis)


class ProfileAuditTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = analysis.SOURCE.read_bytes()
        cls.result = analysis.analyze(cls.raw)

    def mutate(self, predicate, change):
        lines = self.raw.decode().splitlines()
        for i, line in enumerate(lines):
            if not line.startswith('{'):
                continue
            row = json.loads(line)
            if predicate(row):
                change(row)
                lines[i] = json.dumps(row)
                break
        return analysis.analyze(('\n'.join(lines) + '\n').encode())

    def test_expected_capture_status(self):
        self.assertEqual(self.result['issues'], [])
        self.assertEqual(self.result['status'], 'capture_complete_terminal_readout_missing')
        self.assertEqual(self.result['totals']['captured_process_pairs'], 2)
        self.assertEqual(self.result['totals']['decoded_endpoints'], 4)

    def test_exact_sample_coverage(self):
        self.assertEqual(self.result['totals']['samples'], 3035)
        observed = [(r['endpoints']['server']['thread_coverage']['sample_count'],
                     r['endpoints']['client']['thread_coverage']['sample_count'])
                    for r in self.result['runs']]
        self.assertEqual(observed, [(905, 604), (890, 636)])

    def test_measured_decode_cost(self):
        totals = self.result['totals']
        self.assertEqual(totals['raw_data_bytes'], 27667692)
        self.assertAlmostEqual(totals['decoder_seconds_sum'], 4.154001694987528)
        self.assertEqual(totals['decode_retrieval_bytes'], 7557056)
        self.assertIsNone(self.result['execution_cost_scope']['whole_workflow_wall_seconds'])

    def test_print_gaps_are_separate_from_capture(self):
        returned = self.result['returned_performance']
        self.assertEqual([returned[x] for x in ('rpc_metrics_runs', 'cpu_metrics_runs', 'hotspot_runs')], [0, 0, 0])
        terminal = self.result['terminal_readout']
        self.assertEqual(terminal['baseline_end']['population_error_count'], 2)
        self.assertEqual(terminal['profile_end']['next_offset'], 0)
        self.assertEqual(terminal['profile_end']['read_errors'], 0)
        self.assertFalse(self.result['recovery']['workload_rerun_required'])

    def test_identity_and_quality_boundaries(self):
        self.assertEqual(self.result['identity']['binary_sha256_preflight_expected'], analysis.HASHES)
        for run in self.result['runs']:
            for endpoint in run['endpoints'].values():
                self.assertEqual(endpoint['symbol_quality']['status'], 'not_assessed')
                self.assertEqual(endpoint['representation']['callchains'], 'raw_only')

    def test_incomplete_tid_coverage_is_not_accepted(self):
        result = self.mutate(lambda r: 'profile_decode' in r,
                             lambda r: r['profile_decode']['server']['thread_coverage'].update(inventory_complete=False))
        self.assertIn('0000-223bcd91e0:server:thread_coverage_not_complete', result['issues'])

    def test_failed_decode_is_not_accepted(self):
        result = self.mutate(lambda r: 'profile_decode' in r,
                             lambda r: r['profile_decode']['client']['steps']['children'].update(status='timeout'))
        self.assertIn('0000-223bcd91e0:client:decode_not_valid', result['issues'])

    def test_failed_capture_is_not_accepted(self):
        result = self.mutate(lambda r: 'profile_decode' in r, lambda r: r.update(status='failed'))
        self.assertIn('0000-223bcd91e0:capture_not_completed', result['issues'])

    def test_malformed_terminal_record_is_detected(self):
        result = analysis.analyze(self.raw + b'{"event":\n')
        self.assertTrue(any(issue.startswith('invalid_json_line:') for issue in result['issues']))

    def test_saved_evidence_reproducible(self):
        self.assertEqual(json.loads(analysis.EVIDENCE.read_text()), self.result)


if __name__ == '__main__':
    unittest.main()
