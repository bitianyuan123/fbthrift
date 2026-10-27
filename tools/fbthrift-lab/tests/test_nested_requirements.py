"""Replay saved raw records through both runner and offline feature validation."""
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import analyze
import run


class NestedRequirementsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / '0001-saved'
        self.root.mkdir()

    def save(self, server_limit=16, client_limit=16, observed=None, requirements=None):
        parameters = {'transport': 'urma', 'transfer_mode': 'send', 'connections': 4,
                      'server_shared_timer_dispatch_limit': server_limit,
                      'client_shared_timer_dispatch_limit': client_limit}
        # Conflicting defaults prove case parameters override plan.variables.
        plan = {'variables': {'transport': 'tcp', 'server_shared_timer_dispatch_limit': 8,
                              'client_shared_timer_dispatch_limit': 9},
                'expected_transport': '{transport}',
                'urma_requirements': requirements if requirements is not None else {
                    'transfer_mode': '{transfer_mode}',
                    'shared_timer_dispatch_limit_by_role': {
                        'server': '{server_shared_timer_dispatch_limit}',
                        'client': '{client_shared_timer_dispatch_limit}'}}}
        original = {'schema_version': 1, 'run_id': self.root.name, 'repeat_index': 0,
                    'parameters': parameters, 'effective_plan': plan, 'status': 'completed'}
        for role, expected in (('client', client_limit), ('server', server_limit)):
            role_path = self.root / role
            role_path.mkdir(exist_ok=True)
            actual = (observed or {}).get(role, expected)
            transports = []
            for _ in range(4):
                record = {'schema_version': 1, 'record_type': 'transport_summary',
                          'transport': 'urma', 'transfer_mode': 'send', 'uncertain_posts': 0,
                          'protocol_errors': 0, 'write_errors': 0}
                if actual is not None:
                    record['shared_timer_dispatch_limit'] = actual
                transports.append(record)
            if role == 'client':
                summary = {'record_type': 'summary', 'phase': 'measure', 'transport': 'urma',
                           'window': {'begin_ns': 100, 'end_ns': 1100, 'success': 10,
                                      'error': 0, 'timeout': 0, 'cancelled': 0},
                           'latency_ns': {'count': 10, 'sum': 1000, 'min': 100, 'max': 100,
                                          'buckets': [{'upper_bound': 100, 'count': 10}]}}
                records = [summary, *transports]
            else:
                records = [{'record_type': 'server_summary', 'transport': 'urma',
                            'observed_transports': {'urma': 4, 'tcp': 0, 'other': 0}},
                           {'record_type': 'transport_coverage', 'complete': True}, *transports]
            (role_path / (role + '.jsonl')).write_text(''.join(json.dumps(r) + '\n' for r in records))
        (self.root / 'run.json').write_text(json.dumps(original))
        (self.root / 'proc.jsonl').write_text('')
        return original

    def validate_runner(self, original):
        result = copy.deepcopy(original)
        plan = result['effective_plan']
        variables = {**plan['variables'], **result['parameters']}
        run.check_run_evidence(result, self.root, run.expand(plan['expected_transport'], variables),
                               run.expand(plan['urma_requirements'], variables))
        return result

    def hashes(self):
        return {str(p.relative_to(self.root)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in self.root.rglob('*') if p.is_file()}

    def test_real_saved_nested_requirements_match_runner_for_both_arms_without_mutation(self):
        for server_limit in (16, 1):
            original = self.save(server_limit=server_limit)
            before, original_before = self.hashes(), copy.deepcopy(original)
            captured = self.validate_runner(original)
            analyzed = analyze.analyze_run(self.root)
            with self.subTest(server_limit=server_limit):
                self.assertEqual(captured['status'], 'completed')
                self.assertEqual(analyzed['status'], 'completed')
                self.assertEqual(analyzed['urma_feature_validation'], captured['urma_feature_validation'])
                self.assertEqual(analyzed['urma_feature_validation']['requirements']
                                 ['shared_timer_dispatch_limit_by_role'],
                                 {'server': str(server_limit), 'client': '16'})
                self.assertEqual(analyzed['transport_validation']['expected'], 'urma')
                self.assertEqual(original, original_before)
                self.assertEqual(before, self.hashes())

    def test_wrong_or_missing_observed_role_budget_remains_rejected(self):
        for role, value in (('server', 16), ('client', 1), ('server', None), ('client', None),
                            ('server', True), ('client', '16')):
            original = self.save(server_limit=1, observed={role: value})
            captured = self.validate_runner(original)
            analyzed = analyze.analyze_run(self.root)
            with self.subTest(role=role, observed=value):
                self.assertNotEqual(captured['status'], 'completed')
                self.assertNotEqual(analyzed['status'], 'completed')
                self.assertEqual(analyzed['urma_feature_validation'], captured['urma_feature_validation'])
                self.assertEqual(analyzed['execution_status'], 'completed')

    def test_invalid_nested_requested_budget_remains_rejected(self):
        for requested in (0, 17, 'bad', True, None):
            original = self.save(server_limit=requested, observed={'server': 1})
            captured = self.validate_runner(original)
            analyzed = analyze.analyze_run(self.root)
            with self.subTest(requested=requested):
                self.assertEqual(analyzed['urma_feature_validation']['status'], 'invalid')
                self.assertEqual(analyzed['urma_feature_validation'], captured['urma_feature_validation'])

    def test_missing_nested_variable_raises_without_changing_originals(self):
        original = self.save()
        original['effective_plan']['urma_requirements']['shared_timer_dispatch_limit_by_role']['server'] = '{missing}'
        (self.root / 'run.json').write_text(json.dumps(original))
        before = self.hashes()
        with self.assertRaises(KeyError):
            self.validate_runner(original)
        with self.assertRaises(KeyError):
            analyze.analyze_run(self.root)
        self.assertEqual(before, self.hashes())

    def test_legacy_flat_requirements_are_unchanged(self):
        original = self.save(requirements={'transfer_mode': '{transfer_mode}'})
        captured = self.validate_runner(original)
        analyzed = analyze.analyze_run(self.root)
        self.assertEqual(analyzed['status'], 'completed')
        self.assertEqual(analyzed['urma_feature_validation'], captured['urma_feature_validation'])

    def test_cli_saved_run_uses_real_analyzer_without_import_cycle(self):
        self.save(server_limit=1)
        before = self.hashes()
        result = subprocess.run([sys.executable, '-B', str(HERE / 'analyze.py'), str(self.root)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        analyzed = json.loads(result.stdout)
        self.assertEqual(analyzed['status'], 'completed')
        self.assertEqual(analyzed['urma_feature_validation']['requirements']['shared_timer_dispatch_limit_by_role'],
                         {'server': '1', 'client': '16'})
        self.assertEqual(before, self.hashes())


if __name__ == '__main__':
    unittest.main()
