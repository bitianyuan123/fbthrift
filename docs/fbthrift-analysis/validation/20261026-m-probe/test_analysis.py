import copy
import importlib.util
import json
from pathlib import Path
import unittest

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location('m_probe_analysis', HERE / 'analyze.py')
ANALYSIS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ANALYSIS)


class ProbeReviewTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = (ANALYSIS.ROOT / 'tmp_log/20261026/1106-004').read_bytes()
        cls.rows = []
        for line in cls.raw.decode().splitlines():
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict) and value.get('event') == 'urma_baseline_capability_probe':
                cls.rows.append(value)

    def changed(self, mutate):
        rows = copy.deepcopy(self.rows)
        mutate(rows)
        return ANALYSIS.analyze(('\n'.join(json.dumps(row) for row in rows)).encode())

    def test_capture_is_eligible_without_more_help_or_device_claim(self):
        result = ANALYSIS.analyze(self.raw)
        self.assertEqual(result['status'], 'eligible_to_attempt_baseline')
        self.assertFalse(result['repeat_help_required'])
        self.assertEqual(result['baseline']['process_pairs'], 18)
        self.assertEqual(result['baseline']['execution_status'], 'not_executed')
        for row in result['endpoints']:
            self.assertEqual(row['corrected_version']['content_status'], 'unsupported')
            self.assertEqual(row['corrected_version']['reference_source_match'], 'unknown')
            self.assertEqual(row['optional_not_advertised'], ['bond_mode', 'bond_level', 'bw_unit'])
            self.assertEqual(row['device_communication'], 'not_tested')

    def test_required_flag_missing_is_rejected(self):
        result = self.changed(lambda rows: rows[0]['help']['options'].update(ctp='not_advertised'))
        self.assertEqual(result['status'], 'incomplete')
        self.assertEqual(result['endpoints'][0]['baseline_cli']['not_advertised_options'], ['ctp'])

    def test_loader_error_is_not_treated_as_unsupported_version(self):
        result = self.changed(lambda rows: rows[0]['version'].update(
            text='loader: error while loading shared libraries: liburma.so'))
        self.assertEqual(result['status'], 'incomplete')
        self.assertEqual(result['endpoints'][0]['corrected_version']['content_status'], 'error')

    def test_hash_change_and_duplicate_endpoint_are_rejected(self):
        result = self.changed(lambda rows: rows[0]['binary'].update(sha256='0' * 64))
        self.assertIn('endpoint_binary_hash_mismatch', result['issues'])
        result = self.changed(lambda rows: rows.append(copy.deepcopy(rows[0])))
        self.assertIn('expected_one_capture_for_each_endpoint', result['issues'])

    def test_sysfs_limits_and_unknown_values_are_not_passed(self):
        result = self.changed(lambda rows: rows[0]['device_inventory']['devices'][0]
                              ['attributes']['max_write_size'].update(value='1048576'))
        self.assertEqual(result['status'], 'incomplete')
        self.assertIn('capability_below_required_or_unknown:max_write_size', result['endpoints'][0]['issues'])
        result = self.changed(lambda rows: rows[0]['device_inventory']['devices'][0]
                              ['attributes']['max_jfr_depth'].update(status='missing'))
        self.assertEqual(result['status'], 'incomplete')

    def test_conflicting_available_sysfs_alias_not_silently_chosen(self):
        def mutate(rows):
            alias = copy.deepcopy(rows[0]['device_inventory']['devices'][0])
            alias['attributes']['max_jfs_sge']['value'] = '3'
            rows[0]['device_inventory']['devices'].append(alias)
        result = self.changed(mutate)
        self.assertIn('conflicting_sysfs_values', result['endpoints'][0]['issues'])

    def test_help_signal_and_stale_binary_gate(self):
        result = self.changed(lambda rows: rows[0]['help'].update(returncode=-15))
        self.assertEqual(result['status'], 'incomplete')
        result = self.changed(lambda rows: rows[0].update(binary_unchanged_after_commands=False))
        self.assertEqual(result['status'], 'incomplete')

    def test_six_case_argv_have_no_unadvertised_overrides(self):
        result = ANALYSIS.analyze(self.raw)
        self.assertEqual(len(result['baseline']['cases']), 6)
        for args in result['baseline']['cases']:
            self.assertIn(args[0], ANALYSIS.PROBE.COMMANDS)
            size = int(args[args.index('-s') + 1])
            self.assertLessEqual(size, 4096 if args[0].startswith('send_') else 268435456)
            for forbidden in ('--bond_mode', '--bond_level', '--bw_unit'):
                self.assertNotIn(forbidden, args + result['baseline']['common_endpoint_argv'])


if __name__ == '__main__':
    unittest.main()
