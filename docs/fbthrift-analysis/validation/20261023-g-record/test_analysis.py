#!/usr/bin/env python3
import copy
import unittest

import analyze


class SavedRecordExpansionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = analyze.generate(analyze.ROOT / 'tmp_log/20261023/1400-013',
                                      analyze.ROOT / 'tmp_log/20261023/1500-015')

    def test_seven_old_runs_have_both_endpoints_and_no_read_truncation(self):
        c = self.result['coverage']
        self.assertEqual(c['runs'], 7)
        self.assertEqual(c['unique_run_ids'], 7)
        self.assertEqual(c['decode_statuses'], {'valid': 14})
        self.assertEqual(c['thread_coverage_statuses'], {'valid': 14})
        self.assertEqual(c['page_end_statuses'], {'page_complete': 7})
        self.assertEqual(c['page_read_errors'], 0)
        self.assertEqual(c['tables'], 28)
        self.assertEqual(c['source_tables_truncated'], 0)
        self.assertEqual(c['table_invalid_rows'], 0)
        self.assertEqual(c['tables_with_reported_lost_samples'], 0)
        self.assertFalse(c['callchains_printed'])

    def test_common_values_and_long_name_expansion_are_preserved(self):
        c = self.result['comparison']
        self.assertEqual(c['differences'], [])
        self.assertEqual(c['original_symbols'], 298)
        self.assertEqual(c['expanded_symbols'], 736)
        self.assertEqual(c['additional_symbol_rows'], 438)
        self.assertEqual(c['expanded_previously_truncated_names'], 18)
        self.assertEqual(c['identical_event_counts']['perf_tid_share'], 166)

    def test_omissions_are_kept_and_identity_is_f2_not_g1(self):
        c = self.result['coverage']
        self.assertEqual(c['top'], [8])
        self.assertEqual(c['thread_limits'], [4])
        self.assertEqual(c['unprinted_tid_selections'], 110)
        self.assertEqual(c['unprinted_symbol_rows'], 10517)
        groups = self.result['captured_binary_identity']['groups']
        self.assertEqual(len(groups), 2)
        hashes = {g['identity']['binaries'][0]['sha256'] for g in groups}
        self.assertEqual(hashes, {
            '381a8cc4d73922432dfd131a8376e64302744034f67dfb492a10b190274dd27f',
            '48411eb6ec2fc5c071d8672f689954bfe63b8b426ffb13824994944b12428c7b'})

    def test_a_numeric_change_cannot_be_accepted_as_a_reprint(self):
        old = {'event': 'perf_symbol', 'run_id': 'r', 'role': 'server', 'report': 'self',
               'tid': 1, 'rank': 1, 'symbol': 'long', 'symbol_truncated': True,
               'symbol_original_chars': 8, 'percent_by_original_column': {'Overhead': 1.0}}
        new = {**old, 'symbol': 'longname', 'symbol_truncated': False}
        self.assertEqual(analyze.compare([(10, old)], [(20, new)], {'r'})['differences'], [])
        changed = copy.deepcopy(new)
        changed['percent_by_original_column']['Overhead'] = 2.0
        self.assertTrue(analyze.compare([(10, old)], [(20, changed)], {'r'})['differences'])
        changed = {**new, 'symbol': 'bad_name'}
        self.assertTrue(analyze.compare([(10, old)], [(20, changed)], {'r'})['differences'])


if __name__ == '__main__':
    unittest.main()
