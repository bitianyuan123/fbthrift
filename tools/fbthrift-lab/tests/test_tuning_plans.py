import copy
import contextlib
import io
import json
import subprocess
import tempfile
from unittest.mock import ANY, patch
import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from test_v2_plans import fixture, argv_for
import v2_plans
import tuning_plans
from tuning_plans import derive
import run

class TuningPlansTests(unittest.TestCase):
    def setUp(self):
        self.base=v2_plans.generate(fixture(),'test',diagnostic_points='overview')['diagnostic-control']
        self.original=copy.deepcopy(self.base)
    def test_callback_ablation_is_six_runs_with_fixed_shared_timer(self):
        plan = derive(self.base, 'callback-batch')
        self.assertEqual(len(run.matrix(plan)), 6)
        self.assertEqual({c['callback_batch_writes'] for c in plan['cases']}, {0, 1})
        for case in plan['cases']:
            self.assertEqual((case['transport'], case['payload_bytes'], case['inflight'], case['connections']), ('urma', 64, 64, 4))
            for role in ('client', 'server'):
                args = argv_for(plan, role, case)
                for flag in ('--urma_shared_poll_timer=1', '--urma_idle_poll_min_ns=10000', '--urma_idle_poll_max_ns=10000', '--urma_callback_batch_writes=' + str(case['callback_batch_writes'])):
                    self.assertIn(flag, args)
                self.assertEqual(plan[role]['cpu_set'], self.base[role]['cpu_set'])
        self.assertEqual(self.base, self.original)

    def test_tcp_pool_ablation_is_six_runs_client_tx_only(self):
        plan = derive(self.base, 'tcp-tx-pool')
        self.assertEqual(len(run.matrix(plan)), 6)
        self.assertEqual({(c['tcp_tx_pool_slots'], c['tcp_tx_pool_bytes']) for c in plan['cases']}, {(0, 0), (16, 131072)})
        for case in plan['cases']:
            self.assertEqual((case['transport'], case['payload_bytes'], case['inflight'], case['connections']), ('tcp', 65536, 4, 1))
            self.assertIn('--tcp_tx_pool_slots=' + str(case['tcp_tx_pool_slots']), argv_for(plan, 'client', case))
            self.assertFalse(any('tcp_tx_pool' in arg for arg in argv_for(plan, 'server', case)))
        self.assertEqual(self.base, self.original)

    def test_tcp_targeted_profile_preserves_two_arms_and_changes_only_capture(self):
        control = derive(self.base, 'tcp-tx-pool', 1)
        for mode in ('perf-record', 'bpf-syscalls'):
            plan = derive(self.base, 'tcp-tx-pool', 1, mode)
            self.assertEqual(len(run.matrix(plan)), 2)
            self.assertEqual(plan['cases'], control['cases'])
            for key in ('client', 'server', 'duration_ms', 'warmup_ms', 'collector'):
                self.assertEqual(plan.get(key), control.get(key))
            self.assertEqual(plan['profile']['roles'], ['server', 'client'])
            self.assertEqual(plan['profile']['duration_seconds'], 10)
            self.assertEqual(plan['targeted_profile'], 'tcp-tx-pool')
            if mode == 'perf-record':
                self.assertFalse(plan['profile']['inline'])
                self.assertEqual(plan['profile']['detail'], 'summary')
                self.assertEqual(plan['profile']['decode_timeout_seconds'], 60)
        self.assertEqual(self.base, self.original)

    def test_targeted_profile_refuses_broad_or_short_or_instrumented_source(self):
        for kind, repeats, mode in (('callback-batch', 1, 'perf-record'),
                                    ('tcp-tx-pool', 3, 'perf-record'),
                                    ('tcp-tx-pool', 1, 'invalid')):
            with self.assertRaises(ValueError): derive(self.base, kind, repeats, mode)
        short = copy.deepcopy(self.base); short['duration_ms'] = 1000
        with self.assertRaisesRegex(ValueError, '11 seconds'):
            derive(short, 'tcp-tx-pool', 1, 'perf-record')
        sampled = copy.deepcopy(self.base)
        v2_plans.set_flag(sampled, 'server', 'profile_every', 1000)
        with self.assertRaisesRegex(ValueError, 'layer app'):
            derive(sampled, 'tcp-tx-pool', 1, 'perf-record')

    def test_targeted_profile_cli_generates_only_and_uses_distinct_layer_identity(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary); source=root/'source.json'; source.write_text(json.dumps(self.base))
            argv=[str(source),'--kind','tcp-tx-pool','--repeats','1',
                  '--profile-mode','perf-record','--output',str(root/'result')]
            with patch.object(tuning_plans,'execute_workflow') as execute, contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(tuning_plans.main(argv),0)
                execute.assert_not_called()
            entry=json.loads((root/'result/workflow-index.json').read_text())['plans'][0]
            self.assertEqual(entry['suite'],'perf-record')
            self.assertEqual(entry['id'],'tuning-tcp-tx-pool-perf-record')
            self.assertEqual(entry['process_pair_runs'],2)

    def test_targeted_profile_prints_one_bounded_page_even_when_capture_failed(self):
        with tempfile.TemporaryDirectory() as temporary:
            output=Path(temporary); plan=derive(self.base,'tcp-tx-pool',1,'perf-record')
            (output/'plan.json').write_text(json.dumps(plan))
            entry={'id':'tuning-tcp-tx-pool-perf-record','selected':True,'suite':'perf-record',
                   'result_relative':'results/tuning-tcp-tx-pool-perf-record'}
            def fake_command(argv):
                target=Path(argv[argv.index('--output')+1])
                if argv[1].endswith('/run.py'):
                    target.mkdir(parents=True); (target/'plan.json').write_text(json.dumps(plan)); return 1
                target.write_text(json.dumps({'schema_version':1,'runs':[]})); return 0
            with patch('next_step.active_runners',return_value=[]), \
                 patch('baseline_terminal.print_report',return_value=0) as baseline, \
                 patch('profile_terminal.print_report',return_value=2) as profile, \
                 patch('next_step.pages') as pages, contextlib.redirect_stdout(io.StringIO()):
                code=tuning_plans.execute_workflow(output,plan,entry,command_runner=fake_command,max_bytes=65536)
            self.assertEqual(code,2)
            baseline.assert_called_once_with(output,65536,suite='perf-record',output=ANY)
            profile.assert_called_once_with(output/entry['result_relative'],'perf-record',
                                             limit=2,max_bytes=65536,top=8,thread_limit=4,
                                             symbol_chars=160,compact=True,output=ANY)
            pages.assert_not_called()
            self.assertEqual(entry['terminal_sections'],{'workload_metrics':0,'profile':2})
            self.assertEqual(entry['reporting_status'],'incomplete')

    def test_targeted_workflow_real_saved_layout_reports_two_profiled_conditions(self):
        # Exercise the real readers together: mocking both printers previously
        # missed the diagnostic-control/perf-record suite mismatch in N.1.
        from test_baseline_terminal import BaselineTerminalTests
        from test_profile_terminal import SELF, CHILDREN
        fixture = BaselineTerminalTests()
        fixture.setUp()
        self.addCleanup(fixture.temp.cleanup)
        fixture.plan = 'tuning-tcp-tx-pool-perf-record'
        plan = derive(self.base, 'tcp-tx-pool', 1, 'perf-record')
        values = []
        for i, case in enumerate(plan['cases']):
            value = fixture.sample(name=f'{i:04}-case', transport='tcp', payload=65536)
            value['parameters'] = case
            value['comparison_parameters'].update(case)
            value['comparison_parameters']['measurement_profile']['layer'] = 'perf-record'
            value['comparison_parameters']['measurement_profile']['profile'] = plan['profile']
            value['effective_plan'] = plan
            values.append(value)
        fixture.write(values)
        output = fixture.root
        (output/'plan.json').write_text(json.dumps(plan))
        layer = output/'saved/control'
        (layer/'plan.json').write_text(json.dumps(plan))
        for value in values:
            for role in ('server', 'client'):
                folder = layer/value['run_id']/role
                folder.mkdir()
                (folder/(role+'_profiler.stderr')).write_text('')
                (folder/(role+'.perf-record.data')).write_bytes(b'saved')
                (folder/(role+'.perf-record.decode.json')).write_text(json.dumps({'status':'valid'}))
                (folder/(role+'.perf-record.self.txt')).write_text(SELF)
                (folder/(role+'.perf-record.children.txt')).write_text(CHILDREN)
        entry={'id':fixture.plan,'selected':True,'suite':'perf-record',
               'result_relative':'saved/control','process_pair_runs':2}
        commands=[]
        def already_saved(argv):
            commands.append(argv)
            return 0
        stream=io.StringIO()
        with patch('next_step.active_runners',return_value=[]),contextlib.redirect_stdout(stream):
            code=tuning_plans.execute_workflow(output,plan,entry,command_runner=already_saved,max_bytes=65536)
        rows=[json.loads(line) for line in stream.getvalue().splitlines()]
        self.assertEqual(code,0)
        self.assertEqual(len(commands),2)
        self.assertEqual(entry['status'],'completed')
        self.assertEqual(entry['reporting_status'],'complete')
        self.assertEqual(entry['terminal_progress']['baseline_end']['printed_runs'],2)
        self.assertEqual(entry['terminal_progress']['profile_end']['completed_run_records'],2)
        self.assertEqual(next(r for r in rows if r['event']=='scope')['selected_suite'],'perf-record')
        self.assertEqual(rows[-1]['sections'],{'workload_metrics':0,'profile':0})
        # A valid partial page must not be presented as the whole report done.
        def paged(*args, **kwargs):
            kwargs['output'](json.dumps({'event':'profile_end','status':'page_complete',
                'remaining_runs':1,'next_offset':1,'completed_run_records':1,'read_errors':0}))
            return 0
        with patch('next_step.active_runners',return_value=[]), \
             patch('profile_terminal.print_report',side_effect=paged),contextlib.redirect_stdout(io.StringIO()):
            code=tuning_plans.execute_workflow(output,plan,entry,command_runner=already_saved,max_bytes=65536)
        self.assertEqual(code,2)
        self.assertEqual(entry['status'],'completed')
        self.assertEqual(entry['analysis_status'],'completed')
        self.assertEqual(entry['reporting_status'],'incomplete')
        self.assertEqual(entry['terminal_progress']['profile_end']['next_offset'],1)

    def test_targeted_ablations_reject_duplicate_or_sampled_source(self):
        for kind in ('callback-batch', 'tcp-tx-pool'):
            duplicate = copy.deepcopy(self.base)
            duplicate['cases'] *= 2
            with self.assertRaisesRegex(ValueError, 'exactly one'): derive(duplicate, kind)
            sampled = copy.deepcopy(self.base)
            v2_plans.set_flag(sampled, 'server', 'profile_every', '100')
            with self.assertRaisesRegex(ValueError, 'layer app'): derive(sampled, kind)

    def test_actual_callback_policy_required_and_mismatch_rejected(self):
        from analyze import validate_urma_features
        record = {'record_type': 'transport_summary', 'transport': 'urma', 'available': True,
                  'uncertain_posts': 0, 'protocol_errors': 0, 'write_errors': 0}
        coverage = {'record_type': 'transport_coverage', 'complete': True}
        for value in (True, False, None, 'true'):
            actual = dict(record)
            if value is not None: actual['callback_batch_writes'] = value
            result = validate_urma_features([actual], [actual, coverage], 'urma', {'callback_batch_writes': '1'})
            self.assertEqual(result['status'] == 'valid', value is True)

    def test_io_scaling_changes_only_thread_flags_and_keeps_fixed_global_load(self):
        plan=derive(self.base,'io-threads')
        self.assertEqual(len(plan['cases']),48)
        self.assertEqual(len(run.matrix(plan)),144)
        self.assertEqual({(c['client_io_threads'],c['server_io_threads']) for c in plan['cases']},{(1,1),(2,1),(1,2),(2,2)})
        for c in plan['cases']:
            self.assertEqual(c['connections'],4)
            for role in ('client','server'):
                self.assertIn('--io_threads='+str(c[role+'_io_threads']),argv_for(plan,role,c))
                self.assertEqual(plan[role]['cpu_set'],self.base[role]['cpu_set'])
        self.assertEqual(self.base,self.original)
    def test_allocator_is_both_endpoint_explicit_ablation_with_defaults_retained(self):
        plan=derive(self.base,'allocator')
        self.assertEqual(len(plan['cases']),16)
        self.assertEqual(len(run.matrix(plan)),48)
        for c in plan['cases']:
            for role in ('client','server'):
                env=run.expand(plan[role]['env'],{**plan.get('variables',{}),**c})
                self.assertEqual(env['GLIBC_TUNABLES'],'glibc.malloc.mmap_threshold=8388608:glibc.malloc.trim_threshold=16777216' if c['allocator_policy']=='glibc-reuse-8m-16m' else '')
                self.assertNotIn('MALLOC_MMAP_THRESHOLD_',env)
                self.assertNotIn('MALLOC_TRIM_THRESHOLD_',env)
                self.assertEqual(env['LD_LIBRARY_PATH'],'/test/lib')
        self.assertEqual(self.base,self.original)
    def test_reject_sampler_conflicting_allocator_and_no_matching_load(self):
        for mutation,kind in [(lambda p:p.update(profile={'mode':'perf-stat'}),'io-threads'),(lambda p:p['client']['env'].update(GLIBC_TUNABLES='x'),'allocator'),(lambda p:p.update(cases=p['cases'][:1]),'io-threads')]:
            plan=copy.deepcopy(self.base);mutation(plan)
            with self.assertRaises(ValueError):derive(plan,kind)

    def test_rejects_application_sampling_and_unknown_measurement_layer(self):
        for role, flag, value in (
                ('client', 'sample_every', '1000'),
                ('server', 'sample_every', '100'),
                ('server', 'profile_every', '100'),
                ('server', 'scheduler_sample_every', '100'),
                ('server', 'enable_observer', 'true')):
            for kind in ('io-threads', 'allocator'):
                plan=copy.deepcopy(self.base)
                v2_plans.set_flag(plan, role, flag, value)
                with self.subTest(role=role,flag=flag,kind=kind), self.assertRaisesRegex(ValueError,'layer app'):
                    derive(plan,kind)
        plan=copy.deepcopy(self.base)
        plan['client']['argv']=[arg for arg in plan['client']['argv'] if not arg.startswith('--sample_every=')]
        with self.assertRaisesRegex(ValueError,'layer unknown'):
            derive(plan,'io-threads')

    def test_checks_case_expanded_sampling_for_every_selected_source_case(self):
        plan=copy.deepcopy(self.base)
        v2_plans.set_flag(plan,'client','sample_every','{case_sampling}')
        for case in plan['cases']:
            case['case_sampling']=0
        selected=[case for case in plan['cases'] if case['connections']==4 and
                  (case['payload_bytes'],case['inflight']) in ((64,16),(64,64),(65536,16))]
        selected[-1]['case_sampling']=1000
        with self.assertRaisesRegex(ValueError,'layer app'):
            derive(plan,'io-threads')


    def test_generate_only_writes_workflow_and_refuses_existing_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary); source=root/'source.json'; source.write_text(json.dumps(self.base))
            argv=[str(source),'--kind','io-threads','--output',str(root/'result')]
            with patch.object(tuning_plans,'execute_workflow') as execute, contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(tuning_plans.main(argv),0)
                self.assertEqual(tuning_plans.main(argv),2)
                execute.assert_not_called()
            index=json.loads((root/'result/workflow-index.json').read_text())
            self.assertEqual(index['plans'][0]['status'],'not_executed')
            self.assertEqual(index['plans'][0]['process_pair_runs'],144)
            self.assertFalse((root/'result/results').exists())

    def test_environment_probe_refuses_inherited_allocator_override_and_non_glibc(self):
        plan=derive(self.base,'allocator')
        good={'glibc':{'returncode':0,'stdout':'glibc 2.36'},
              'ldd':{'returncode':0,'stdout':'libc.so.6','stderr':''},
              'overrides':{},'system_preload_noncomment_lines':0}
        for changes in ({}, {'overrides':{'GLIBC_TUNABLES':'glibc.malloc.mmap_threshold=1'}},
                        {'overrides':{'MALLOC_ARENA_MAX':'1'}},
                        {'ldd':{'returncode':0,'stdout':'libjemalloc.so.2','stderr':''}},
                        {'system_preload_noncomment_lines':1},
                        {'glibc':{'returncode':0,'stdout':'musl'}}):
            data={**good,**changes}
            response=subprocess.CompletedProcess([],0,json.dumps(data),'')
            with patch.object(tuning_plans.subprocess,'run',return_value=response) as runner:
                result=tuning_plans.allocator_preflight(plan)
            self.assertEqual(result['server']['status'],'eligible' if not changes else 'refused')
            request=json.loads(runner.call_args.kwargs['input'])
            self.assertNotIn('MALLOC_MMAP_THRESHOLD_',request['env'])
            self.assertNotIn('GLIBC_TUNABLES',request['env'])
            self.assertEqual(request['env']['LD_LIBRARY_PATH'],'/test/lib')

    def test_execute_records_failure_analyzes_and_prints_partial_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            output=Path(temporary);plan=derive(self.base,'io-threads')
            (output/'plan.json').write_text(json.dumps(plan))
            entry={'id':'tuning-io-threads','selected':True,'suite':'diagnostic-control',
                   'result_relative':'results/tuning-io-threads'}
            commands=[]
            def fake_command(argv):
                commands.append(argv)
                target=Path(argv[argv.index('--output')+1])
                if argv[1].endswith('/run.py'):
                    target.mkdir(parents=True);(target/'plan.json').write_text(json.dumps(plan));return 1
                target.write_text(json.dumps({'schema_version':1,'runs':[]}));return 0
            with patch('next_step.active_runners',return_value=[]), patch('next_step.pages',return_value=0) as pages, contextlib.redirect_stdout(io.StringIO()):
                code=tuning_plans.execute_workflow(output,plan,entry,command_runner=fake_command)
            self.assertEqual(code,2)
            self.assertEqual(entry['status'],'failed')
            self.assertEqual(entry['analysis_status'],'completed')
            self.assertEqual(len(commands),2)
            self.assertEqual(pages.call_count,5)
            self.assertEqual({c.args[0][-1] for c in pages.call_args_list[:4]},{'cpu','app','transport','threads'})
            os_command=pages.call_args_list[4].args[0]
            self.assertTrue(os_command[1].endswith('/os_terminal.py'))
            self.assertEqual(os_command[2],str(output/'results/tuning-io-threads'))
            self.assertEqual(os_command[3:],['--limit','1','--compact'])
            self.assertEqual(set(entry['terminal_sections']),{'cpu','app','transport','threads','os'})
            self.assertEqual(json.loads((output/'workflow-index.json').read_text())['plans'][0]['runner_returncode'],1)

    def test_preflight_failure_never_starts_workload(self):
        with tempfile.TemporaryDirectory() as temporary:
            output=Path(temporary);plan=derive(self.base,'allocator')
            entry={'id':'tuning-allocator','result_relative':'results/tuning-allocator'}
            with patch('next_step.active_runners',return_value=[]), patch.object(tuning_plans,'command') as runner:
                code=tuning_plans.execute_workflow(output,plan,entry,command_runner=runner,
                    probe=lambda p:{'server':{'status':'refused'},'client':{'status':'eligible'}})
            self.assertEqual(code,2);runner.assert_not_called()
            self.assertEqual(entry['status'],'preflight_failed')
            self.assertTrue((output/'allocator-preflight.json').exists())

    def test_active_capture_refuses_and_parameter_displays_preserve_variants(self):
        import overview_report,profile_terminal
        for field in ('client_io_threads','server_io_threads','allocator_policy','malloc_mmap_threshold','malloc_trim_threshold'):
            self.assertIn(field,overview_report.CONDITION_FIELDS)
            self.assertIn(field,profile_terminal.PARAMETERS)
        with patch('next_step.active_runners',return_value=[{'pid':123}]), self.assertRaises(ValueError):
            tuning_plans.execute_workflow(Path('/unused'),{}, {'id':'tuning-allocator'})


    def test_environment_probe_timeout_is_saved_and_both_sides_reported(self):
        plan=derive(self.base,'allocator')
        with patch.object(tuning_plans.subprocess,'run',side_effect=subprocess.TimeoutExpired('probe',55)):
            result=tuning_plans.allocator_preflight(plan)
        self.assertEqual(set(result),{'server','client'})
        self.assertTrue(all(r['status']=='probe_failed' for r in result.values()))

if __name__=='__main__':unittest.main()
