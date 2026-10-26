#!/usr/bin/env python3
"""Evidence integrity checks, including rejection of misleading profiler populations."""
import copy
import importlib.util
import json
from pathlib import Path
import unittest

spec=importlib.util.spec_from_file_location('v_evidence',Path(__file__).with_name('analyze.py'))
v=importlib.util.module_from_spec(spec);spec.loader.exec_module(v)

class Evidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data=v.analyze()
    def group(self,phase='selected-turn',point='multi',arm='gather8-spin8us-turn1'):
        return self.data['groups']['/'.join((phase,point,arm))]
    def profiles(self):return copy.deepcopy(self.data['profiles'])
    def test_exact_saved_evidence(self):
        self.assertEqual(self.data,json.loads(v.OUTPUT.read_text()))
    def test_execution_population(self):
        c=self.data['checks'];self.assertEqual([c[k] for k in ('new_standard_functional_pairs','new_candidate_functional_pairs','new_control_pairs','new_app_pairs','new_record_pairs','new_process_pairs')],[31,4,12,2,2,51])
    def test_workflows_complete(self):
        self.assertEqual(len(self.data['execution']['ends']),3)
        self.assertTrue(all(x['capture_status']=='completed' and x['reporting_status']=='complete' for x in self.data['execution']['ends'].values()))
    def test_record_current_version(self):
        server=next(i for i in self.data['identities'].values() if i['role']=='server')
        self.assertEqual(server['repositories'][0]['head'],v.SOURCE_COMMIT)
        self.assertFalse(server['repositories'][0]['dirty'])
    def test_client_source_absent(self):
        self.assertEqual(next(i for i in self.data['identities'].values() if i['role']=='client')['repositories'],[])
    def test_interleaved_controls(self):
        order=self.data['execution']['runner_order'];self.assertEqual(len(order),12)
        self.assertEqual([(i['point'],i['arm']) for i in order[:4]],[('small','tcp'),('small','gather8-turn1'),('multi','tcp'),('multi','gather8-spin8us-turn1')])
    def test_cpu_gap(self):
        metric=self.data['comparisons']['multi/tcp_to_gather8-spin8us-turn1']['metrics']['client_cpu_us_per_rpc']
        self.assertAlmostEqual(metric['change_percent'],54.35399928060149)
        self.assertEqual(metric['ranges'],'after_above')
    def test_cross_version_not_gain(self):
        metrics=self.data['comparisons']['cross_version/multi/gather8-spin8us-turn1']['metrics']
        self.assertAlmostEqual(metrics['qps']['change_percent'],-2.282271798490032)
        self.assertEqual(metrics['client_cpu_us_per_rpc']['ranges'],'overlap_or_missing')
    def test_runtime_clock_reuse(self):
        for role in v.ROLES:self.assertGreater(self.group()['mechanism_summary'][role]['poll_timer_dispatch_clock_reuses']['median'],0)
    def test_transport_error_and_copy_counters(self):
        for g in self.data['groups'].values():
            for d in g['runs']:
                for role,t in d['transport_lifetime'].items():
                    for k in ('copied_tx_bytes','copied_rx_bytes','pool_misses','remote_credit_stalls','protocol_errors','write_errors','uncertain_posts'):self.assertEqual(t['lifetime_counters'][k],0)
    def test_application_sampling(self):
        for arm,count in [('tcp',2463),('gather8-spin8us-turn1',2611)]:
            p=self.group('app','multi',arm)['population_notes']['client_sampling']['observed']
            self.assertEqual(p['name'],'splitmix64_threshold_v1');self.assertEqual(p['retained'],count);self.assertEqual(p['samples_dropped'],0)
    def test_bad_sampling_policy_rejected(self):
        d=copy.deepcopy(self.group('app')['runs'][0]);d['application_stages']['client'][0]['sample_policy']['name']='periodic'
        with self.assertRaises(ValueError):v.sampling_policy(d)
    def test_dropped_sample_rejected(self):
        d=copy.deepcopy(self.group('app')['runs'][0]);d['application_stages']['client'][0]['sample_policy']['samples_dropped']=1
        with self.assertRaises(ValueError):v.sampling_policy(d)
    def test_no_connection_coverage_invention(self):
        self.assertIn('not_printed',self.group('app')['population_notes']['client_sampling']['connection_coverage'])
    def test_six_stage_partition(self):
        for arm,count in [('tcp',2825),('gather8-spin8us-turn1',3019)]:
            s=self.group('app','multi',arm)['runs'][0]['application_stages']['server_local']
            self.assertEqual(s['valid_ordered_samples'],count)
            stages={**s['stages'],**s['process_split']['stages'],**s['write_split']['stages']}
            names=('read_end_to_process_begin','process_begin_to_reply_ready','reply_ready_to_process_end','process_end_to_write_begin','write_begin_to_write_submitted','write_submitted_to_write_end')
            self.assertAlmostEqual(sum(stages[k]['mean_ns'] for k in names),stages['read_end_to_write_end']['mean_ns'])
    def test_cpu_clock_boundaries(self):
        self.assertFalse(self.data['checks']['cross_host_business_window_alignment_verified'])
        self.assertEqual(len(self.data['process_cpu']),14)
    def test_profile_count_and_frequency(self):
        self.assertEqual(self.data['checks']['record_endpoint_samples'],29294)
        self.assertEqual([p['profile_options']['frequency'] for p in self.data['profiles'].values()],[499,499])
    def test_profile_complete_all_rows(self):
        for p in self.data['profiles'].values():
            for d in p['roles'].values():
                self.assertTrue(d['self_totals']['source_complete']);self.assertEqual(d['self_totals']['omitted_dsos'],0)
                self.assertEqual(d['decode']['status'],'valid');self.assertEqual(d['decode']['symbol_quality']['status'],'not_assessed')
    def test_lost_samples_zero(self):
        for p in self.data['profiles'].values():
            for d in p['roles'].values():
                for table in d['tables'].values():self.assertEqual(table['metadata']['lost_samples_as_reported'],0)
    def test_unresolved_remains_unknown(self):
        for p in self.data['profiles'].values():
            for d in p['roles'].values():self.assertGreater(d['self_totals']['unresolved_addresses']['self_percent'],20)
    def test_self_dso_partition(self):
        p=self.profiles();v.check_self_totals(p)
        next(iter(p.values()))['roles']['client']['self_totals']['dsos'][0]['self_percent']+=1
        with self.assertRaises(ValueError):v.check_self_totals(p)
    def test_incomplete_self_rejected(self):
        p=self.profiles();next(iter(p.values()))['roles']['client']['self_totals']['source_complete']=False
        with self.assertRaises(ValueError):v.check_self_totals(p)
    def test_union_not_sum(self):
        for p in self.data['profiles'].values():
            for d in p['roles'].values():
                totals=d['self_totals'];self.assertLessEqual(totals['symbol_union']['self_percent'],sum(x['self_percent'] for x in totals['symbol_groups'])+1e-9)
    def test_raw_callchains_not_printed(self):
        for p in self.data['profiles'].values():
            for d in p['roles'].values():self.assertEqual(d['decode']['representation']['callchains'],'raw_only')
    def test_record_not_control(self):
        change=self.data['comparisons']['record_perturbation/gather8-spin8us-turn1']['metrics']
        self.assertGreater(change['client_cpu_us_per_rpc']['change_percent'],5)
        self.assertLess(change['qps']['change_percent'],-2)
    def test_baseline_not_accepted(self):self.assertEqual(self.data['checks']['performance_acceptance'],'not_established')

if __name__=='__main__':unittest.main()
