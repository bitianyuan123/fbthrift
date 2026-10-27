#!/usr/bin/env python3
"""Y evidence integrity: CPU/EVB contrasts, profile denominators and artifact identity."""
import copy
import importlib.util
import json
from pathlib import Path
import unittest

spec=importlib.util.spec_from_file_location('y_evidence',Path(__file__).with_name('analyze.py'))
y=importlib.util.module_from_spec(spec);spec.loader.exec_module(y)

class Evidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.data=y.analyze()
    def group(self,phase='reply-dispatch',point='capacity-c64',arm='gather8-spin8us-turn1'):
        return self.data['groups']['/'.join((phase,point,arm))]
    def profiles(self):return copy.deepcopy(self.data['profiles'])
    def by_id(self):return {d['run_id']:d for g in self.data['groups'].values() for d in g['runs']}
    def test_exact_saved_evidence(self):self.assertEqual(self.data,json.loads(y.OUTPUT.read_text()))
    def test_twenty_new_pairs_and_no_repeated_standard_gate(self):
        c=self.data['checks'];self.assertEqual([c[k] for k in ('new_standard_functional_pairs','new_candidate_functional_pairs','new_control_pairs','new_app_pairs','new_record_pairs','new_process_pairs')],[0,4,12,2,2,20]);self.assertEqual(c['reused_standard_functional_pairs'],31)
    def test_all_phases_complete(self):
        self.assertEqual(set(self.data['execution']['ends']),{'app','perf-record','reply-dispatch'})
        for end in self.data['execution']['ends'].values():self.assertEqual(end['capture_status'],'completed');self.assertEqual(end['reporting_status'],'complete')
    def test_profile_pagination_complete(self):self.assertEqual([p['next_offset'] for p in self.data['execution']['print_pages']['perf-record/profiles']],[1,None])
    def test_control_cpu_pagination_complete(self):
        self.assertEqual([p['printed_runs'] for p in self.data['execution']['print_pages']['reply-dispatch/metrics']],[12]);self.assertEqual([p['next_offset'] for p in self.data['execution']['print_pages']['control-cpu/system']],[None]);self.assertEqual(len(self.data['process_cpu']),14)
    def test_artifact_continuity_not_checkout_identity(self):
        old=json.loads(y.PREVIOUS.read_text());expected=old['execution']['prepared']['capacity']['binary_requirements']
        for p in self.data['execution']['prepared'].values():self.assertEqual(p['binary_requirements'],expected)
        server=next(i for i in self.data['identities'].values() if i['role']=='server')
        self.assertEqual(server['repositories'][0]['head'],y.CHECKOUT_COMMIT);self.assertNotEqual(y.CHECKOUT_COMMIT,y.SOURCE_COMMIT)
    def test_elf_snapshot_hashes(self):
        requirements=self.data['execution']['prepared']['app']['binary_requirements']
        for role,e in self.data['execution']['elf_snapshots'].items():self.assertIn(e['sha256'],requirements[role].values())
    def test_dispatch_execution_order(self):
        order=self.data['execution']['control_run_order'];self.assertEqual(len(order),12)
        self.assertEqual([v['arm'] for v in order[:4]],['tcp','gather8-spin8us-turn1','tcp-evb','gather8-spin8us-turn1-evb'])
        self.assertEqual([v['repeat_index'] for v in order],[0]*4+[1]*4+[2]*4)
    def test_dispatch_changes_only_method_and_arm(self):
        for arm in y.CPU_ARMS:
            a=self.group(arm=arm)['runs'][0]['parameters'];b=self.group(arm=arm+'-evb')['runs'][0]['parameters']
            self.assertEqual({k for k in a if a[k]!=b[k]},{'method','convergence_arm'})
    def test_mislabeled_method_rejected(self):
        p=copy.deepcopy(self.group(arm='tcp-evb')['runs'][0]['parameters']);p['method']='serialize_cpu'
        with self.assertRaises(ValueError):y.check_capacity_parameters(p)
    def test_fixed_capacity_resource_contract(self):
        for g in self.data['groups'].values():
            for d in g['runs']:y.check_capacity_parameters(d['parameters'])
    def test_evb_regression_repeated_not_one_run(self):
        c=self.data['comparisons']['reply_transport/evb'];self.assertAlmostEqual(c['metrics']['qps']['change_percent'],-24.438256,places=5)
        self.assertEqual(c['metrics']['qps']['ranges'],'after_below');self.assertEqual(c['metrics']['client_cpu_us_per_rpc']['ranges'],'after_above')
        self.assertTrue(all(p['change_percent']['qps']<0 for p in c['paired_by_repeat']))
    def test_dispatch_gain_is_net_effect(self):
        c=self.data['comparisons']['dispatch/tcp'];self.assertGreater(c['metrics']['qps']['change_percent'],98);self.assertIn('not exclusively queue',c['scope'])
        c=self.data['comparisons']['dispatch/gather8-spin8us-turn1'];self.assertGreater(c['metrics']['qps']['change_percent'],39);self.assertLess(c['metrics']['client_cpu_us_per_rpc']['change_percent'],-13)
    def test_no_evb_profile_claim(self):self.assertTrue(self.data['checks']['EVB_control_completed']);self.assertFalse(self.data['checks']['EVB_app_record_collected'])
    def test_transport_resource_or_copy_errors_absent(self):
        for g in self.data['groups'].values():
            for d in g['runs']:
                for t in d['transport_lifetime'].values():
                    for name in ('pool_misses','remote_credit_stalls','copied_tx_bytes','copied_rx_bytes','protocol_errors','write_errors','uncertain_posts'):self.assertEqual(t['lifetime_counters'][name],0)
    def test_six_stages_same_sample_population(self):
        for arm,n in [('tcp',3765),('gather8-spin8us-turn1',3456)]:
            s=self.group('app','capacity-c256',arm)['server_six_stage_mean_us'];self.assertEqual(s['count'],n);self.assertAlmostEqual(sum(s['values'].values()),s['sum'])
    def test_client_sampling_population(self):
        for arm,n in [('tcp',3295),('gather8-spin8us-turn1',2997)]:
            p=self.group('app','capacity-c256',arm)['population_notes']['client_sampling']['observed'];self.assertEqual(p['retained'],n);self.assertEqual(p['samples_dropped'],0)
    def test_server_cpu_not_cross_host_normalized(self):self.assertFalse(self.data['checks']['cross_host_business_window_alignment_verified'])
    def test_current_record_inventory(self):
        self.assertEqual(self.data['checks']['record_samples'],29841)
        self.assertEqual(sorted(d['decode']['thread_coverage']['sample_count'] for p in self.data['profiles'].values() for d in p['roles'].values()),[3351,4191,10555,11744])
    def test_record_has_reported_no_sample_loss(self):
        for p in self.data['profiles'].values():
            for d in p['roles'].values():
                for t in d['tables'].values():self.assertEqual(t['metadata']['lost_samples_as_reported'],0)
    def test_self_children_columns_distinct(self):
        for p in self.data['profiles'].values():
            for d in p['roles'].values():
                for g in d['symbols']:
                    expected={'Overhead'} if g['report']=='self' else {'Children','Self'}
                    self.assertTrue(all(set(r['percent'])==expected for r in g['rows']))
    def test_inclusive_children_cannot_be_mislabeled_self(self):
        profiles=self.profiles();d=next(iter(profiles.values()))['roles']['server'];s=next(g for g in d['symbols'] if g['report']=='self');s['rows'][0]['percent']={'Children':50,'Self':1}
        with self.assertRaises(ValueError):y.hv.check_profiles(profiles,self.by_id())
    def test_self_sample_population_mismatch_rejected(self):
        p=self.profiles();next(iter(p.values()))['roles']['server']['self_totals']['samples_column_sum']+=1
        with self.assertRaises(ValueError):y.hv.check_self_totals(p)
    def test_unresolved_address_not_zero_or_clock_named(self):
        for p in self.data['profiles'].values():
            for d in p['roles'].values():self.assertGreater(d['self_totals']['unresolved_addresses']['self_percent'],20)
    def test_sdk_self_is_not_total_sdk_path(self):
        p=next(p for p in self.data['profiles'].values() if p['parameters']['transport']=='urma')
        self.assertAlmostEqual(p['roles']['client']['self_totals']['SDK_DSO_self_percent'],2.4);self.assertIn('not total SDK',p['roles']['client']['self_totals']['SDK_DSO_scope'])
    def test_baseline_not_accepted(self):self.assertEqual(self.data['checks']['performance_acceptance'],'not_established')

if __name__=='__main__':unittest.main()
