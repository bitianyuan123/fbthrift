import contextlib
import copy
import hashlib
import io
import json
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import convergence_workflow as workflow
import binary_identity
import baseline_terminal
import run
import v2_plans
import connection_pool_lab
import convergence_supplement as supplement
from test_v2_plans import fixture, argv_for
from test_overview_report import run as analyzed_run


class ConvergenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.base = v2_plans.generate(fixture(), 'converge', diagnostic_points='overview')['diagnostic-control']
        self.source = self.root / 'source.json'
        self.source.write_text(json.dumps(self.base))
        self.hashes = {role: {'/test/bin/fbthrift_transport_lab_' + role: char * 64}
                       for role, char in (('server', 'a'), ('client', 'b'))}
        self.gate = self.root / 'functional'
        self.gate.mkdir()
        entries = []
        v2 = v2_plans.generate(fixture(), 'functional')
        v3 = connection_pool_lab.generate_plans(fixture(), 'pool-functional')
        for name in workflow.GATES:
            plan = v3['functional'] if name == 'v3-functional' else v2[name[3:]]
            entry = dict(id=name, suite='functional', selected=True, status='passed',
                process_pair_runs=len(run.matrix(plan)), result_relative='results/' + name, analysis_status='completed')
            self.save_runs(self.gate, entry, plan)
            entries.append(entry)
        (self.gate / 'workflow-index.json').write_text(json.dumps({'schema_version': 1, 'plans': entries}))

    def save_runs(self, root, entry, plan):
        directory = root / entry['result_relative']
        directory.mkdir(parents=True, exist_ok=True)
        (directory / 'plan.json').write_text(json.dumps(plan))
        runs = []
        layer = 'app' if entry['suite'] == 'app' else plan.get('profile', {}).get('mode', 'none')
        layer = 'baseline' if layer == 'none' else layer
        for index, (repeat, case) in enumerate(run.matrix(plan)):
            ident = f'{index:04}-fixture'
            folder = directory / ident
            folder.mkdir()
            analyzed = analyzed_run(layer=layer, name=ident, transport=case['transport'])
            analyzed['parameters'] = case
            analyzed['comparison_parameters'].update(case)
            analyzed['roles']['client']['summaries'][0]['window'].update(error=0, timeout=0, cancelled=0)
            analyzed['roles']['server'] = {'parse_errors': []}
            original = dict(schema_version=1, run_id=ident, repeat_index=repeat, parameters=case,
                effective_plan=plan, status='completed', transport_validation={'status': 'valid'},
                urma_feature_validation={'status': 'valid' if case['transport'] == 'urma' else 'not_requested'})
            (folder / 'run.json').write_text(json.dumps(original))
            for role in ('server', 'client'):
                (folder / (role + '-host.json')).write_text(json.dumps({'metadata': {
                    'hostname': role, 'kernel': 'test-kernel', 'machine': 'aarch64',
                    'binaries': {p: {'status': 'valid', 'sha256': sha} for p, sha in self.hashes[role].items()}}}))
            runs.append(analyzed)
        (root / 'analysis').mkdir(exist_ok=True)
        (root / 'analysis' / (entry['id'] + '.json')).write_text(json.dumps({'schema_version': 1, 'runs': runs}))

    def prepare(self, **kwargs):
        output = kwargs.pop('output', self.root / 'control')
        with contextlib.redirect_stdout(io.StringIO()):
            plan, index = workflow.prepare(self.source, output, 'control', self.gate, **kwargs)
        return output, plan, index

    def complete_control(self):
        output, plan, index = self.prepare()
        entry = index['plans'][0]
        self.save_runs(output, entry, plan)
        entry.update(status='completed', analysis_status='completed')
        index['capture_status'] = 'completed'
        (output / 'workflow-index.json').write_text(json.dumps(index))
        return output, plan, index

    def complete_gather(self):
        reference, _, _ = self.complete_control()
        output = self.root/'gather-shared'
        with contextlib.redirect_stdout(io.StringIO()):
            plan, index = workflow.prepare(None, output, 'gather', reference=reference, arms=['shared'])
        for entry in index['plans']:
            self.save_runs(output, entry, workflow.load(output/entry['plan_relative']))
            entry.update(status='completed', analysis_status='completed')
        index['capture_status'] = 'completed'
        (output/'workflow-index.json').write_text(json.dumps(index))
        return output, plan, index

    def test_explicit_app_supplement_is_readonly_and_does_not_redirect_control(self):
        calls = []
        def printer(path, **kwargs):
            calls.append((Path(path), kwargs['section']))
            kwargs['output'](json.dumps({'event': 'end', 'next_offset': None, 'error_count': 0, 'stop_reason': None}))
        app = self.root/'saved-app'
        with mock.patch.object(supplement, 'print_system', side_effect=printer), contextlib.redirect_stdout(io.StringIO()):
            result = supplement.main([str(self.root), '--app-directory', str(app),
                '--section', 'app', '--section', 'app-threads', '--section', 'app-cpu', '--section', 'control-cpu'])
        self.assertEqual(result, 0)
        self.assertEqual(calls, [(app, 'app'), (app, 'threads'), (app, 'cpu'), (self.root/'control', 'cpu')])
        self.assertFalse(app.exists())
        self.assertEqual(len(supplement.DEFAULT_SECTIONS), 5)

    def test_cpu_candidates_change_one_variable_and_keep_yield_disabled(self):
        output = self.root/'cpu-candidates'
        with contextlib.redirect_stdout(io.StringIO()):
            plan, index = workflow.prepare(self.source, output, 'cpu-candidates', self.gate)
        self.assertEqual([p['process_pair_runs'] for p in index['plans']], [8, 24])
        self.assertAlmostEqual(index['workload_seconds_lower_bound'], 413.6)
        # Compare generated options to the benchmark's actual gflags definitions.
        definitions = (Path(__file__).resolve().parents[3] / 'thrift/benchmark/transport_lab/TransportConfig.h').read_text()
        declared = set(re.findall(r'DEFINE_\w+\(\s*(urma_\w+)\s*,', definitions))
        for role in ('client', 'server'):
            for arg in argv_for(plan, role, plan['cases'][0]):
                if arg.startswith('--urma_'):
                    self.assertIn(arg[2:].split('=')[0], declared)
        for point in workflow.POINTS:
            cases = {c['convergence_arm']: c for c in plan['cases'] if c['convergence_point'] == point}
            self.assertEqual(set(cases), {'tcp', 'gather8', 'gather12', 'gather8-spin8us'})
            self.assertEqual({k for k in cases['gather8'] if cases['gather8'][k] != cases['gather8-spin8us'][k]}, {'convergence_arm', 'active_spin_ns'})
            left, right = cases['gather8'], cases['gather12']
            self.assertEqual({k for k in left if left[k] != right[k]}, {'convergence_arm', 'send_gather_parts'})
            for case in cases.values():
                for role in ('client', 'server'):
                    self.assertIn('--urma_yield_after_rx=0', argv_for(plan, role, case))
                    self.assertIn('--urma_spin_ns=' + str(case['active_spin_ns']), argv_for(plan, role, case))
                    self.assertIn('--urma_min_spin_ns=8000', argv_for(plan, role, case))
                    self.assertIn('--urma_send_gather_parts=' + str(case['send_gather_parts']), argv_for(plan, role, case))
        functional = workflow.load(output/'cpu-candidates-functional.json')
        for case in functional['cases']:
            self.assertIn('--verify_request=true', argv_for(functional, 'server', case))
            self.assertIn('--verify_payload=true', argv_for(functional, 'client', case))
        for entry in index['plans']:
            self.save_runs(output, entry, workflow.load(output/entry['plan_relative']))
            entry.update(status='completed', analysis_status='completed')
        index['capture_status'] = 'completed'
        (output/'workflow-index.json').write_text(json.dumps(index))
        for phase in ('app', 'perf-record'):
            diagnostic, gate = workflow.profile_plan(output, phase, 'multi', ['gather8', 'gather12'])
            self.assertEqual([c['send_gather_parts'] for c in diagnostic['cases']], [8, 12])
            self.assertEqual(gate['binary_requirements'], self.hashes)
        index['plans'][0]['status'] = 'failed'
        (output/'workflow-index.json').write_text(json.dumps(index))
        with self.assertRaisesRegex(ValueError, 'functional evidence missing'):
            workflow.profile_plan(output, 'app', 'multi', ['tcp', 'gather12'])

    def test_io_turn_uses_measured_spin_per_load_and_only_varies_poll_count(self):
        output = self.root/'io-turn'
        with contextlib.redirect_stdout(io.StringIO()):
            plan, index = workflow.prepare(self.source, output, 'io-turn', self.gate)
        self.assertEqual([p['process_pair_runs'] for p in index['plans']], [6, 18])
        self.assertAlmostEqual(index['workload_seconds_lower_bound'], 310.2)
        definitions = (Path(__file__).resolve().parents[3] / 'thrift/benchmark/transport_lab/TransportConfig.h').read_text()
        declared = set(re.findall(r'DEFINE_\w+\(\s*(urma_\w+)\s*,', definitions))
        for point, arm, spin in [('small', 'gather8', 50000), ('multi', 'gather8-spin8us', 8000)]:
            cases = {c['convergence_arm']: c for c in plan['cases'] if c['convergence_point'] == point}
            self.assertEqual(set(cases), {'tcp', arm, arm + '-turn1'})
            left, right = cases[arm], cases[arm + '-turn1']
            self.assertEqual({k for k in left if left[k] != right[k]}, {'convergence_arm', 'polls_per_turn'})
            self.assertEqual(left['active_spin_ns'], spin)
            for case in cases.values():
                for role in ('client', 'server'):
                    argv = argv_for(plan, role, case)
                    self.assertIn('--urma_polls_per_turn=' + str(case['polls_per_turn']), argv)
                    self.assertIn('--urma_poll_turn_ns=25000', argv)
                    self.assertIn('--urma_yield_after_rx=0', argv)
                    for arg in argv:
                        if arg.startswith('--urma_'):
                            self.assertIn(arg[2:].split('=')[0], declared)
        functional = workflow.load(output/'io-turn-functional.json')
        for case in functional['cases']:
            self.assertIn('--verify_request=true', argv_for(functional, 'server', case))
            self.assertIn('--verify_payload=true', argv_for(functional, 'client', case))
        for entry in index['plans']:
            self.save_runs(output, entry, workflow.load(output/entry['plan_relative']))
            entry.update(status='completed', analysis_status='completed')
        index['capture_status'] = 'completed'
        (output/'workflow-index.json').write_text(json.dumps(index))
        for phase in ('app', 'perf-record'):
            diagnostic, gate = workflow.profile_plan(output, phase, 'multi', ['tcp', 'gather8-spin8us'])
            self.assertEqual([c['active_spin_ns'] for c in diagnostic['cases']], [50000, 8000])
            self.assertEqual(gate['binary_requirements'], self.hashes)
        index['plans'][0]['status'] = 'failed'
        (output/'workflow-index.json').write_text(json.dumps(index))
        with self.assertRaisesRegex(ValueError, 'functional evidence missing'):
            workflow.profile_plan(output, 'app', 'multi', ['tcp', 'gather8-spin8us'])

    def test_selected_turn_keeps_measured_load_contract_and_profiles_both_points(self):
        output = self.root/'selected-turn'
        with contextlib.redirect_stdout(io.StringIO()):
            plan, index = workflow.prepare(self.source, output, 'selected-turn', self.gate)
        self.assertEqual([p['process_pair_runs'] for p in index['plans']], [4, 12])
        self.assertAlmostEqual(index['workload_seconds_lower_bound'], 206.8)
        for point, arm, spin in [('small', 'gather8-turn1', 50000), ('multi', 'gather8-spin8us-turn1', 8000)]:
            cases = {c['convergence_arm']: c for c in plan['cases'] if c['convergence_point'] == point}
            self.assertEqual(set(cases), {'tcp', arm})
            self.assertEqual(cases[arm]['active_spin_ns'], spin)
            self.assertEqual(cases[arm]['polls_per_turn'], 1)
            self.assertEqual(cases[arm]['poll_turn_ns'], 25000)
            self.assertEqual(cases[arm]['send_gather_parts'], 8)
        for entry in index['plans']:
            self.save_runs(output, entry, workflow.load(output/entry['plan_relative']))
            entry.update(status='completed', analysis_status='completed')
        index['capture_status'] = 'completed'
        (output/'workflow-index.json').write_text(json.dumps(index))
        for point, arm in [('small', 'gather8-turn1'), ('multi', 'gather8-spin8us-turn1')]:
            diagnostic, gate = workflow.profile_plan(output, 'app', point, ['tcp', arm])
            self.assertEqual([c['convergence_arm'] for c in diagnostic['cases']], ['tcp', arm])
            self.assertEqual(gate['binary_requirements'], self.hashes)

    def test_gate_requires_all_suites_originals_analysis_and_same_binary(self):
        gate = workflow.functional_gate(self.gate)
        self.assertEqual(gate['runs'], 31)
        self.assertEqual(gate['binary_requirements'], self.hashes)
        path = next((self.gate/'results/v3-functional').glob('*/client-host.json'))
        original = path.read_text()
        path.write_text(original.replace('b' * 64, 'c' * 64))
        with self.assertRaisesRegex(ValueError, 'executable differs'):
            workflow.functional_gate(self.gate)
        path.write_text(original)
        with self.assertRaisesRegex(ValueError, 'changed'):
            damaged = copy.deepcopy(gate)
            damaged['source_sha256']['workflow-index.json'] = '0' * 64
            workflow.assert_gate_unchanged(damaged)
        raw = next((self.gate/'results/v3-functional').glob('*/run.json'))
        raw.unlink()
        with self.assertRaisesRegex(ValueError, 'population mismatch'):
            workflow.functional_gate(self.gate)

    def complete_selected_turn(self):
        output = self.root / 'selected-turn'
        with contextlib.redirect_stdout(io.StringIO()):
            plan, index = workflow.prepare(self.source, output, 'selected-turn', self.gate)
        for entry in index['plans']:
            self.save_runs(output, entry, workflow.load(output / entry['plan_relative']))
            entry.update(status='completed', analysis_status='completed')
        index['capture_status'] = 'completed'
        (output / 'workflow-index.json').write_text(json.dumps(index))
        return output, plan, index

    def test_capacity_reuses_verified_artifact_and_fixes_maximum_resource_budget(self):
        reference, parent, _ = self.complete_selected_turn()
        output = self.root / 'capacity'
        with contextlib.redirect_stdout(io.StringIO()):
            plan, index = workflow.prepare(None, output, 'capacity', reference=reference)
        self.assertEqual([p['process_pair_runs'] for p in index['plans']], [6, 18])
        self.assertAlmostEqual(index['workload_seconds_lower_bound'], 310.2)
        self.assertEqual(plan['binary_requirements'], self.hashes)
        self.assertEqual(plan['capacity_contract']['pool_budget_inflight'], 256)
        self.assertEqual(plan['client'], parent['client'])
        server = copy.deepcopy(plan['server'])
        server['argv'] = [a for a in server['argv'] if not a.startswith('--max_requests=')]
        self.assertEqual(server, parent['server'])
        for arm in ('tcp', 'gather8-spin8us-turn1'):
            cases = [c for c in plan['cases'] if c['convergence_arm'] == arm]
            self.assertEqual([c['inflight'] for c in cases], [16, 64, 256])
            baseline = {k: v for k, v in cases[0].items() if k not in ('inflight', 'convergence_point')}
            for case in cases:
                self.assertEqual({k: v for k, v in case.items() if k not in ('inflight', 'convergence_point')}, baseline)
                self.assertEqual(case['connections'], 4)
                self.assertEqual(case['tx_slots'], 1040)
                self.assertEqual(case['rx_slots'], 1040)
                self.assertEqual(case['max_writes'], 512)
                self.assertEqual(workflow.measurement_signature({'effective_plan': plan, 'parameters': case})['layer'], 'baseline')
        for entry in index['plans']:
            self.save_runs(output, entry, workflow.load(output / entry['plan_relative']))
            entry.update(status='completed', analysis_status='completed')
        index['capture_status'] = 'completed'
        (output / 'workflow-index.json').write_text(json.dumps(index))
        diagnostic, gate = workflow.profile_plan(output, 'app', 'capacity-c256', ['tcp', 'gather8-spin8us-turn1'])
        self.assertEqual([c['inflight'] for c in diagnostic['cases']], [256, 256])
        self.assertIn('--observer_records=200000', argv_for(diagnostic, 'server', diagnostic['cases'][0]))
        self.assertEqual(gate['binary_requirements'], self.hashes)
        index['plans'][0]['status'] = 'failed'
        (output / 'workflow-index.json').write_text(json.dumps(index))
        with self.assertRaisesRegex(ValueError, 'functional evidence missing'):
            workflow.profile_plan(output, 'app', 'capacity-c256', ['tcp', 'gather8-spin8us-turn1'])

    def test_capacity_rejects_incomplete_or_wrong_reference_and_changed_binaries(self):
        reference, _, _ = self.complete_control()
        with self.assertRaisesRegex(ValueError, 'selected-turn'):
            workflow.capacity_plan(reference)
        reference, _, index = self.complete_selected_turn()
        index['capture_status'] = 'running'
        (reference / 'workflow-index.json').write_text(json.dumps(index))
        with self.assertRaisesRegex(ValueError, 'completed convergence'):
            workflow.capacity_plan(reference)
        index['capture_status'] = 'completed'
        (reference / 'workflow-index.json').write_text(json.dumps(index))
        host = next((reference / 'results/convergence-diagnostic-control').glob('*/client-host.json'))
        host.write_text(host.read_text().replace('b' * 64, 'c' * 64))
        with self.assertRaisesRegex(ValueError, 'executable differs'):
            workflow.capacity_plan(reference)

    def test_capacity_new_artifact_uses_standard_gate_without_redundant_control_runs(self):
        output = self.root / 'capacity-new'
        with contextlib.redirect_stdout(io.StringIO()):
            plan, index = workflow.prepare(self.source, output, 'capacity', self.gate)
        self.assertEqual([p['process_pair_runs'] for p in index['plans']], [6, 18])
        self.assertEqual(index['functional_gate']['runs'], 31)
        self.assertEqual(plan['binary_requirements'], self.hashes)
        self.assertIsNone(index['reference_control'])
        for kwargs in ({'reference': self.gate}, {'point': 'multi'}, {'arms': ['tcp']}):
            with self.assertRaises(ValueError):
                workflow.prepare(self.source, self.root / 'invalid', 'capacity', self.gate, **kwargs)

    def test_capacity_rejects_hidden_literal_concurrency_resources_and_low_admission(self):
        selected, _ = workflow.selected_turn_plan(self.base)
        for role, flag, value, reason in (
                ('client', 'inflight', 64, 'does not expand inflight'),
                ('server', 'urma_tx_slots', 272, 'does not expand server urma_tx_slots'),
                ('server', 'max_requests', 128, 'max_requests at least256')):
            changed = copy.deepcopy(selected)
            workflow.set_flag(changed, role, flag, value)
            with self.assertRaisesRegex(ValueError, reason):
                workflow.capacity_from_selected(changed)
        for key, value in (('transport', 'tcp'), ('transfer_mode', 'read'), ('polls_per_turn', 8)):
            changed = copy.deepcopy(selected)
            next(c for c in changed['cases'] if c['convergence_arm'] == 'gather8-spin8us-turn1')[key] = value
            with self.assertRaisesRegex(ValueError, 'arm label differs'):
                workflow.capacity_from_selected(changed)

    def complete_capacity(self):
        output = self.root / 'capacity-reference'
        with contextlib.redirect_stdout(io.StringIO()):
            plan, index = workflow.prepare(self.source, output, 'capacity', self.gate)
        for entry in index['plans']:
            self.save_runs(output, entry, workflow.load(output / entry['plan_relative']))
            entry.update(status='completed', analysis_status='completed')
        index['capture_status'] = 'completed'
        (output / 'workflow-index.json').write_text(json.dumps(index))
        return output, plan, index

    def complete_reply_dispatch(self):
        reference, _, _ = self.complete_capacity()
        output = self.root / 'reply-dispatch'
        with contextlib.redirect_stdout(io.StringIO()):
            plan, index = workflow.prepare(None, output, 'reply-dispatch',
                reference=reference, point='capacity-c64')
        for entry in index['plans']:
            self.save_runs(output, entry, workflow.load(output / entry['plan_relative']))
            entry.update(status='completed', analysis_status='completed')
        index['capture_status'] = 'completed'
        (output / 'workflow-index.json').write_text(json.dumps(index))
        return output, plan, index

    def test_reply_dispatch_reuses_gate_and_changes_only_method_at_explicit_capacity_point(self):
        reference, parent, parent_index = self.complete_capacity()
        before = copy.deepcopy(parent)
        expected_arms = ['tcp', 'gather8-spin8us-turn1', 'tcp-evb', 'gather8-spin8us-turn1-evb']
        for point in ('capacity-c64', 'capacity-c256'):
            output = self.root / ('dispatch-' + point)
            with contextlib.redirect_stdout(io.StringIO()):
                plan, index = workflow.prepare(None, output, 'reply-dispatch', reference=reference, point=point)
            self.assertEqual([e['process_pair_runs'] for e in index['plans']], [4, 12])
            self.assertEqual([e['suite'] for e in index['plans']], ['functional', 'diagnostic-control'])
            self.assertAlmostEqual(index['workload_seconds_lower_bound'], 206.8)
            self.assertEqual(index['functional_gate'], parent_index['functional_gate'])
            self.assertEqual(plan['binary_requirements'], self.hashes)
            self.assertIsNone(index['source_plan'])
            for role in ('server', 'client'):
                self.assertEqual(plan[role], parent[role])
            for repeat in range(3):
                self.assertEqual([c['convergence_arm'] for r, c in run.matrix(plan) if r == repeat], expected_arms)
            cases = {c['convergence_arm']: c for c in plan['cases']}
            for arm in workflow.REPLY_DISPATCH_ARMS:
                cpu, evb = cases[arm], cases[arm + '-evb']
                self.assertEqual({k for k in cpu if cpu[k] != evb[k]}, {'method', 'convergence_arm'})
                self.assertEqual(workflow.dispatch_contract(plan, cpu), workflow.dispatch_contract(plan, evb))
                self.assertIn('--method=serialize_cpu', argv_for(plan, 'client', cpu))
                self.assertIn('--method=serialize_evb', argv_for(plan, 'client', evb))
            functional = workflow.load(output / 'reply-dispatch-functional.json')
            self.assertEqual(functional['binary_requirements'], self.hashes)
            for case in functional['cases']:
                self.assertIn('--verify_payload=true', argv_for(functional, 'client', case))
                self.assertIn('--verify_request=true', argv_for(functional, 'server', case))
            self.assertIn('not exclusively', plan['reply_dispatch_contract']['scope'])
        self.assertEqual(parent, before)

    def test_reply_dispatch_rejects_noncapacity_incomplete_failed_or_changed_reference(self):
        selected, _, _ = self.complete_selected_turn()
        with self.assertRaisesRegex(ValueError, 'completed capacity'):
            workflow.reply_dispatch_plan(selected, 'capacity-c64')
        reference, _, index = self.complete_capacity()
        index_path = reference / 'workflow-index.json'
        index['capture_status'] = 'running'
        index_path.write_text(json.dumps(index))
        with self.assertRaisesRegex(ValueError, 'completed convergence'):
            workflow.reply_dispatch_plan(reference, 'capacity-c64')
        index['capture_status'] = 'completed'
        index['plans'][0]['status'] = 'failed'
        index_path.write_text(json.dumps(index))
        with self.assertRaisesRegex(ValueError, 'functional evidence missing'):
            workflow.reply_dispatch_plan(reference, 'capacity-c64')
        index['plans'][0]['status'] = 'completed'
        index['plans'][1]['analysis_status'] = 'running'
        index_path.write_text(json.dumps(index))
        with self.assertRaisesRegex(ValueError, 'completed and analyzed'):
            workflow.reply_dispatch_plan(reference, 'capacity-c64')
        index['plans'][1]['analysis_status'] = 'completed'
        index_path.write_text(json.dumps(index))
        host = next((reference / 'results/convergence-diagnostic-control').glob('*/server-host.json'))
        host.write_text(host.read_text().replace('a' * 64, 'c' * 64))
        with self.assertRaisesRegex(ValueError, 'executable differs'):
            workflow.reply_dispatch_plan(reference, 'capacity-c64')

    def test_reply_dispatch_rejects_arbitrary_source_gate_arms_and_implicit_points(self):
        reference, parent, _ = self.complete_capacity()
        for point in (None, 'small', 'multi', 'capacity-c16'):
            with self.assertRaisesRegex(ValueError, 'explicit point'):
                workflow.reply_dispatch_from_capacity(parent, point)
        for source, kwargs in ((self.source, {}), (None, {'gate_root': self.gate}),
                (None, {'arms': ['tcp']}), (None, {'arms': ['tcp', 'gather8-spin8us-turn1']})):
            with self.assertRaisesRegex(ValueError, 'no source/gate/arms'):
                workflow.prepare(source, self.root / 'rejected', 'reply-dispatch',
                    reference=reference, point='capacity-c64', **kwargs)
        with self.assertRaisesRegex(ValueError, 'reference-control'):
            workflow.prepare(None, self.root / 'rejected', 'reply-dispatch', point='capacity-c64')

    def test_reply_dispatch_rejects_literal_duplicate_method_and_method_dependent_workload(self):
        selected, _ = workflow.selected_turn_plan(self.base)
        parent, _ = workflow.capacity_from_selected(selected)
        split_option = copy.deepcopy(parent)
        index = split_option['client']['argv'].index('--method={method}')
        split_option['client']['argv'][index:index + 1] = ['--method', '{method}']
        split_plan, _ = workflow.reply_dispatch_from_capacity(split_option, 'capacity-c64')
        self.assertEqual([workflow.flag_values(argv_for(split_plan, 'client', c), 'method')
                          for c in split_plan['cases']],
                         [['serialize_cpu'], ['serialize_cpu'], ['serialize_evb'], ['serialize_evb']])
        for literal in ('serialize_cpu', 'serialize_evb'):
            changed = copy.deepcopy(parent)
            workflow.set_flag(changed, 'client', 'method', literal)
            with self.assertRaisesRegex(ValueError, 'exactly one method'):
                workflow.reply_dispatch_from_capacity(changed, 'capacity-c64')
        changed = copy.deepcopy(parent)
        changed['client']['argv'].append('--method={method}')
        with self.assertRaisesRegex(ValueError, 'exactly one method'):
            workflow.reply_dispatch_from_capacity(changed, 'capacity-c64')
        # The label may expand correctly while secretly changing an environment
        # or placement contract; only the client RPC method is allowed to vary.
        changed = copy.deepcopy(parent)
        changed['server'].setdefault('env', {})['DISPATCH_DEPENDENT'] = '{method}'
        with self.assertRaisesRegex(ValueError, 'beyond the RPC method'):
            workflow.reply_dispatch_from_capacity(changed, 'capacity-c64')

    def test_reply_dispatch_diagnostics_select_cpu_evb_or_same_method_transport_pair(self):
        reference, _, index = self.complete_reply_dispatch()
        for phase in ('app', 'perf-record'):
            for arms in (['tcp', 'tcp-evb'], ['gather8-spin8us-turn1', 'gather8-spin8us-turn1-evb'],
                         ['tcp-evb', 'gather8-spin8us-turn1-evb']):
                plan, gate = workflow.profile_plan(reference, phase, 'capacity-c64', arms)
                self.assertEqual([c['convergence_arm'] for c in plan['cases']], arms)
                self.assertEqual(len(run.matrix(plan)), 2)
                self.assertEqual(gate['binary_requirements'], self.hashes)
                for case in plan['cases']:
                    method = 'serialize_evb' if case['convergence_arm'].endswith('-evb') else 'serialize_cpu'
                    self.assertEqual(case['method'], method)
                    self.assertIn('--method=' + method, argv_for(plan, 'client', case))
            if phase == 'app':
                self.assertIn('--observer_records=200000', argv_for(plan, 'server', plan['cases'][0]))
        index['plans'][0]['status'] = 'failed'
        (reference / 'workflow-index.json').write_text(json.dumps(index))
        with self.assertRaisesRegex(ValueError, 'functional evidence missing'):
            workflow.profile_plan(reference, 'app', 'capacity-c64', ['tcp', 'tcp-evb'])

    def test_reply_dispatch_failed_byte_gate_blocks_control_and_prints_cpu_section(self):
        reference, _, _ = self.complete_capacity()
        output = self.root / 'reply-failure'
        with contextlib.redirect_stdout(io.StringIO()):
            plan, index = workflow.prepare(None, output, 'reply-dispatch', reference=reference, point='capacity-c64')
        calls = []
        def command(argv, timeout, log):
            calls.append(argv)
            return 2
        with mock.patch.object(workflow, 'active_runners', return_value=[]), \
                mock.patch.object(workflow, 'print_system', wraps=workflow.print_system) as cpu_print, \
                contextlib.redirect_stdout(io.StringIO()):
            result = workflow.execute(output, plan, index, command_runner=command)
        self.assertEqual(result, 2)
        self.assertEqual(len(calls), 1)
        self.assertEqual(index['plans'][1]['status'], 'blocked')
        self.assertNotEqual(index['capture_status'], 'completed')
        self.assertTrue(any(c.kwargs.get('section') == 'cpu' for c in cpu_print.call_args_list))

    def new_gate(self, name='new-functional', chars=('c', 'd'), move_paths=False):
        destination = self.root / name
        shutil.copytree(self.gate, destination)
        old = copy.deepcopy(self.hashes)
        hashes = {role: {(path.replace('/test/bin/', '/new/bin/') if move_paths else path): char * 64
                         for path in self.hashes[role]}
                  for role, char in zip(('server', 'client'), chars)}
        for path in destination.rglob('*.json'):
            text = path.read_text()
            for role in ('server', 'client'):
                for binary, value in old[role].items():
                    text = text.replace(value, next(iter(hashes[role].values())))
                    if move_paths:
                        text = text.replace(binary, binary.replace('/test/bin/', '/new/bin/'))
            if move_paths:
                text = text.replace('"/test/bin"', '"/new/bin"')
            path.write_text(text)
        return destination, hashes

    def test_reply_retest_preserves_four_contracts_with_separate_old_and_new_identities(self):
        reference, old_plan, old_index = self.complete_reply_dispatch()
        new_gate, new_hashes = self.new_gate()
        before = {str(p): p.read_bytes() for p in reference.rglob('*') if p.is_file()}
        output = self.root / 'retest'
        with mock.patch.object(workflow, 'execute') as start, contextlib.redirect_stdout(io.StringIO()) as stdout:
            code = workflow.main(['--phase', 'reply-retest', '--reference-control', str(reference),
                '--gate-workflow', str(new_gate), '--point', 'capacity-c64', '--output', str(output)])
        self.assertEqual(code, 0)
        start.assert_not_called()
        index, plan = workflow.load(output / 'workflow-index.json'), workflow.load(output / 'plan.json')
        self.assertEqual([e['process_pair_runs'] for e in index['plans']], [4, 12])
        self.assertAlmostEqual(index['workload_seconds_lower_bound'], 206.8)
        self.assertEqual(index['capture_status'], 'not_executed')
        self.assertTrue(index['performance_acceptance'].startswith('pending'))
        self.assertEqual(index['functional_gate']['runs'], 31)
        self.assertEqual(index['functional_gate']['binary_requirements'], new_hashes)
        self.assertEqual(index['retest_reference']['binary_requirements'], self.hashes)
        self.assertEqual(index['retest_reference']['functional_gate'], old_index['functional_gate'])
        self.assertEqual(plan['binary_requirements'], new_hashes)
        self.assertTrue(plan['retest_contract']['binary_identity_changed'])
        self.assertEqual(plan['cases'], old_plan['cases'])
        functional = workflow.load(output / 'reply-retest-functional.json')
        self.assertEqual(functional['binary_requirements'], new_hashes)
        for case in plan['cases']:
            self.assertEqual(workflow.workload_contract(plan, case), workflow.workload_contract(old_plan, case))
            self.assertEqual(workflow.measurement_signature({'effective_plan': plan, 'parameters': case}),
                             workflow.measurement_signature({'effective_plan': old_plan, 'parameters': case}))
            self.assertIn('--verify_request=true', argv_for(functional, 'server', case))
            self.assertIn('--verify_payload=true', argv_for(functional, 'client', case))
        for repeat in range(3):
            self.assertEqual([c['convergence_arm'] for r, c in run.matrix(plan) if r == repeat],
                             ['tcp', 'gather8-spin8us-turn1', 'tcp-evb', 'gather8-spin8us-turn1-evb'])
        prepared = json.loads(stdout.getvalue().splitlines()[-1])
        self.assertEqual(prepared['reference_binary_requirements'], self.hashes)
        self.assertEqual(prepared['binary_requirements'], new_hashes)
        self.assertIn('not single-cause', prepared['comparison_scope'])
        self.assertEqual(before, {str(p): p.read_bytes() for p in reference.rglob('*') if p.is_file()})

    def test_reply_retest_accepts_only_explicit_c64_reference_and_new_standard_gate(self):
        reference, _, _ = self.complete_reply_dispatch()
        new_gate, _ = self.new_gate()
        for kwargs in ({'source': self.source}, {'arms': ['tcp']}, {'gate_root': None},
                       {'reference': None}, {'point': None}, {'point': 'capacity-c256'}):
            options = dict(source=None, output=self.root/'invalid', phase='reply-retest',
                           reference=reference, gate_root=new_gate, point='capacity-c64')
            options.update(kwargs)
            with self.subTest(options=kwargs), self.assertRaises(ValueError):
                workflow.prepare(**options)
            self.assertFalse((self.root/'invalid').exists())
        with self.assertRaisesRegex(ValueError, 'completed reply-dispatch or reply-retest'):
            workflow.reply_retest_plan(self.root/'capacity-reference', new_gate, 'capacity-c64')
        moved_gate, _ = self.new_gate('moved-functional', move_paths=True)
        with self.assertRaisesRegex(ValueError, 'unchanged executable/capture paths'):
            workflow.reply_retest_plan(reference, moved_gate, 'capacity-c64')
        victim = next((new_gate/'results/v2-functional').glob('*/run.json'))
        victim.unlink()
        with self.assertRaisesRegex(ValueError, 'population mismatch'):
            workflow.reply_retest_plan(reference, new_gate, 'capacity-c64')

    def test_reply_retest_rejects_failed_reference_and_old_identity_replaced_with_new_sha(self):
        reference, _, index = self.complete_reply_dispatch()
        new_gate, new_hashes = self.new_gate()
        path = reference/'workflow-index.json'
        for status_field, value in (('capture_status', 'running'), ('analysis_status', 'failed'), ('selected', False)):
            changed = copy.deepcopy(index)
            if status_field == 'capture_status': changed[status_field] = value
            else: changed['plans'][1][status_field] = value
            path.write_text(json.dumps(changed))
            with self.assertRaises(ValueError):
                workflow.reply_retest_plan(reference, new_gate, 'capacity-c64')
        path.write_text(json.dumps(index))
        saved = reference/'results/convergence-diagnostic-control/plan.json'
        before = saved.read_text()
        changed = json.loads(before)
        changed['reply_dispatch_contract']['point'] = 'capacity-c256'
        saved.write_text(json.dumps(changed))
        with self.assertRaisesRegex(ValueError, 'four-condition C64'):
            workflow.reply_retest_plan(reference, new_gate, 'capacity-c64')
        saved.write_text(before)
        host = next((reference/'results/convergence-diagnostic-control').glob('*/server-host.json'))
        host.write_text(host.read_text().replace('a'*64, next(iter(new_hashes['server'].values()))))
        with self.assertRaisesRegex(ValueError, 'executable differs'):
            workflow.reply_retest_plan(reference, new_gate, 'capacity-c64')

    def test_reply_retest_uses_saved_plan_not_edited_top_level_and_rejects_missing_byte_original(self):
        reference, original, _ = self.complete_reply_dispatch()
        new_gate, _ = self.new_gate()
        edited = workflow.load(reference/'plan.json')
        edited['server']['cpu_set'] = '99'
        (reference/'plan.json').write_text(json.dumps(edited))
        plan, _, _, _ = workflow.reply_retest_plan(reference, new_gate, 'capacity-c64')
        self.assertEqual(plan['server']['cpu_set'], original['server']['cpu_set'])
        raw = next((reference/'results/convergence-reply-dispatch-functional').glob('*/run.json'))
        raw.unlink()
        with self.assertRaisesRegex(ValueError, 'population mismatch'):
            workflow.reply_retest_plan(reference, new_gate, 'capacity-c64')

    def test_reply_retest_rechecks_old_reference_old_gate_and_new_gate_before_execution(self):
        reference, _, _ = self.complete_reply_dispatch()
        new_gate, _ = self.new_gate()
        output = self.root/'retest'
        with contextlib.redirect_stdout(io.StringIO()):
            plan, index = workflow.prepare(None, output, 'reply-retest', new_gate,
                                          reference=reference, point='capacity-c64')
        victims = [next((reference/'results/convergence-diagnostic-control').glob('*/run.json')),
                   next((self.gate/'results/v3-functional').glob('*/run.json')),
                   next((new_gate/'results/v3-functional').glob('*/run.json'))]
        for victim in victims:
            before = victim.read_bytes()
            victim.write_bytes(before + b' ')
            command = mock.Mock(return_value=0)
            with self.subTest(victim=str(victim)), mock.patch.object(workflow, 'active_runners', return_value=[]), \
                    self.assertRaisesRegex(ValueError, 'evidence changed'):
                workflow.execute(output, plan, index, command_runner=command)
            command.assert_not_called()
            victim.write_bytes(before)

    def test_reply_retest_runs_new_identity_then_supports_profiles_and_next_retest(self):
        reference, _, _ = self.complete_reply_dispatch()
        new_gate, new_hashes = self.new_gate()
        output = self.root/'retest'
        with contextlib.redirect_stdout(io.StringIO()):
            plan, index = workflow.prepare(None, output, 'reply-retest', new_gate,
                                          reference=reference, point='capacity-c64')
        old_hashes = copy.deepcopy(self.hashes)
        self.hashes = new_hashes
        calls = []
        def command(argv, timeout, log):
            calls.append(argv)
            if any(arg.endswith('/run.py') for arg in argv):
                entry = next(e for e in index['plans'] if str(output/e['plan_relative']) in argv)
                self.save_runs(output, entry, workflow.load(output/entry['plan_relative']))
            return 0
        with mock.patch.object(workflow, 'active_runners', return_value=[]), contextlib.redirect_stdout(io.StringIO()):
            code = workflow.execute(output, plan, index, command_runner=command)
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 4)
        for phase in ('app', 'perf-record'):
            profile, gate = workflow.profile_plan(output, phase, 'capacity-c64', ['tcp-evb', 'gather8-spin8us-turn1-evb'])
            self.assertEqual(len(run.matrix(profile)), 2)
            self.assertEqual(gate['binary_requirements'], new_hashes)
        self.hashes = old_hashes  # new_gate copies the original standard fixture.
        next_gate, next_hashes = self.new_gate('next-functional', chars=('e', 'f'))
        with contextlib.redirect_stdout(io.StringIO()):
            next_plan, next_index = workflow.prepare(None, self.root/'next-retest', 'reply-retest', next_gate,
                                                    reference=output, point='capacity-c64')
        self.assertEqual(next_plan['binary_requirements'], next_hashes)
        self.assertEqual(next_index['retest_reference']['binary_requirements'], new_hashes)

    def test_reply_retest_old_binary_or_failed_byte_gate_blocks_controls(self):
        reference, _, _ = self.complete_reply_dispatch()
        new_gate, _ = self.new_gate()
        for stale_binary in (False, True):
            output = self.root / ('retest-stale' if stale_binary else 'retest-fail')
            with contextlib.redirect_stdout(io.StringIO()):
                plan, index = workflow.prepare(None, output, 'reply-retest', new_gate,
                                              reference=reference, point='capacity-c64')
            calls = []
            def command(argv, timeout, log):
                calls.append(argv)
                if stale_binary:
                    if any(arg.endswith('/run.py') for arg in argv):
                        self.save_runs(output, index['plans'][0], workflow.load(output/index['plans'][0]['plan_relative']))
                    return 0
                return 2
            with mock.patch.object(workflow, 'active_runners', return_value=[]), contextlib.redirect_stdout(io.StringIO()):
                result = workflow.execute(output, plan, index, command_runner=command)
            self.assertEqual(result, 2)
            self.assertEqual(len(calls), 2 if stale_binary else 1)
            self.assertEqual(index['plans'][1]['status'], 'blocked')
            self.assertNotEqual(index['capture_status'], 'completed')

    def test_thirty_interleaved_controls_keep_threads_placement_and_single_variable_chain(self):
        before = copy.deepcopy(self.base)
        _, plan, index = self.prepare()
        self.assertEqual(len(run.matrix(plan)), 30)
        self.assertEqual(index['workload_seconds_lower_bound'], 510)
        self.assertEqual(plan['binary_requirements'], self.hashes)
        self.assertEqual(self.base, before)
        for repeat in range(3):
            points = [case for n, case in run.matrix(plan) if n == repeat]
            self.assertEqual([c['convergence_arm'] for c in points], list(workflow.ARMS) * 2)
        for role in ('server', 'client'):
            for key in ('cpu_set', 'numa_node', 'env'):
                self.assertEqual(plan[role][key], self.base[role][key])
        for point in workflow.POINTS:
            cases = {c['convergence_arm']: c for c in plan['cases'] if c['convergence_point'] == point}
            for a, b, changed in (('timer', 'fixed', 'idle_poll_max_ns'),
                                  ('fixed', 'shared', 'shared_poll_timer'), ('fixed', 'busy', 'poll_mode')):
                self.assertEqual({k for k in cases[a] if cases[a][k] != cases[b][k]}, {'convergence_arm', changed})
            for case in cases.values():
                self.assertEqual(case['send_gather_parts'], 1)
                self.assertEqual(case['callback_batch_writes'], 0)
                self.assertEqual(case['tcp_tx_pool_slots'], 0)
                self.assertIn('--observer_records=0', argv_for(plan, 'server', case))
                self.assertEqual(workflow.measurement_signature({'effective_plan': plan, 'parameters': case})['layer'], 'baseline')

    def test_diagnostics_require_two_arms_and_completed_same_binary_reference(self):
        reference, _, _ = self.complete_control()
        for phase in ('app', 'perf-record'):
            plan, gate = workflow.profile_plan(reference, phase, 'multi', ['tcp', 'shared'])
            self.assertEqual(len(run.matrix(plan)), 2)
            self.assertEqual(gate['binary_requirements'], self.hashes)
            if phase == 'app':
                self.assertIn('--observer_records=4096', argv_for(plan, 'server', plan['cases'][0]))
                self.assertIn('--sample_every=1000', argv_for(plan, 'client', plan['cases'][0]))
            else:
                self.assertEqual(plan['profile']['decode_timeout_seconds'], 60)
        for point, arms in ((None, ['tcp', 'shared']), ('multi', None), ('multi', ['tcp']), ('multi', ['tcp', 'tcp'])):
            with self.assertRaises(ValueError):
                workflow.profile_plan(reference, 'app', point, arms)
        path = next((reference/'results/convergence-diagnostic-control').glob('*/server-host.json'))
        path.write_text(path.read_text().replace('a' * 64, 'c' * 64))
        with self.assertRaisesRegex(ValueError, 'executable differs'):
            workflow.profile_plan(reference, 'app', 'multi', ['tcp', 'shared'])

    def test_explicit_record_frequency_changes_only_profiler_contract(self):
        reference, _, _ = self.complete_control()
        default, _ = workflow.profile_plan(reference, 'perf-record', 'multi', ['tcp', 'shared'])
        selected, _ = workflow.profile_plan(reference, 'perf-record', 'multi', ['tcp', 'shared'], 499)
        self.assertEqual(default['profile']['frequency'], 99)
        self.assertEqual(selected['profile']['frequency'], 499)
        expected = copy.deepcopy(default)
        expected['profile']['frequency'] = 499
        self.assertEqual(selected, expected)
        for value in (0, 1000, True, 2.5):
            with self.assertRaises(ValueError):
                workflow.profile_plan(reference, 'perf-record', 'multi', ['tcp', 'shared'], value)
        with self.assertRaises(ValueError):
            workflow.profile_plan(reference, 'app', 'multi', ['tcp', 'shared'], 499)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(workflow.main(['--print-existing', str(reference), '--record-frequency', '499']), 2)
            plan, _ = workflow.prepare(None, self.root/'record499', 'perf-record', reference=reference,
                                       point='multi', arms=['tcp', 'shared'], record_frequency=499)
        self.assertEqual(plan['profile']['frequency'], 499)

    def test_gather_requires_own_four_functional_runs_before_twelve_controls(self):
        reference, _, _ = self.complete_control()
        with contextlib.redirect_stdout(io.StringIO()):
            plan, index = workflow.prepare(None, self.root/'gather', 'gather', reference=reference, arms=['shared'])
        self.assertEqual([p['process_pair_runs'] for p in index['plans']], [4, 12])
        self.assertEqual(index['plans'][0]['suite'], 'functional')
        self.assertEqual({(c['convergence_point'], c['send_gather_parts']) for c in plan['cases']},
                         {(p, n) for p in workflow.POINTS for n in (1, 8)})
        for point in workflow.POINTS:
            left, right = [c for c in plan['cases'] if c['convergence_point'] == point]
            self.assertEqual({k for k in left if left[k] != right[k]}, {'convergence_arm', 'send_gather_parts'})
        functional = workflow.load(self.root/'gather/gather-functional.json')
        for case in functional['cases']:
            self.assertIn('--verify_payload=true', argv_for(functional, 'client', case))
            self.assertIn('--verify_request=true', argv_for(functional, 'server', case))
        self.assertAlmostEqual(index['workload_seconds_lower_bound'], 206.8)

    def test_generate_only_and_readonly_print_never_start_processes(self):
        with mock.patch.object(workflow, 'execute') as execute, contextlib.redirect_stdout(io.StringIO()):
            result = workflow.main([str(self.source), '--gate-workflow', str(self.gate),
                                    '--output', str(self.root/'generated')])
        self.assertEqual(result, 0)
        execute.assert_not_called()
        reference, _, _ = self.complete_control()
        before = {str(p): p.read_bytes() for p in reference.rglob('*') if p.is_file()}
        with mock.patch.object(workflow.subprocess, 'Popen') as start, contextlib.redirect_stdout(io.StringIO()):
            workflow.main(['--print-existing', str(reference), '--max-bytes', '65536'])
        start.assert_not_called()
        self.assertEqual(before, {str(p): p.read_bytes() for p in reference.rglob('*') if p.is_file()})

    def test_execution_validates_and_keeps_performance_acceptance_pending(self):
        output, plan, index = self.prepare()
        calls = []
        def command(argv, timeout, log):
            calls.append(argv)
            if any(arg.endswith('/run.py') for arg in argv):
                self.save_runs(output, index['plans'][0], plan)
            return 0
        with mock.patch.object(workflow, 'active_runners', return_value=[]), contextlib.redirect_stdout(io.StringIO()):
            code = workflow.execute(output, plan, index, command_runner=command)
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 2)
        self.assertEqual(index['capture_status'], 'completed')
        self.assertTrue(index['performance_acceptance'].startswith('pending'))
        self.assertEqual(index['reporting_status'], 'complete')

    def test_failed_candidate_functional_blocks_control_without_retry(self):
        reference, _, _ = self.complete_control()
        output = self.root/'gather'
        with contextlib.redirect_stdout(io.StringIO()):
            plan, index = workflow.prepare(None, output, 'gather', reference=reference, arms=['shared'])
        calls = []
        def command(argv, timeout, log):
            calls.append(argv)
            return 2
        with mock.patch.object(workflow, 'active_runners', return_value=[]), contextlib.redirect_stdout(io.StringIO()):
            code = workflow.execute(output, plan, index, command_runner=command)
        self.assertEqual(code, 2)
        self.assertEqual(len(calls), 1)
        self.assertEqual(index['plans'][1]['status'], 'blocked')
        self.assertNotEqual(index['capture_status'], 'completed')

    def test_binary_requirements_reject_unknown_or_mismatched_hashes(self):
        for role in ('server', 'client'):
            good = {'binaries': {p: {'status': 'valid', 'sha256': sha} for p, sha in self.hashes[role].items()}}
            self.assertEqual(binary_identity.verify(self.hashes, role, good)['status'], 'valid')
            bad = copy.deepcopy(good)
            next(iter(bad['binaries'].values()))['sha256'] = 'f' * 64
            with self.assertRaises(ValueError): binary_identity.verify(self.hashes, role, bad)
        for malformed in ({}, {'server': {}}, {'server': {'x': 'a' * 64}, 'client': {'/x': 'b' * 64}}):
            with self.assertRaises(ValueError): binary_identity.validate_requirements(malformed)

    def test_gate_rejects_shrunken_plan_and_control_requires_known_window(self):
        path = self.gate / 'results/v2-functional/plan.json'
        plan = workflow.load(path)
        plan['cases'] = plan['cases'][:1]
        path.write_text(json.dumps(plan))
        with self.assertRaises(ValueError):
            workflow.functional_gate(self.gate)
        for field, value in (('warmup_ms', 0), ('duration_ms', 11000), ('drain_ms', 0)):
            bad = copy.deepcopy(self.base)
            bad[field] = value
            with self.assertRaises(ValueError):
                workflow.control_plan(bad)

    def test_expired_owned_command_is_interrupted_and_not_silently_left_active(self):
        process = mock.Mock()
        process.wait.side_effect = subprocess.TimeoutExpired(['runner'], 15)
        with mock.patch.object(workflow.subprocess, 'Popen', return_value=process), \
             mock.patch.object(workflow.time, 'monotonic', side_effect=[0, 0, 0, 1, 2]), \
             mock.patch.object(workflow, 'cleanup_owned_runner', return_value={'status': 'possibly_active'}) as cleanup, \
             contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaises(TimeoutError) as raised:
                workflow.bounded_command([sys.executable, '-B', 'run.py'], 1, self.root/'timeout.log')
        cleanup.assert_called_once_with(process)
        self.assertEqual(raised.exception.owned_runner_cleanup, {'status': 'possibly_active'})
        progress = next(json.loads(line) for line in output.getvalue().splitlines()
                        if json.loads(line)['event'] == 'convergence_progress')
        self.assertEqual(progress['command'], 'run.py')

    def test_mismatched_binary_is_rejected_before_either_endpoint_starts(self):
        endpoint = self.root / 'endpoint.py'
        marker = self.root / 'was-started'
        endpoint.write_text('from pathlib import Path\nPath(' + repr(str(marker)) + ').touch()\n')
        binary = str(Path(sys.executable).resolve())
        sha = hashlib.sha256(Path(binary).read_bytes()).hexdigest()
        plan = {'collector': {'enabled': False}, 'timeout_seconds': 1,
                'binary_requirements': {'server': {binary: sha}, 'client': {binary: '0' * 64}}}
        for role in ('server', 'client'):
            plan[role] = {'argv': [binary, str(endpoint)]}
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            result = run.execute(plan, self.root, 0, {}, 0)
        self.assertEqual(result['status'], 'failed')
        self.assertIn('executable differs', result['error'])
        self.assertEqual(result['binary_identity_validation']['server']['status'], 'valid')
        self.assertFalse(marker.exists())
        self.assertNotIn('server_process', result)

    def test_reference_uses_verified_execution_plan_and_checks_each_effective_contract(self):
        reference, original, index = self.complete_control()
        edited = workflow.load(reference/'plan.json')
        edited['server']['argv'].append('--cpu_threads=99')
        edited['server']['cpu_set'] = '99'
        (reference/'plan.json').write_text(json.dumps(edited))
        diagnostic, _ = workflow.profile_plan(reference, 'app', 'multi', ['tcp', 'shared'])
        self.assertEqual(diagnostic['server']['cpu_set'], original['server']['cpu_set'])
        self.assertNotIn('--cpu_threads=99', diagnostic['server']['argv'])
        saved = next((reference/'results/convergence-diagnostic-control').glob('*/run.json'))
        changed = workflow.load(saved)
        changed['effective_plan']['server']['cpu_set'] = '99'
        saved.write_text(json.dumps(changed))
        with self.assertRaisesRegex(ValueError, 'effective workload differs'):
            workflow.profile_plan(reference, 'app', 'multi', ['tcp', 'shared'])

    def test_hashing_old_binary_cannot_authorize_a_different_executable(self):
        endpoint = self.root / 'different-binary'
        marker = self.root / 'different-was-started'
        endpoint.write_text('#!/bin/sh\ntouch ' + str(marker) + '\n')
        endpoint.chmod(0o755)
        hashed_binary = str(Path(sys.executable).resolve())
        sha = hashlib.sha256(Path(hashed_binary).read_bytes()).hexdigest()
        plan = {'collector': {'enabled': False}, 'timeout_seconds': 1,
                'binary_requirements': {role: {hashed_binary: sha} for role in ('server', 'client')}}
        for role in ('server', 'client'):
            plan[role] = {'argv': [str(endpoint)], 'binaries': [hashed_binary]}
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            result = run.execute(plan, self.root, 0, {}, 0)
        self.assertEqual(result['status'], 'failed')
        self.assertIn('argv[0]', result['error'])
        self.assertFalse(marker.exists())
        self.assertNotIn('server_process', result)

    def test_new_counter_pages_are_bounded_and_resume_whole_conditions(self):
        reference, _, _ = self.complete_control()
        path = reference/'analysis/convergence-diagnostic-control.json'
        analysis = workflow.load(path)
        raw = {k: 123456 for k in (*baseline_terminal.METRICS, *baseline_terminal.BATCH_COUNTERS)}
        raw.update(available=True, send_gather_parts=1,
            batch_histogram_upper_bounds=[1, 2, 4, 8, 16, 32, None],
            write_parts_histogram=[12000, 300, 40, 5, 0, 0, 0],
            accepted_post_wrs_histogram=[10000, 3000, 40, 5, 0, 0, 0])
        for row in analysis['runs']:
            for side in ('server', 'client'):
                row['roles'][side]['application_profiles'] = {'transport': [{'raw_summary': raw}]}
        path.write_text(json.dumps(analysis))
        cursor, identifiers, pages = 0, [], 0
        with mock.patch.object(workflow.subprocess, 'Popen') as start:
            while True:
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    code = workflow.print_results(reference, max_bytes=32768, max_pages=1,
                                                  start_condition=cursor)
                lines = output.getvalue().splitlines(keepends=True)
                rows = [json.loads(line) for line in lines]
                self.assertLessEqual(sum(len(line.encode()) for line in lines[:-1]), 32768)
                identifiers.extend(row['run_id'] for row in rows if row['event'] == 'run')
                end = rows[-1]
                pages += 1
                if code == 0: break
                self.assertGreater(end['next_condition'], cursor)
                cursor = end['next_condition']
                self.assertLess(pages, 11)
        start.assert_not_called()
        self.assertGreater(pages, 1)
        self.assertEqual(len(identifiers), 30)
        self.assertEqual(len(set(identifiers)), 30)

    def test_gather_diagnostics_borrow_only_verified_parent_tcp(self):
        reference, _, _ = self.complete_gather()
        for phase in ('app', 'perf-record'):
            plan, _ = workflow.profile_plan(reference, phase, 'multi', ['tcp', 'gather8'])
            self.assertEqual(len(run.matrix(plan)), 2)
            self.assertEqual([c['convergence_arm'] for c in plan['cases']], ['tcp', 'gather8'])
            self.assertEqual(plan['comparison_references'], {'tcp': str(self.root/'control'), 'gather8': str(reference)})
        with self.assertRaises(ValueError):
            workflow.profile_plan(reference, 'perf-record', 'multi', ['fixed', 'gather8'])
        # A changed top-level source is ignored, while changed original execution
        # contracts are rejected rather than becoming a supposedly matched profile.
        parent = self.root/'control'
        top = workflow.load(parent/'plan.json')
        top['server']['cpu_set'] = '99'
        (parent/'plan.json').write_text(json.dumps(top))
        plan, _ = workflow.profile_plan(reference, 'perf-record', 'multi', ['tcp', 'gather8'])
        self.assertNotEqual(plan['server']['cpu_set'], '99')
        raw = next((parent/'results/convergence-diagnostic-control').glob('*/run.json'))
        changed = workflow.load(raw)
        changed['effective_plan']['server']['cpu_set'] = '99'
        raw.write_text(json.dumps(changed))
        with self.assertRaisesRegex(ValueError, 'effective workload differs'):
            workflow.profile_plan(reference, 'perf-record', 'multi', ['tcp', 'gather8'])

    def test_cross_reference_rejects_a_self_consistent_but_different_thread_budget(self):
        reference, _, _ = self.complete_gather()
        directory = reference/'results/convergence-diagnostic-control'
        for path in [directory/'plan.json', *directory.glob('*/run.json')]:
            data = workflow.load(path)
            (data.get('effective_plan') or data)['server']['cpu_set'] = '99'
            path.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, 'contracts differ'):
            workflow.profile_plan(reference, 'perf-record', 'multi', ['tcp', 'gather8'])

    def test_supplement_reads_saved_tail_without_subprocess_or_source_changes(self):
        self.complete_gather()
        parent = self.root/'control'
        with contextlib.redirect_stdout(io.StringIO()):
            plan, index = workflow.prepare(None, self.root/'app-multi-tcp-shared', 'app',
                reference=parent, point='multi', arms=['tcp', 'shared'])
        app = self.root/'app-multi-tcp-shared'
        self.save_runs(app, index['plans'][0], plan)
        index['plans'][0].update(status='completed', analysis_status='completed')
        index['capture_status'] = 'completed'
        (app/'workflow-index.json').write_text(json.dumps(index))
        before = {str(p): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        with mock.patch.object(workflow.subprocess, 'Popen') as popen, contextlib.redirect_stdout(io.StringIO()) as output:
            code = supplement.main([str(self.root)])
        rows = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(code, 0)
        self.assertEqual(rows[-1]['event'], 'supplement_end')
        self.assertEqual(rows[-1]['status'], 'complete')
        self.assertEqual(next(r for r in rows if r['event'] == 'baseline_end')['printed_runs'], 3)
        self.assertEqual([r['section'] for r in rows if r['event'] == 'supplement_section'], list(supplement.DEFAULT_SECTIONS))
        self.assertEqual(before, {str(p): p.read_bytes() for p in self.root.rglob('*') if p.is_file()})
        popen.assert_not_called()

    def test_supplement_missing_conditions_remain_incomplete_and_never_advance(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            code = supplement.main([str(self.root), '--section', 'app', '--offset', '0', '--max-pages', '2'])
        rows = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(code, 2)
        self.assertEqual(rows[-1]['status'], 'incomplete')
        self.assertEqual(rows[-1]['sections'][0]['pages'], 1)

    def test_candidate_is_six_functional_then_eighteen_control_without_old_sweep(self):
        output = self.root/'candidate'
        with contextlib.redirect_stdout(io.StringIO()):
            plan, index = workflow.prepare(self.source, output, 'candidate', self.gate)
        self.assertEqual([e['process_pair_runs'] for e in index['plans']], [6, 18])
        self.assertEqual(index['workload_seconds_lower_bound'], 310.2)
        self.assertEqual(plan['binary_requirements'], self.hashes)
        self.assertEqual([(c['convergence_point'], c['convergence_arm']) for c in plan['cases']],
                         [(point, arm) for point in ('small', 'multi') for arm in ('tcp', 'gather8', 'gather8-rx-yield')])
        for repeat in range(3):
            self.assertEqual([c['convergence_arm'] for r, c in run.matrix(plan) if r == repeat],
                             ['tcp', 'gather8', 'gather8-rx-yield'] * 2)
        for case in plan['cases']:
            self.assertEqual(case['send_gather_parts'], 8 if case['transport'] == 'urma' else 1)
            self.assertEqual(case['yield_after_rx'], int(case['convergence_arm'] == 'gather8-rx-yield'))
            for role in ('server', 'client'):
                self.assertIn('--urma_yield_after_rx=' + str(case['yield_after_rx']), argv_for(plan, role, case))
            self.assertEqual(case['callback_batch_writes'], 0)
            self.assertEqual(case['tcp_tx_pool_slots'], 0)
            if case['transport'] == 'urma':
                self.assertEqual((case['poll_mode'], case['idle_fallback'], case['idle_poll_min_ns'],
                                  case['idle_poll_max_ns'], case['shared_poll_timer']),
                                 ('adaptive', 'timer', 10000, 10000, 1))
            self.assertEqual(workflow.measurement_signature({'effective_plan': plan, 'parameters': case})['layer'], 'baseline')
        self.assertEqual(plan['urma_requirements']['yield_after_rx'], '{yield_after_rx}')
        for point in workflow.POINTS:
            off, on = [c for c in plan['cases'] if c['convergence_point'] == point and c['transport'] == 'urma']
            self.assertEqual({k: v for k, v in off.items() if k not in ('convergence_arm', 'yield_after_rx')},
                             {k: v for k, v in on.items() if k not in ('convergence_arm', 'yield_after_rx')})
        functional = workflow.load(output/'candidate-functional.json')
        for case in functional['cases']:
            self.assertIn('--verify_request=true', argv_for(functional, 'server', case))
            self.assertIn('--verify_payload=true', argv_for(functional, 'client', case))
        calls = []
        def command(argv, timeout, log):
            calls.append(argv)
            if any(arg.endswith('/run.py') for arg in argv):
                entry = next(e for e in index['plans'] if str(output/e['plan_relative']) in argv)
                self.save_runs(output, entry, workflow.load(output/entry['plan_relative']))
            return 0
        with mock.patch.object(workflow, 'active_runners', return_value=[]), contextlib.redirect_stdout(io.StringIO()) as stdout:
            code = workflow.execute(output, plan, index, command_runner=command)
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 4)
        rows = [json.loads(line) for line in stdout.getvalue().splitlines()]
        self.assertEqual([r['process_pair_runs'] for r in rows if r['event'] == 'convergence_plan_end'], [6, 18])
        final_print = next(r for r in rows if r['event'] == 'convergence_print_end')
        self.assertGreater(final_print['cpu_pages'], 0)
        self.assertIsNone(final_print['next_cpu_offset'])
        self.assertTrue(index['performance_acceptance'].startswith('pending'))
        for phase in ('app', 'perf-record'):
            diagnosis, _ = workflow.profile_plan(output, phase, 'multi', ['tcp', 'gather8'])
            self.assertEqual(len(run.matrix(diagnosis)), 2)
            diagnosis, _ = workflow.profile_plan(output, phase, 'multi', ['gather8', 'gather8-rx-yield'])
            self.assertEqual([c['yield_after_rx'] for c in diagnosis['cases']], [0, 1])
            self.assertEqual(len(run.matrix(diagnosis)), 2)
        raw = next((output/'results/convergence-candidate-functional').glob('*/run.json'))
        raw.unlink()
        with self.assertRaisesRegex(ValueError, 'population mismatch'):
            workflow.profile_plan(output, 'app', 'multi', ['tcp', 'gather8'])

    def test_candidate_functional_failure_blocks_control_and_default_cli_is_plan_only(self):
        output = self.root/'candidate'
        with mock.patch.object(workflow, 'execute') as execute, contextlib.redirect_stdout(io.StringIO()):
            code = workflow.main([str(self.source), '--phase', 'candidate', '--gate-workflow', str(self.gate),
                                  '--output', str(output)])
        self.assertEqual(code, 0)
        execute.assert_not_called()
        index = workflow.load(output/'workflow-index.json')
        plan = workflow.load(output/'plan.json')
        with mock.patch.object(workflow, 'active_runners', return_value=[]), contextlib.redirect_stdout(io.StringIO()):
            command = mock.Mock(return_value=2)
            code = workflow.execute(output, plan, index, command_runner=command)
        self.assertEqual(code, 2)
        self.assertEqual(command.call_count, 1)
        self.assertEqual(index['plans'][1]['status'], 'blocked')


if __name__ == '__main__':
    unittest.main()
