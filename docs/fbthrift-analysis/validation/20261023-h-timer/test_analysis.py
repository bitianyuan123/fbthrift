#!/usr/bin/env python3
import json
import unittest

import analyze


class HTimerAnalysisTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = analyze.LOG.read_text()
        cls.result = analyze.generate()

    def changed(self, predicate, mutation):
        lines = self.text.splitlines()
        for index, line in enumerate(lines):
            if not line.startswith('{'):
                continue
            row = json.loads(line)
            if predicate(row):
                mutation(row)
                lines[index] = json.dumps(row)
                return '\n'.join(lines)
        self.fail('mutation target not found')

    def test_six_executions_not_eighteen_reprinted_windows(self):
        coverage = self.result['coverage']
        self.assertEqual(coverage['runs'], 6)
        self.assertEqual(coverage['endpoint_identities'], 12)
        self.assertEqual(coverage['thread_rows_printed'], 156)
        self.assertEqual(coverage['thread_rows_omitted'], 18)
        self.assertFalse(coverage['new_app_record_bpf_or_os_evidence'])
        self.assertEqual([r['idle_poll_max_ns'] for r in self.result['execution_order']],
                         [1000000, 10000, 1000000, 10000, 10000, 1000000])
        self.assertEqual({r['rpc']['line'] for r in self.result['runs']},
                         {142, 152, 162, 173, 183, 193})

    def test_known_window_values_and_tail_tradeoff_preserved(self):
        base, cap = (self.result['summary'][str(n)] for n in (1000000, 10000))
        self.assertEqual(base['successful_rpc_per_second']['median'], 75631.8)
        self.assertAlmostEqual(cap['successful_rpc_per_second']['median'], 114114.93333333333)
        self.assertAlmostEqual(cap['client_cpu_us_per_rpc']['median'], 6.58625105449243)
        change = self.result['candidate_change_percent_from_medians']
        self.assertAlmostEqual(change['successful_rpc_per_second'], 50.88221268478779)
        self.assertAlmostEqual(change['client_cpu_us_per_rpc'], 29.956590480397473)
        self.assertGreater(change['max_ns'], 0)  # p99 improvement is not every-tail improvement.
        for run in self.result['runs']:
            self.assertIsNone(run['roles']['server']['resource'])
            self.assertEqual(run['roles']['server']['cpu_bounds']['values']['status'], 'not_computed')
            self.assertIn('approximate_window', run['roles']['client']['resource']['values']['normalization_status'])

    def test_actual_candidate_requests_and_wake_lateness_are_different_metrics(self):
        for run in self.result['runs']:
            for role in run['roles'].values():
                if run['idle_poll_max_ns'] == 10000:
                    self.assertEqual(role['derived']['timer_request_mean_us'], 10)
                    self.assertGreater(role['derived']['timer_wake_lateness_mean_us'], 0)
                self.assertEqual(role['transport_population']['values']['records'], 4)
        groups = self.result['identity']
        self.assertEqual({r['data']['identity']['binaries'][0]['sha256'] for r in groups}, {
            '59d1ad069685052d9d2513d3013ca9613f75ca57f7ef17ec95737b4a847d2fda',
            'cdb000085bdb8d3e1bad4b44a94514e9a38d0b0c5e10dc1f3fb0a9953012ea36'})

    def test_changed_reprint_is_rejected_instead_of_counted_as_new_measurement(self):
        text = self.changed(lambda d: d.get('event') == 'rpc' and d.get('c') == 0,
                            lambda d: d['v'].__setitem__(7, d['v'][7] + 100))
        with self.assertRaisesRegex(ValueError, 'reprinted rpc changed'):
            analyze.analyze_text(text)

    def test_truncated_vector_missing_contributor_and_null_counter_are_rejected(self):
        cases = (
            (lambda d: d['v'].pop(), 'column/vector width'),
            (lambda d: d['n'].__setitem__(0, 3), 'counter contributor'),
            (lambda d: d['v'].__setitem__(0, None), 'missing is not zero'),
        )
        for mutation, message in cases:
            with self.subTest(message=message):
                text = self.changed(lambda d: d.get('event') == 'transport', mutation)
                with self.assertRaisesRegex(ValueError, message):
                    analyze.analyze_text(text)

    def test_wrong_request_sum_failed_capture_or_identity_gap_are_not_accepted(self):
        cases = (
            (lambda d: d.get('event') == 'poll_policy' and d.get('c') == 0,
             lambda d: d['v'].__setitem__(10, d['v'][10] + 1), 'configured interval'),
            (lambda d: d.get('event') == 'focused_end',
             lambda d: d.update(capture_status='failed'), 'did not complete'),
            (lambda d: d.get('event') == 'identity_group' and
             d.get('layers') == {'focus-diagnostic-control': 6},
             lambda d: d.update(records=5), 'identity coverage'),
        )
        for predicate, mutation, message in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    analyze.analyze_text(self.changed(predicate, mutation))

    def test_duplicate_execution_and_missing_completion_fail_closed(self):
        duplicate = next(l for l in self.text.splitlines()
                         if l.startswith('{"run_id": "0000-527456f755"'))
        with self.assertRaisesRegex(ValueError, 'duplicate/missing execution'):
            analyze.analyze_text(self.text + '\n' + duplicate)
        lines = [l for l in self.text.splitlines() if not (
            l.startswith('{') and json.loads(l).get('event') == 'focused_end')]
        with self.assertRaisesRegex(ValueError, 'focused_end'):
            analyze.analyze_text('\n'.join(lines))

    def test_raw_resource_drift_cannot_hide_behind_equal_display_columns(self):
        text = self.changed(lambda d: d.get('run_id') == '0000-527456f755' and 'event' not in d,
                            lambda d: d['parameters'].update(tx_slots=273))
        with self.assertRaisesRegex(ValueError, 'resource parameters differ'):
            analyze.analyze_text(text)

    def test_checked_in_evidence_is_reproducible(self):
        self.assertEqual(json.loads(analyze.OUTPUT.read_text()), self.result)


if __name__ == '__main__':
    unittest.main()
