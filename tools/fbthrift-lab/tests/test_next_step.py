#!/usr/bin/env python3
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import signal
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import next_step as n


class NextStepTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.tools = self.root / 'tools'
        self.tools.mkdir()
        self.patch = patch.object(n, 'TOOLS', self.tools)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.args = argparse.Namespace(original=self.root / 'original', review=self.root / 'review',
            record=self.root / 'record', state=self.root / 'state.json', capture_tools=self.tools,
            output_parent=self.root / 'outputs', section='all', max_bytes=32768,
            top=3, thread_limit=4, symbol_chars=None)
        for layer in n.LAYERS:
            path = self.args.original / 'v2-plans' / (layer + '.json')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({'schema_version': 1, 'profile': {'mode': layer}}))

    def script(self, name, text):
        (self.tools / name).write_text(text)

    def workflow(self, suites):
        root=self.root/'new-workflow';root.mkdir()
        self.args.workflow=root
        entries=[]
        for suite in suites:
            ident='custom-'+suite
            relative='saved/'+suite
            entries.append({'id':ident,'suite':suite,'selected':True,'result_relative':relative})
            directory=root/relative/'0000-example';directory.mkdir(parents=True)
            (directory/'run.json').write_text('{}')
            for side in ('server','client'):
                (directory/(side+'-host.json')).write_text(json.dumps({'metadata':{'hostname':'fixture'}}))
        (root/'workflow-index.json').write_text(json.dumps({'schema_version':1,'plans':entries}))
        return root

    def test_new_workflow_routes_actual_paths_and_never_reads_legacy_state(self):
        root=self.workflow(('diagnostic-control','app','perf-stat','perf-record',*n.LAYERS))
        self.args.state.write_text('invalid legacy state must not be read')
        before={str(p):p.read_bytes() for p in root.rglob('*') if p.is_file()}
        with patch.object(n,'active_runners',return_value=[]), patch.object(n,'pages',return_value=0) as pages, \
                patch.object(n,'read_state',side_effect=AssertionError('legacy state read')):
            code,rows=self.quiet(n.print_workflow,self.args)
        self.assertEqual(code,0)
        self.assertEqual(pages.call_count,8) # four system, OS, record, two BPF
        profiles=[c.args[0] for c in pages.call_args_list if 'profile_terminal.py' in c.args[0][2]]
        self.assertEqual(len(profiles),3)
        self.assertEqual(sum('--mode' in c and c[c.index('--mode')+1]=='perf-record' for c in profiles),1)
        self.assertTrue(all(str(root/'saved') in ' '.join(c) for c in profiles))
        self.assertEqual(before,{str(p):p.read_bytes() for p in root.rglob('*') if p.is_file()})
        self.assertEqual(rows[-1]['action'],'print-workflow')
        identity = next(r for r in rows if r['event']=='identity_end')
        self.assertEqual(identity['expected_host_records'],12)
        self.assertEqual(identity['read_host_records'],12)

    def test_bpf_identity_missing_metadata_remains_missing(self):
        root=self.workflow(('bpf-syscalls','bpf-offcpu'))
        (root/'saved/bpf-offcpu/0000-example/client-host.json').unlink()
        self.args.section='identity'
        with patch.object(n,'active_runners',return_value=[]):
            code,rows=self.quiet(n.print_workflow,self.args)
        self.assertEqual(code,2)
        identity = next(r for r in rows if r['event']=='identity_end')
        self.assertEqual(identity['expected_host_records'],4)
        self.assertEqual(identity['missing_host_records'],1)

    def test_workflow_missing_selected_layer_continues_and_unselected_is_not_failure(self):
        root=self.workflow(('diagnostic-control','perf-record'))
        (root/'saved/perf-record/0000-example/run.json').unlink()
        with patch.object(n,'active_runners',return_value=[]), patch.object(n,'pages',return_value=0) as pages:
            code,rows=self.quiet(n.print_workflow,self.args)
        self.assertEqual(code,2)
        self.assertEqual(pages.call_count,5) # valid control system and OS still print
        self.assertTrue(any(r['event']=='next_step_missing' and r['section']=='custom-perf-record' for r in rows))
        self.assertTrue(any(r['event']=='next_step_not_selected' and r['section']=='bpf-offcpu' for r in rows))
        self.args.section='os'
        with patch.object(n,'active_runners',return_value=[]), patch.object(n,'pages',return_value=0) as pages:
            code,_=self.quiet(n.print_workflow,self.args)
        self.assertEqual(code,0);self.assertEqual(pages.call_count,1)

    def test_workflow_section_and_active_capture_guard(self):
        root=self.workflow(('perf-record',))
        self.args.section='record-new'
        with patch.object(n,'active_runners',return_value=[]), patch.object(n,'pages',return_value=0) as pages:
            code,_=self.quiet(n.print_workflow,self.args)
        self.assertEqual(code,0);self.assertEqual(pages.call_count,1)
        self.assertIn(str(root/'saved/perf-record'),pages.call_args.args[0])
        with patch.object(n,'active_runners',return_value=[{'pid':1}]), self.assertRaisesRegex(ValueError,'active'):
            n.print_workflow(self.args)

    def reports(self):
        self.script('system_terminal.py', '''import sys,json
section=sys.argv[sys.argv.index('--section')+1]
offset=int(sys.argv[sys.argv.index('--offset')+1])
print(json.dumps({'event':'value','section':section,'offset':offset}))
print(json.dumps({'event':'end','next_offset': None if offset==1 else 1,'error_count':0}))
sys.exit(2 if section=='app' else 0)
''')
        for name, end in [('profile_terminal.py', 'profile_end'), ('os_terminal.py', 'os_end')]:
            self.script(name, "import json,sys\n" + ("assert '--compact' in sys.argv\n" if name == 'os_terminal.py' else '')
                        + "print(json.dumps({'event':'" + end + "','next_offset':None}))\n")

    def collection(self, fail=False, no_missing=False):
        self.script('profile_recovery.py', '''import sys,json,pathlib,hashlib
out=pathlib.Path(sys.argv[sys.argv.index('--output')+1]);out.mkdir()
plan=pathlib.Path(sys.argv[sys.argv.index('--plan')+1]);value=json.loads(plan.read_text())
indices=INDEX
(out/'retry-plan.json').write_text(json.dumps(value))
(out/'retry-indices.json').write_text(json.dumps(indices))
(out/'recovery.json').write_text(json.dumps({'counts':{'captured':0,'review_required':0,'redecode_existing':0,'not_started':len(indices)}}))
'''.replace('INDEX', '[]' if no_missing else '[1, 3]'))
        self.script('run.py', '''import sys,json,pathlib
out=pathlib.Path(sys.argv[sys.argv.index('--output')+1]);out.mkdir()
(out/'0001-0123456789').mkdir()
(out/'0001-0123456789'/'run.json').write_text('{}')
(out/'argv.json').write_text(json.dumps(sys.argv))
sys.exit(EXIT)
'''.replace('EXIT', '7' if fail else '0'))

    def quiet(self, function, *args):
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            result = function(*args)
        return result, [json.loads(line) for line in stream.getvalue().splitlines()]

    def test_pagination_advances_and_error_section_does_not_stop_other_sections(self):
        self.reports()
        with patch.object(n, 'active_runners', return_value=[]):
            code, rows = self.quiet(n.print_existing, self.args)
        self.assertEqual(code, 2)  # Missing identity plus explicit app failure.
        cpu = [r['offset'] for r in rows if r['event'] == 'next_step_page' and r['section'] == 'cpu']
        self.assertEqual(cpu, [0, 1])
        self.assertTrue(any(r.get('section') == 'threads' for r in rows))
        self.assertTrue(any(r.get('section') == 'os' for r in rows))

    def test_nonadvancing_cursor_fails_without_loop(self):
        self.script('stuck.py', "import json\nprint(json.dumps({'event':'end','next_offset':0,'error_count':0}))")
        code, rows = self.quiet(n.pages, [sys.executable, str(self.tools/'stuck.py')], 'stuck')
        self.assertEqual(code, 2)
        self.assertEqual(sum(row['event'] == 'next_step_page' for row in rows), 1)

    def test_new_record_can_print_without_reading_old_failed_decode(self):
        self.reports()
        self.args.section = 'record-new'
        with patch.object(n, 'active_runners', return_value=[]), \
                patch.object(n, 'pages', return_value=0) as pages:
            code, _ = self.quiet(n.print_existing, self.args)
        self.assertEqual(code, 0)
        self.assertEqual(pages.call_count, 1)
        command, label, _ = pages.call_args.args
        self.assertEqual(label, 'record-supplement')
        self.assertIn(str(self.args.record), command)
        self.assertNotIn(str(self.args.original / 'results/v2-perf-record'), command)
        self.assertLess(n.SECTIONS.index('os'), n.SECTIONS.index('record-old'))

    def test_pure_budget_stall_doubles_but_read_error_does_not_retry(self):
        self.script('budget.py', '''import sys,json
budget=int(sys.argv[sys.argv.index('--max-bytes')+1])
small=budget<65536
print(json.dumps({'event':'end','next_offset':0 if small else None,'error_count':0,
 'stop_reason':'next_complete_condition_exceeds_remaining_budget' if small else None}))
sys.exit(2 if small else 0)
''')
        code, rows = self.quiet(n.pages, [sys.executable, str(self.tools/'budget.py')], 'budget')
        self.assertEqual(code, 0)
        self.assertEqual(sum(row['event'] == 'budget_adjust' for row in rows), 1)
        self.script('bad.py', "import json,sys\nprint(json.dumps({'event':'end','next_offset':0,'error_count':1,'stop_reason':'next_complete_condition_exceeds_remaining_budget'}));sys.exit(2)")
        code, rows = self.quiet(n.pages, [sys.executable, str(self.tools/'bad.py')], 'bad')
        self.assertEqual(code, 2)
        self.assertFalse(any(row['event'] == 'budget_adjust' for row in rows))

    def test_profile_and_os_budget_metadata_are_supported(self):
        for event, field in [('profile_end', "'read_errors':0,'budget_blocked_run_offset':0"),
                             ('os_end', "'read_errors':0,'budget_limited':True")]:
            with self.subTest(event=event):
                self.script('budget.py', '''import sys,json
small=int(sys.argv[sys.argv.index('--max-bytes')+1])<65536
print(json.dumps({'event':'EVENT','next_offset':0 if small else None,FIELDS}))
sys.exit(2 if small else 0)
'''.replace('EVENT',event).replace('FIELDS',field))
                code,rows=self.quiet(n.pages,[sys.executable,str(self.tools/'budget.py')],event)
                self.assertEqual(code,0)
                self.assertEqual(sum(r['event']=='budget_adjust' for r in rows),1)

    def test_errors_with_proven_complete_advancing_records_continue_but_final_fail(self):
        self.script('partial.py', '''import sys,json
offset=int(sys.argv[sys.argv.index('--offset')+1])
print(json.dumps({'event':'saved','offset':offset}))
print(json.dumps({'event':'profile_end','next_offset':1 if offset==0 else None,
                  'completed_run_records':1,'partial_run_offset':None,'read_errors':1}))
sys.exit(2)
''')
        code,rows=self.quiet(n.pages,[sys.executable,str(self.tools/'partial.py')],'partial')
        self.assertEqual(code,2)
        self.assertEqual([r['offset'] for r in rows if r['event']=='saved'],[0,1])
        self.assertEqual(rows[-1]['status'],'printed_with_errors')

    def test_collection_records_original_indices_and_refuses_repeat_without_touching_inputs(self):
        self.collection()
        before = {str(p): p.read_bytes() for p in self.args.original.rglob('*') if p.is_file()}
        with patch.object(n, 'active_runners', return_value=[]):
            code, _ = self.quiet(n.collect_bpf, self.args)
            self.assertEqual(code, 0)
            state = json.loads(self.args.state.read_text())
            self.assertEqual(state['status'], 'queue_finished')
            for item in state['layers']:
                self.assertEqual(item['selected_indices'], [1, 3])
                self.assertEqual(item['runner_returncode'], 0)
                argv = json.loads((Path(item['results_directory'])/'argv.json').read_text())
                self.assertIn('--continue-diagnostics', argv)
                self.assertIn('--indices-file', argv)
                self.assertEqual(len(item['source_plan_sha256']), 64)
            saved = self.args.state.read_bytes()
            with self.assertRaisesRegex(ValueError, 'already exists'):
                n.collect_bpf(self.args)
            self.assertEqual(self.args.state.read_bytes(), saved)
        self.assertEqual(before, {str(p): p.read_bytes() for p in self.args.original.rglob('*') if p.is_file()})

    def test_collector_failure_stops_second_layer_and_partial_state_can_print(self):
        self.collection(fail=True)
        self.reports()
        with patch.object(n, 'active_runners', return_value=[]):
            code, _ = self.quiet(n.collect_bpf, self.args)
            self.assertEqual(code, 2)
            state = json.loads(self.args.state.read_text())
            self.assertEqual(state['status'], 'stopped')
            self.assertEqual(state['layers'][0]['runner_returncode'], 7)
            self.assertEqual(state['layers'][1]['status'], 'blocked')
            self.assertNotIn('selection_directory', state['layers'][1])
            code, rows = self.quiet(n.print_bpf, self.args)
        self.assertEqual(code, 2)
        self.assertTrue(any(row.get('section') == 'bpf-syscalls-supplement' for row in rows))
        self.assertTrue(any(row.get('section') == 'bpf-offcpu-supplement' and row['event'] == 'next_step_missing' for row in rows))

    def test_empty_selection_never_starts_runner(self):
        self.collection(no_missing=True)
        with patch.object(n, 'active_runners', return_value=[]):
            code, _ = self.quiet(n.collect_bpf, self.args)
        self.assertEqual(code, 0)
        state = json.loads(self.args.state.read_text())
        for item in state['layers']:
            self.assertEqual(item['status'], 'no_missing_cases')
            self.assertNotIn('runner_returncode', item)
            self.assertFalse(Path(item['results_directory']).exists())

    def test_no_missing_claim_without_original_evidence_is_not_print_success(self):
        self.collection(no_missing=True)
        with patch.object(n, 'active_runners', return_value=[]):
            self.quiet(n.collect_bpf, self.args)
            code, rows = self.quiet(n.print_bpf, self.args)
        self.assertEqual(code, 2)
        self.assertEqual(rows[-1]['sections']['bpf-syscalls-original'], 2)

    def fake_recovery(self, command):
        selection=Path(command[command.index('--output')+1]);selection.mkdir()
        value=json.loads(Path(command[command.index('--plan')+1]).read_text())
        (selection/'retry-plan.json').write_text(json.dumps(value))
        (selection/'retry-indices.json').write_text('[1]')
        (selection/'recovery.json').write_text(json.dumps({'counts':{'review_required':0,'redecode_existing':0}}))
        return argparse.Namespace(returncode=0)

    def test_interrupted_wait_signals_and_reaps_only_owned_runner(self):
        self.collection()
        child=Mock(pid=4321)
        child.poll.return_value=None
        child.wait.side_effect=[KeyboardInterrupt(),0]
        with patch.object(n,'active_runners',return_value=[]), \
             patch.object(n.subprocess,'run',side_effect=self.fake_recovery), \
             patch.object(n.subprocess,'Popen',return_value=child):
            with self.assertRaises(KeyboardInterrupt):
                self.quiet(n.collect_bpf,self.args)
        child.send_signal.assert_called_once_with(signal.SIGINT)
        self.assertEqual(child.wait.call_args.kwargs,{'timeout':30})
        state=json.loads(self.args.state.read_text())
        self.assertEqual(state['runner_cleanup']['status'],'interrupted_and_reaped')
        self.assertEqual(state['layers'][1]['status'],'blocked')
        child.terminate.assert_not_called()
        child.kill.assert_not_called()

    def test_post_spawn_state_write_failure_still_cleans_owned_runner(self):
        self.collection()
        child=Mock(pid=4321)
        child.poll.return_value=None
        child.wait.return_value=0
        real=n.persist
        failed=[False]
        def save(path,state):
            if not failed[0] and state['layers'][0].get('runner_pid'):
                failed[0]=True
                raise OSError('fixture state write failure')
            return real(path,state)
        with patch.object(n,'active_runners',return_value=[]), \
             patch.object(n.subprocess,'run',side_effect=self.fake_recovery), \
             patch.object(n.subprocess,'Popen',return_value=child), patch.object(n,'persist',side_effect=save):
            code,_=self.quiet(n.collect_bpf,self.args)
        self.assertEqual(code,2)
        child.send_signal.assert_called_once_with(signal.SIGINT)
        child.wait.assert_called_once_with(timeout=30)
        self.assertEqual(json.loads(self.args.state.read_text())['runner_cleanup']['status'],'interrupted_and_reaped')

    def test_cleanup_timeout_records_possibly_active_instead_of_stopped(self):
        self.collection()
        child=Mock(pid=4321)
        child.poll.return_value=None
        child.wait.side_effect=[KeyboardInterrupt(),subprocess.TimeoutExpired('owned runner',30)]
        with patch.object(n,'active_runners',return_value=[]), \
             patch.object(n.subprocess,'run',side_effect=self.fake_recovery), \
             patch.object(n.subprocess,'Popen',return_value=child):
            with self.assertRaises(KeyboardInterrupt):
                self.quiet(n.collect_bpf,self.args)
        state=json.loads(self.args.state.read_text())
        self.assertEqual(state['status'],'possibly_active')
        self.assertEqual(state['runner_cleanup']['pid'],4321)
        self.assertEqual(state['runner_cleanup']['reason'],'runner_cleanup_timeout')

    def test_plan_mismatch_and_active_runner_refuse_before_state_creation(self):
        self.collection()
        path = self.args.original/'v2-plans/bpf-offcpu.json'
        path.write_text('{"profile":{"mode":"perf-record"}}')
        with patch.object(n, 'active_runners', return_value=[]):
            with self.assertRaisesRegex(ValueError, 'plan/profile mismatch'):
                n.collect_bpf(self.args)
        self.assertFalse(self.args.state.exists())
        with patch.object(n, 'active_runners', return_value=[{'pid':123}]):
            with self.assertRaisesRegex(ValueError, 'active'):
                n.collect_bpf(self.args)
            with self.assertRaisesRegex(ValueError, 'active'):
                n.print_existing(self.args)

    def test_existing_review_required_stops_queue_without_running_any_capture(self):
        self.collection()
        script=self.tools/'profile_recovery.py'
        script.write_text(script.read_text().replace("'review_required':0", "'review_required':1"))
        with patch.object(n,'active_runners',return_value=[]):
            code,_=self.quiet(n.collect_bpf,self.args)
        self.assertEqual(code,2)
        state=json.loads(self.args.state.read_text())
        self.assertEqual(state['status'],'stopped')
        self.assertNotIn('runner_returncode',state['layers'][0])
        self.assertEqual(state['layers'][1]['status'],'blocked')

    def test_print_and_status_do_not_create_state_or_modify_saved_evidence(self):
        self.reports()
        self.args.section='cpu'
        before={str(p):p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        with patch.object(n,'active_runners',return_value=[]):
            code,_=self.quiet(n.print_existing,self.args)
            self.assertEqual(code,0)
            code,rows=self.quiet(n.status,self.args)
            self.assertEqual(code,0)
            self.assertEqual(rows[0]['state_status'],'not_created')
        self.assertFalse(self.args.state.exists())
        self.assertEqual(before,{str(p):p.read_bytes() for p in self.root.rglob('*') if p.is_file()})

    def test_owned_process_detection_uses_uid_script_path_and_ignores_other_repositories(self):
        proc = self.root/'proc'
        proc.mkdir()
        for pid, script in [(123,self.tools/'run.py'),(124,self.root/'unrelated/run.py')]:
            p=proc/str(pid);p.mkdir()
            (p/'cmdline').write_bytes(b'python\0'+os.fsencode(script)+b'\0arg\0')
        self.assertEqual([r['pid'] for r in n.active_runners(self.tools,proc)], [123])

    def test_identity_groups_print_hashes_without_environment_or_dirty_paths(self):
        roots=[self.args.original/'results'/('v2-'+name) for name in ('diagnostic-control','app','perf-stat')]+[self.args.record]
        for root in roots:
            directory=root/'0000-0123456789';directory.mkdir(parents=True)
            (directory/'run.json').write_text('{}')
            for role in ('server','client'):
                meta={'hostname':'host','kernel':'kernel','machine':'aarch64',
                      'binaries':{'/x/program':{'status':'valid','sha256':'a'*64}},
                      'repositories':{'/repo':{'head':{'status':'valid','stdout':'b'*40+'\n'},
                          'status':{'status':'valid','stdout':' M PRIVATE_FILE\n'},
                          'diff_sha256':{'status':'valid','sha256':'c'*64,'includes_untracked_files':False}}},
                      'env':'SECRET'}
                (directory/(role+'-host.json')).write_text(json.dumps({'metadata':meta}))
        code,rows=self.quiet(n.identities,self.args)
        self.assertEqual(code,0)
        self.assertEqual(rows[-1]['total_groups'],2)
        self.assertEqual(rows[-1]['read_host_records'],8)
        text=json.dumps(rows)
        self.assertNotIn('PRIVATE_FILE',text)
        self.assertNotIn('SECRET',text)
        self.assertTrue(rows[1]['identity']['repositories'][0]['dirty'])


if __name__=='__main__':
    unittest.main()
