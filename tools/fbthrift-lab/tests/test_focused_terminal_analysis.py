#!/usr/bin/env python3
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import focused_terminal_analysis as report


class FocusedEvidenceTests(unittest.TestCase):
    def condition(self, run_id='a', qps=100, payload=64, p99=1000):
        return {'id': str(payload), 'parameters': {'payload_bytes': payload}, 'runs': [
            {'metadata': {'plan': report.CONTROL, 'run_id': run_id}, 'roles': {
                'server': {}, 'client': {'rpc': [{'values': {
                    'successful_rpc_per_second': qps, 'p99_ns': p99}}]}}}]}

    def test_missing_and_nonfinite_are_not_zero(self):
        self.assertEqual(report.distribution([None, float('nan'), True, 0, 2]),
                         {'n': 2, 'missing': 3, 'min': 0, 'median': 1, 'max': 2})

    def test_repetitions_keep_p99_per_run_and_ignore_app(self):
        old, new = self.condition('a', 90), self.condition('c', 120, p99=100)
        new['runs'] += self.condition('d', 130, p99=300)['runs']
        new['runs'] += self.condition('e', 140, p99=700)['runs']
        app = self.condition('app', 999, p99=999)['runs'][0]
        app['metadata']['plan'] = 'focus-app'
        new['runs'].append(app)
        row = report.compare({'conditions': [old]}, {'conditions': [new]})[0]
        self.assertEqual(row['after']['run_ids'], ['c', 'd', 'e'])
        self.assertEqual(row['after']['metrics']['rtt_p99_upper_ns']['median'], 300)
        self.assertFalse(row['qps_observed_ranges_overlap'])

    def test_missing_before_and_missing_qps_do_not_fabricate_comparison(self):
        old, new = self.condition(), self.condition('b', None)
        row = report.compare({'conditions': [old]}, {'conditions': [new]})[0]
        self.assertIsNone(row['qps_median_change_percent'])
        self.assertIsNone(row['qps_observed_ranges_overlap'])
        new['parameters']['payload_bytes'] = 2097152
        row = report.compare({'conditions': [old]}, {'conditions': [new]})[0]
        self.assertIsNone(row['before'])
        self.assertNotIn('qps_median_change_percent', row)

    def test_duplicate_conditions_or_run_ids_rejected(self):
        condition = self.condition()
        for before, after in (([condition] * 2, [condition]),
                              ([condition], [condition] * 2)):
            with self.assertRaisesRegex(ValueError, 'ambiguous'):
                report.compare({'conditions': before}, {'conditions': after})
        condition['runs'] *= 2
        with self.assertRaisesRegex(ValueError, 'duplicate experiment'):
            report.condition_stats(condition)

    def test_saved_print_and_execution_markers_remain_distinct(self):
        rows = [{'event': 'pool_run', 'run_id': 'same', 'execution_status': 'completed'},
                {'event': 'focused_saved_end', 'found': 16},
                {'run_id': 'executed', 'status': 'completed'},
                {'event': 'focused_end', 'capture_status': 'completed', 'print_exit': 0}]
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'log'
            path.write_text('\n'.join(json.dumps(row) for row in rows))
            _, evidence = report.event_summary(path)
        self.assertEqual(evidence['execution_records'], 1)
        self.assertEqual([r['event'] for r in evidence['markers']],
                         ['focused_saved_end', 'focused_end'])
        self.assertEqual(evidence['markers'][0]['source_line'], 2)

    def test_pool_pause_and_unavailable_fields_preserved(self):
        rows = []
        for run_id, pause in [('a', 0), ('b', 10)]:
            rows.extend([(10, {'event': 'pool_run', 'run_id': run_id,
                'parameters': {'connection_round_pause_ms': pause},
                'source_directory': '/saved/v3-prepared/' + run_id,
                'execution_status': 'completed', 'valid_for_comparison': True,
                'connections': {'processes': [], 'observed_records': 5}}),
                (11, {'event': 'pool_memory', 'run_id': run_id, 'status': 'observed',
                      'processes': [{'fields': {'VmHugetlb': {'status': 'not_collected', 'max_bytes': None}}}]})])
        evidence = report.pool_evidence(rows)
        self.assertEqual(len(evidence['runs']), 2)
        self.assertEqual([r['parameters']['connection_round_pause_ms'] for r in evidence['runs']], [0, 10])
        self.assertIsNone(evidence['runs'][0]['memory'][0]['fields']['VmHugetlb']['max_bytes'])
        with self.assertRaisesRegex(ValueError, 'duplicate pool'):
            report.pool_evidence(rows + [rows[0]])

    def test_compaction_preserves_windows_and_unknowns(self):
        original_os = ['after', 'c', 'r', 'client', 100, 'boot', 100, 'host.intr', 'count', 'valid', 0, 9, None, None]
        data = {'os_columns': list('abcdefghijklmno')[:14], 'os_rows': [original_os],
                'irq_columns': list('abcdefghijkl'), 'irq_rows': [
                    ['after', 'c', 'r', 'client', 100, '2069', 'ceq', 192, 'count', 'valid', 0, 7]],
                'runs': [{'campaign': 'after', 'metadata': {'run_id': 'r'}, 'rpc': {'p99_ns': None},
                          'roles': {'client': {'resource': {'cpu': 0}, 'proc': {'cpu': None}}}}]}
        compact = report.compact(copy.deepcopy(data))
        row = compact['os_rows'][0]
        self.assertEqual(compact['os_contexts'][row[0]] + compact['os_metrics'][row[1]] + row[2:], original_os)
        self.assertEqual(compact['run_tables']['rpc']['rows'], [[0, 'client', None]])
        self.assertEqual(compact['run_tables']['resource']['rows'], [[0, 'client', 0]])
        self.assertEqual(compact['irq_rows'][0][2:], [0, 7])


if __name__ == '__main__':
    unittest.main()
