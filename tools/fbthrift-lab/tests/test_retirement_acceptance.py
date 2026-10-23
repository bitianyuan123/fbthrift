import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import retirement_acceptance as proof


def records(role):
    metrics = {k: 0 for k in (*proof.ZERO_GAUGES, *proof.PENDING, *proof.COUNTERS)}
    metrics.update(retire_completions=2, failed=False, async_consumer_dead=False)
    snapshot = dict(record_type='process_pool_snapshot', role=role, run_id='run',
                    process_instance=role + '-pid-start', pool_id=17, enabled=True,
                    monotonic_ns=200, stage='after_serve' if role == 'server' else 'after_retirement_wait',
                    metrics=metrics)
    result = [snapshot]
    if role == 'client':
        result += [dict(record_type='retirement_wait', role=role, run_id='run',
                        process_instance=snapshot['process_instance'], stage='after_retirement_wait', status='complete',
                        budget_ms=5000, begin_ns=100, end_ns=199, elapsed_ns=99, samples=2,
                        metrics={**metrics, 'pending_retirements': 0, 'retire_pending_total': 0})]
        result += [dict(record_type='connection_sample', role=role, run_id='run',
                        process_instance=snapshot['process_instance'], round_index=i,
                        connection_id=0, transport='urma', attempt_begin_ns=10+i*10,
                        ready_ns=11+i*10, close_begin_ns=12+i*10, closed_ns=13+i*10,
                        status='success', close_status='success') for i in range(2)]
    return result


class RetirementAcceptanceTests(unittest.TestCase):
    def test_terminal_proof_and_cache_entries(self):
        for role in ('server', 'client'):
            rows = records(role)
            rows[0]['metrics']['imported_entries'] = 9
            self.assertEqual(proof.endpoint_result(rows, role, 2)['status'], 'passed')

    def test_old_client_snapshot_is_unobserved_not_leak_or_pass(self):
        rows = records('client')
        rows[0]['stage'] = 'after_workers_destroyed'
        rows[0]['metrics'].update(retire_completions=0, receive_windows_in_use=2)
        value = proof.endpoint_result(rows[:1], 'client', 2)
        self.assertEqual(value['status'], 'not_observed')
        self.assertEqual(value['counters']['retire_completions'], 0)
        self.assertFalse(value['errors'])

    def test_completions_alone_do_not_release_leases_or_pending_dma(self):
        for key in (*proof.ZERO_GAUGES, *proof.PENDING):
            with self.subTest(key=key):
                rows = records('client'); rows[0]['metrics'][key] = 1
                self.assertEqual(proof.endpoint_result(rows, 'client', 2)['status'], 'failed')

    def test_timeout_and_late_snapshot_cannot_be_upgraded_to_pass(self):
        rows = records('client');rows[1]['status'] = 'timeout'
        self.assertEqual(proof.endpoint_result(rows, 'client', 2)['status'], 'failed')
        rows = records('client');rows[1]['metrics']['pending_retirements'] = 1
        self.assertEqual(proof.endpoint_result(rows, 'client', 2)['status'], 'failed')

    def test_missing_boolean_or_counter_does_not_become_zero(self):
        for key in ('failed', 'async_consumer_dead', 'receive_windows_in_use', proof.PENDING[0]):
            rows=records('server');del rows[0]['metrics'][key]
            self.assertEqual(proof.endpoint_result(rows, 'server', 2)['status'], 'not_observed')
        rows=records('client');del rows[1]['metrics']['pending_retirements']
        self.assertEqual(proof.endpoint_result(rows, 'client', 2)['status'], 'not_observed')

    def test_faults_ambiguous_identity_and_duplicate_final(self):
        for key in ('async_faults', 'retire_wait_errors', 'retire_notify_fd_errors'):
            rows=records('server');rows[0]['metrics'][key]=1
            self.assertEqual(proof.endpoint_result(rows,'server',2)['status'],'failed')
        rows=records('server');rows.append(copy.deepcopy(rows[0]))
        self.assertEqual(proof.endpoint_result(rows,'server',2)['status'],'not_observed')
        rows=records('client');rows[1]['process_instance']='foreign'
        self.assertEqual(proof.endpoint_result(rows,'client',2)['status'],'not_observed')

    def test_files_require_matching_ids_and_successful_closure(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            run=dict(run_id='run',status='completed',parameters={'connections':1,'connection_rounds':2},
                     transport_validation={'status':'valid'},urma_feature_validation={'status':'valid'})
            (root/'run.json').write_text(json.dumps(run))
            for role in ('server','client'):
                (root/role).mkdir()
                (root/role/(role+'.jsonl')).write_text(''.join(json.dumps(r)+'\n' for r in records(role)))
            self.assertEqual(proof.assess_run(root)['status'],'passed')
            rows=records('client');rows[-1]['close_status']='timeout'
            path=root/'client/client.jsonl';path.write_text(''.join(json.dumps(r)+'\n' for r in rows))
            self.assertEqual(proof.assess_run(root)['status'],'failed')
            rows[0]['run_id']='wrong';path.write_text(''.join(json.dumps(r)+'\n' for r in rows))
            with self.assertRaisesRegex(ValueError,'identity'):
                proof.assess_run(root)

    def test_wait_and_final_snapshot_must_agree_in_time_stage_and_completions(self):
        for field, value in (('stage','before_retirement_wait'),('elapsed_ns',98),('end_ns',201)):
            rows=records('client');rows[1][field]=value
            self.assertNotEqual(proof.endpoint_result(rows,'client',2)['status'],'passed')
        rows=records('client');rows[1]['metrics']['retire_completions']=0
        self.assertEqual(proof.endpoint_result(rows,'client',2)['status'],'failed')
