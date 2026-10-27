import contextlib
import copy
import io
import json
from pathlib import Path
import unittest
from unittest import mock

import analyze
import baseline_terminal
import convergence_workflow as w
import test_convergence_workflow as fixtures
from test_v2_plans import argv_for


class DispatchLimitTests(unittest.TestCase):
    setUp = fixtures.ConvergenceTests.setUp
    save_runs = fixtures.ConvergenceTests.save_runs
    complete_capacity = fixtures.ConvergenceTests.complete_capacity
    complete_reply_dispatch = fixtures.ConvergenceTests.complete_reply_dispatch
    new_gate = fixtures.ConvergenceTests.new_gate

    def prepare_candidate(self):
        reference, _, _ = self.complete_reply_dispatch()
        gate, hashes = self.new_gate()
        output = self.root / 'dispatch-limit'
        with contextlib.redirect_stdout(io.StringIO()):
            plan, index = w.prepare(None, output, 'dispatch-limit', gate,
                                   reference=reference, point='capacity-c64')
        return output, plan, index, hashes

    def test_only_candidate_server_changes_and_counts_are_fixed(self):
        output, plan, index, hashes = self.prepare_candidate()
        self.assertEqual([e['process_pair_runs'] for e in index['plans']], [5, 15])
        self.assertAlmostEqual(index['workload_seconds_lower_bound'], 258.5)
        self.assertEqual(plan['binary_requirements'], hashes)
        base, candidate = plan['cases'][-2:]
        self.assertEqual({k for k in base if base[k] != candidate[k]},
                         {'convergence_arm', 'server_shared_timer_dispatch_limit'})
        self.assertEqual(argv_for(plan, 'client', base), argv_for(plan, 'client', candidate))
        for c in plan['cases']:
            self.assertIn('--urma_shared_timer_dispatch_limit=16', argv_for(plan, 'client', c))
            self.assertIn('--urma_shared_timer_dispatch_limit=' + str(c['server_shared_timer_dispatch_limit']),
                          argv_for(plan, 'server', c))
        self.assertFalse((output / 'results').exists())

    def test_hidden_candidate_dependent_flag_rejected(self):
        _, plan, _ = self.complete_reply_dispatch()
        plan['client']['argv'].append('--unexpected={convergence_arm}')
        with self.assertRaisesRegex(ValueError, 'beyond server owner budget'):
            w.dispatch_limit_from_retest(plan)

    def test_completed_candidate_validates_then_supports_same_binary_app_pair(self):
        output, plan, index, hashes = self.prepare_candidate()
        self.hashes = hashes
        for e in index['plans']:
            self.save_runs(output, e, w.load(output / e['plan_relative']))
            e.update(status='completed', analysis_status='completed')
        index['capture_status'] = 'completed'
        (output / 'workflow-index.json').write_text(json.dumps(index))
        w.validated_reference(output)
        app, gate = w.profile_plan(output, 'app', 'capacity-c64',
                                   [plan['cases'][-2]['convergence_arm'], plan['cases'][-1]['convergence_arm']])
        self.assertEqual(len(app['cases']), 2)
        self.assertEqual(gate['binary_requirements'], hashes)
        self.assertEqual([c['server_shared_timer_dispatch_limit'] for c in app['cases']], [16, 1])
        for c in app['cases']:
            self.assertEqual(w.workload_contract(app, c), w.workload_contract(plan, c))

    def test_old_reference_mutation_blocks_execution_before_runner(self):
        output, plan, index, _ = self.prepare_candidate()
        original = Path(index['retest_reference']['root']) / 'workflow-index.json'
        original.write_text(original.read_text() + '\n')
        with mock.patch.object(w, 'active_runners', return_value=[]), mock.patch.object(w, 'bounded_command') as runner:
            with self.assertRaisesRegex(ValueError, 'reference evidence changed'):
                w.execute(output, plan, index, command_runner=runner)
            runner.assert_not_called()

    def test_observed_per_role_value_required_not_inferred_from_flag(self):
        client = dict(record_type='transport_summary', transport='urma',
                      shared_timer_dispatch_limit=16, uncertain_posts=0, protocol_errors=0, write_errors=0)
        server = {**client, 'shared_timer_dispatch_limit': 1}
        coverage = dict(record_type='transport_coverage', complete=True)
        req = {'shared_timer_dispatch_limit_by_role': {'server': '1', 'client': '16'}}
        check = lambda c, s, r=req: analyze.validate_urma_features([c], [s, coverage], 'urma', r)['status']
        self.assertEqual(check(client, server), 'valid')
        self.assertEqual(check(server, client), 'invalid')
        for bad in (True, '1', 1.0, None):
            self.assertEqual(check(client, {**server, 'shared_timer_dispatch_limit': bad}), 'unverified')
        self.assertEqual(check(client, {**server, 'shared_timer_dispatch_limit': 16}), 'invalid')
        self.assertEqual(check(client, server, {'shared_timer_dispatch_limit_by_role': {'server': 0, 'client': 16}}), 'invalid')
        self.assertEqual(check(client, server, {'shared_timer_dispatch_limit_by_role': 'bad'}), 'invalid')

    def test_printed_limits_are_per_connection_not_summed_or_defaulted(self):
        records = [{'raw_summary': {'shared_timer_dispatch_limit': 1}}, {'raw_summary': {}}]
        role = {'application_profiles': {'transport': records}}
        actual = baseline_terminal.transport_values(role, True)['shared_timer_dispatch']
        self.assertEqual(actual['observed_limits'], {'1': 1, 'missing_or_invalid': 1})
        self.assertEqual(actual['status'], 'missing_or_partial')
        self.assertIsNone(actual['owners_per_nonempty_dispatch'])


if __name__ == '__main__':
    unittest.main()
