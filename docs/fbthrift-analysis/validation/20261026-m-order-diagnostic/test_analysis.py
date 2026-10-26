import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze


class OrderDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.raw = analyze.SOURCE.read_bytes()

    def mutate(self, change):
        result = []
        for line in self.raw.decode().splitlines():
            if line.startswith('{'):
                row = json.loads(line)
                change(row)
                line = json.dumps(row)
            result.append(line)
        return '\n'.join(result).encode()

    def test_recorded_contract_and_table_units_are_preserved(self):
        result = analyze.analyze(self.raw)
        self.assertEqual(result['issues'], [])
        point = result['variants']['minimal_default_order']['endpoints']['client']
        self.assertEqual(point['latency_columns_us']['average'], 1.89)
        self.assertEqual(point['latency_columns_us']['p99'], 2.03)
        self.assertEqual(point['latency_columns_us']['maximum'], 9.77)
        self.assertIn('t_avg[us]', point['original_tables'][0]['header'])
        self.assertEqual(result['execution']['completed'], 1)
        self.assertEqual(result['reference_source_interpretation']['default_order']['target_mapping'], 'unknown')

    def test_extra_inline_change_cannot_be_called_order_isolation(self):
        def change(row):
            if row.get('event') == 'sdk_bind_run' and row.get('index') == 1:
                argv = row['argv']['client']; argv[argv.index('-I') + 1] = '0'
        result = analyze.analyze(self.mutate(change))
        self.assertIn('client:order_was_not_isolated', result['issues'])

    def test_missing_ioctl_or_different_errno_is_not_original_evidence(self):
        def change(row):
            if row.get('event') == 'sdk_bind_run' and row.get('index') == 1:
                record = row['endpoints']['server']['failure_journal']['stdout']
                record['text'] = record['text'].replace('errno=1,', 'errno=22,')
        result = analyze.analyze(self.mutate(change))
        self.assertIn('minimal_order_3:server:missing_bind_ioctl_evidence', result['issues'])

    def test_wrong_hash_and_incomplete_samples_fail_closed(self):
        def change(row):
            if row.get('event') == 'sdk_bind_run' and row.get('index') == 0:
                endpoint = row['endpoints']['client']
                endpoint['binary_sha256'] = 'a' * 64
                endpoint['table']['tables'][0]['values'][1] = 9999
        result = analyze.analyze(self.mutate(change))
        self.assertIn('minimal_default_order:client:binary_identity_mismatch', result['issues'])
        self.assertIn('minimal_default_order:client:missing_complete_latency_table', result['issues'])

    def test_missing_end_or_false_third_step_is_not_complete(self):
        def change(row):
            if row.get('event') == 'sdk_bind_end': row['expected'] = 18
            if row.get('event') == 'sdk_bind_summary' and row.get('index') == 2:
                row['status'] = 'completed'
        result = analyze.analyze(self.mutate(change))
        self.assertIn('unexpected_execution_totals', result['issues'])
        self.assertIn('configured_variant_not_proven_unexecuted', result['issues'])

    def test_saved_json_is_reproducible(self):
        self.assertEqual(json.loads(analyze.EVIDENCE.read_text()), analyze.analyze(self.raw))


if __name__ == '__main__': unittest.main()
