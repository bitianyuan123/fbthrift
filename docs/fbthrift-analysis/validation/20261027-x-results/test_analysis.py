#!/usr/bin/env python3
"""Reproducibility and population/identity boundaries for the saved X terminal."""
import copy
import importlib.util
import json
from pathlib import Path
import unittest

spec=importlib.util.spec_from_file_location('x_evidence',Path(__file__).with_name('analyze.py'))
x=importlib.util.module_from_spec(spec);spec.loader.exec_module(x)

class Evidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.data=x.analyze()
    def group(self,phase='capacity',point='capacity-c64',arm='gather8-spin8us-turn1'):
        return self.data['groups']['/'.join((phase,point,arm))]
    def focuses(self):return {(f['old_run_id'],f['role']):copy.deepcopy(f['raw_focus']) for f in self.data['old_record_focus']}
    def old_record(self):return json.loads(x.OLD_RECORD.read_text())
    def test_exact_saved_evidence(self):self.assertEqual(self.data,json.loads(x.OUTPUT.read_text()))
    def test_execution_population(self):
        c=self.data['checks'];self.assertEqual([c[k] for k in ('new_standard_functional_pairs','new_candidate_functional_pairs','new_control_pairs','new_app_pairs','new_record_pairs','new_process_pairs')],[31,6,18,2,0,57])
    def test_metric_pagination_complete_across_pages(self):
        p=self.data['execution']['print_pages']['capacity/metrics'];self.assertEqual([v['printed_runs'] for v in p],[15,3]);self.assertEqual([v['next_condition'] for v in p],[5,None])
    def test_cpu_pagination_complete(self):
        self.assertEqual([v['next_offset'] for v in self.data['execution']['print_pages']['control-cpu/system']],[5,None]);self.assertEqual(len(self.data['process_cpu']),20)
    def test_interleaved_order(self):
        o=self.data['execution']['runner_order'];self.assertEqual(len(o),18)
        self.assertEqual([(v['point'],v['arm']) for v in o[:6]],[(p,a) for p in x.SELECTED for a in ('tcp',x.SELECTED[p])])
    def test_current_identity(self):
        s=next(v for v in self.data['identities'].values() if v['role']=='server');self.assertEqual(s['repositories'][0]['head'],x.SOURCE_COMMIT);self.assertFalse(s['repositories'][0]['dirty'])
        self.assertEqual(next(v for v in self.data['identities'].values() if v['role']=='client')['repositories'],[])
    def test_resource_budget_fixed(self):
        for g in self.data['groups'].values():
            for d in g['runs']:x.check_capacity_parameters(d['parameters'])
    def test_variable_pool_budget_rejected(self):
        p=copy.deepcopy(self.group()['runs'][0]['parameters']);p['tx_slots']=272
        with self.assertRaises(ValueError):x.check_capacity_parameters(p)
    def test_capacity_label_not_observation_rejected(self):
        p=copy.deepcopy(self.group()['runs'][0]['parameters']);p['inflight']=16
        with self.assertRaises(ValueError):x.check_capacity_parameters(p)
    def test_mislabeled_transport_rejected(self):
        p=copy.deepcopy(self.group()['runs'][0]['parameters']);p['transport']='tcp'
        with self.assertRaises(ValueError):x.check_capacity_parameters(p)
    def test_actual_hugetlb(self):
        for g in self.data['groups'].values():
            for d in g['runs']:
                if d['parameters']['transport']=='urma':
                    for role in x.ROLES:
                        m=d['actual_memory'][role][0];self.assertEqual(m['memory_mode'],'hugetlb');self.assertEqual(m['arena_mapped_bytes'],14*1024*1024);self.assertEqual(m['connection_summary_records'],4)
    def test_transport_no_pool_credit_copy_errors(self):
        for g in self.data['groups'].values():
            for d in g['runs']:
                for t in d['transport_lifetime'].values():
                    for k in ('pool_misses','remote_credit_stalls','copied_tx_bytes','copied_rx_bytes','protocol_errors','write_errors','uncertain_posts'):self.assertEqual(t['lifetime_counters'][k],0)
    def test_c64_cpu_gap(self):
        m=self.data['comparisons']['capacity-c64/tcp_to_gather8-spin8us-turn1']['metrics']['client_cpu_us_per_rpc'];self.assertAlmostEqual(m['change_percent'],50.169899,places=5);self.assertEqual(m['ranges'],'after_above')
    def test_c256_qps_overlap_not_certain_regression(self):
        m=self.data['comparisons']['capacity-c256/tcp_to_gather8-spin8us-turn1']['metrics'];self.assertAlmostEqual(m['qps']['change_percent'],-2.436452,places=5);self.assertEqual(m['qps']['ranges'],'overlap_or_missing');self.assertEqual(m['client_cpu_us_per_rpc']['ranges'],'after_above')
    def test_c256_still_grows(self):
        m=self.data['comparisons']['capacity_scaling/gather8-spin8us-turn1/64_to_256']['metrics'];self.assertGreater(m['qps']['change_percent'],13);self.assertGreater(m['mean_us']['change_percent'],250)
    def test_cross_version_not_isolated_atomic_gain(self):self.assertIn('resource budget changed',self.data['comparisons']['cross_version/c64/gather8-spin8us-turn1']['scope'])
    def test_six_stages_same_request(self):
        for arm,n in [('tcp',2808),('gather8-spin8us-turn1',3094)]:
            d=self.group('app',arm=arm)['server_six_stage_mean_us'];self.assertEqual(d['count'],n);self.assertAlmostEqual(sum(d['values'].values()),d['sum'])
    def test_server_app_capacity_and_no_drop(self):
        for arm in ('tcp','gather8-spin8us-turn1'):
            c=self.group('app',arm=arm)['runs'][0]['application_stages']['server_local']['coverage'][0];self.assertEqual(c['capacity'],200000);self.assertEqual(c['records_dropped'],0)
    def test_client_sample_retention(self):
        for arm,n in [('tcp',2446),('gather8-spin8us-turn1',2692)]:
            p=self.group('app',arm=arm)['population_notes']['client_sampling']['observed'];self.assertEqual(p['name'],'splitmix64_threshold_v1');self.assertEqual(p['retained'],n);self.assertEqual(p['samples_dropped'],0)
    def test_drop_rejected(self):
        d=copy.deepcopy(self.group('app')['runs'][0]);d['application_stages']['client'][0]['sample_policy']['samples_dropped']=1
        with self.assertRaises(ValueError):x.sampling_policy(d)
    def test_server_cpu_clock_boundary(self):self.assertFalse(self.data['checks']['cross_host_business_window_alignment_verified'])
    def test_old_record_inventory(self):
        self.assertEqual(sum(f['raw_focus']['inventory']['observed_samples'] for f in self.data['old_record_focus']),29294)
        for f in self.focuses().values():self.assertTrue(f['raw_stat_unchanged']);self.assertTrue(f['inventory']['matches']);self.assertEqual(f['decode']['returncode'],0)
    def test_focus_decode_complete_not_analysis_complete(self):
        for f in self.focuses().values():
            self.assertEqual(f['status'],'partial');self.assertEqual(f['decode']['status'],'complete');self.assertGreater(f['events'][0]['invalid_samples'],0);self.assertFalse(f['events'][0]['complete_event_period_denominator'])
    def test_missing_offsets_never_resolved(self):
        for f in self.focuses().values():
            self.assertFalse(f['decode']['capability_probe']['dsoff_advertised']);self.assertEqual(f['events'][0]['resolved_leaf_samples'],0)
    def test_partial_percent_rejected(self):
        f=self.focuses();next(iter(f.values()))['events'][0]['direct_callers'][0]['percent_of_complete_event_period']=25
        with self.assertRaises(ValueError):x.check_focus(f,self.old_record())
    def test_changed_raw_size_rejected(self):
        f=self.focuses();next(iter(f.values()))['raw_bytes']+=1
        with self.assertRaises(ValueError):x.check_focus(f,self.old_record())
    def test_current_and_old_artifacts_separate(self):
        for f in self.data['old_record_focus']:
            if f['role']=='server':self.assertEqual(f['old_identity']['repositories'][0]['head'],'fa3152d8088c3debef20407d54a37ff15da01266')
    def test_baseline_not_accepted(self):self.assertEqual(self.data['checks']['performance_acceptance'],'not_established')

if __name__=='__main__':unittest.main()
