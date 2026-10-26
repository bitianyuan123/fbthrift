#!/usr/bin/env python3
"""Arithmetic, coverage and negative evidence tests; never runs target workloads."""
import copy
import importlib.util
import json
from pathlib import Path
import unittest
from unittest import mock

HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('t_analysis',HERE/'analyze.py')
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

    def test_new59_not_runner_reprints_or_old_s(self):
        c=self.result['checks'];self.assertEqual(c['new_process_pairs'],59)
        self.assertEqual([c[k] for k in ('new_standard_functional_pairs','new_candidate_functional_pairs','new_control_pairs','new_app_pairs','new_record_pairs')],[31,6,18,2,2])
        self.assertEqual(sum(len(g['runs']) for g in self.result['groups'].values()),22)
        self.assertEqual(len(self.result['execution']['runner_order']),18)
        self.assertEqual(c['record_endpoint_samples'],3460)

    def test_identity_target_not_repository_head(self):
        server=next(v for v in self.result['identities'].values() if v['role']=='server')
        self.assertEqual(server['repositories'][0]['head'],'bb29b00d4d4012701a2ebb61d14460d2338a9964')
        self.assertFalse(server['repositories'][0]['dirty'])
        self.assertEqual(server['binaries'][0]['sha256'],'7b990e0e74493f36760c7ee8b4325ad352c3e67fe122b6d765eaf6920e87175f')
        self.assertTrue(all(self.result['checks']['same_endpoint_boot_ids_as_S'].values()))

    def test_all_pages_resumed(self):
        p=self.result['execution']['print_pages']
        self.assertEqual([v['printed_runs'] for v in p['io-turn/metrics']],[15,3])
        self.assertTrue(p['io-turn/metrics'][-1]['complete'])
        self.assertEqual([v['next_offset'] for v in p['control-cpu/system']],[5,None])
        self.assertEqual([v['next_offset'] for v in p['perf-record/profiles']],[1,None])

    def test_wrong_qps_denominator_rejected(self):
        self.altered(lambda v:v.get('event')=='run' and 'windows'in v,
            lambda v:v['windows'][0]['rpc'].__setitem__(3,1),'QPS denominator')

    def test_wrong_process_window_rejected(self):
        self.altered(lambda v:v.get('event')=='proc',lambda v:v['v'].__setitem__(2,999),'process CPU denominator')

    def test_other_host_cpu_not_business_normalized(self):
        for v in self.result['process_cpu'].values():self.assertEqual(v['roles']['server']['cpu_bounds']['status'],'not_computed')
        self.altered(lambda v:v.get('event')=='cpu_bounds' and v['side']=='server',lambda v:v['v'].__setitem__(1,'bounded'),'server clock domain')

    def test_turn_arm_must_match_both_flags(self):
        self.altered(lambda v:v.get('event')=='contract',lambda v:v['server']['flags'].__setitem__(9,'3'),'observed contract flag')

    def test_parameter_cannot_silently_add_time_budget_change(self):
        self.altered(lambda v:v.get('event')=='condition' and 'parameters'in v,
            lambda v:v['parameters'].__setitem__('poll_turn_ns',30000),'runner parameters differ|nonexperimental budget changed')

    def test_disabled_yield_positive_is_invalid(self):
        self.altered(lambda v:v.get('event')=='run' and 'windows'in v and 'client'in v['transport'],
            lambda v:v['transport']['client']['rx_yield']['rx_progress_yields'].__setitem__('sum',1),'disabled RX yield')

    def test_write_missing_is_not_zero(self):
        self.altered(lambda v:'application_stages'in v,
            lambda v:v['application_stages']['server_local']['write_split']['counts'].__setitem__('missing',1),'write split coverage')

    def test_write_partition_same_samples(self):
        def change(v):
            h=v['application_stages']['server_local']['write_split']['stages']['write_submitted_to_write_end'];h['sum_ns']+=1000;h['mean_ns']=h['sum_ns']/h['count']
        self.altered(lambda v:'application_stages'in v,change,'write split additive sums')

    def test_stage_population_is_not_silently_swapped(self):
        self.altered(lambda v:'application_stages'in v,
            lambda v:v['application_stages']['server_local']['write_split'].__setitem__('retained_samples',1),'write split coverage')

    def test_missing_channel_observation_rejected(self):
        self.altered(lambda v:'application_stages'in v,
            lambda v:v['application_stages']['client'][0]['channel_timing']['counts'].__setitem__('missing',1),'channel coverage')

    def test_turn1_tradeoffs_preserved(self):
        small=self.result['comparisons']['small/gather8_to_gather8-turn1'];multi=self.result['comparisons']['multi/gather8-spin8us_to_gather8-spin8us-turn1']
        self.assertTrue(all(v['change_percent']['qps']>6 and v['change_percent']['client_cpu_us_per_rpc']< -6 for v in small['paired_by_repeat']))
        self.assertTrue(all(v['change_percent']['qps']<0 and v['change_percent']['client_cpu_us_per_rpc']< -3 for v in multi['paired_by_repeat']))
        self.assertGreater(multi['metrics']['mean_us']['change_percent'],0)
        self.assertGreater(small['metrics']['client_system_us_per_rpc']['change_percent'],87)

    def test_app_record_do_not_claim_turn1(self):
        for phase in ('app','perf-record'):
            self.assertFalse(any(k.startswith(phase+'/') and 'turn1'in k for k in self.result['groups']))
            for arm in ('tcp','gather8-spin8us'):
                self.assertEqual(self.result['groups'][phase+'/multi/'+arm]['runs'][0]['parameters']['polls_per_turn'],8)

    def test_sample_rtt_bias_can_change_sign(self):
        self.assertLess(self.result['groups']['app/multi/tcp']['population_notes']['sample_mean_change_percent'],-4)
        self.assertGreater(self.result['groups']['app/multi/gather8-spin8us']['population_notes']['sample_mean_change_percent'],1)

    def test_decode_coverage_must_not_be_invented(self):
        self.altered(lambda v:v.get('event')=='profile_decode',lambda v:v['thread_coverage'].__setitem__('sampled_tids_count',1),'profile TID population')

    def test_reported_lost_samples_not_hidden(self):
        self.altered(lambda v:v.get('event')=='perf_table',lambda v:v['metadata'].__setitem__('lost_samples_as_reported',1),'reported loss')

    def test_self_and_children_columns_not_combined(self):
        self.altered(lambda v:v.get('event')=='perf_symbols' and v['report']=='self',
            lambda v:v['rows'][0].__setitem__(2,{'Children':1,'Self':1}),'self/children columns')

    def test_percent_denominator_is_not_samples_count(self):
        p=self.result['profiles']['0000-e2506c7483']['roles']['client']
        callback=next(x for group in p['symbols'] if group['report']=='self' for x in group['rows'] if 'RequestCallback::onResponse'in x['symbol'])
        self.assertEqual(callback['samples'],1)
        self.assertEqual(callback['percent'],{'Overhead':5.25})
        self.assertNotAlmostEqual(callback['percent']['Overhead'],100/p['decode']['thread_coverage']['sample_count'])

    def test_profiler_omissions_and_unknown_addresses_retained(self):
        p=self.result['profiles']['0001-d3a235d32e']['roles']['client']
        self.assertEqual(p['selection']['omitted_tids'],6)
        self.assertEqual(p['tables']['self']['unresolved_address_rows'],58)
        self.assertGreater(p['summary']['symbols_omitted_within_selected_threads'],0)
        self.altered(lambda v:v.get('event')=='perf_thread',lambda v:v.__setitem__('omitted_symbols',0),'profile symbol omissions')


if __name__=='__main__':unittest.main()
