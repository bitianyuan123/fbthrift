import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze


class SDKResultsTests(unittest.TestCase):
    def setUp(self):
        self.raw = analyze.SOURCE.read_bytes()

    def mutate(self, callback):
        lines = []
        for line in self.raw.decode().splitlines():
            if line.startswith('{'):
                row = json.loads(line)
                callback(row)
                line = json.dumps(row)
            lines.append(line)
        return '\n'.join(lines).encode()

    def test_replay_counts_and_send_variation(self):
        result = analyze.analyze(self.raw)
        self.assertEqual(result['issues'], [])
        self.assertEqual(result['coverage']['completed_process_pairs'], 18)
        self.assertEqual(result['coverage']['client_result_tables'], 18)
        points = result['conditions']['send_bw']['client_columns']
        self.assertEqual(points['average_tool_MB_per_sec']['values'], [42.61, 456.28, 198.04])
        self.assertGreater(points['message_rate_Mpps']['max_over_min'], 10.7)
        self.assertEqual(result['conditions']['send_lat']['client_columns']['average_us']['median'], 1.8)

    def test_passive_read_server_is_not_missing_client_evidence(self):
        result = analyze.analyze(self.raw)
        rows = [r for r in result['runs'] if r['case'] == 'read_lat']
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(r['endpoints']['server']['numeric_original_units'] is None for r in rows))
        self.assertTrue(all(r['endpoints']['client']['numeric_original_units'] is not None for r in rows))

    def test_missing_client_table_cannot_be_complete(self):
        def change(row):
            if row.get('event') == 'sdk_run' and row.get('index') == 2:
                row['endpoints']['client']['table']['tables'] = []
        self.assertIn('2:client:invalid_table', analyze.analyze(self.mutate(change))['issues'])

    def test_mixed_order_and_binary_do_not_certify_baseline(self):
        def change(row):
            if row.get('event') == 'sdk_run' and row.get('index') == 1:
                row['order_policy'] = 'explicit-ol'
                row['endpoints']['client']['binary_sha256'] = '0' * 64
        issues = analyze.analyze(self.mutate(change))['issues']
        self.assertIn('1:mixed_order_policy', issues)
        self.assertIn('1:client:binary_mismatch', issues)

    def test_duplicate_repeat_and_truncated_configuration_are_visible(self):
        def change(row):
            if row.get('event') == 'sdk_run' and row.get('index') == 10:
                row['repeat'] = 0
                row['endpoints']['server']['configuration_excerpt'] = {'omitted_bytes': 100}
        issues = analyze.analyze(self.mutate(change))['issues']
        self.assertIn('duplicate_or_missing_case_repeat', issues)
        self.assertIn('10:server:configuration_excerpt_incomplete', issues)

    def test_renamed_unit_does_not_silently_relabel_table(self):
        def change(row):
            if row.get('event') == 'sdk_run' and row.get('index') == 4:
                row['endpoints']['client']['table']['tables'][0]['header'] = analyze.BW_HEADER.replace('MB/sec', 'GB/sec')
        self.assertIn('4:client:invalid_table', analyze.analyze(self.mutate(change))['issues'])

    def test_wrong_summary_and_termination_cannot_be_complete(self):
        def change(row):
            if row.get('event') == 'sdk_summary' and row.get('case') == 'send_bw':
                row['columns_median_min_max'][3][0] = 456.28
            if row.get('event') == 'sdk_run' and row.get('index') == 0:
                row['endpoints']['server']['exit']['termination']['forced_kill'] = True
            if row.get('event') == 'sdk_end':
                row['completed'] = 17
        issues = analyze.analyze(self.mutate(change))['issues']
        self.assertIn('send_bw:summary_mismatch', issues)
        self.assertIn('0:server:unclean_exit', issues)
        self.assertIn('end_not_complete', issues)

    def test_original_bandwidth_units_and_reference_limit(self):
        result = analyze.analyze(self.raw)
        self.assertEqual(result['reference_source_semantics']['target_source_match'], 'unknown')
        for case in ('send_bw', 'read_bw', 'write_bw'):
            residuals = result['conditions'][case]['unit_consistency']['binary_MB_residual']
            self.assertTrue(all(abs(value) < 1.01 for value in residuals))
        self.assertEqual(result['conditions']['read_bw']['client_columns']['average_tool_MB_per_sec']['median'], 78737.68)

    def test_saved_evidence_matches_terminal(self):
        self.assertEqual(json.loads(analyze.EVIDENCE.read_text()), analyze.analyze(self.raw))


if __name__ == '__main__':
    unittest.main()
