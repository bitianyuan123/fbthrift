import copy
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import analyze
import poll_timer_plan as timer
import run
from test_v2_plans import fixture
import v2_plans
import connection_pool_lab


class PollTimerPlanTests(unittest.TestCase):
    def test_plan_labels_and_both_argv_are_mandatory(self):
        plan = fixture()
        timer.apply(plan, 1)
        run.validate_plan(plan)
        for mutate in [lambda p: p['cases'][0].update(shared_poll_timer=True),
                       lambda p: p['cases'][0].update(shared_poll_timer=2),
                       lambda p: p['cases'][0].pop('shared_poll_timer'),
                       lambda p: p['server']['argv'].append('--urma_shared_poll_timer=1'),
                       lambda p: p['client']['argv'].__setitem__(-1, '--urma_shared_poll_timer=0'),
                       lambda p: p['urma_requirements'].pop('shared_poll_timer')]:
            damaged = copy.deepcopy(plan)
            mutate(damaged)
            with self.subTest(damaged=damaged), self.assertRaisesRegex(ValueError, 'shared_poll_timer'):
                run.validate_plan(damaged)
        # Omitting both new label and new flags keeps old saved plans valid.
        run.validate_plan(fixture())

    def test_all_regenerated_v2_v3_cases_inherit_one_explicit_setting(self):
        base = fixture()
        timer.apply(base, 1)
        plans = list(v2_plans.generate(base, 'timer').values()) + list(
            connection_pool_lab.generate_plans(base, 'timer', connection_counts=(1, 4),
                rounds=5, repeats=1).values())
        for plan in plans:
            run.validate_plan(plan)
            for _, case in run.matrix(plan):
                self.assertEqual(case['shared_poll_timer'], 1)
                variables = {**plan.get('variables', {}), **case, 'run_id': 'fixture',
                    'artifact_dir': '/fixture', 'repeat_index': 0,
                    **{k: plan[k] for k in ('warmup_ms', 'duration_ms', 'drain_ms')}}
                for role in ('server', 'client'):
                    self.assertEqual(timer.flag_values(run.start_spec(plan[role], variables, role)['argv']), ['1'])

    def test_runtime_requires_both_roles_actual_boolean_or_zero_one(self):
        record = {'record_type': 'transport_summary', 'transport': 'urma',
            'shared_poll_timer': True, 'uncertain_posts': 0, 'protocol_errors': 0, 'write_errors': 0}
        coverage = {'record_type': 'transport_coverage', 'complete': True}
        check = lambda observed, requirement: analyze.validate_urma_features([record],
            [observed, coverage], 'urma', {'shared_poll_timer': requirement})
        for requirement in (True, 1, '1'):
            self.assertEqual(check(record, requirement)['status'], 'valid')
        self.assertEqual(check({**record, 'shared_poll_timer': 1}, '1')['status'], 'valid')
        for wrong in (False, 0, '1', 2, 1.0, None):
            self.assertEqual(check({**record, 'shared_poll_timer': wrong}, '1')['status'], 'invalid')
        missing = dict(record); missing.pop('shared_poll_timer')
        self.assertEqual(check(missing, '1')['status'], 'unverified')
        self.assertEqual(check(record, 'bogus')['status'], 'invalid')


if __name__ == '__main__':
    unittest.main()
