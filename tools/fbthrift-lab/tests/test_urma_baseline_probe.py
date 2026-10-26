import contextlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

MODULE_PATH = Path(__file__).parents[1] / 'urma_baseline_probe.py'
spec = importlib.util.spec_from_file_location('urma_baseline_probe', MODULE_PATH)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)

COMMAND_LIST = ('Usage: urma_perftest command [command options]\nCommand syntax:\n'
                '  send_lat Test for send latency.\n  send_bw Test for send bandwidth.\n')
OPTION_HELP = COMMAND_LIST + 'Options:\n  --sge_num N\n  --ctp\n  --cq_mod N\n'


class BaselineProbeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='urma-baseline-probe-test-')
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def executable(self, body):
        p = self.root / 'perftest'
        p.write_text('#!/usr/bin/env python3\n' + body)
        p.chmod(0o700)
        return p

    def test_only_fixed_read_only_arguments(self):
        for args in (['urma_perftest'], ['urma_perftest', 'send_lat'],
                     ['urma_perftest', '--help', '--dev=foo'], ['urma_admin', 'show'],
                     ['urma_perftest', 'send_bw', '--help'],
                     ['urma_perftest', 'send_lat', '--help', '-d', 'foo'],
                     ['urma_perftest', 'send_lat', '-h']):
            with self.subTest(args=args), self.assertRaises(ValueError):
                probe.bounded_command(args)

    def test_nonzero_help_and_version_exit_is_preserved_not_load_failure(self):
        exe = self.executable(
            'import sys\n'
            'assert len(sys.argv)==2\n'
            'if sys.argv[1]=="--help":\n'
            f' print({OPTION_HELP!r})\n'
            'elif sys.argv[1]=="--version": print("The version remains undefined.")\n'
            'else: raise AssertionError("load attempted")\n'
            'sys.exit(255)\n')
        result = probe.probe(str(exe))
        self.assertEqual(result['status'], 'inventory_complete')
        self.assertEqual(result['help']['returncode'], 255)
        self.assertEqual(result['version']['returncode'], 255)
        self.assertEqual(result['version']['content_status'], 'undefined')
        self.assertIsNone(result['version']['reported_version'])
        self.assertEqual(result['version']['reference_source_match'], 'unknown')
        self.assertEqual(result['help']['options']['sge_num'], 'advertised')
        self.assertEqual(result['help']['options']['hugepage_size'], 'not_advertised')
        self.assertTrue(result['binary_unchanged_after_commands'])

    def test_recognized_version_does_not_claim_source_equivalence(self):
        features = probe.version_features({'status': 'complete', 'returncode': 255,
            'text': 'perftest_version: Version: A5-1.2.3\n'})
        self.assertEqual(features['content_status'], 'recognized')
        self.assertEqual(features['reported_version'], 'A5-1.2.3')
        self.assertEqual(features['reference_source_match'], 'unknown')

    def test_version_unknown_and_partial_output_not_recognized(self):
        for text in ('', 'Version 1.0', 'warning\nThe version remains undefined.'):
            with self.subTest(text=text):
                features = probe.version_features({'status': 'complete', 'returncode': 0,
                                                   'text': text})
                self.assertEqual(features['content_status'], 'unrecognized')
        features = probe.version_features({'status': 'output_limit', 'returncode': -9,
            'text': 'perftest_version: Version: A5-1.2.3'})
        self.assertEqual(features['content_status'], 'incomplete')

    def test_version_loader_error_is_not_inventory_complete(self):
        exe = self.executable('import sys\n'
            f'if sys.argv[1]=="--help": print({OPTION_HELP!r})\n'
            'else: print("error while loading shared libraries: liburma.so")\n')
        result = probe.probe(str(exe))
        self.assertEqual(result['version']['content_status'], 'error')
        self.assertEqual(result['status'], 'inventory_incomplete')

    def test_version_signal_is_not_inventory_complete(self):
        exe = self.executable('import os, signal, sys\n'
            f'if sys.argv[1]=="--help": print({OPTION_HELP!r})\n'
            'else:\n'
            ' print("perftest_version: Version: A5-1.2.3", flush=True)\n'
            ' os.kill(os.getpid(), signal.SIGTERM)\n')
        result = probe.probe(str(exe))
        self.assertEqual(result['version']['content_status'], 'signal')
        self.assertEqual(result['version']['returncode'], -15)
        self.assertEqual(result['status'], 'inventory_incomplete')

    def test_version_unknown_is_not_inventory_complete(self):
        exe = self.executable('import sys\n'
            f'if sys.argv[1]=="--help": print({OPTION_HELP!r})\n'
            'else: print("wrapper returned successfully")\n')
        result = probe.probe(str(exe))
        self.assertEqual(result['version']['content_status'], 'unrecognized')
        self.assertEqual(result['status'], 'inventory_incomplete')

    def test_version_error_cannot_hide_behind_undefined_output(self):
        features = probe.version_features({'status': 'complete', 'returncode': 1,
            'text': 'The version remains undefined.\nloader: symbol lookup error'})
        self.assertEqual(features['content_status'], 'error')

    def test_unsupported_version_is_not_help_documentation_error(self):
        text = ("/usr/bin/urma_perftest: unrecognized option '--version'\n" +
                OPTION_HELP + '  --err_timeout timeout before report error\n')
        features = probe.version_features({'status': 'complete', 'returncode': 255, 'text': text})
        self.assertEqual(features['content_status'], 'unsupported')
        self.assertIsNone(features['reported_version'])
        self.assertEqual(features['reference_source_match'], 'unknown')

    def test_unsupported_version_with_complete_help_is_complete_inventory(self):
        exe = self.executable('import sys\n'
            'if sys.argv[1]=="--help":\n'
            f' print({OPTION_HELP!r})\n'
            'else:\n'
            ' print("perftest: unrecognized option \'--version\'")\n'
            f' print({OPTION_HELP!r})\n'
            ' print("  --err_timeout time before report error")\n'
            'sys.exit(255)\n')
        result = probe.probe(str(exe))
        self.assertEqual(result['status'], 'inventory_complete')
        self.assertEqual(result['version']['content_status'], 'unsupported')
        self.assertEqual(result['readout_summary']['version_identity'], 'unknown')
        self.assertEqual(result['device_communication'], 'not_tested')

    def test_loader_error_precedes_version_unsupported(self):
        rejected = "perftest: unrecognized option '--version'\n" + OPTION_HELP
        for text in ('loader: symbol lookup error\n' + rejected,
                     rejected + '\nloader: symbol lookup error',
                     rejected + '\nerror while loading shared libraries: liburma.so'):
            with self.subTest(text=text):
                features = probe.version_features({'status': 'complete', 'returncode': 1,
                                                    'text': text})
                self.assertEqual(features['content_status'], 'error')

    def test_baseline_cli_does_not_require_optional_bond_or_units(self):
        fields = {'recognized_complete_help': True,
                  'options': {key: 'advertised' for key in probe.BASELINE_OPTIONS},
                  'commands': {key: 'advertised' for key in probe.COMMANDS}}
        fields['options'].update(bond_mode='not_advertised', bond_level='not_advertised',
                                 bw_unit='not_advertised')
        result = probe.baseline_cli_features(fields)
        self.assertEqual(result['status'], 'advertised')
        self.assertEqual(result['not_advertised_options'], [])
        fields['options']['ctp'] = 'not_advertised'
        result = probe.baseline_cli_features(fields)
        self.assertEqual(result['status'], 'incomplete')
        self.assertEqual(result['not_advertised_options'], ['ctp'])

    def test_baseline_cli_missing_help_or_commands_does_not_pass(self):
        fields = {'recognized_complete_help': True,
                  'options': {key: 'advertised' for key in probe.BASELINE_OPTIONS},
                  'commands': {key: 'advertised' for key in probe.COMMANDS}}
        del fields['commands']['read_bw']
        result = probe.baseline_cli_features(fields)
        self.assertEqual(result['status'], 'incomplete')
        self.assertEqual(result['unknown_commands'], ['read_bw'])
        fields['commands']['read_bw'] = 'advertised'
        fields['recognized_complete_help'] = False
        self.assertEqual(probe.baseline_cli_features(fields)['status'], 'incomplete')

    def test_unknown_output_not_false_unsupported(self):
        features = probe.help_features({'status': 'complete', 'text': 'loader: missing library'})
        self.assertFalse(features['recognized_complete_help'])
        self.assertEqual(set(features['options'].values()), {'unknown'})

    def test_signalled_help_does_not_certify_complete_inventory(self):
        features = probe.help_features({'status': 'complete', 'returncode': -15,
                                       'text': 'Usage: x send_lat --sge_num'})
        self.assertFalse(features['recognized_complete_help'])
        self.assertEqual(features['options']['ctp'], 'unknown')

    def test_truncated_output_does_not_certify_missing_options(self):
        features = probe.help_features({'status': 'output_limit',
                                       'text': COMMAND_LIST + 'Options:\n  --sge_num N'})
        self.assertFalse(features['recognized_complete_help'])
        self.assertEqual(features['options']['sge_num'], 'advertised')
        self.assertEqual(features['options']['ctp'], 'unknown')

    def test_option_boundaries_not_prefix_matching(self):
        features = probe.help_features({'status': 'complete',
            'text': COMMAND_LIST + 'Options:\n --sge_num_extra N\n --size_limit N\n --port N\n --server IP'})
        self.assertEqual(features['options']['sge_num'], 'not_advertised')
        self.assertEqual(features['options']['size'], 'not_advertised')
        self.assertEqual(features['options']['port'], 'advertised')

    def test_command_list_keeps_options_unknown(self):
        text = 'Input command invalid with argv[1]: --help.\n' + COMMAND_LIST
        features = probe.help_features({'status': 'complete', 'returncode': 255, 'text': text})
        self.assertEqual(features['content_status'], 'command_list')
        self.assertFalse(features['recognized_complete_help'])
        self.assertEqual(set(features['options'].values()), {'unknown'})
        self.assertEqual(features['commands']['send_lat'], 'advertised')

    def test_error_echo_is_not_option_advertisement(self):
        features = probe.help_features({'status': 'complete', 'returncode': 255,
            'text': 'unknown option --dev\n' + COMMAND_LIST})
        self.assertEqual(features['options']['dev'], 'unknown')
        self.assertEqual(features['selected_option_lines'], [])

    def test_fallback_requires_explicit_complete_command_rejection(self):
        rejection = {'status': 'complete', 'returncode': 255,
                     'text': 'Input command invalid with argv[1]: --help.\n' + COMMAND_LIST}
        self.assertTrue(probe.command_first_fallback_allowed(rejection, '--help'))
        self.assertFalse(probe.command_first_fallback_allowed(rejection, '--version'))
        for change in ({'status': 'timeout'}, {'returncode': -15}, {'text': COMMAND_LIST},
                       {'text': 'loader: error loading library'},
                       {'text': 'Input command invalid with argv[1]: --helpful.\n' + COMMAND_LIST}):
            with self.subTest(change=change):
                self.assertFalse(probe.command_first_fallback_allowed({**rejection, **change}, '--help'))

    def test_command_first_fallback_uses_only_four_fixed_forms(self):
        calls = self.root / 'calls.jsonl'
        exe = self.executable('import json, sys\n'
            f'with open({str(calls)!r}, "a") as log: log.write(json.dumps(sys.argv[1:])+"\\n")\n'
            'if len(sys.argv)==2:\n'
            f' print("Input command invalid with argv[1]: "+sys.argv[1]+".\\n"+{COMMAND_LIST!r})\n'
            'elif sys.argv[1:]==["send_lat", "--help"]:\n'
            f' print({OPTION_HELP!r})\n'
            'elif sys.argv[1:]==["send_lat", "--version"]: print("The version remains undefined.")\n'
            'else: raise AssertionError("load attempted")\n'
            'sys.exit(255)\n')
        result = probe.probe(str(exe))
        self.assertEqual(result['status'], 'inventory_complete')
        self.assertEqual(result['help']['argv'][1:], ['send_lat', '--help'])
        self.assertEqual(result['version']['argv'][1:], ['send_lat', '--version'])
        self.assertEqual(result['version']['content_status'], 'undefined')
        self.assertEqual(result['version']['reference_source_match'], 'unknown')
        attempts = result['command_first_fallback']['top_level_attempts']
        self.assertEqual(len(attempts), 2)
        self.assertEqual([a['content_status'] for a in attempts], ['command_list', 'command_list'])
        self.assertEqual([json.loads(line) for line in calls.read_text().splitlines()],
                         [['--version'], ['--help'], ['send_lat', '--version'], ['send_lat', '--help']])

    def test_fallback_help_returned_as_version_remains_incomplete(self):
        exe = self.executable('import sys\n'
            'if len(sys.argv)==2:\n'
            f' print("Input command invalid with argv[1]: "+sys.argv[1]+".\\n"+{COMMAND_LIST!r})\n'
            'else:\n'
            f' print({OPTION_HELP!r})\n'
            'sys.exit(255)\n')
        result = probe.probe(str(exe))
        self.assertEqual(result['status'], 'inventory_incomplete')
        self.assertEqual(result['help']['content_status'], 'option_help')
        self.assertEqual(result['version']['content_status'], 'unrecognized')
        self.assertEqual(result['readout_summary']['option_help'], 'available')
        self.assertEqual(result['readout_summary']['version_identity'], 'unknown')
        self.assertEqual(result['device_communication'], 'not_tested')

    def test_loader_error_does_not_trigger_fallback(self):
        exe = self.executable('print("loader: failed to load liburma")\n')
        result = probe.probe(str(exe))
        self.assertEqual(result['status'], 'inventory_incomplete')
        self.assertFalse(result['command_first_fallback']['used'])

    def test_output_bound_and_timeout(self):
        exe = self.executable('import sys\nsys.stdout.write("x"*100000)\nsys.stdout.flush()\n')
        result = probe.bounded_command([str(exe), '--help'], limit=1024)
        self.assertEqual(result['status'], 'output_limit')
        self.assertEqual(result['captured_bytes'], 1024)
        self.assertLessEqual(result['bytes_read'], 1025)
        exe = self.executable('import time\ntime.sleep(60)\n')
        result = probe.bounded_command([str(exe), '--version'], timeout=0.1)
        self.assertEqual(result['status'], 'timeout')
        self.assertLess(result['elapsed_seconds'], 3)

    def test_missing_binary_never_launches(self):
        with mock.patch.object(probe, 'bounded_command', side_effect=AssertionError('no child')):
            result = probe.probe(str(self.root / 'absent'))
        self.assertEqual(result['status'], 'binary_unavailable')

    def test_binary_hash_and_limits(self):
        p = self.root / 'bin'
        p.write_bytes(b'abc')
        result = probe.binary_identity(p)
        self.assertEqual(result['sha256'], 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad')
        self.assertEqual(probe.binary_identity(p, limit=2)['status'], 'oversized')
        self.assertEqual(probe.binary_identity(self.root)['status'], 'not_regular')

    def test_sysfs_filter_uses_ubdev_and_preserves_missing(self):
        p = self.root / 'ubcore' / 'uburma0'
        (p / 'eids').mkdir(parents=True)
        (p / 'ubdev').write_text('bonding_dev_0\n')
        (p / 'max_jfs_sge').write_text('0x10\n')
        (p / 'eids' / 'eid2').write_text('::ffff:192.0.2.1\n')
        result = probe.device_inventory(self.root, 'bonding_dev_0', 2)
        self.assertEqual(result['matching_entries'], 1)
        entry = result['devices'][0]
        self.assertEqual(entry['attributes']['max_jfs_sge']['value'], '0x10')
        self.assertEqual(entry['attributes']['max_read_size']['status'], 'missing')
        self.assertEqual(entry['eid']['value'], '::ffff:192.0.2.1')

    def test_sysfs_missing_bonding_device_remains_unknown(self):
        result = probe.device_inventory(self.root, 'bonding_dev_0')
        self.assertEqual(result['matching_entries'], 0)
        self.assertIn('unknown', result['scope'])

    def test_device_count_and_field_size_bounds(self):
        for i in range(10):
            p = self.root / 'ubcore' / f'dev{i}'
            p.mkdir(parents=True)
            (p / 'max_jfs_sge').write_text('1' * 300)
        result = probe.device_inventory(self.root, limit=3)
        self.assertEqual((len(result['devices']), result['omitted_entries']), (3, 7))
        self.assertEqual(result['devices'][0]['attributes']['max_jfs_sge']['status'], 'oversized')

    def test_json_output_and_incomplete_exit(self):
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            rc = probe.main(['--binary', str(self.root / 'absent')])
        self.assertEqual(rc, 2)
        row = json.loads(stream.getvalue())
        self.assertEqual(row['event'], 'urma_baseline_capability_probe')
        self.assertIn('No workload', row['scope'])


if __name__ == '__main__':
    unittest.main()
