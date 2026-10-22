#!/usr/bin/env python3
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import os_record_analysis as log


class OsRecordAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'terminal'
        self.previous = {'sources': [], 'conditions': [{'id': 'condition',
            'parameters': {'transport': 'urma', 'payload_bytes': 64, 'method': 'serialize_cpu'},
            'runs': [{'metadata': {'plan': 'v2-diagnostic-control', 'run_id': 'control'}}]}]}

    def os_row(self):
        return {'event': 'os_run', 'run_id': 'control', 'read_truncated': False, 'read_errors': {},
                'segments': [{'identity': {'role': 'server'}, 'availability': {}, 'disks': {}, 'irqs': {},
                    'metric_tables': [{'prefix': 'process.cpu',
                        'columns': ['name', 'unit_id', 'window_id', 'status_id', 'delta'],
                        'rows': [['user_ticks', 0, 1, 0, 5]]}]}],
                'metric_dictionary': {'schema_version': 1, 'indexing': 'zero_based',
                    'units': ['USER_HZ_ticks'], 'statuses': ['valid_delta'], 'windows': [[1, 2], [10, 30]]}}

    def parse(self, rows):
        self.path.write_text('shell prompt\n' + '\n'.join(json.dumps(row) for row in rows) + '\n')
        return log.parse_evidence(self.path, self.previous)

    def test_dictionary_resolves_own_window_and_does_not_fill_absence(self):
        row = self.os_row()
        metric = log.decode_metrics(row, row['segments'][0])['process.cpu.user_ticks']
        self.assertEqual(metric, {'delta': 5, 'unit': 'USER_HZ_ticks', 'status': 'valid_delta', 'window': [10, 30]})
        compact = log.compact_summary(self.parse([row]))
        values = dict(zip(compact['os_columns'], compact['os_rows'][0]))
        self.assertEqual(values['user_ticks'], 5)
        self.assertIsNone(values['system_ticks'])
        self.assertIsNone(values['pss_max_bytes'])

    def test_bad_indices_and_vector_length_are_reported(self):
        for value in (-1, True, 5):
            row = self.os_row()
            row['segments'][0]['metric_tables'][0]['rows'][0][1] = value
            result = self.parse([row])
            self.assertEqual(result['issues'][0]['kind'], 'invalid_os_schema')
        row['segments'][0]['metric_tables'][0]['rows'][0].pop()
        self.assertEqual(self.parse([row])['issues'][0]['kind'], 'invalid_os_schema')

    def test_same_control_is_deduplicated_but_conflict_is_visible(self):
        row = self.os_row()
        self.assertEqual(len(self.parse([row, row])['os']), 1)
        changed = self.os_row()
        changed['segments'][0]['metric_tables'][0]['rows'][0][-1] = 9
        result = self.parse([row, changed])
        self.assertEqual(result['issues'][0]['kind'], 'conflicting_os_run')
        self.assertEqual(result['os']['control']['segments'][0]['metrics']['process.cpu.user_ticks']['delta'], 5)

    def test_profile_match_requires_all_condition_dimensions(self):
        p = self.previous['conditions'][0]['parameters']
        self.assertEqual(log.match_condition(p, self.previous['conditions']), ['condition'])
        self.assertEqual(log.match_condition({**p, 'method': 'iobuf_cpu'}, self.previous['conditions']), [])
        ambiguous = self.previous['conditions'] * 2
        self.assertEqual(len(log.match_condition(p, ambiguous)), 2)

    def test_missing_profile_context_cannot_reuse_other_file(self):
        result = self.parse([{'event': 'profile_scope', 'mode': 'perf-record'},
                             {'event': 'profile_capture', 'run_id': 'unknown', 'role': 'server'}])
        self.assertEqual(result['issues'][0]['kind'], 'missing_profile_context')

    def test_unresolved_top_and_process_percent_are_kept_without_children_sum(self):
        rows = [{'event': 'profile_scope', 'mode': 'perf-record'},
                {'event': 'profile_run', 'run_id': 'record',
                 'parameters': self.previous['conditions'][0]['parameters']}]
        for report, percent in [('self', 20.0), ('children', 80.0)]:
            rows.append({'event': 'perf_symbol', 'run_id': 'record', 'role': 'server', 'report': report,
                         'percent_by_original_column': {'Overhead': percent}, 'samples_column': 12,
                         'dso': 'libc.so.6', 'symbol': '[.] 0x99cf0', 'unresolved_address': True,
                         'symbol_truncated': False, 'tid': 9, 'comm': 'worker'})
        compact = log.compact_summary(self.parse(rows))
        self.assertEqual(compact['profiles'][0]['roles']['server']['top_self'][0][1], 20.0)
        self.assertEqual(compact['symbols'][0], ['libc.so.6', '[.] 0x99cf0', False, True])
        self.assertNotIn('client', compact['profiles'][0]['roles'])

    def test_bad_json_records_line_and_source_hash(self):
        self.path.write_text('shell\n{"event":\n')
        events, source, issues = log.read_events(self.path)
        self.assertEqual(events, [])
        self.assertEqual(issues, [{'line': 2, 'kind': 'invalid_json'}])
        self.assertEqual(len(source['sha256']), 64)


if __name__ == '__main__':
    unittest.main()
