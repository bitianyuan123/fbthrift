import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from host_agent import Agent
import sdk_resources as resources


def sample(second, ticks=0):
    return {'status': 'valid', 'pid': 123, 'expected_start_ticks': 50,
        'monotonic_begin_ns': int(second * 1e9), 'monotonic_end_ns': int(second * 1e9) + 100,
        'clock_ticks_per_second': 100,
        'stat': {'start_ticks': 50, 'user_ticks': ticks, 'system_ticks': 0, 'minor_faults': 0,
                 'major_faults': 0, 'last_cpu': 1, 'thread_count': 1},
        'placement_and_status': {'Cpus_allowed_list': '0-3', 'Mems_allowed_list': '0',
                                'voluntary_ctxt_switches': ticks, 'nonvoluntary_ctxt_switches': 0},
        'main_thread_migrations': 0, 'files': {},
        'schedstat': {'status': 'valid', 'runtime_ns': ticks * 10000000,
                      'runqueue_ns': ticks * 1000, 'timeslices': ticks}}


class SdkResourcesTests(unittest.TestCase):
    def test_explicit_window_and_normalized_cpu_preserve_scope(self):
        result = resources.summarize([sample(1, 20), sample(3, 120)])
        self.assertEqual(result['status'], 'valid')
        self.assertEqual(result['delta']['average_cpu_cores'], .5)
        self.assertEqual(result['delta']['user_seconds'], 1)
        self.assertEqual(result['delta']['main_thread_runqueue_ns'], 100000)
        self.assertIn('Not the perftest bandwidth window', result['scope'])
        self.assertNotIn('cpu_per_operation', result)

    def test_unavailable_samples_and_optional_fields_are_not_zero(self):
        self.assertIsNone(resources.summarize([{'status': 'process_exited'}])['delta'])
        left, right = sample(1), sample(2)
        left['schedstat'] = right['schedstat'] = {'status': 'not_found'}
        left['placement_and_status'] = right['placement_and_status'] = {}
        result = resources.summarize([left, right])
        self.assertIsNone(result['delta']['main_thread_runqueue_ns'])
        self.assertIsNone(result['delta']['voluntary_ctxt_switches'])
        self.assertEqual(result['delta']['minor_faults'], 0)

    def test_process_identity_and_counter_resets_are_rejected(self):
        for mutate, expected in (
            (lambda r: r.update(pid=124), 'identity_mismatch'),
            (lambda r: r['stat'].update(start_ticks=51), 'identity_mismatch'),
            (lambda r: r.update(monotonic_begin_ns=1000000000), 'invalid_window'),
            (lambda r: r['stat'].update(user_ticks=0), 'counter_reset_or_missing')):
            right = sample(2, 20)
            mutate(right)
            value = resources.summarize([sample(1, 10), right])
            self.assertEqual(value['status'], expected)
            self.assertIsNone(value['delta'])

    def test_collection_error_remains_partial_and_print_is_small(self):
        result = resources.summarize([sample(1), sample(2)], ['unsupported'] * 10)
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['omitted_errors'], 6)
        self.assertLess(len(json.dumps(result).encode()), 4096)

    def test_proc_input_limits_and_unavailable_frequency(self):
        with tempfile.TemporaryDirectory() as root:
            proc, system = Path(root) / 'proc', Path(root) / 'sys'
            base = proc / str(os.getpid())
            base.mkdir(parents=True)
            source = Path('/proc/self/stat').read_text()
            (base / 'stat').write_text(source)
            start = resources.parse_stat(source)['start_ticks']
            (base / 'status').write_text('Cpus_allowed_list:\t0-3\nMems_allowed_list:\t0\n')
            (base / 'schedstat').write_text('bad syntax')
            (base / 'numa_maps').write_text('a N0=1 N1=2\n' * 10000)
            result = resources.snapshot(os.getpid(), start, proc, system)
            self.assertEqual(result['status'], 'valid')
            self.assertEqual(result['files']['numa_maps']['included_bytes'], 32768)
            self.assertEqual(result['numa_mapping_pages']['status'], 'partial')
            self.assertEqual(result['schedstat']['status'], 'unrecognized')
            self.assertTrue(all(r['status'] == 'not_found' for r in result['last_cpu_info']['frequency_files'].values()))
            self.assertEqual(resources.snapshot(os.getpid(), start + 1, proc, system)['status'], 'unavailable')

    def test_real_owned_child_and_pid_identity_guard(self):
        with tempfile.TemporaryDirectory() as root:
            agent = Agent()
            agent.root = Path(root)
            agent.request({'op': 'start', 'role': 'server',
                           'argv': [sys.executable, '-c', 'import time; time.sleep(20)']})
            try:
                snapshot = agent.request({'op': 'sdk_snapshot', 'role': 'server'})
                self.assertEqual(snapshot['status'], 'valid')
                with patch('host_agent.process_start', return_value=-1), \
                     patch('sdk_resources.snapshot') as reader:
                    self.assertEqual(agent.request({'op': 'sdk_snapshot', 'role': 'server'})['status'], 'identity_mismatch')
                    reader.assert_not_called()
                with self.assertRaises(KeyError):
                    agent.request({'op': 'sdk_snapshot', 'role': 'unowned'})
            finally:
                agent.close()
            self.assertEqual(agent.request({'op': 'sdk_snapshot', 'role': 'server'})['status'], 'process_exited')


if __name__ == '__main__':
    unittest.main()
