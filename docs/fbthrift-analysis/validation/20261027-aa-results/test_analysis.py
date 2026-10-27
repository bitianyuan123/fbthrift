#!/usr/bin/env python3
"""Validate returned AA populations, identities, arithmetic and comparison scope."""
import copy
import importlib.util
import json
from pathlib import Path
import unittest

spec=importlib.util.spec_from_file_location('aa_evidence',Path(__file__).with_name('analyze.py'))
aa=importlib.util.module_from_spec(spec);spec.loader.exec_module(aa)


class Evidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data=aa.analyze();cls.old=json.loads(aa.PREVIOUS.read_text())
    def group(self,arm='gather8-spin8us-turn1'):
        return self.data['groups'][arm]
    def pages(self):
        p=self.data['execution']['print_pages'];return [copy.deepcopy(p[k]) for k in ('metrics','cpu','end')]
    def identities(self):
        e=self.data['execution'];return [copy.deepcopy(e['prepared']),copy.deepcopy(e['saved_functional_identity']),
            copy.deepcopy({v['role']:v for v in self.data['identities'].values()}),self.old]
    def test_exact_reproduction(self):self.assertEqual(self.data,json.loads(aa.OUTPUT.read_text()))
    def test_new_runs_and_reused_gate_not_double_counted(self):
        c=self.data['checks'];self.assertEqual([c[k] for k in ('new_standard_functional_pairs','reused_standard_functional_pairs_identity_verified',
            'new_candidate_functional_pairs','new_control_pairs','new_app_pairs','new_record_pairs','new_process_pairs')],[0,31,4,12,0,0,16])
    def test_complete_selected_pages(self):aa.checked_pages(*self.pages())
    def test_metric_truncation_rejected(self):
        p=self.pages();p[0]['remaining_runs']=1
        with self.assertRaises(ValueError):aa.checked_pages(*p)
    def test_metric_cursor_rejected(self):
        p=self.pages();p[0]['next_condition']=1
        with self.assertRaises(ValueError):aa.checked_pages(*p)
    def test_cpu_omission_rejected(self):
        p=self.pages();p[1]['omissions']['rpc_windows']=1
        with self.assertRaises(ValueError):aa.checked_pages(*p)
    def test_capture_error_rejected(self):
        p=self.pages();p[2]['guidance']['capture_status']='failed'
        with self.assertRaises(ValueError):aa.checked_pages(*p)
    def test_summary_does_not_claim_full_details(self):
        p=self.pages();self.assertEqual(p[2]['guidance']['detail_status'],'selected_summary_only')
    def test_gate_control_identities_match(self):aa.checked_identity(*self.identities())
    def test_wrong_gate_identity_rejected(self):
        v=self.identities();next(iter(v[1]['binary_requirements']['server']))
        v[1]['binary_requirements']['server']={k:'0'*64 for k in v[1]['binary_requirements']['server']}
        with self.assertRaises(ValueError):aa.checked_identity(*v)
    def test_old_endpoint_candidate_rejected(self):
        v=self.identities();old=self.old['execution']['prepared']['reply-dispatch']['binary_requirements']['client']
        v[0]['binary_requirements']['client']=v[1]['binary_requirements']['client']=old
        v[2]['client']['binaries'][0]['sha256']=next(iter(old.values()))
        with self.assertRaises(ValueError):aa.checked_identity(*v)
    def test_wrong_observed_binary_rejected(self):
        v=self.identities();v[2]['server']['binaries'][0]['sha256']='0'*64
        with self.assertRaises(ValueError):aa.checked_identity(*v)
    def test_four_conditions_three_repeats(self):
        self.assertEqual(set(self.data['groups']),set(aa.ARMS))
        for g in self.data['groups'].values():self.assertEqual([d['repeat_index'] for d in g['runs']],[0,1,2])
    def test_interleaved_control_order(self):
        self.assertEqual([(d['repeat_index'],d['arm']) for d in self.data['execution']['run_order']],[(r,a) for r in range(3) for a in aa.ARMS])
    def test_parameters_identical_to_y(self):
        for arm,g in self.data['groups'].items():
            for d in g['runs']:self.assertEqual(d['parameters'],self.old['groups']['reply-dispatch/capacity-c64/'+arm]['runs'][0]['parameters'])
    def test_cpu_pairing_uses_run_id_not_condition_index(self):
        for arm,g in self.data['groups'].items():
            for d in g['runs']:
                r=self.data['process_cpu'][d['run_id']]['roles']['client']['resource_window']
                self.assertAlmostEqual(r['cpu_seconds_per_successful_rpc']*1e6,d['client_resource']['total_us_per_rpc'])
        self.assertAlmostEqual(self.group()['process_summary']['client']['rss_peak_sampled_bytes']['median']/1048576,27.453125)
        self.assertAlmostEqual(self.group('gather8-spin8us-turn1-evb')['process_summary']['client']['rss_peak_sampled_bytes']['median']/1048576,29.9765625)
    def test_cpu_transport_metrics(self):
        c=self.data['comparisons']['transport/cpu']['metrics']
        self.assertAlmostEqual(c['qps']['change_percent'],8.30858230)
        self.assertAlmostEqual(c['client_cpu_us_per_rpc']['change_percent'],57.5508442536945)
    def test_evb_transport_metrics(self):
        c=self.data['comparisons']['transport/evb']['metrics']
        self.assertAlmostEqual(c['qps']['change_percent'],-22.80986136751231)
        self.assertAlmostEqual(c['client_cpu_us_per_rpc']['change_percent'],19.38900705481228)
    def test_evb_qps_ranges_do_not_overlap(self):
        self.assertLess(self.group('gather8-spin8us-turn1-evb')['summary']['qps']['max'],self.group('tcp-evb')['summary']['qps']['min'])
    def test_evb_cpu_gap_is_user_not_system(self):
        c=self.data['comparisons']['transport/evb']['median_client_CPU_partition_us']
        self.assertGreater(c['client_user_us_per_rpc']['difference'],0)
        self.assertLess(c['client_system_us_per_rpc']['difference'],0)
    def test_descriptor_rss_decrease_each_method_each_role(self):
        for arm in ('gather8-spin8us-turn1','gather8-spin8us-turn1-evb'):
            c=self.data['comparisons']['RSS_Y_to_AA/'+arm]
            for role in aa.ROLES:self.assertLess(c['roles'][role]['median_MiB']['difference'],-250)
    def test_arena_did_not_shrink(self):
        for arm in ('gather8-spin8us-turn1','gather8-spin8us-turn1-evb'):
            for d in self.group(arm)['runs']:
                for role in aa.ROLES:self.assertEqual(d['actual_memory'][role][0]['arena_mapped_bytes'],14*1048576)
    def test_business_and_process_fault_windows_distinct(self):
        for arm,g in self.data['groups'].items():
            for role in aa.ROLES:self.assertEqual(g['process_summary'][role]['major_faults']['max'],0)
            self.assertLessEqual(g['process_summary']['client']['business_minor_faults']['max'],3)
    def test_no_server_clock_domain_invention(self):
        self.assertFalse(self.data['checks']['cross_host_business_window_alignment_verified'])
        for d in self.data['process_cpu'].values():
            self.assertEqual(d['roles']['server']['cpu_bounds']['status'],'not_computed')
            self.assertNotIn('resource_window',d['roles']['server'])
    def test_transport_anomalies_zero(self):
        for g in self.data['groups'].values():
            for d in g['runs']:
                for t in d['transport_lifetime'].values():
                    self.assertEqual(t['lifetime_counters']['registration_calls'],4)
                    for k in aa.ANOMALIES:self.assertEqual(t['lifetime_counters'][k],0)
    def test_no_instrumented_metrics_mixed(self):
        for g in self.data['groups'].values():
            for d in g['runs']:self.assertEqual(d['measurement_profile']['layer'],'baseline')
        self.assertEqual(self.data['checks']['new_app_pairs'],0)
    def test_old_stage_source_stays_old(self):
        h=self.data['inherited_stage_evidence'];self.assertEqual(h['binary_requirements'],self.data['execution']['prepared']['reference_binary_requirements'])
        self.assertNotEqual(h['binary_requirements'],self.data['execution']['prepared']['binary_requirements'])
    def test_baseline_not_granted_by_complete_print(self):
        self.assertEqual(self.data['checks']['performance_acceptance'],'not_established_by_capture_or_printing')


if __name__=='__main__':unittest.main()
