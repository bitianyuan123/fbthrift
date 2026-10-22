#!/usr/bin/env python3
import json
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import terminal_log_analysis as log


class TerminalLogAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def rows(self, section='cpu', qps=10, c=0):
        return [
            {'event': 'scope', 'section': section, 'columns': {
                'condition': ['transport', 'payload_bytes'], 'run': ['plan', 'run_id', 'status'],
                'rpc': ['window_index', 'successful_rpc_per_second', 'p99_ns'],
                'proc': ['status', 'average_cpu_cores']}},
            {'event': 'condition', 'c': c, 'id': 'same', 'v': ['tcp', 64], 'pairing_issues': []},
            {'event': 'run', 'c': c, 'r': 0, 'v': ['v2-diagnostic-control', '0000-case', 'completed']},
            {'event': 'rpc', 'c': c, 'r': 0, 'side': 'client', 'v': [0, qps, 100]},
            {'event': 'proc', 'c': c, 'r': 0, 'side': 'server', 'v': ['valid', 0.5]},
            {'event': 'end', 'next_offset': None, 'error_count': 0}]

    def parse(self, rows):
        path = self.root / 'log'
        path.write_text('shell prompt\n' + '\n'.join(json.dumps(row) for row in rows) + '\n')
        return log.parse_logs([path])

    def test_schema_decodes_values_and_keeps_source_lines(self):
        result = self.parse(self.rows())
        self.assertEqual(result['parse_issues'], [])
        self.assertEqual(result['conflicts'], [])
        condition = result['conditions'][0]
        self.assertEqual(condition['parameters'], {'transport': 'tcp', 'payload_bytes': 64})
        rpc = condition['runs'][0]['roles']['client']['rpc'][0]
        self.assertEqual(rpc['values']['successful_rpc_per_second'], 10)
        self.assertEqual(rpc['source_refs'][0]['line'], 5)
        self.assertEqual(result['coverage']['os_status'], 'not_returned_in_supplied_logs')

    def test_duplicate_sections_are_not_repeat_experiments(self):
        result = self.parse(self.rows() + self.rows('app', c=99))
        self.assertEqual(result['coverage']['system_runs'], 1)
        self.assertEqual(result['coverage']['deduplicated_metric_rows'], 2)
        rpc = result['conditions'][0]['runs'][0]['roles']['client']['rpc']
        self.assertEqual(len(rpc), 1)
        self.assertEqual(len(rpc[0]['source_refs']), 2)

    def test_conflicting_values_are_reported_and_never_averaged(self):
        result = self.parse(self.rows() + self.rows('app', qps=20))
        rpc = result['conditions'][0]['runs'][0]['roles']['client']['rpc']
        self.assertEqual([row['values']['successful_rpc_per_second'] for row in rpc], [10, 20])
        self.assertEqual(len(result['conflicts']), 1)

    def test_schema_mismatch_is_not_silently_zipped_or_zero_filled(self):
        rows = self.rows()
        rows[3]['v'].pop()
        result = self.parse(rows)
        self.assertEqual(result['parse_issues'][0]['kind'], 'schema_or_vector_mismatch')
        self.assertNotIn('client', result['conditions'][0]['runs'][0]['roles'])

    def test_new_page_cannot_reuse_missing_condition_context(self):
        rows = self.rows()
        result = self.parse(rows + [rows[0], rows[3]])
        self.assertEqual(result['parse_issues'][0]['kind'], 'missing_condition_context')

    def test_source_hash_and_profiles_do_not_become_system_measurements(self):
        result = self.parse(self.rows() + [
            {'event': 'profile_scope', 'mode': 'bpf-offcpu'},
            {'event': 'profile_run', 'run_id': 'new-profile'},
            {'event': 'profile_run', 'run_id': 'new-profile'}])
        self.assertEqual(result['coverage']['system_runs'], 1)
        self.assertEqual(result['coverage']['profile_unique_runs'], {'bpf-offcpu': 1})
        self.assertEqual(len(result['sources'][0]['sha256']), 64)

    def test_nonfinite_and_duplicate_json_are_rejected(self):
        for text in ('{"x":NaN}', '{"x":1,"x":2}'):
            with self.assertRaises(ValueError):
                log.strict_loads(text)

    def test_bad_json_like_line_is_an_explicit_parse_issue(self):
        path = self.root / 'broken'
        path.write_text('shell prompt\n{"event":"rpc",\n')
        result = log.parse_logs([path])
        self.assertEqual(result['sources'][0]['json_like_parse_errors'], [2])
        self.assertEqual(result['parse_issues'][0]['kind'], 'malformed_json_like_line')
        self.assertEqual(result['sources'][0]['sha256'], hashlib.sha256(path.read_bytes()).hexdigest())

    def test_each_source_requires_its_own_schema_context(self):
        first = self.root / 'first'
        second = self.root / 'second'
        first.write_text('\n'.join(json.dumps(row) for row in self.rows()) + '\n')
        second.write_text(json.dumps(self.rows()[3]) + '\n')
        result = log.parse_logs([first, second])
        rpc = result['conditions'][0]['runs'][0]['roles']['client']['rpc'][0]
        self.assertEqual(len(rpc['source_refs']), 1)
        self.assertEqual(result['sources'][1]['event_counts']['rpc'], 1)

    def test_missing_bpf_client_and_top_aggregate_counts_do_not_become_zero_wait(self):
        result = self.parse(self.rows() + [
            {'event': 'profile_scope', 'mode': 'bpf-syscalls'},
            {'event': 'profile_run', 'run_id': 'bpf-run', 'parameters': {'transport': 'tcp', 'payload_bytes': 64},
             'status': 'completed'},
            {'event': 'profile_capture', 'run_id': 'bpf-run', 'role': 'server', 'status': 'valid_tool_exit'},
            {'event': 'bpf_table', 'run_id': 'bpf-run', 'role': 'server', 'status': 'parsed'},
            {'event': 'bpf_aggregate', 'run_id': 'bpf-run', 'role': 'server', 'tid': 10,
             'aggregate_index': 0, 'kind': 'syscall', 'syscall_id': 22, 'calls': 5},
            {'event': 'profile_capture', 'run_id': 'bpf-run', 'role': 'client', 'status': 'not_started'},
            {'event': 'bpf_table', 'run_id': 'bpf-run', 'role': 'client', 'status': 'empty_aggregate'}])
        summary = log.compact_summary(result)
        run = summary['bpf_runs'][0]
        self.assertEqual(run['condition_ids_matching_printed_fields'], ['same'])
        self.assertEqual(run['roles']['server']['displayed_calls_by_syscall'], {22: 5})
        self.assertEqual(run['roles']['client']['capture'][0]['status'], 'not_started')
        self.assertEqual(run['roles']['client']['displayed_buckets'], [])
        metrics = log.key_metrics(result)
        self.assertEqual(metrics['bpf'][0]['roles']['client']['all_tid_sample_counts'], {})
        self.assertIsNone(metrics['bpf'][0]['roles']['client']['displayed_syscall_counts']['22'])

    def test_chart_metrics_keep_distinct_runs_in_same_layer(self):
        second = self.rows()
        second[2]['v'][1] = '0001-another-repeat'
        result = self.parse(self.rows() + second)
        metrics = log.key_metrics(result)
        self.assertEqual(len(metrics['conditions'][0]['runs']), 2)
        summary = log.compact_summary(result)['conditions'][0]
        self.assertEqual(summary['layers'], {})
        self.assertEqual(len(summary['repeated_layer_runs']['v2-diagnostic-control']), 2)


if __name__ == '__main__':
    unittest.main()
