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
