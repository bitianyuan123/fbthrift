import copy
import importlib.util
import json
from pathlib import Path
import unittest

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location('sdk_bind_review', HERE / 'analyze.py')
REVIEW = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(REVIEW)


class SDKBindEvidenceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = REVIEW.CAPTURE.read_bytes()
        cls.refs = json.loads(REVIEW.REFERENCES.read_text())
        cls.events = [json.loads(line) for line in cls.raw.decode().splitlines() if line.startswith('{')]

    def changed(self, mutate):
        events = copy.deepcopy(self.events)
        mutate(events)
        return REVIEW.analyze(('\n'.join(json.dumps(row) for row in events) + '\n').encode(), self.refs)

    def test_real_failure_has_no_new_performance(self):
        result = REVIEW.analyze(self.raw, self.refs)
        self.assertEqual(result['status'], 'recorded_bind_failure')
        self.assertEqual(result['issues'], [])
        self.assertEqual(result['execution']['started_pairs'], 1)
        self.assertEqual(result['execution']['completed_pairs'], 0)
        self.assertEqual(result['execution']['unstarted_pairs'], 17)
        self.assertAlmostEqual(result['execution']['execution_seconds'], 0.2645094500039704)
        self.assertEqual(result['performance']['new_valid_measurements'], 0)
        self.assertIsNone(result['performance']['latency_us'])
        for endpoint in result['execution']['endpoints'].values():
            self.assertEqual(endpoint['returncode'], 255)
            self.assertFalse(endpoint['termination']['term_sent'])
            self.assertFalse(endpoint['termination']['forced_kill'])

    def test_historical_success_contains_all_three_warnings(self):
        history = REVIEW.analyze(self.raw, self.refs)['historical_review']
        self.assertTrue(history['same_executable_sha256_as_current'])
        self.assertTrue(history['reference_bind_message_zero_is_loop_index'])
        self.assertEqual(history['target_source_match'], 'unknown')
        self.assertEqual(len(history['successful_warning_counterexamples']), 2)
        for example in history['successful_warning_counterexamples']:
            self.assertTrue(all(example['warning_presence'].values()))
            self.assertEqual(example['raw_64_byte_table_row'][:2], ['64', '10000'])

    def test_missing_or_duplicate_events_rejected(self):
        self.assertIn('incomplete_or_duplicate_event_sequence', self.changed(lambda rows: rows.pop())['issues'])
        self.assertIn('incomplete_or_duplicate_event_sequence', self.changed(lambda rows: rows.append(rows[2]))['issues'])

    def test_truncated_json_not_ignored(self):
        result = REVIEW.analyze(self.raw + b'\n{"event":"sdk_run"\n', self.refs)
        self.assertTrue(any(issue.startswith('malformed_json_line:') for issue in result['issues']))

    def test_claimed_success_cannot_be_hidden_as_bind_failure(self):
        result = self.changed(lambda rows: rows[-1].update(completed=1))
        self.assertIn('run_count_or_terminal_status_mismatch', result['issues'])
        result = self.changed(lambda rows: rows[2]['endpoints']['client']['exit'].update(returncode=0))
        self.assertIn('unexpected_exit_or_cleanup:client', result['issues'])

    def test_missing_or_truncated_bind_evidence_rejected(self):
        result = self.changed(lambda rows: rows[2]['endpoints']['server']['stderr'].update(omitted_bytes=100))
        self.assertIn('bind_error_capture_missing_or_truncated:server', result['issues'])

    def test_unexpected_table_is_not_new_performance(self):
        result = self.changed(lambda rows: rows[2]['endpoints']['client']['table'].update(tables=[[1.0]]))
        self.assertIn('unexpected_performance_table:client', result['issues'])
        self.assertEqual(result['performance']['new_valid_measurements'], 0)

    def test_changed_binary_and_reference_hash_rejected(self):
        result = self.changed(lambda rows: rows[2]['endpoints']['client'].update(binary_sha256='0' * 64))
        self.assertIn('endpoint_binary_identity_mismatch', result['issues'])
        refs = copy.deepcopy(self.refs)
        refs[0]['excerpts'][0]['text'] += 'changed\n'
        result = REVIEW.analyze(self.raw, refs)
        self.assertIn('historical_reference_incomplete', result['issues'])


if __name__ == '__main__':
    unittest.main()
