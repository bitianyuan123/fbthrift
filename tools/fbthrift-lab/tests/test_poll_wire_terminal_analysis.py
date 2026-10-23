#!/usr/bin/env python3
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import poll_wire_terminal_analysis as report


class PollWireEvidenceTests(unittest.TestCase):
    def workload(self, name='a', polls=8, turns=1):
        return {'metadata': {'plan': 'focus-diagnostic-control', 'run_id': name},
                'roles': {'server': {}, 'client': {'rpc': [{'values': {
                    'successful_rpc_per_second': 100, 'p99_ns': 1000}}],
                    'poll_policy': [{'values': {'poll_calls': polls, 'turns': turns}}]}}}

    def test_ratio_unknown_zero_and_boolean_never_become_known_zero_cost(self):
        runs = [self.workload('a', 16, 2), self.workload('b', None, 1),
                self.workload('c', 10, 0), self.workload('d', True, 1)]
        result = report.ratio_distribution(runs, 'client', 'poll_policy', 'poll_calls', 'turns')
        self.assertEqual(result, {'n': 1, 'missing': 3, 'min': 8, 'median': 8, 'max': 8})

    def test_poll_budgets_and_repeated_runs_are_distinct(self):
        conditions = []
        for budget in (8, 32, 64):
            conditions.append({'id': str(budget), 'parameters': {'polls_per_turn': budget},
                'runs': [self.workload(str(i), budget, 1) for i in range(3)]})
        result = report.poll_summary({'conditions': conditions})
        self.assertEqual([r['parameters']['polls_per_turn'] for r in result], [8, 32, 64])
        self.assertEqual([r['metrics']['client_polls_per_turn']['median'] for r in result], [8, 32, 64])
        self.assertTrue(all(r['metrics']['qps']['n'] == 3 for r in result))

    def os_fixture(self):
        identity = {'role': 'server', 'metadata_boot_id': 'boot'}
        raw = {'identity': identity, 'omitted_metric_observations': 5, 'irqs': {'records': []}}
        metrics = {'host.cpu_ticks.user': {'unit': 'USER_HZ_ticks', 'status': 'valid_delta',
                   'window': [100, 200], 'delta': 9}}
        return {'os': {'a': {'condition_id': 'c', 'line': 9,
            'record': {'read_errors': {}, 'read_truncated': False, 'segments': [raw]},
            'segments': [{'identity': identity, 'availability': {}, 'metrics': metrics}]}}}

    def test_complete_raw_read_does_not_erase_partial_projection_or_missing_fields(self):
        parsed = self.os_fixture()
        result = report.os_projection(parsed)
        self.assertEqual(result['contexts'][0]['raw_read_errors'], {})
        self.assertFalse(result['contexts'][0]['raw_read_truncated'])
        self.assertEqual(result['issues'][0]['observations'], 5)
        self.assertIn('host.Tcp.RetransSegs', result['contexts'][0]['required_metrics_missing'])
        self.assertEqual(result['windows_ns'], [[100, 200]])
        self.assertEqual(result['rows'][0][5:], [9, None, None])

    def test_zero_available_anomaly_preserves_raw_zero_and_separate_window(self):
        parsed = self.os_fixture()
        metrics = parsed['os']['a']['segments'][0]['metrics']
        for name, value in [('MemAvailable', 0), ('MemFree', 200)]:
            metrics['host.memory.' + name] = {'unit': 'bytes', 'status': 'sampled_range',
                'window': [110, 210], 'minimum': value, 'maximum': value}
        before = copy.deepcopy(parsed)
        result = report.os_projection(parsed)
        self.assertEqual(parsed, before)
        self.assertEqual(result['data_quality_findings'][0]['kind'], 'memavailable_zero_with_nonzero_memfree')
        row = next(row for row in result['rows'] if row[1] == 'host.memory.MemAvailable')
        self.assertEqual(row[6:], [0, 0])
        self.assertEqual(result['windows_ns'][row[4]], [110, 210])


if __name__ == '__main__':
    unittest.main()
