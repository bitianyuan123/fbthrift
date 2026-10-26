import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from host_agent import Agent, child_journal, poll_child


class ChildJournalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.item = {'process': Mock(pid=123, poll=Mock(return_value=255)),
                     'start_realtime_ns': 100500000000}

    def test_owned_pid_boot_time_filter_and_bounded_output(self):
        def run(argv, **kwargs):
            self.assertIn('_PID=123', argv)
            self.assertIn('-b', argv)
            self.assertIn('--since=@100.500000', argv)
            self.assertIn('--until=@102.900000', argv)
            self.assertIn('--lines=40', argv)
            self.assertEqual(kwargs['timeout'], 5)
            kwargs['stdout'].write(b'x' * 10000)
            kwargs['stderr'].write(b'y' * 1200)
            return subprocess.CompletedProcess(argv, 0)
        with patch('host_agent.subprocess.run', side_effect=run), patch('host_agent.time.time_ns', return_value=102900000000):
            value = child_journal(self.item, self.root, 'server')
        self.assertEqual(value['status'], 'recorded')
        self.assertEqual(value['stdout']['included_bytes'], 8192)
        self.assertEqual(value['stdout']['omitted_bytes'], 1808)
        self.assertEqual(value['stderr']['omitted_bytes'], 176)
        self.assertEqual((self.root/'server.journal.stdout').stat().st_size, 10000)
        self.assertIn('does not prove process generation', value['scope'])

    def test_first_exit_time_is_not_extended_by_delayed_or_repeated_queries(self):
        agent = Agent(); agent.root = self.root
        self.item['start_ticks'] = 1
        agent.children['server'] = self.item
        with patch('host_agent.time.time_ns', return_value=102900123999):
            self.assertEqual(agent.request({'op': 'poll'})['server']['returncode'], 255)
        with patch('host_agent.time.time_ns', return_value=999000000000), \
             patch('host_agent.subprocess.run', return_value=subprocess.CompletedProcess([], 0)) as command:
            for _ in range(2):
                agent.request({'op': 'poll'})
                value = agent.request({'op': 'child_journal', 'role': 'server'})
                self.assertEqual(value['end_realtime_ns'], 102900123999)
                self.assertIn('--until=@102.900123', command.call_args.args[0])
        self.assertEqual(self.item['end_realtime_ns'], 102900123999)

    def test_running_poll_has_no_exit_time_and_listening_records_first_exit(self):
        agent = Agent(); agent.root = self.root
        self.item['start_ticks'] = 1
        agent.children['server'] = self.item
        self.item['process'].poll.return_value = None
        self.assertIsNone(poll_child(self.item))
        self.assertNotIn('end_realtime_ns', self.item)
        self.item['process'].poll.return_value = 255
        with patch('host_agent.time.time_ns', return_value=102900000000):
            self.assertEqual(agent.request({'op': 'listening', 'role': 'server', 'port': 22115}),
                             {'status': 'exited', 'returncode': 255})
        self.assertEqual(self.item['end_realtime_ns'], 102900000000)

    def test_stop_records_real_child_exit_and_later_stop_preserves_it(self):
        agent = Agent()
        agent.request({'op': 'initialize', 'artifact_dir': str(self.root / 'real-child')})
        agent.request({'op': 'start', 'role': 'server',
                       'argv': [sys.executable, '-c', 'import time; time.sleep(30)']})
        try:
            with patch('host_agent.time.time_ns', return_value=102900000000):
                first = agent.request({'op': 'stop', 'role': 'server', 'grace_seconds': 1})
            self.assertIsNotNone(first['returncode'])
            self.assertEqual(agent.children['server']['end_realtime_ns'], 102900000000)
            with patch('host_agent.time.time_ns', return_value=999000000000):
                agent.request({'op': 'stop', 'role': 'server', 'grace_seconds': 1})
            self.assertEqual(agent.children['server']['end_realtime_ns'], 102900000000)
        finally:
            agent.close()

    def test_no_entries_not_equivalent_to_no_provider_error(self):
        with patch('host_agent.subprocess.run', return_value=subprocess.CompletedProcess([], 0)):
            self.assertEqual(child_journal(self.item, self.root, 'server')['status'], 'no_entries')

    def test_missing_tool_timeout_and_command_failure_preserve_status(self):
        for outcome, expected in ((FileNotFoundError(), 'unavailable'),
                                  (subprocess.TimeoutExpired('journalctl', 5), 'timeout'),
                                  (subprocess.CompletedProcess([], 1), 'command_failed')):
            mock = {'side_effect': outcome} if isinstance(outcome, Exception) else {'return_value': outcome}
            with self.subTest(expected=expected), patch('host_agent.subprocess.run', **mock):
                self.assertEqual(child_journal(self.item, self.root, 'server')['status'], expected)

    def test_running_unknown_or_missing_identity_does_not_query_global_journal(self):
        with patch('host_agent.subprocess.run') as command:
            self.item['process'].poll.return_value = None
            with self.assertRaises(ValueError): child_journal(self.item, self.root, 'server')
            self.item['process'].poll.return_value = 255
            self.item.pop('start_realtime_ns')
            self.assertEqual(child_journal(self.item, self.root, 'server')['status'], 'unavailable')
            agent = Agent(); agent.root = self.root
            with self.assertRaises(KeyError): agent.request({'op':'child_journal','role':'unknown'})
            command.assert_not_called()

    def test_backwards_clock_is_not_used_as_unbounded_log_window(self):
        with patch('host_agent.subprocess.run') as command, patch('host_agent.time.time_ns', return_value=1):
            self.assertEqual(child_journal(self.item, self.root, 'server')['reason'], 'realtime_clock_moved_backwards')
            command.assert_not_called()


if __name__ == '__main__': unittest.main()
