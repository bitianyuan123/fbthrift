#!/usr/bin/env python3
"""Evidence integrity checks, including rejection of misleading profiler populations."""
import copy
import importlib.util
import json
from pathlib import Path
import unittest

spec=importlib.util.spec_from_file_location('w_evidence',Path(__file__).with_name('analyze.py'))
v=importlib.util.module_from_spec(spec);spec.loader.exec_module(v)

class Evidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data=v.analyze()
    def group(self,phase='selected-turn',point='multi',arm='gather8-spin8us-turn1'):
        return self.data['groups']['/'.join((phase,point,arm))]
    def focus(self):
        return {(x['old_run_id'],x['role']):copy.deepcopy(x['raw_focus']) for x in self.data['old_record_focus']}
    def previous(self):return json.loads(v.PREVIOUS.read_text())
    def test_exact_saved_evidence(self):
        self.assertEqual(self.data,json.loads(v.OUTPUT.read_text()))
    def test_execution_population(self):
        c=self.data['checks'];self.assertEqual([c[k] for k in ('new_standard_functional_pairs','new_candidate_functional_pairs','new_control_pairs','new_app_pairs','new_record_pairs','new_process_pairs')],[31,4,12,2,0,49])
    def test_workflows_complete(self):
        self.assertEqual(len(self.data['execution']['ends']),2)
        self.assertTrue(all(x['capture_status']=='completed' and x['reporting_status']=='complete' for x in self.data['execution']['ends'].values()))
    def test_measured_server_version(self):
        server=next(i for i in self.data['identities'].values() if i['role']=='server')
        self.assertEqual(server['repositories'][0]['head'],v.SOURCE_COMMIT)
        self.assertFalse(server['repositories'][0]['dirty'])
    def test_client_source_absent(self):
        self.assertEqual(next(i for i in self.data['identities'].values() if i['role']=='client')['repositories'],[])
    def test_interleaved_controls(self):
        order=self.data['execution']['runner_order'];self.assertEqual(len(order),14)
        self.assertEqual([(i['point'],i['arm']) for i in order[:4]],[('small','tcp'),('small','gather8-turn1'),('multi','tcp'),('multi','gather8-spin8us-turn1')])
    def test_cpu_gap(self):
        metric=self.data['comparisons']['multi/tcp_to_gather8-spin8us-turn1']['metrics']['client_cpu_us_per_rpc']
        self.assertAlmostEqual(metric['change_percent'],54.02040018672325)
        self.assertEqual(metric['ranges'],'after_above')
    def test_cross_version_small_change_not_isolated_gain(self):
        metrics=self.data['comparisons']['cross_version/multi/gather8-spin8us-turn1']['metrics']
        self.assertAlmostEqual(metrics['qps']['change_percent'],0.4417764688699362)
        self.assertEqual(metrics['client_cpu_us_per_rpc']['ranges'],'overlap_or_missing')
    def test_runtime_clock_reuse(self):
        for role in v.ROLES:self.assertGreater(self.group()['mechanism_summary'][role]['poll_timer_dispatch_clock_reuses']['median'],0)
    def test_transport_error_and_copy_counters(self):
        for g in self.data['groups'].values():
            for d in g['runs']:
                for role,t in d['transport_lifetime'].items():
                    for k in ('copied_tx_bytes','copied_rx_bytes','pool_misses','remote_credit_stalls','protocol_errors','write_errors','uncertain_posts'):self.assertEqual(t['lifetime_counters'][k],0)
    def test_application_sampling(self):
        for arm,count in [('tcp',2483),('gather8-spin8us-turn1',2629)]:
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
        for arm,count in [('tcp',2855),('gather8-spin8us-turn1',3030)]:
            s=self.group('app','multi',arm)['runs'][0]['application_stages']['server_local']
            self.assertEqual(s['valid_ordered_samples'],count)
            stages={**s['stages'],**s['process_split']['stages'],**s['write_split']['stages']}
            names=('read_end_to_process_begin','process_begin_to_reply_ready','reply_ready_to_process_end','process_end_to_write_begin','write_begin_to_write_submitted','write_submitted_to_write_end')
            self.assertAlmostEqual(sum(stages[k]['mean_ns'] for k in names),stages['read_end_to_write_end']['mean_ns'])
    def test_cpu_clock_boundaries(self):
        self.assertFalse(self.data['checks']['cross_host_business_window_alignment_verified'])
        self.assertEqual(len(self.data['process_cpu']),14)
    def test_no_new_record(self):
        c=self.data['checks'];self.assertEqual(c['new_record_pairs'],0);self.assertEqual(c['new_focus_samples'],0)
    def test_four_failed_focus_endpoints(self):
        self.assertEqual(len(self.data['old_record_focus']),4)
        self.assertEqual(self.data['checks']['old_focus_failed_endpoints'],4)
    def test_old_raw_unchanged(self):
        for f in self.focus().values():self.assertTrue(f['raw_stat_unchanged'])
    def test_failed_focus_not_empty_hotspots(self):
        for f in self.focus().values():
            self.assertEqual(f['status'],'partial');self.assertEqual(f['decode']['returncode'],129)
            self.assertEqual(f['decode']['bytes_read'],0);self.assertEqual(f['events'],[])
            self.assertFalse(f['inventory']['matches'])
    def test_stderr_head_missing(self):
        for f in self.focus().values():self.assertGreater(f['decode']['stderr_omitted_bytes'],0)
    def test_old_sample_inventory_preserved(self):
        self.assertEqual(sum(x['raw_focus']['inventory']['recorded_sample_count'] for x in self.data['old_record_focus']),29294)
    def test_new_samples_on_failed_focus_rejected(self):
        f=self.focus();next(iter(f.values()))['inventory']['observed_samples']=1
        with self.assertRaises(ValueError):v.check_focus(f,self.previous())
    def test_changed_raw_size_rejected(self):
        f=self.focus();next(iter(f.values()))['raw_bytes']+=1
        with self.assertRaises(ValueError):v.check_focus(f,self.previous())
    def test_old_focus_identity_not_new_version(self):
        for f in self.data['old_record_focus']:
            if f['role']=='server':self.assertEqual(f['old_identity']['repositories'][0]['head'],'fa3152d8088c3debef20407d54a37ff15da01266')
    def test_old_self_kept_with_scope(self):
        for f in self.data['old_record_focus']:
            self.assertTrue(f['recorded_self_totals']['source_complete'])
            self.assertIn('no current W record',f['scope'])
    def test_baseline_not_accepted(self):self.assertEqual(self.data['checks']['performance_acceptance'],'not_established')

if __name__=='__main__':unittest.main()
