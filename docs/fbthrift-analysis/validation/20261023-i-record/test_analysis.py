#!/usr/bin/env python3
import copy
import json
import unittest
import analyze


class IRecordTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows, errors = analyze.terminal_objects(analyze.LOG)
        assert not errors
        cls.result = analyze.generate()

    def changed(self, event, mutation, **fields):
        rows = copy.deepcopy(self.rows)
        for _, row in rows:
            if row.get('event') == event and all(row.get(k) == v for k, v in fields.items()):
                mutation(row)
                return rows
        self.fail('mutation target missing')

    def test_two_new_profiles_and_omission_accounting(self):
        c = self.result['coverage']
        self.assertEqual(c['runs'], 2)
        self.assertEqual(c['printed_symbol_rows'], 220)
        self.assertEqual(c['omitted_symbol_rows_in_selected_tids'], 3808)
        self.assertEqual(c['unprinted_tid_details'], 36)
        self.assertEqual(c['sample_count_by_run_role'], {
            '0000-1bcbf3fc98': {'server': 819, 'client': 469},
            '0001-3556a5f06a': {'server': 1400, 'client': 848}})
        self.assertFalse(c['callchains_printed'])

    def test_known_timer_values_keep_counts_and_endpoint_denominator(self):
        timer = self.result['matched_primary_self_symbols'][0]
        self.assertEqual(timer['baseline']['percent_by_original_column']['Overhead'], 2.78)
        self.assertEqual(timer['cap_10us']['percent_by_original_column']['Overhead'], 4.01)
        self.assertEqual(timer['baseline']['samples_column'], 12)
        self.assertEqual(timer['cap_10us']['samples_column'], 31)
        self.assertEqual(timer['baseline']['source_line'], 271)
        self.assertEqual(timer['cap_10us']['source_line'], 434)
        # Rounded zero shares do not erase nonzero sample rows.
        self.assertTrue(any(s['samples_column'] > 0 and s['percent_by_original_column']['Overhead'] == 0
            for s in self.result['runs'][0]['roles']['client']['symbols'] if s['report'] == 'self'))

    def test_identity_not_borrowed_from_h_or_g(self):
        hashes = {g['identity']['binaries'][0]['sha256'] for g in self.result['identity']}
        self.assertIn('2ac900141ec87134d93efb4b9232a016fdaf450cf435a51540eff7198b94cd48', hashes)
        for prior in self.result['prior_control_identity']:
            self.assertTrue(hashes.isdisjoint(g['identity']['binaries'][0]['sha256'] for g in prior['groups']))
            self.assertFalse(prior['performance_numbers_merged'])

    def test_page_capture_and_table_failures_rejected(self):
        for event, mutation, message in [
            ('profile_end', lambda r: r.update(remaining_runs=1), 'incomplete profile page'),
            ('profile_capture', lambda r: r.update(returncode=1), 'capture failed'),
            ('perf_table', lambda r: r['source_state'].update(truncated=True), 'table loss'),
            ('profile_decode', lambda r: r['thread_coverage'].update(inventory_complete=False), 'coverage incomplete')]:
            with self.subTest(event=event), self.assertRaisesRegex(ValueError, message):
                analyze.analyze(self.changed(event, mutation))

    def test_hidden_execution_parameter_drift_rejected(self):
        with self.assertRaisesRegex(ValueError, 'non-cap resource/workload drift'):
            analyze.analyze(self.changed(None, lambda r: r['parameters'].update(tx_slots=273),
                                        run_id='0000-1bcbf3fc98'))

    def test_projection_missing_symbol_or_share_rejected(self):
        for event, error in [('perf_symbol', 'symbol omission'), ('perf_tid_share', 'TID share')]:
            rows = copy.deepcopy(self.rows)
            index = next(i for i, (_, r) in enumerate(rows) if r.get('event') == event)
            rows.pop(index)
            with self.assertRaisesRegex(ValueError, error):
                analyze.analyze(rows)

    def test_duplicate_profile_not_counted_as_new_sample(self):
        duplicate = next(p for p in self.rows if p[1].get('event') == 'profile_run')
        with self.assertRaisesRegex(ValueError, 'exactly two unique'):
            analyze.analyze(self.rows + [duplicate])

    def test_reproducible_checked_in_evidence(self):
        self.assertEqual(json.loads(analyze.OUTPUT.read_text()), self.result)


if __name__ == '__main__':
    unittest.main()
