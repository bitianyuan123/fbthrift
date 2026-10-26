import contextlib
import copy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_v2_plans import fixture
import focused_workflow as focus
import run
import v2_plans


class FocusedTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'original'
        self.output = self.root / 'focused'
        self.plans = v2_plans.generate(fixture(), 'original', diagnostic_points='overview')
        entries = []
        for layer in focus.LAYERS:
            folder = self.source / 'results' / ('v2-' + layer)
            folder.mkdir(parents=True)
            (folder / 'plan.json').write_text(json.dumps(self.plans[layer]))
            entries.append({'id':'v2-'+layer,'suite':layer,'selected':True,
                            'result_relative':'results/v2-'+layer})
        (self.source / 'workflow-index.json').write_text(json.dumps({'schema_version':1,'plans':entries}))

    def test_preserves_endpoint_resource_and_sampler_contracts(self):
        index = focus.prepare(self.source,self.output,['hotpath','large'],
                              ['diagnostic-control','app','perf-record'],3)
        self.assertEqual(index['process_pair_runs'],80)
        self.assertEqual(index['workload_seconds_lower_bound'],1360)
        for entry in index['plans']:
            plan = json.loads((self.output/entry['plan_relative']).read_text())
            original = self.plans[entry['suite']]
            self.assertEqual(plan['server'],original['server'])
            self.assertEqual(plan['client'],original['client'])
            self.assertEqual(plan['profile'],original['profile'])
            self.assertEqual(plan['collector'],original['collector'])
            self.assertTrue(all(c in original['cases'] for c in plan['cases']))
            self.assertEqual(plan['repeats'],3 if entry['suite']=='diagnostic-control' else 1)
            for host in original['hosts']:
                self.assertTrue(plan['hosts'][host]['artifact_root'].startswith(original['hosts'][host]['artifact_root']+'/focused-'))

    def test_new_plans_never_write_inside_original_and_order_is_serial(self):
        with self.assertRaisesRegex(ValueError, 'outside the original'):
            focus.prepare(self.source, self.source/'nested', ['large'], ['app'], 3)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(focus.main([str(self.source), '--output', str(self.output),
                             '--layers', 'perf-record,app,diagnostic-control']), 0)
        index = json.loads((self.output/'workflow-index.json').read_text())
        self.assertEqual([e['suite'] for e in index['plans']], ['diagnostic-control','app','perf-record'])

    def test_groups_and_missing_ambiguous_case_refusal(self):
        plan=self.plans['diagnostic-control']
        self.assertEqual(len(focus.select(plan,['hotpath'])),12)
        self.assertEqual(len(focus.select(plan,['large'])),4)
        self.assertEqual(len(focus.select(plan,['iobuf'])),8)
        selected=focus.select(plan,['large'])
        missing=copy.deepcopy(plan);missing['cases'].remove(selected[0])
        with self.assertRaisesRegex(ValueError,'missing saved'):focus.select(missing,['large'])
        duplicate=copy.deepcopy(plan);duplicate['cases'].append(selected[0])
        with self.assertRaisesRegex(ValueError,'ambiguous'):focus.select(duplicate,['large'])

    def test_targeted_variants_preserve_actual_cases_and_control_repeats(self):
        index = focus.prepare(self.source, self.output, ['medium', 'large'],
                              ['diagnostic-control', 'app'], 3, variants=['tcp', 'send'])
        self.assertEqual(index['process_pair_runs'], 16)  # 4*3 control +4 app
        self.assertEqual(index['variants'], ['tcp', 'send'])
        for entry in index['plans']:
            plan = json.loads((self.output / entry['plan_relative']).read_text())
            self.assertEqual(len(plan['cases']), 4)
            self.assertEqual({focus.coordinate(c)[:2] for c in plan['cases']},
                             {('tcp', 'send'), ('urma', 'send')})
            self.assertTrue(all(c in self.plans[entry['suite']]['cases'] for c in plan['cases']))
        self.assertEqual(len(focus.select(self.plans['app'], ['multi'], ['read'])), 1)
        for bad in ([], ['unknown']):
            with self.assertRaisesRegex(ValueError, 'variants'):
                focus.select(self.plans['app'], ['large'], bad)

    def test_targeted_saved_print_keeps_real_offset_and_never_executes(self):
        folder = self.source / 'results/v2-perf-record'
        cases = focus.select(self.plans['perf-record'], ['large'])
        for i, case in enumerate(cases):
            path = folder / f'{i:04}-saved'
            path.mkdir()
            (path / 'run.json').write_text(json.dumps({'run_id': path.name,
                'parameters': case, 'effective_plan': self.plans['perf-record']}))
        target = next(i for i, c in enumerate(cases) if c['transport'] == 'urma' and c['transfer_mode'] == 'send')
        before = {str(p): p.read_bytes() for p in self.source.rglob('*') if p.is_file()}
        with patch.object(focus, 'active_runners', return_value=[]), \
                patch.object(focus, 'execute') as execute, \
                patch('profile_terminal.print_report', return_value=0) as printer, \
                contextlib.redirect_stdout(io.StringIO()):
            rc = focus.main([str(self.source), '--group', 'large', '--variant', 'send',
                             '--layers', 'perf-record', '--print-existing', '--top', '10',
                             '--max-bytes', '131072'])
        self.assertEqual(rc, 0)
        execute.assert_not_called()
        self.assertEqual(printer.call_count, 1)
        self.assertEqual(printer.call_args.args[2:4], (target, 1))
        self.assertEqual(printer.call_args.kwargs['max_bytes'], 131072)
        self.assertEqual(before, {str(p): p.read_bytes() for p in self.source.rglob('*') if p.is_file()})

    def test_poll_sweep_changes_only_explicit_budget_and_never_repeats_tcp_variants(self):
        index=focus.prepare(self.source,self.output,['hotpath'],['diagnostic-control'],3,[8,32,64])
        self.assertEqual(index['process_pair_runs'],90)
        plan=json.loads((self.output/index['plans'][0]['plan_relative']).read_text())
        self.assertEqual(sum(c['transport']=='tcp' for c in plan['cases']),3)
        self.assertEqual(sum(c['transport']=='urma' for c in plan['cases']),27)
        for role in ('server','client'):
            self.assertIn('--urma_polls_per_turn={polls_per_turn}',plan[role]['argv'])
        source=self.plans['diagnostic-control']
        for case in plan['cases']:
            plain=dict(case);plain.pop('polls_per_turn')
            self.assertIn(plain,source['cases'])
        self.assertEqual(plan['profile'],source['profile'])

    def test_shared_timer_cli_fixed_ten_us_exact_six_runs_and_real_argv(self):
        before = {str(p): p.read_bytes() for p in self.source.rglob('*') if p.is_file()}
        args = [str(self.source), '--output', str(self.output), '--group', 'multi',
                '--variant', 'send', '--shared-poll-timer', '--fixed-idle-poll-ns', '10000',
                '--layers', 'diagnostic-control', '--repeats', '3',
                '--print-section', 'identity', '--print-section', 'cpu',
                '--print-section', 'transport', '--print-section', 'threads']
        with patch.object(focus, 'execute') as execute, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(focus.main(args), 0)
        execute.assert_not_called()
        index = json.loads((self.output / 'workflow-index.json').read_text())
        self.assertEqual(index['process_pair_runs'], 6)
        self.assertEqual(index['print_sections'], ['identity', 'cpu', 'transport', 'threads'])
        self.assertEqual(index['focused_overrides'][-1]['values'], [0, 1])
        self.assertEqual(index['focused_overrides'][-1]['kind'], 'comparison_variable')
        plan = json.loads((self.output / index['plans'][0]['plan_relative']).read_text())
        original = focus.select(self.plans['diagnostic-control'], ['multi'], ['send'])[0]
        self.assertEqual([c['shared_poll_timer'] for c in plan['cases']], [0, 1])
        for case in plan['cases']:
            self.assertEqual({k: v for k, v in case.items() if k not in
                ('shared_poll_timer', 'idle_poll_min_ns', 'idle_poll_max_ns')}, original)
            self.assertEqual(case['idle_poll_min_ns'], case['idle_poll_max_ns'])
            for role in ('server', 'client'):
                argv = focus.workload_contract(plan, case)[role]['start']['argv']
                for name, value in [('urma_shared_poll_timer', case['shared_poll_timer']),
                                    ('urma_idle_poll_min_ns', 10000), ('urma_idle_poll_max_ns', 10000)]:
                    self.assertEqual(focus.explicit_flag(argv, name), str(value))
        self.assertEqual(plan['profile'], self.plans['diagnostic-control']['profile'])
        self.assertEqual(plan['collector'], self.plans['diagnostic-control']['collector'])
        self.assertEqual(before, {str(p): p.read_bytes() for p in self.source.rglob('*') if p.is_file()})

    def test_shared_timer_requires_fixed_interval_and_excludes_other_sweeps(self):
        for kwargs in ({'shared_poll_timer': True}, {'fixed_idle_poll_ns': 10000},
                       {'shared_poll_timer': True, 'fixed_idle_poll_ns': 0},
                       {'shared_poll_timer': True, 'fixed_idle_poll_ns': 10000, 'poll_modes': ['busy']},
                       {'shared_poll_timer': True, 'fixed_idle_poll_ns': 10000, 'polls_per_turn': [8]},
                       {'shared_poll_timer': True, 'fixed_idle_poll_ns': 10000, 'idle_poll_max_ns': 10000}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                focus.prepare(self.source, self.output, ['multi'], ['diagnostic-control'], 3,
                              variants=['send'], **kwargs)
        self.assertFalse(self.output.exists())

    def test_shared_timer_tcp_is_not_duplicated_and_legacy_source_is_supported(self):
        index = focus.prepare(self.source, self.output, ['multi'], ['diagnostic-control'], 3,
            variants=['tcp', 'send'], shared_poll_timer=True, fixed_idle_poll_ns=10000)
        self.assertEqual(index['process_pair_runs'], 9)
        plan = json.loads((self.output / index['plans'][0]['plan_relative']).read_text())
        tcp = [c for c in plan['cases'] if c['transport'] == 'tcp']
        self.assertEqual(len(tcp), 1)
        self.assertEqual(tcp[0]['shared_poll_timer'], 0)
        self.assertEqual(tcp[0]['idle_poll_max_ns'], 1000000)

    def test_shared_timer_original_endpoint_and_resource_drift_rejected(self):
        path = self.source / 'results/v2-app/plan.json'
        plan = json.loads(path.read_text())
        v2_plans.set_flag(plan, 'client', 'urma_idle_poll_max_ns', '500000')
        path.write_text(json.dumps(plan))
        with self.assertRaisesRegex(ValueError, 'actual workload/host/timing'):
            focus.prepare(self.source, self.output, ['multi'], ['diagnostic-control', 'app'], 3,
                variants=['send'], shared_poll_timer=True, fixed_idle_poll_ns=10000)
        self.assertFalse(self.output.exists())

    def test_shared_timer_requires_actual_adaptive_timer_endpoints(self):
        path = self.source / 'results/v2-diagnostic-control/plan.json'
        plan = json.loads(path.read_text())
        v2_plans.set_flag(plan, 'client', 'urma_poll_mode', 'busy')
        path.write_text(json.dumps(plan))
        with self.assertRaisesRegex(ValueError, 'actual adaptive/timer'):
            focus.prepare(self.source, self.output, ['multi'], ['diagnostic-control'], 3,
                variants=['send'], shared_poll_timer=True, fixed_idle_poll_ns=10000)

    def test_poll_modes_cli_generates_exactly_six_multi_send_runs(self):
        before = {str(p): p.read_bytes() for p in self.source.rglob('*') if p.is_file()}
        args = [str(self.source), '--output', str(self.output), '--group', 'multi',
                '--variant', 'send', '--poll-modes', 'adaptive,busy',
                '--layers', 'diagnostic-control', '--repeats', '3']
        with patch.object(focus, 'execute') as execute, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(focus.main(args), 0)
        execute.assert_not_called()
        index = json.loads((self.output / 'workflow-index.json').read_text())
        self.assertEqual(index['process_pair_runs'], 6)
        self.assertTrue(index['source_contract_validated_before_override'])
        self.assertEqual(index['focused_overrides'][0]['values'], ['adaptive', 'busy'])
        self.assertEqual(index['focused_overrides'][0]['roles'], ['server', 'client'])
        plan = json.loads((self.output / index['plans'][0]['plan_relative']).read_text())
        self.assertEqual(len(plan['cases']), 2)
        self.assertEqual(plan['focused_overrides'], index['focused_overrides'])
        source = focus.select(self.plans['diagnostic-control'], ['multi'], ['send'])[0]
        for case in plan['cases']:
            self.assertEqual({**case, 'poll_mode': 'adaptive'}, source)
            for role in ('server', 'client'):
                argv = focus.workload_contract(plan, case)[role]['start']['argv']
                self.assertIn('--urma_poll_mode=' + case['poll_mode'], argv)
        self.assertEqual(before, {str(p): p.read_bytes() for p in self.source.rglob('*') if p.is_file()})

    def test_poll_modes_duplicate_only_urma_and_preserve_all_other_fields(self):
        index = focus.prepare(self.source, self.output, ['multi'],
                              ['diagnostic-control', 'app'], 3,
                              variants=['tcp', 'send'], poll_modes=['adaptive', 'busy'])
        self.assertEqual(index['process_pair_runs'], 12)  # 3*3 control +3 app
        for entry in index['plans']:
            plan = json.loads((self.output / entry['plan_relative']).read_text())
            original = self.plans[entry['suite']]
            self.assertEqual(sum(c['transport'] == 'tcp' for c in plan['cases']), 1)
            self.assertEqual(sum(c['transport'] == 'urma' for c in plan['cases']), 2)
            self.assertEqual(plan['profile'], original['profile'])
            self.assertEqual(plan['collector'], original['collector'])
            for role in ('server', 'client'):
                expected = copy.deepcopy(original)
                v2_plans.set_flag(expected, role, 'urma_poll_mode', '{poll_mode}')
                self.assertEqual(plan[role], expected[role])
            for case in plan['cases']:
                self.assertIn({**case, 'poll_mode': 'adaptive'}, original['cases'])
                self.assertEqual(case['idle_fallback'], 'timer')

    def test_single_busy_mode_and_tcp_only_refusal(self):
        with self.assertRaisesRegex(ValueError, 'at least one selected URMA'):
            focus.prepare(self.source, self.output, ['multi'], ['diagnostic-control'],
                          3, variants=['tcp'], poll_modes=['busy'])
        self.assertFalse(self.output.exists())
        index = focus.prepare(self.source, self.output, ['multi'], ['app'], 3,
                              variants=['send'], poll_modes=['busy'])
        self.assertEqual(index['process_pair_runs'], 1)
        plan = json.loads((self.output / index['plans'][0]['plan_relative']).read_text())
        self.assertEqual(plan['cases'][0]['poll_mode'], 'busy')

    def test_idle_cap_cli_six_runs_change_only_max_and_preserve_source(self):
        before = {str(p): p.read_bytes() for p in self.source.rglob('*') if p.is_file()}
        args = [str(self.source), '--output', str(self.output), '--group', 'multi',
                '--variant', 'send', '--idle-poll-max-ns', '10000',
                '--layers', 'diagnostic-control', '--repeats', '3']
        with patch.object(focus, 'execute') as execute, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(focus.main(args), 0)
        execute.assert_not_called()
        index = json.loads((self.output / 'workflow-index.json').read_text())
        self.assertEqual(index['process_pair_runs'], 6)
        self.assertEqual(index['workload_seconds_lower_bound'], 102)
        override = index['focused_overrides'][0]
        self.assertEqual(override['values'], [1000000, 10000])
        self.assertEqual(override['unchanged_idle_poll_min_ns'], 10000)
        self.assertTrue(index['source_contract_validated_before_override'])
        plan = json.loads((self.output / index['plans'][0]['plan_relative']).read_text())
        self.assertEqual(plan['focused_overrides'], index['focused_overrides'])
        original = self.plans['diagnostic-control']
        source_case = focus.select(original, ['multi'], ['send'])[0]
        for case in plan['cases']:
            self.assertEqual({k: v for k, v in case.items()
                              if k not in ('idle_poll_min_ns', 'idle_poll_max_ns')}, source_case)
            for role in ('server', 'client'):
                actual = focus.workload_contract(plan, case)[role]
                expected = focus.workload_contract(original, source_case)[role]
                actual['start']['argv'] = [a for a in actual['start']['argv']
                                          if not a.startswith('--urma_idle_poll_max_ns=')]
                expected['start']['argv'] = [a for a in expected['start']['argv']
                                            if not a.startswith('--urma_idle_poll_max_ns=')]
                self.assertEqual(actual, expected)
                self.assertEqual(focus.idle_timer_contract(plan, case),
                                 (10000, case['idle_poll_max_ns']))
        self.assertEqual(before, {str(p): p.read_bytes() for p in self.source.rglob('*') if p.is_file()})

    def test_idle_cap_tcp_is_not_duplicated_and_layers_keep_sampling(self):
        index = focus.prepare(self.source, self.output, ['multi'], ['diagnostic-control', 'app'],
                              3, variants=['tcp', 'send'], idle_poll_max_ns=10000)
        self.assertEqual(index['process_pair_runs'], 12)
        for entry in index['plans']:
            plan = json.loads((self.output / entry['plan_relative']).read_text())
            self.assertEqual(sum(c['transport'] == 'tcp' for c in plan['cases']), 1)
            self.assertEqual(sum(c['transport'] == 'urma' for c in plan['cases']), 2)
            self.assertEqual(plan['profile'], self.plans[entry['suite']]['profile'])
            tcp = next(c for c in plan['cases'] if c['transport'] == 'tcp')
            self.assertEqual(tcp['idle_poll_max_ns'], 1000000)

    def test_idle_cap_invalid_candidate_modes_and_tcp_only_refused(self):
        for candidate in (0, -1, 9999, 1000000, 1000001, True, '10000'):
            with self.subTest(candidate=candidate), self.assertRaisesRegex(ValueError, 'idle-poll-max-ns'):
                focus.prepare(self.source, self.output, ['multi'], ['diagnostic-control'],
                              3, variants=['send'], idle_poll_max_ns=candidate)
        for other in ({'poll_modes': ['busy']}, {'polls_per_turn': [8, 32]}):
            with self.assertRaisesRegex(ValueError, 'mutually exclusive'):
                focus.prepare(self.source, self.output, ['multi'], ['diagnostic-control'],
                              3, idle_poll_max_ns=10000, **other)
        with self.assertRaisesRegex(ValueError, 'at least one selected URMA'):
            focus.prepare(self.source, self.output, ['multi'], ['diagnostic-control'],
                          3, variants=['tcp'], idle_poll_max_ns=10000)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            focus.main([str(self.source), '--idle-poll-max-ns', '10000', '--poll-modes', 'busy'])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(focus.main([str(self.source), '--print-existing',
                '--layers', 'perf-record', '--idle-poll-max-ns', '10000']), 2)
        self.assertFalse(self.output.exists())

    def test_idle_cap_source_flags_are_explicit_matching_and_unambiguous(self):
        path = self.source / 'results/v2-diagnostic-control/plan.json'
        original = json.loads(path.read_text())
        def remove_max(plan):
            plan['client']['argv'] = [a for a in plan['client']['argv']
                                      if not a.startswith('--urma_idle_poll_max_ns=')]
        changes = {
            'missing': remove_max,
            'duplicate': lambda p: p['client']['argv'].append('--urma_idle_poll_max_ns=1000000'),
            'role_drift': lambda p: v2_plans.set_flag(p, 'server', 'urma_idle_poll_max_ns', 100000),
            'mode': lambda p: v2_plans.set_flag(p, 'server', 'urma_poll_mode', 'busy'),
            'event': lambda p: v2_plans.set_flag(p, 'server', 'urma_idle_fallback', 'event'),
        }
        for name, change in changes.items():
            with self.subTest(name=name):
                altered = copy.deepcopy(original); change(altered)
                path.write_text(json.dumps(altered))
                with self.assertRaises(ValueError):
                    focus.prepare(self.source, self.output, ['multi'], ['diagnostic-control'],
                                  3, variants=['send'], idle_poll_max_ns=10000)
                self.assertFalse(self.output.exists())

    def test_idle_cap_does_not_mask_cross_layer_timer_drift(self):
        path = self.source / 'results/v2-app/plan.json'
        altered = json.loads(path.read_text())
        for role in ('server', 'client'):
            v2_plans.set_flag(altered, role, 'urma_idle_poll_max_ns', 100000)
        path.write_text(json.dumps(altered))
        with self.assertRaisesRegex(ValueError, 'actual workload/host/timing'):
            focus.prepare(self.source, self.output, ['multi'], ['diagnostic-control', 'app'],
                          3, variants=['send'], idle_poll_max_ns=10000)
        self.assertFalse(self.output.exists())

    def test_poll_override_never_masks_original_workload_host_or_case_drift(self):
        path = self.source / 'results/v2-app/plan.json'
        original = json.loads(path.read_text())
        def change_case(plan):
            key = focus.coordinate(focus.select(plan, ['multi'], ['send'])[0])
            next(c for c in plan['cases'] if focus.coordinate(c) == key
                 and c['poll_mode'] == 'adaptive' and c['idle_fallback'] == 'timer')['tx_slots'] += 1
        changes = {
            'poll_flag': lambda p: v2_plans.set_flag(p, 'client', 'urma_poll_mode', 'busy'),
            'host': lambda p: p['hosts']['client'].update(ssh='root@192.0.2.17'),
            'load': lambda p: p['client']['argv'].append('--rate_rps=123'),
            'case': change_case,
        }
        for name, change in changes.items():
            with self.subTest(name=name):
                altered = copy.deepcopy(original)
                change(altered)
                path.write_text(json.dumps(altered))
                with self.assertRaisesRegex(ValueError, 'source layers differ'):
                    focus.prepare(self.source, self.output, ['multi'],
                                  ['diagnostic-control', 'app'], 3,
                                  variants=['send'], poll_modes=['adaptive', 'busy'])
                self.assertFalse(self.output.exists())

    def test_invalid_mode_and_incompatible_options_never_generate(self):
        for modes in ([], ['event'], ['adaptive', 'adaptive'], ['adaptive', '']):
            with self.subTest(modes=modes), self.assertRaisesRegex(ValueError, 'poll-modes'):
                focus.prepare(self.source, self.output, ['multi'], ['diagnostic-control'],
                              3, poll_modes=modes)
        with self.assertRaisesRegex(ValueError, 'mutually exclusive'):
            focus.prepare(self.source, self.output, ['multi'], ['diagnostic-control'],
                          3, [8, 32], poll_modes=['busy'])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            focus.main([str(self.source), '--output', str(self.output),
                        '--poll-modes', 'adaptive,busy', '--polls-per-turn', '8,32'])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(focus.main([str(self.source), '--print-existing',
                '--layers', 'perf-record', '--poll-modes', 'busy']), 2)
        self.assertFalse(self.output.exists())

    def test_post_execution_prints_only_requested_sections(self):
        sections = ['identity', 'cpu', 'transport', 'threads']
        index = focus.prepare(self.source, self.output, ['multi'], ['diagnostic-control'],
                              3, variants=['send'], poll_modes=['adaptive', 'busy'],
                              print_sections=sections)
        commands = []
        def command(argv):
            commands.append(argv)
            return 0
        with patch.object(focus, 'active_runners', return_value=[]), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(focus.execute(self.output, index, command), 0)
        printed = [argv for argv in commands if 'print-workflow' in argv]
        self.assertEqual(len(printed), 4)
        self.assertEqual([argv[argv.index('--section') + 1] for argv in printed], sections)
        self.assertFalse(any('os' in argv or 'all' in argv for argv in printed))
        self.assertEqual(sum(argv[1].endswith('/run.py') for argv in commands), 1)
        self.assertEqual(index['plans'][0]['process_pair_runs'], 6)

    def test_baseline_section_cli_and_execution_use_compact_reader_directly(self):
        with patch.object(focus, 'execute') as execute, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(focus.main([str(self.source), '--output', str(self.output),
                '--group', 'hotpath', '--group', 'large', '--layers', 'diagnostic-control',
                '--repeats', '3', '--print-section', 'baseline']), 0)
        execute.assert_not_called()
        index = json.loads((self.output / 'workflow-index.json').read_text())
        self.assertEqual(index['process_pair_runs'], 48)
        self.assertEqual(index['print_sections'], ['baseline'])
        commands = []
        def command(argv):
            commands.append(argv)
            return 2 if argv[1].endswith('/baseline_terminal.py') else 0
        with patch.object(focus, 'active_runners', return_value=[]), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(focus.execute(self.output, index, command), 2)
        printed = [argv for argv in commands if argv[1].endswith('/baseline_terminal.py')]
        self.assertEqual(printed, [[sys.executable, str(focus.HERE / 'baseline_terminal.py'), str(self.output)]])
        self.assertFalse(any('print-workflow' in argv for argv in commands))
        self.assertEqual(index['plans'][0]['status'], 'passed')

    def test_print_failure_is_nonzero_and_keeps_other_requested_evidence(self):
        index = focus.prepare(self.source, self.output, ['multi'], ['diagnostic-control'],
                              3, variants=['send'], print_sections=['identity', 'transport'])
        printed = []
        def command(argv):
            if 'print-workflow' not in argv:
                return 0
            section = argv[argv.index('--section') + 1]
            printed.append(section)
            return 1 if section == 'identity' else 0
        with patch.object(focus, 'active_runners', return_value=[]), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(focus.execute(self.output, index, command), 2)
        self.assertEqual(printed, ['identity', 'transport'])
        self.assertEqual(index['plans'][0]['status'], 'passed')

    def test_print_sections_cli_deduplicates_and_rejects_all_mixed(self):
        args = [str(self.source), '--output', str(self.output), '--group', 'multi',
                '--variant', 'send', '--layers', 'diagnostic-control',
                '--print-section', 'identity', '--print-section', 'identity',
                '--print-section', 'threads']
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(focus.main(args), 0)
        index = json.loads((self.output / 'workflow-index.json').read_text())
        self.assertEqual(index['print_sections'], ['identity', 'threads'])
        with self.assertRaisesRegex(ValueError, 'all must be selected alone'):
            focus.prepare(self.source, self.root / 'bad', ['multi'], ['diagnostic-control'],
                          3, print_sections=['all', 'identity'])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(focus.main([str(self.source), '--print-existing',
                '--layers', 'perf-record', '--print-section', 'identity']), 2)

    def test_cross_layer_case_drift_and_false_baseline_refused_before_output(self):
        file=self.source/'results/v2-app/plan.json'
        plan=json.loads(file.read_text())
        case=focus.select(plan,['large'])[0]
        for row in plan['cases']:
            if row==case:row['tx_slots']+=1
        file.write_text(json.dumps(plan))
        with self.assertRaisesRegex(ValueError,'differ in case'):
            focus.prepare(self.source,self.output,['large'],['diagnostic-control','app'],3)
        self.assertFalse(self.output.exists())
        baseline=self.source/'results/v2-diagnostic-control/plan.json'
        plan=json.loads(baseline.read_text())
        v2_plans.set_flag(plan,'client','sample_every',100)
        baseline.write_text(json.dumps(plan))
        with self.assertRaisesRegex(ValueError,'actual measurement layer'):
            focus.prepare(self.source,self.output,['large'],['diagnostic-control'],3)
        self.assertFalse(self.output.exists())

    def test_default_generate_only_does_not_start_run_or_modify_original(self):
        before={str(p):p.read_bytes() for p in self.source.rglob('*') if p.is_file()}
        args=[str(self.source),'--output',str(self.output)]
        with patch.object(focus,'execute') as execute,contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(focus.main(args),0)
            self.assertEqual(focus.main(args),2)
            execute.assert_not_called()
        self.assertEqual(before,{str(p):p.read_bytes() for p in self.source.rglob('*') if p.is_file()})
        self.assertFalse((self.output/'results').exists())

    def test_cross_layer_actual_load_host_environment_and_windows_must_match(self):
        path = self.source / 'results/v2-app/plan.json'
        original = json.loads(path.read_text())
        changes = {
            'duration': lambda p: p.update(duration_ms=1234),
            'warmup': lambda p: p.update(warmup_ms=12),
            'drain': lambda p: p.update(drain_ms=12),
            'cpu_threads': lambda p: p['server']['argv'].append('--cpu_threads=37'),
            'arrival': lambda p: p['client']['argv'].extend(
                ['--load_model=open_loop', '--rate_rps=123']),
            'environment': lambda p: p['server']['env'].update(
                LD_PRELOAD='/test/different-allocator.so'),
            'cpu_set': lambda p: p['server'].update(cpu_set='12-15'),
            'numa_node': lambda p: p['client'].update(numa_node=3),
            'cwd': lambda p: p['server'].update(cwd='/different/cwd'),
            'expanded_variable': lambda p: p['variables'].update(address='192.0.2.17'),
            'host_route': lambda p: p['hosts']['client'].update(ssh='root@192.0.2.17'),
        }
        for name, change in changes.items():
            with self.subTest(name=name):
                value = copy.deepcopy(original)
                change(value)
                path.write_text(json.dumps(value))
                with self.assertRaisesRegex(ValueError, 'actual workload/host/timing'):
                    focus.prepare(self.source, self.output, ['large'],
                                  ['diagnostic-control', 'app'], 3)
                self.assertFalse(self.output.exists())

    def test_saved_control_is_reference_even_when_not_scheduled(self):
        path = self.source / 'results/v2-app/plan.json'
        original = json.loads(path.read_text())
        changed = copy.deepcopy(original)
        changed['server']['argv'].append('--cpu_threads=37')
        path.write_text(json.dumps(changed))
        with self.assertRaisesRegex(ValueError, 'app vs diagnostic-control'):
            focus.prepare(self.source, self.output, ['large'], ['app'], 3)
        self.assertFalse(self.output.exists())
        path.write_text(json.dumps(original))
        index = focus.prepare(self.source, self.output, ['large'], ['app'], 3)
        self.assertEqual([p['suite'] for p in index['plans']], ['app'])
        self.assertEqual(index['workload_reference']['suite'], 'diagnostic-control')

    def test_external_profiler_must_not_hide_enabled_application_sampling(self):
        for layer in ('perf-stat', 'perf-record', 'bpf-syscalls', 'bpf-offcpu'):
            for role, flag in (('server', 'enable_observer'), ('server', 'profile_every'),
                               ('client', 'sample_every')):
                with self.subTest(layer=layer, role=role, flag=flag):
                    path = self.source / ('results/v2-' + layer) / 'plan.json'
                    original = json.loads(path.read_text())
                    changed = copy.deepcopy(original)
                    v2_plans.set_flag(changed, role, flag, 'true' if flag == 'enable_observer' else 100)
                    path.write_text(json.dumps(changed))
                    with self.assertRaisesRegex(ValueError, 'sampling must be explicitly disabled'):
                        focus.prepare(self.source, self.output, ['large'], [layer], 3)
                    self.assertFalse(self.output.exists())
                    path.write_text(json.dumps(original))

    def test_sampling_flag_spelling_and_layer_artifact_roots_may_differ(self):
        path = self.source / 'results/v2-app/plan.json'
        value = json.loads(path.read_text())
        for role in ('server', 'client'):
            argv = []
            for arg in value[role]['argv']:
                if arg.startswith('--') and arg[2:].partition('=')[0] in focus.SAMPLING_FLAGS[role]:
                    argv.extend(arg.split('=', 1))
                else:
                    argv.append(arg)
            value[role]['argv'] = argv
        for host in value['hosts'].values():
            host['artifact_root'] += '/different-layer-namespace'
        path.write_text(json.dumps(value))
        index = focus.prepare(self.source, self.output, ['large'], ['diagnostic-control', 'app'], 3)
        self.assertEqual(len(index['plans']), 2)

    def test_readonly_record_expansion_requires_no_baseline_plan(self):
        path = self.source / 'workflow-index.json'
        index = json.loads(path.read_text())
        index['plans'] = [p for p in index['plans'] if p['suite'] == 'perf-record']
        path.write_text(json.dumps(index))
        (self.source / 'results/v2-diagnostic-control/plan.json').unlink()
        folder = self.source / 'results/v2-perf-record'
        for i, case in enumerate(focus.select(self.plans['perf-record'], ['large'])):
            directory = folder / f'{i:04}-saved'
            directory.mkdir()
            (directory / 'run.json').write_text(json.dumps({
                'run_id': directory.name, 'parameters': case,
                'effective_plan': self.plans['perf-record']}))
        before = {str(p): p.read_bytes() for p in self.source.rglob('*') if p.is_file()}
        with patch.object(focus, 'active_runners', return_value=[]), \
                patch('profile_terminal.print_report', return_value=0), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(focus.print_existing(self.source, ['large'], ['perf-record'], 20, 8), 0)
        self.assertEqual(before, {str(p): p.read_bytes() for p in self.source.rglob('*') if p.is_file()})

    def test_failure_stops_later_layers_but_prints_saved_evidence(self):
        index=focus.prepare(self.source,self.output,['large'],['diagnostic-control','app'],3)
        commands=[]
        def command(argv):
            commands.append(argv)
            return 1 if argv[1].endswith('/run.py') else 0
        with patch.object(focus,'active_runners',return_value=[]),contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(focus.execute(self.output,index,command),2)
        self.assertEqual(index['plans'][0]['status'],'failed')
        self.assertEqual(index['plans'][1]['status'],'not_executed')
        self.assertEqual(len(commands),3)
        self.assertIn('print-workflow',commands[-1])

    def test_readonly_expansion_selects_actual_run_offsets(self):
        layer='perf-record';folder=self.source/('results/v2-'+layer)
        cases=self.plans[layer]['cases']
        selected={focus.coordinate(c) for c in focus.select(self.plans[layer],['large'])}
        offsets=[]
        for i,c in enumerate(cases):
            d=folder/f'{i:04}-abcdef0123';d.mkdir()
            (d/'run.json').write_text(json.dumps({'run_id':d.name,'parameters':c,'effective_plan':self.plans[layer]}))
            if focus.coordinate(c) in selected and c in focus.select(self.plans[layer],['large']):offsets.append(i)
        before={str(p):p.read_bytes() for p in self.source.rglob('*') if p.is_file()}
        with patch.object(focus,'active_runners',return_value=[]),patch('profile_terminal.print_report',return_value=0) as printer,contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(focus.print_existing(self.source,['large'],[layer],20,8),0)
        self.assertEqual([c.args[2] for c in printer.call_args_list],offsets)
        self.assertEqual(before,{str(p):p.read_bytes() for p in self.source.rglob('*') if p.is_file()})

    def test_source_path_escape_and_active_runner_refused(self):
        p=self.source/'workflow-index.json';index=json.loads(p.read_text())
        index['plans'][0]['result_relative']='../outside'
        p.write_text(json.dumps(index))
        with self.assertRaisesRegex(ValueError,'escapes'):focus.saved_layers(self.source,['diagnostic-control'])
        with patch.object(focus,'active_runners',return_value=[{'pid':123}]),contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(focus.main([str(self.source),'--output',str(self.output),'--execute']),2)
        self.assertFalse(self.output.exists())


if __name__=='__main__':unittest.main()
