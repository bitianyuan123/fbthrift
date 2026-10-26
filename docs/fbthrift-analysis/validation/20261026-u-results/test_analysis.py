#!/usr/bin/env python3
"""Reproducibility and adversarial denominator/population checks; no workload."""
import copy
import importlib.util
import json
from pathlib import Path
import unittest
from unittest import mock

HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('u_analysis',HERE/'analyze.py')
a=importlib.util.module_from_spec(spec);spec.loader.exec_module(a)


class EvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows=a.q.decode(a.SOURCE);cls.result=a.analyze()

    def altered(self,choose,change,message):
        rows=copy.deepcopy(self.rows);change(next(v for _,v in rows if choose(v)))
        with mock.patch.object(a.q,'decode',return_value=rows),self.assertRaisesRegex(ValueError,message):a.analyze()

    def test_exact_reproduction(self):
        self.assertEqual(a.OUTPUT.read_text(),json.dumps(self.result,indent=2,ensure_ascii=False,allow_nan=False)+'\n')

    def test_new49_excludes_old_record_and_runner_reprints(self):
        c=self.result['checks']
        self.assertEqual([c[k] for k in ('new_standard_functional_pairs','new_candidate_functional_pairs','new_control_pairs','new_app_pairs','new_record_pairs')],[31,4,12,2,0])
        self.assertEqual(c['new_process_pairs'],49)
        self.assertEqual(c['old_record_pairs_reprinted'],2)
        self.assertEqual(c['old_record_endpoint_samples'],3460)
        self.assertEqual(len(self.result['execution']['runner_order']),12)
        self.assertEqual(sum(len(g['runs'])for g in self.result['groups'].values()),14)

    def test_printing_all_complete(self):
        pages=self.result['execution']['print_pages']
        self.assertEqual([r['next_offset']for r in pages['old-record/profiles']],[1,None])
        self.assertEqual([r['printed_runs']for r in pages['selected-turn/metrics']],[12])
        self.assertEqual([r['next_offset']for r in pages['control-cpu/system']],[None])
        self.assertEqual(len(self.result['execution']['supplement_sections']),3)

    def test_old_record_identity_not_replaced_by_new_binary(self):
        for v in self.result['old_record_profiles'].values():
            self.assertEqual(v['parameters']['polls_per_turn'],8)
            self.assertEqual(v['identities_from_T']['server']['repositories'][0]['head'],'bb29b00d4d4012701a2ebb61d14460d2338a9964')
        server=next(v for v in self.result['identities'].values()if v['role']=='server')
        self.assertEqual(server['repositories'][0]['head'],'271e498dd6e556d5900df1da9e96e2bbba7a1cf3')
        self.assertFalse(server['repositories'][0]['dirty'])

    def test_old_record_redecode_or_different_file_rejected(self):
        self.altered(lambda v:v.get('event')=='profile_decode',lambda v:v.__setitem__('elapsed_seconds',9),'old profiler evidence changed')

    def test_old_profile_parameters_may_not_claim_turn1(self):
        self.altered(lambda v:v.get('event')=='profile_run',lambda v:v['parameters'].__setitem__('polls_per_turn',1),'profile workload contract')

    def test_new_binary_requirement_must_match_observed_sha(self):
        def change(v):v['binary_requirements']['server'][next(iter(v['binary_requirements']['server']))]='0'*64
        self.altered(lambda v:v.get('event')=='convergence_prepared',change,'prepared binary changed')

    def test_wrong_qps_denominator_rejected(self):
        self.altered(lambda v:v.get('event')=='run'and'windows'in v,lambda v:v['windows'][0]['rpc'].__setitem__(3,1),'QPS denominator')

    def test_wrong_process_cpu_denominator_rejected(self):
        self.altered(lambda v:v.get('event')=='proc',lambda v:v['v'].__setitem__(2,999),'process CPU denominator')

    def test_server_cross_host_cpu_not_normalized(self):
        self.assertFalse(self.result['checks']['cross_host_business_window_alignment_verified'])
        self.assertEqual(self.result['checks']['server_local_same_request_partition'],'validated')
        self.assertTrue(all(v['roles']['server']['cpu_bounds']['status']=='not_computed'for v in self.result['process_cpu'].values()))
        self.altered(lambda v:v.get('event')=='cpu_bounds'and v['side']=='server',lambda v:v['v'].__setitem__(1,'bounded'),'server clock domain')

    def test_new_turn_parameters_checked_against_argv(self):
        self.altered(lambda v:v.get('event')=='contract',lambda v:v['server']['flags'].__setitem__(9,'8'),'observed contract flag')

    def test_disabled_yield_cannot_have_positive_count(self):
        self.altered(lambda v:v.get('event')=='run'and'windows'in v and'client'in v['transport'],
            lambda v:v['transport']['client']['rx_yield']['rx_progress_yields'].__setitem__('sum',1),'disabled RX yield')

    def test_server_same_sample_write_coverage(self):
        self.altered(lambda v:'application_stages'in v,
            lambda v:v['application_stages']['server_local']['write_split']['counts'].__setitem__('missing',1),'write split coverage')

    def test_server_write_partition_cannot_change_sum(self):
        def change(v):
            h=v['application_stages']['server_local']['write_split']['stages']['write_submitted_to_write_end'];h['sum_ns']+=1000;h['mean_ns']=h['sum_ns']/h['count']
        self.altered(lambda v:'application_stages'in v,change,'write split additive sums')

    def test_missing_channel_is_not_filled_with_zero(self):
        self.altered(lambda v:'application_stages'in v,
            lambda v:v['application_stages']['client'][0]['channel_timing']['counts'].__setitem__('missing',1),'channel coverage')

    def test_client_connection_alias_is_source_inference_not_raw_observation(self):
        for key,g in self.result['groups'].items():
            if not key.startswith('app/'):continue
            m=g['population_notes']['client_sampling_connection_inference']
            self.assertEqual(m['connection_indices'],[3]);self.assertEqual(m['gcd'],4)
            self.assertIn('not independently verified',m['scope'])
        self.assertEqual({(n*997-1)%4 for n in range(1,5)},{0,1,2,3})

    def test_sampled_and_cohort_latencies_remain_distinct(self):
        self.assertGreater(self.result['groups']['app/multi/tcp']['population_notes']['sample_mean_change_percent'],4)
        self.assertGreater(self.result['groups']['app/multi/gather8-spin8us-turn1']['population_notes']['sample_mean_change_percent'],.6)

    def test_old_self_totals_retain_original_rounded_denominator(self):
        d=self.result['old_record_profiles']['0001-d3a235d32e']['roles']['client']['self_totals']
        self.assertAlmostEqual(d['reported_self_percent_sum'],100.03)
        self.assertAlmostEqual(d['unresolved_addresses']['self_percent'],25.08)
        self.assertAlmostEqual(d['SDK_DSO_self_percent'],3.17)
        self.assertLess(d['symbol_union']['self_percent'],sum(g['self_percent']for g in d['symbol_groups']))

    def test_partial_self_totals_rejected(self):
        self.altered(lambda v:v.get('event')=='perf_self_totals',lambda v:v.__setitem__('source_complete',False),'self totals incomplete')

    def test_cross_event_total_rejected(self):
        self.altered(lambda v:v.get('event')=='perf_self_totals',lambda v:v.__setitem__('event_name','instructions'),'denominator mismatch')

    def test_dso_weights_cannot_omit_unprinted_cost(self):
        self.altered(lambda v:v.get('event')=='perf_self_totals',lambda v:v['dsos'][0].__setitem__('self_percent',0),'DSO partition sum')

    def test_unknown_addresses_not_renamed_or_dropped(self):
        self.altered(lambda v:v.get('event')=='perf_self_totals',lambda v:v['unresolved_addresses'].__setitem__('rows',0),'unresolved address total')

    def test_filter_groups_cannot_use_sum_as_union(self):
        self.altered(lambda v:v.get('event')=='perf_self_totals',lambda v:v['symbol_union'].__setitem__('self_percent',100),'substring union')

    def test_filter_omitted_matches_retained(self):
        d=self.result['old_record_profiles']['0001-d3a235d32e']['roles']['client']
        self.assertEqual(d['omissions'][0]['filter']['matched_rows_not_printed'],18)
        self.altered(lambda v:v.get('event')=='perf_thread'and v['symbol_filter']['matched_rows_not_printed']>0,
            lambda v:v['symbol_filter'].__setitem__('matched_rows_not_printed',0),'filtered symbol population')

    def test_old_children_are_not_self(self):
        self.altered(lambda v:v.get('event')=='perf_symbols'and v['report']=='self',
            lambda v:v['rows'][0].__setitem__(2,{'Children':1,'Self':1}),'self/children columns')

    def test_cpu_gap_still_open_and_cross_version_not_causal(self):
        m=self.result['comparisons']['multi/tcp_to_gather8-spin8us-turn1']['metrics']
        self.assertGreater(m['client_cpu_us_per_rpc']['change_percent'],54)
        self.assertEqual(self.result['checks']['performance_acceptance'],'not_established')
        cross=self.result['comparisons']['cross_version/multi/gather8-spin8us-turn1']
        self.assertIn('no isolated shared-timer',cross['scope'])
        self.assertGreater(cross['metrics']['client_cpu_us_per_rpc']['change_percent'],-.3)
        stages=self.result['comparisons']['app_combined_version_turn_change/gather8-spin8us-turn1']['stages']
        self.assertLess(stages['write_begin_to_write_end']['change_percent'],0)
        self.assertGreater(stages['reply_ready_to_process_end']['change_percent'],0)


if __name__=='__main__':unittest.main()
