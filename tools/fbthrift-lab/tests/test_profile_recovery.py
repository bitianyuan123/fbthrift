#!/usr/bin/env python3
"""Offline recovery preserves original matrix indices and never retries evidence."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from profile_recovery import prepare
from run import matrix


def plan(mode='perf-record'):
    return {'schema_version': 1, 'expected_transport': 'tcp',
            'server': {'argv': ['server'], 'env': {'KEEP': 'literal'}},
            'client': {'argv': ['client']}, 'matrix': {'inflight': [1, 4]},
            'repeats': 2, 'randomize': True, 'random_seed': 9,
            'profile': {'mode': mode, 'frequency': 71, 'duration_seconds': 9,
                        'call_graph': 'dwarf,8192', 'decode_timeout_seconds': 77}}


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def record(root, original, index, state='completed'):
    repeat, parameters = matrix(original)[index]
    directory = root / f'{index:04d}-0123456789'
    run = {'run_id': directory.name, 'repeat_index': repeat, 'parameters': parameters,
           'effective_plan': copy.deepcopy(original), 'status': state, 'workload_status': 'completed',
           'transport_validation': {'status': 'valid'}, 'urma_feature_validation': {'status': 'not_requested'},
           'profiles': {}, 'artifact_retrieval': {}}
    for role in ('server', 'client'):
        run[role+'_exit'] = {'returncode': 0, 'termination': {'forced_kill': False}}
        run['artifact_retrieval'][role] = {'status': 'recorded'}
        run['profiles'][role] = {'status': 'valid_tool_exit', 'returncode': 0, 'decode': {'status': 'valid'}}
        run['profiles'][role]['decode']['thread_coverage'] = {
            'status': 'valid', 'sampled_tids': [123], 'reported_tids': [123], 'omitted_due_to_limit': 0}
        summary = {'record_type': 'server_summary'} if role == 'server' else {
            'record_type': 'summary', 'phase': 'measure', 'success': 2, 'error': 0, 'timeout': 0, 'cancelled': 0}
        save(directory / role / (role+'.jsonl'), summary)
        save(directory / (role+'-host.json'), {'artifact_dir': '/saved/'+role})
        mode = original['profile']['mode']
        suffix = '.data' if mode == 'perf-record' else '.txt'
        (directory / role / (role+'.'+mode+suffix)).write_text('@calls[1, 2]: 5\n')
        if mode == 'perf-record':
            for name in ['header', 'buildids', 'self', 'children', 'script']:
                (directory / role / (role+'.perf-record.'+name+'.txt')).write_text('fixture evidence\n')
    if state == 'failed':
        run['failures'] = [{'stage': 'profile_decode'}]
        run['profiles']['server']['decode']['status'] = 'incomplete'
    save(directory / 'run.json', run)
    return directory, run


class RecoveryTests(unittest.TestCase):
    def test_exact_randomized_mapping_and_safe_classification(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t); source = root/'runs'; source.mkdir(); p = plan()
            save(source/'plan.json', p)
            record(source, p, 0)
            record(source, p, 1, 'failed')
            directory, failed = record(source, p, 2, 'failed')
            failed['failures'] = [{'stage': 'cleanup'}]
            save(directory/'run.json', failed)
            result = prepare(source, root/'selection')
            self.assertEqual([x['status'] for x in result['items']],
                             ['captured', 'redecode_existing', 'review_required', 'not_started'])
            self.assertEqual(result['retry_indices'], [3])
            self.assertEqual(result['items'][3]['repeat_index'], matrix(p)[3][0])
            self.assertEqual(result['items'][1]['captures']['server']['source_artifact_dir'], '/saved/server')
            retry = json.loads((root/'selection/retry-plan.json').read_text())
            self.assertEqual(retry['profile']['decode_timeout_seconds'], 77)
            expected = copy.deepcopy(p); expected['profile'].update(detail='summary', inline=False)
            self.assertEqual(retry, expected)
            self.assertEqual(matrix(retry), matrix(p))
            scope = result['artifact_location_scope']
            self.assertEqual(scope['configured_artifact_roots'], {'local': None})
            self.assertIn('preserved', scope['agent_raw_outputs'])
            self.assertIn('not overwritten', scope['existing_data'])

    def test_missing_directory_uses_original_plan_and_default_budget_only_if_missing(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t); p=plan(); del p['profile']['decode_timeout_seconds']
            save(root/'original.json', p)
            result=prepare(root/'never-created', root/'out', root/'original.json')
            self.assertEqual(result['retry_indices'], list(range(4)))
            self.assertEqual(json.loads((root/'out/retry-plan.json').read_text())['profile']['decode_timeout_seconds'],300)

    def test_missing_raw_business_or_collector_failure_is_never_retried(self):
        for reason in ('raw', 'business', 'collector'):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as t:
                root=Path(t); p=plan(); save(root/'runs/plan.json', p)
                directory, run=record(root/'runs', p, 0, 'failed')
                if reason=='raw': (directory/'server/server.perf-record.data').unlink()
                if reason=='business': run['workload_status']='failed'
                if reason=='collector': run['profiles']['server']['status']='permission_denied'
                save(directory/'run.json',run)
                result=prepare(root/'runs',root/'out')
                self.assertEqual(result['items'][0]['status'],'review_required')
                self.assertNotIn(0,result['retry_indices'])

    def test_existing_directory_without_run_record_requires_review(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t); p=plan(); save(root/'runs/plan.json',p)
            (root/'runs/0000-0123456789').mkdir()
            result=prepare(root/'runs',root/'out')
            self.assertEqual(result['items'][0]['status'],'review_required')
            self.assertEqual(result['retry_indices'],[1,2,3])

    def test_bpf_requires_positive_aggregate_and_never_selects_existing_failure(self):
        for text, status in [('@calls[1, 2]: 5\n','captured'),('@owned[1]: 1\n','review_required')]:
            with self.subTest(text=text),tempfile.TemporaryDirectory() as t:
                root=Path(t); p=plan('bpf-syscalls'); save(root/'runs/plan.json',p)
                directory,_=record(root/'runs',p,0)
                (directory/'server/server.bpf-syscalls.txt').write_text(text)
                result=prepare(root/'runs',root/'out')
                self.assertEqual(result['items'][0]['status'],status)
                self.assertNotIn(0,result['retry_indices'])
                self.assertEqual(json.loads((root/'out/retry-plan.json').read_text()),p)

    def test_corrupt_running_mismatched_and_duplicate_records_are_rejected(self):
        for defect in ('bad_json','duplicate_json','running','wrong_index','duplicate_run','changed_plan'):
            with self.subTest(defect=defect),tempfile.TemporaryDirectory() as t:
                root=Path(t); p=plan(); save(root/'runs/plan.json',p)
                directory,run=record(root/'runs',p,0)
                if defect=='bad_json': (directory/'run.json').write_text('{')
                elif defect=='duplicate_json': (directory/'run.json').write_text('{"status":0,"status":1}')
                elif defect=='running': run['status']='running'; save(directory/'run.json',run)
                elif defect=='wrong_index': run['parameters']={'inflight':999}; save(directory/'run.json',run)
                elif defect=='changed_plan': run['effective_plan']['profile']['frequency']=1; save(directory/'run.json',run)
                else:
                    extra=directory.with_name('0000-aaaaaaaaaa'); run['run_id']=extra.name; save(extra/'run.json',run)
                with self.assertRaises(ValueError): prepare(root/'runs',root/'out')
                self.assertFalse((root/'out').exists())

    def test_duplicate_matrix_and_override_mismatch_are_rejected(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t); p=plan(); p['matrix']['inflight']=[1,1]; save(root/'runs/plan.json',p)
            with self.assertRaises(ValueError): prepare(root/'runs',root/'out')
            p=plan(); save(root/'runs/plan.json',p); p['duration_ms']=100; save(root/'other.json',p)
            with self.assertRaises(ValueError): prepare(root/'runs',root/'out',root/'other.json')

    def test_no_retry_when_all_recorded_and_output_cannot_overwrite(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t); p=plan(); save(root/'runs/plan.json',p)
            for i in range(4): record(root/'runs',p,i)
            result=prepare(root/'runs',root/'out')
            self.assertEqual(result['retry_indices'],[])
            with self.assertRaises(ValueError): prepare(root/'runs',root/'out')

    def test_decode_valid_without_reports_or_complete_tid_coverage_needs_redecode(self):
        for defect in ('file', 'coverage', 'full_inventory'):
            with self.subTest(defect=defect), tempfile.TemporaryDirectory() as t:
                root=Path(t); p=plan(); save(root/'runs/plan.json',p)
                directory,run=record(root/'runs',p,0)
                if defect=='file': (directory/'server/server.perf-record.self.txt').unlink()
                elif defect=='coverage': run['profiles']['server']['decode']['thread_coverage']['reported_tids']=[]
                else: run['profiles']['server']['decode']['detail']='full'
                save(directory/'run.json',run)
                result=prepare(root/'runs',root/'out')
                self.assertEqual(result['items'][0]['status'],'redecode_existing')
                self.assertNotIn(0,result['retry_indices'])

    def test_selected_retry_input_and_symlinks_are_refused(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t); p=plan(); save(root/'runs/plan.json',p)
            save(root/'runs/selection.json',{'indices':[1]})
            with self.assertRaisesRegex(ValueError,'selected retry'):
                prepare(root/'runs',root/'out')
            (root/'runs/selection.json').unlink()
            (root/'link').symlink_to(root/'runs',target_is_directory=True)
            with self.assertRaisesRegex(ValueError,'symlinked'):
                prepare(root/'link',root/'out')


if __name__=='__main__': unittest.main()
