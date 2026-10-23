#!/usr/bin/env python3
"""Regression checks against the two immutable returned terminal logs."""
from collections import Counter
import unittest

import analyze


class ReturnedEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.evidence = analyze.generate(
            analyze.ROOT / 'tmp_log/20261023/1400-013',
            analyze.ROOT / 'tmp_log/20261023/1405-014',
            analyze.ROOT / 'tmp_log/20261023/1256-012')

    def test_json_and_completion_are_separate_from_retirement(self):
        e = self.evidence
        self.assertTrue(all(not s['parse_issues'] for s in e['sources']))
        self.assertEqual(e['tabular_parser_diagnostics']['conflicts'], [])
        endings = [r for r in e['markers'] if r['event'] == 'focused_end']
        self.assertEqual(len(endings), 2)
        self.assertTrue(all(r['capture_status'] == 'completed' and r['print_returncode'] == 0
                            for r in endings))
        functional = [r for r in e['markers'] if r['event'] == 'overview_plan']
        self.assertEqual(sum(r['planned_runs'] for r in functional), 31)
        self.assertTrue(all(r['status'] == 'passed' and r['missing_runs'] == 0 for r in functional))

    def test_new_os_fields_complete_and_boot_stable_within_f2(self):
        rows = [r for r in self.evidence['os']['contexts'] if r['phase'] in ('before', 'after')]
        self.assertEqual(len(rows), 192)
        self.assertTrue(all(not r['read_errors'] and not r['read_truncated'] and
                            not r['required_missing'] and r['omitted_metric_observations'] == 0 for r in rows))
        summary = self.evidence['summary']['os']
        self.assertEqual(summary['before']['boot_ids_by_role'], summary['after']['boot_ids_by_role'])
        self.assertNotEqual(summary['before']['boot_ids_by_role'],
                            summary['old_D_reprint']['boot_ids_by_role'])
        for phase in ('before', 'after'):
            self.assertGreater(summary[phase]['metrics']['host.memory.MemAvailable']['distribution']['min'], 0)

    def test_old_reprint_restores_only_projection_and_preserves_common_windows(self):
        rows = self.evidence['old_reprint_comparison']['rows']
        self.assertEqual(len(rows), 70)
        self.assertTrue(all(r['raw_read_bytes_equal'] and r['raw_read_lines_equal'] and
                            not r['changed_common_metrics'] and not r['required_still_missing'] and
                            r['new_omitted_observations'] == 0 for r in rows))
        restored = Counter(name for r in rows for name in r['restored_required'])
        self.assertEqual(len(restored), 8)
        self.assertEqual(set(restored.values()), {53})

    def test_retirement_remains_failed_despite_completed_rpc(self):
        runs = self.evidence['retirement']['runs']
        self.assertEqual(len(runs), 6)
        for run in runs:
            self.assertEqual(run['execution_status'], 'completed')
            self.assertEqual(len(run['pools']), 2)
            for pool in run['pools']:
                self.assertEqual(pool['missing_counters'], [])
                fields = pool['fields']
                self.assertEqual(fields['retire_completions']['last'], 0)
                attempts = fields['retire_attempts']['last']
                self.assertGreater(attempts, 0)
                for name in ('retire_wait_calls', 'retire_wait_events', 'retire_notify_fd_ready',
                             'retire_blocked_notification_empty'):
                    self.assertEqual(fields[name]['last'], attempts)

    def test_record_decode_complete_but_top_selection_is_not_full_export(self):
        s = self.evidence['summary']['profiles']
        self.assertEqual(s['runs'], 16)
        self.assertEqual(s['decode_statuses'], {'valid': 32})
        self.assertEqual(s['coverage_statuses'], {'valid': 32})
        self.assertEqual(s['source_tables_truncated'], 0)
        self.assertEqual(s['tables_with_lost_samples'], 0)
        self.assertEqual(s['unprinted_tid_selections'], 257)
        self.assertEqual(s['unprinted_symbol_rows_across_tables'], 22160)

    def test_thread_omissions_and_identity_not_erased(self):
        t = self.evidence['threads']
        self.assertEqual(len(t['rows']), 2821)
        self.assertEqual(len(t['contexts']), 224)
        self.assertEqual(sum(c['thread_population']['omitted_records'] for c in t['contexts']), 252)
        self.assertEqual(analyze.phase('/x/wire-before-test/run/a'), 'old_wire_before_reprint')
        self.assertEqual(analyze.phase('/x/owner-rx/after/results/a'), 'after')


if __name__ == '__main__':
    unittest.main()
