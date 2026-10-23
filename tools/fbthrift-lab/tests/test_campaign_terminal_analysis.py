#!/usr/bin/env python3
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import campaign_terminal_analysis as report


class CampaignEvidenceTests(unittest.TestCase):
    def read(self, text):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'terminal'
            path.write_text(text)
            return report.terminal_objects(path)

    def test_pretty_smoke_json_is_not_a_broken_run(self):
        records, issues = self.read('shell prompt\n{\n "checks": ["tcp"],\n "artifacts":"local"\n}\n'
                                   '{"run_id":"A","status":"completed"}\n')
        self.assertEqual(issues, [])
        self.assertEqual([line for line, _ in records], [2, 6])
        self.assertEqual(records[1][1]['run_id'], 'A')

    def test_bad_single_line_cannot_swallow_next_valid_record(self):
        records, issues = self.read('{"broken":\n{"run_id":"B","status":"completed"}\n')
        self.assertEqual(issues, [{'line': 1, 'kind': 'invalid_json_object'}])
        self.assertEqual(records[0][1]['run_id'], 'B')

    def test_unterminated_pretty_object_and_duplicate_json_keys_are_errors(self):
        self.assertEqual(self.read('{\n"checks": [')[1][0]['kind'], 'unterminated_multiline_object')
        self.assertEqual(self.read('{"x":1,"x":2}\n')[1][0]['kind'], 'invalid_json_object')

    def test_missing_optional_parameter_is_not_zero(self):
        self.assertEqual(report.parameter_key({'mode': 'send', 'threads': None}),
                         report.parameter_key({'mode': 'send'}))
        self.assertNotEqual(report.parameter_key({'threads': 0}), report.parameter_key({}))

    def test_condition_match_requires_unique_full_parameter_match(self):
        conditions = [{'id': 'timer', 'parameters': {'mode': 'send', 'fallback': 'timer'}},
                      {'id': 'event', 'parameters': {'mode': 'send', 'fallback': 'event'}}]
        self.assertEqual(report.matched_condition({'mode': 'send', 'fallback': 'timer'}, conditions), 'timer')
        for params, cases in [({'mode': 'send'}, conditions),
                              ({'mode': 'send', 'fallback': 'timer'}, conditions[:1] * 2)]:
            with self.assertRaises(ValueError):
                report.matched_condition(params, cases)

    def condition(self, qps, run_id):
        return {'id': 'c', 'parameters': {'payload_bytes': 64, 'transport': 'urma'},
                'runs': [{'metadata': {'plan': 'v2-diagnostic-control', 'run_id': run_id},
                          'roles': {'client': {'rpc': [{'values': {
                              'successful_rpc_per_second': qps, 'mean_ns': 200}}]}}}]}

    def test_comparison_does_not_blend_distinct_repetitions(self):
        old, new = self.condition(100, 'old'), self.condition(120, 'new')
        rows = report.old_comparison({'conditions': [new]}, {'conditions': [old]})
        self.assertEqual(rows[0][1:5], ['old', 'new', 100, 120])
        self.assertAlmostEqual(rows[0][5], 20)
        old['runs'] *= 2
        with self.assertRaises(ValueError):
            report.old_comparison({'conditions': [new]}, {'conditions': [old]})

    def test_focus_requires_transport_policy_and_business_not_only_payload(self):
        case = {'method': 'serialize_cpu', 'transport': 'urma', 'payload_bytes': 64,
                'inflight': 64, 'connections': 4, 'poll_mode': 'adaptive', 'idle_fallback': 'timer'}
        self.assertTrue(report.focus(case))
        self.assertFalse(report.focus({**case, 'idle_fallback': 'event'}))
        self.assertFalse(report.focus({**case, 'method': 'echo_cpu'}))


if __name__ == '__main__':
    unittest.main()
