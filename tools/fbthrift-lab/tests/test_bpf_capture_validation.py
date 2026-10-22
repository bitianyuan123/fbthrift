import copy
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run import diagnostic_failure_only, profile_results, validate_bpf_capture, validate_plan


class BpfCaptureValidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.run = {
            'status': 'completed', 'workload_status': 'completed',
            'effective_plan': {'profile': {'mode': 'bpf-syscalls'}},
            'profiles': {r: {'status': 'valid_tool_exit', 'returncode': 0} for r in ('server', 'client')},
            'artifact_retrieval': {r: {'status': 'recorded'} for r in ('server', 'client')},
            'server_exit': {'returncode': 0}, 'client_exit': {'returncode': 0}}
        for role in ('server', 'client'):
            (self.root / role).mkdir()
            (self.root / role / (role + '.bpf-syscalls.txt')).write_text('@calls[12, 22]: 7\n')

    def test_missing_client_does_not_turn_server_capture_into_two_host_success(self):
        self.run['profiles']['client'] = {'status': 'not_installed'}
        validate_bpf_capture(self.run, self.root)
        self.assertEqual(self.run['status'], 'failed')
        self.assertEqual(self.run['workload_status'], 'completed')
        self.assertEqual(self.run['profiles']['server']['capture_validation']['status'], 'recorded')
        self.assertIn('client: profiler not_installed', self.run['error'])
        self.assertTrue(diagnostic_failure_only(self.run))
        self.run['client_exit']['returncode'] = 1
        self.assertFalse(diagnostic_failure_only(self.run))

    def test_empty_bookkeeping_and_missing_or_malformed_aggregate_fail(self):
        for content in (None, '', '@owned[12]: 1\n', '@calls[12, 22]: 1\n@wall_us[12, 22]:\nnot-a-bucket\n'):
            with self.subTest(content=content):
                run = copy.deepcopy(self.run)
                path = self.root / 'client/client.bpf-syscalls.txt'
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_text(content)
                validate_bpf_capture(run, self.root)
                self.assertEqual(run['status'], 'failed')
                self.assertEqual(run['profiles']['client']['capture_validation']['status'], 'incomplete')

    def test_explicit_server_only_profile_does_not_require_client(self):
        self.run['effective_plan']['profile']['roles'] = ['server']
        self.run['profiles']['client'] = {'status': 'not_requested'}
        validate_bpf_capture(self.run, self.root)
        self.assertEqual(self.run['status'], 'completed')
        self.assertNotIn('capture_validation', self.run['profiles']['client'])

    def test_successful_both_endpoints_and_offcpu_histogram(self):
        validate_bpf_capture(self.run, self.root)
        self.assertEqual(self.run['status'], 'completed')
        self.run['effective_plan']['profile']['mode'] = 'bpf-offcpu'
        for role in ('server', 'client'):
            (self.root / role / (role + '.bpf-offcpu.txt')).write_text('@offcpu_us[12, 1]:\n[1, 2) 3 |@@@|\n')
        validate_bpf_capture(self.run, self.root)
        self.assertEqual(self.run['status'], 'completed')

    def test_start_error_is_retained_when_no_profiler_was_created(self):
        class Host:
            def rpc(self, op):
                return {}
        result = profile_results(Host(), 'client', 'bpf-syscalls',
                                 {'status': 'not_installed', 'error': 'bpftrace missing'})
        self.assertEqual(result, {'status': 'not_installed', 'start_error': 'bpftrace missing'})

    def test_unrequested_role_is_explicit_and_does_not_poll_profiler(self):
        class Host:
            def rpc(self, op):
                raise AssertionError('unrequested profiler must not be queried')
        result = profile_results(Host(), 'client', 'bpf-syscalls', requested=False)
        self.assertEqual(result, {'status': 'not_requested'})

    def test_profile_cannot_request_no_roles_or_ambiguous_roles(self):
        plan = {'schema_version': 1, 'server': {'argv': ['server']},
                'client': {'argv': ['client']}, 'profile': {'mode': 'bpf-syscalls'}}
        for roles in ([], None, 'server', ['server', 'server'], ['unknown'], [{}]):
            with self.subTest(roles=roles), self.assertRaises(ValueError):
                plan['profile']['roles'] = roles
                validate_plan(plan)
        for roles in (['server'], ['client'], ['server', 'client']):
            plan['profile']['roles'] = roles
            validate_plan(plan)


if __name__ == '__main__':
    unittest.main()
