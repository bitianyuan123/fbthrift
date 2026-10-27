#!/usr/bin/env python3
"""Z evidence contracts: old/new artifact separation, sample populations and incomplete callers."""
import copy
import importlib.util
import json
from pathlib import Path
import unittest

spec=importlib.util.spec_from_file_location('z_evidence',Path(__file__).with_name('analyze.py'))
z=importlib.util.module_from_spec(spec);spec.loader.exec_module(z)


class Evidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data=z.analyze();cls.old=json.loads(z.PREVIOUS.read_text())
    def group(self,phase='app',arm='gather8-spin8us-turn1-evb'):
        return self.data['groups'][phase+'/capacity-c64/'+arm]
    def by_id(self):return {d['run_id']:d for g in self.data['groups'].values() for d in g['runs']}
    def test_exact_reproduction(self):self.assertEqual(self.data,json.loads(z.OUTPUT.read_text()))
    def test_execution_population(self):
        c=self.data['checks'];self.assertEqual([c[k] for k in ('new_standard_functional_pairs','new_candidate_functional_pairs','new_control_pairs','new_app_pairs','new_record_pairs','new_process_pairs')],[31,0,0,2,2,35])
    def test_two_diagnostic_phases_completed(self):
        self.assertEqual(set(self.data['execution']['ends']),{'app','perf-record'})
        for p in self.data['execution']['ends'].values():self.assertEqual((p['capture_status'],p['reporting_status']),('completed','complete'))
    def test_record_pages_closed(self):self.assertEqual([p['next_offset'] for p in self.data['execution']['print_pages']['perf-record/profiles']],[1,None])
    def test_all_three_app_supplements_closed(self):
        for section in ('app','app-threads','app-cpu'):
            self.assertEqual(self.data['execution']['supplement_sections'][section]['end']['status'],'complete')
            self.assertIsNone(self.data['execution']['supplement_sections'][section]['end']['next_offset'])
    def test_target_old_artifact_not_checkout(self):
        req=self.old['execution']['prepared']['app']['binary_requirements']
        for p in self.data['execution']['prepared'].values():self.assertEqual(p['binary_requirements'],req)
        self.assertEqual(self.data['sampling_source']['commit'],'a8cb96776672e606f0564ccabae908036647f847')
        server=next(i for i in self.data['identities'].values() if i['role']=='server')
        self.assertEqual(server['repositories'][0]['head'],z.CHECKOUT_COMMIT)
    def test_new_gate_identity_not_fabricated(self):
        self.assertFalse(self.data['checks']['new_functional_binary_identity_printed'])
        self.assertFalse(self.data['checks']['new_descriptor_candidate_control_printed'])
        self.assertIn('not_printed',self.data['execution']['new_functional_overview']['binary_identity'])
    def test_functional_counts_complete(self):
        plans=self.data['execution']['new_functional_overview']['plans']
        self.assertEqual({k:v['runs'] for k,v in plans.items()},{'v2-functional':22,'v3-functional':7,'v2-functional-send-large':2})
        self.assertTrue(all(v['status']=='passed' for v in plans.values()))
    def test_duplicate_path_error_not_first_gate_failure(self):
        e=self.data['execution']['duplicate_directory_retry']
        self.assertEqual(e['status'],'rejected_before_new_workflow_creation')
        self.assertIn('[Errno 17] File exists:',e['errors'][0]['text'])
        self.assertGreater(e['errors'][0]['source_line'],max(v['source_line'] for v in self.data['execution']['new_functional_overview']['plans'].values()))
    def test_all_measurements_are_c64_evb_singletons(self):
        for g in self.data['groups'].values():
            self.assertEqual(len(g['runs']),1);p=g['runs'][0]['parameters']
            self.assertEqual((p['inflight'],p['connections'],p['method']),(64,4,'serialize_evb'))
            self.assertEqual(g['summary']['qps']['n'],1)
    def test_resource_budget_preserved(self):
        for g in self.data['groups'].values():z.y.check_capacity_parameters(g['runs'][0]['parameters'])
    def test_wrong_method_rejected(self):
        p=copy.deepcopy(self.group()['runs'][0]['parameters']);p['method']='serialize_cpu'
        with self.assertRaises(ValueError):z.y.check_capacity_parameters(p)
    def test_app_transport_metrics(self):
        c=self.data['comparisons']['app/transport']['metrics']
        self.assertAlmostEqual(c['qps']['change_percent'],-23.8864447361)
        self.assertAlmostEqual(c['mean_us']['change_percent'],19.1592326251)
        self.assertAlmostEqual(c['client_cpu_us_per_rpc']['change_percent'],23.2621405589)
    def test_remaining_cpu_difference_is_user_not_system(self):
        a=self.group(arm='tcp-evb')['summary'];b=self.group()['summary']
        self.assertGreater(b['client_user_us_per_rpc']['median'],a['client_user_us_per_rpc']['median'])
        self.assertLess(b['client_system_us_per_rpc']['median'],a['client_system_us_per_rpc']['median'])
        self.assertAlmostEqual(b['client_cpu_us_per_rpc']['median']-a['client_cpu_us_per_rpc']['median'],0.525637787456)
    def test_y_instrumented_comparison_is_not_patch(self):
        for phase in ('app','perf-record'):
            for arm in z.ARMS:
                c=self.data['comparisons']['Y_control_to_'+phase+'/'+arm]
                self.assertIn('not isolated instrumentation overhead or descriptor optimization',c['scope'])
                self.assertEqual(c['metrics']['qps']['before']['n'],3);self.assertEqual(c['metrics']['qps']['after']['n'],1)
    def test_same_server_partition(self):
        for arm,count,total in [('tcp-evb',5529,46.3137892928),('gather8-spin8us-turn1-evb',4187,79.4759448292)]:
            stages=self.group(arm=arm)['server_six_stage_mean_us']
            self.assertEqual(stages['count'],count);self.assertAlmostEqual(stages['sum'],total)
            self.assertAlmostEqual(sum(stages['values'].values()),total)
    def test_evb_reply_handoff_tens_of_ns(self):
        for arm in z.ARMS:self.assertLess(self.group(arm=arm)['server_six_stage_mean_us']['values']['reply_ready_to_process_end'],0.06)
    def test_executor_single_sample_is_not_rpc_population(self):
        for arm in z.ARMS:
            rows=[r for r in self.data['app_context'][arm]['app']['rows']['app_stage'] if r['population']=='executor']
            self.assertEqual(len(rows),2);self.assertTrue(all(r['count']==1 for r in rows))
    def test_hash_samples_and_no_drop(self):
        for arm,count in [('tcp-evb',4797),('gather8-spin8us-turn1-evb',3659)]:
            p=self.group(arm=arm)['population_notes']['client_sampling']['observed']
            self.assertEqual(p['retained'],count);self.assertEqual(p['samples_dropped'],0)
    def test_thread_print_limits_preserved(self):
        groups=[s for c in self.data['app_context'].values() for s in c['thread_summary'].values()]
        self.assertEqual(sum(s['printed'] for s in groups),16);self.assertEqual(sum(s['omitted'] for s in groups),34)
    def test_no_cross_host_cpu_normalization(self):
        self.assertFalse(self.data['checks']['cross_host_business_window_alignment_verified'])
        for d in self.data['process_cpu'].values():self.assertEqual(d['roles']['server']['cpu_bounds']['status'],'not_computed')
    def test_no_transport_anomalies(self):
        for g in self.data['groups'].values():
            for t in g['runs'][0]['transport_lifetime'].values():
                for k in ('pool_misses','remote_credit_stalls','copied_tx_bytes','copied_rx_bytes','protocol_errors','write_errors','uncertain_posts'):self.assertEqual(t['lifetime_counters'][k],0)
    def test_record_sample_counts(self):
        self.assertEqual(self.data['checks']['record_samples'],17961)
        self.assertEqual(sorted(d['decode']['thread_coverage']['sample_count'] for p in self.data['profiles'].values() for d in p['roles'].values()),[4185,4327,4575,4874])
    def test_reported_record_loss_and_app_symbols(self):
        for p in self.data['profiles'].values():
            for d in p['roles'].values():
                self.assertTrue(d['self_totals']['source_complete'])
                self.assertTrue(all(t['metadata']['lost_samples_as_reported']==0 for t in d['tables'].values()))
                app=next(x for x in d['self_totals']['dsos'] if x['dso'].startswith('fbthrift_transport_lab_'))
                self.assertEqual(app['unresolved_address_self_percent'],0)
    def test_children_cannot_be_mislabeled_self(self):
        p=copy.deepcopy(self.data['profiles']);d=next(iter(p.values()))['roles']['server'];s=next(g for g in d['symbols'] if g['report']=='self')
        s['rows'][0]['percent']={'Children':50,'Self':1}
        with self.assertRaises(ValueError):z.hv.check_profiles(p,self.by_id())
    def test_wrong_self_sample_count_rejected(self):
        p=copy.deepcopy(self.data['profiles']);next(iter(p.values()))['roles']['server']['self_totals']['samples_column_sum']+=1
        with self.assertRaises(ValueError):z.hv.check_self_totals(p)
    def test_focus_readonly_complete_headers_partial_stacks(self):
        f=self.data['old_record_focus'];self.assertTrue(f['raw']['raw_stat_unchanged'])
        self.assertEqual(f['raw']['decode']['status'],'complete');self.assertEqual(f['raw']['status'],'partial')
        self.assertEqual(f['quality']['empty_stack_count'],476);self.assertFalse(f['quality']['full_event_period_attribution_available'])
    def test_partial_focus_must_not_acquire_full_event_percentage(self):
        f=copy.deepcopy(self.data['old_record_focus']['raw']);f['events'][0]['direct_callers'][0]['percent_of_complete_event_period']=1
        with self.assertRaises(ValueError):z.check_focus(f,self.old)
    def test_focus_cannot_be_promoted_complete(self):
        f=copy.deepcopy(self.data['old_record_focus']['raw']);f['status']='complete'
        with self.assertRaises(ValueError):z.check_focus(f,self.old)
    def test_focus_inventory_mismatch_rejected(self):
        f=copy.deepcopy(self.data['old_record_focus']['raw']);f['inventory']['observed_samples']+=1
        with self.assertRaises(ValueError):z.check_focus(f,self.old)
    def test_focus_symbols_not_guessed(self):
        f=self.data['old_record_focus']['raw']['events'][0]
        self.assertEqual(f['resolved_leaf_samples'],0)
        self.assertTrue(all(a['resolution']['status']=='no_sized_function_interval' for a in f['unknown_addresses']))
    def test_baseline_not_established(self):self.assertEqual(self.data['checks']['performance_acceptance'],'not_established')


if __name__=='__main__':unittest.main()
