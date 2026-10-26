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

    def test_only_top_level_read_only_arguments(self):
        for args in (['urma_perftest'], ['urma_perftest', 'send_lat'],
                     ['urma_perftest', '--help', '--dev=foo'], ['urma_admin', 'show']):
            with self.subTest(args=args), self.assertRaises(ValueError):
                probe.bounded_command(args)

    def test_nonzero_help_and_version_exit_is_preserved_not_load_failure(self):
        exe = self.executable(
            'import sys\n'
            'assert len(sys.argv)==2\n'
            'if sys.argv[1]=="--help":\n'
            ' print("Usage: urma_perftest command\\n send_lat\\n send_bw\\n --sge_num N\\n --ctp\\n --cq_mod N")\n'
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
            'if sys.argv[1]=="--help": print("Usage: x send_lat --sge_num")\n'
            'else: print("error while loading shared libraries: liburma.so")\n')
        result = probe.probe(str(exe))
        self.assertEqual(result['version']['content_status'], 'error')
        self.assertEqual(result['status'], 'inventory_incomplete')

    def test_version_signal_is_not_inventory_complete(self):
        exe = self.executable('import os, signal, sys\n'
            'if sys.argv[1]=="--help": print("Usage: x send_lat --sge_num")\n'
            'else:\n'
            ' print("perftest_version: Version: A5-1.2.3", flush=True)\n'
            ' os.kill(os.getpid(), signal.SIGTERM)\n')
        result = probe.probe(str(exe))
        self.assertEqual(result['version']['content_status'], 'signal')
        self.assertEqual(result['version']['returncode'], -15)
        self.assertEqual(result['status'], 'inventory_incomplete')

    def test_version_unknown_is_not_inventory_complete(self):
        exe = self.executable('import sys\n'
            'if sys.argv[1]=="--help": print("Usage: x send_lat --sge_num")\n'
            'else: print("wrapper returned successfully")\n')
        result = probe.probe(str(exe))
        self.assertEqual(result['version']['content_status'], 'unrecognized')
        self.assertEqual(result['status'], 'inventory_incomplete')

    def test_version_error_cannot_hide_behind_undefined_output(self):
        features = probe.version_features({'status': 'complete', 'returncode': 1,
            'text': 'The version remains undefined.\nloader: symbol lookup error'})
        self.assertEqual(features['content_status'], 'error')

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
                                       'text': 'Usage: x send_lat --sge_num'})
        self.assertFalse(features['recognized_complete_help'])
        self.assertEqual(features['options']['sge_num'], 'advertised')
        self.assertEqual(features['options']['ctp'], 'unknown')

    def test_option_boundaries_not_prefix_matching(self):
        features = probe.help_features({'status': 'complete',
            'text': 'Usage: x send_lat --sge_num_extra --size_limit --port --server'})
        self.assertEqual(features['options']['sge_num'], 'not_advertised')
        self.assertEqual(features['options']['size'], 'not_advertised')
        self.assertEqual(features['options']['port'], 'advertised')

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
