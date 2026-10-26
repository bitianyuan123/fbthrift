#!/usr/bin/env python3
"""Check terminal evidence arithmetic and reject misleading populations."""
import copy
import importlib.util
import json
from pathlib import Path
import unittest
from unittest import mock

HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('s_analysis',HERE/'analyze.py')
a=importlib.util.module_from_spec(spec);spec.loader.exec_module(a)


class EvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows=a.q.decode(a.SOURCE)
        cls.result=a.analyze()

    def altered(self,choose,change,message):
        rows=copy.deepcopy(self.rows)
        change(next(v for _,v in rows if choose(v)))
        with mock.patch.object(a.q,'decode',return_value=rows),self.assertRaisesRegex(ValueError,message):
            a.analyze()

    def test_exact_reproduction(self):
        self.assertEqual(a.OUTPUT.read_text(),json.dumps(self.result,indent=2,ensure_ascii=False,allow_nan=False)+'\n')

    def test_new_execution_excludes_old_app_and_runner_reprints(self):
        checks=self.result['checks']
        self.assertEqual(checks['new_process_pairs'],65)
        self.assertEqual(checks['old_R_app_pairs_reprinted'],2)
        self.assertEqual(checks['new_record_pairs'],0)
        self.assertEqual(sum(len(g['runs']) for g in self.result['groups'].values()),26)
        self.assertEqual(len(self.result['execution']['runner_order']),24)
        self.assertEqual(self.result['app_context']['old_R/tcp']['reference_scope'],'previous R evidence identities/contracts')

    def test_observed_identity_not_current_checkout(self):
        server=next(v for v in self.result['identities'].values() if v['role']=='server')
        self.assertEqual(server['repositories'][0]['head'],'0a13aad013f9c9b7197cc279ca1433004e345071')
        self.assertFalse(server['repositories'][0]['dirty'])
        self.assertEqual(server['binaries'][0]['sha256'],'d9b9ec4e1949a3211636402523d381d1f1c480955e5cd1dcf86ef3d674deae19')

    def test_pagination_and_cpu_population_complete(self):
        pages=self.result['execution']['print_pages']
        self.assertEqual([p['printed_runs'] for p in pages['new_S/cpu-candidates/metrics']],[12,12])
        self.assertTrue(pages['new_S/cpu-candidates/metrics'][-1]['complete'])
        self.assertEqual(len(self.result['process_cpu']),28)
        self.assertEqual(self.result['checks']['new_control_CPU_endpoints'],48)

    def test_bad_qps_denominator_rejected(self):
        self.altered(lambda v:v.get('event')=='run' and 'windows' in v,
            lambda v:v['windows'][0]['rpc'].__setitem__(3,1),'QPS denominator')

    def test_wrong_process_cpu_denominator_rejected(self):
        self.altered(lambda v:v.get('event')=='proc',lambda v:v['v'].__setitem__(2,999),'process CPU denominator')

    def test_server_not_normalized_by_other_host_clock(self):
        for cpu in self.result['process_cpu'].values():
            self.assertEqual(cpu['roles']['server']['cpu_bounds']['status'],'not_computed')
        self.altered(lambda v:v.get('event')=='cpu_bounds' and v['side']=='server',
            lambda v:v['v'].__setitem__(1,'bounded'),'server clock domain')

    def test_closed_yield_cannot_have_positive_counter(self):
        self.altered(lambda v:v.get('event')=='run' and 'windows' in v and 'client' in v['transport'],
            lambda v:v['transport']['client']['rx_yield']['rx_progress_yields'].__setitem__('sum',1),'disabled RX yield')

    def test_reply_ready_missing_is_not_zero(self):
        self.altered(lambda v:'application_stages' in v,
            lambda v:v['application_stages']['server_local']['process_split']['counts'].__setitem__('missing',1),'reply split coverage')

    def test_reply_split_sum_must_partition_same_samples(self):
        def change(v):
            h=v['application_stages']['server_local']['process_split']['stages']['reply_ready_to_process_end']
            h['sum_ns']+=100000;h['mean_ns']=h['sum_ns']/h['count']
        self.altered(lambda v:'application_stages' in v,change,'reply split additive sums')

    def test_reply_split_population_cannot_differ_from_original_four_stages(self):
        self.altered(lambda v:'application_stages' in v,
            lambda v:v['application_stages']['server_local']['process_split'].__setitem__('retained_samples',1),'reply split coverage')

    def test_invalid_channel_observation_rejected(self):
        self.altered(lambda v:'application_stages' in v,
            lambda v:v['application_stages']['client'][0]['channel_timing']['counts'].__setitem__('missing',1),'channel coverage')

    def test_old_app_supplement_must_match_old_evidence(self):
        self.altered(lambda v:v.get('event')=='app_stage' and v['side']=='server' and v['v'][0]=='server_summaries',
            lambda v:v['v'].__setitem__(5,1),'server stage supplement changed')

    def test_source_contract_must_contain_actual_spin_flag(self):
        self.altered(lambda v:v.get('event')=='contract',
            lambda v:v['client']['flags'].__setitem__(7,'1'),'spin flag contract')

    def test_binary_metadata_must_match_prepared_requirement(self):
        self.altered(lambda v:v.get('event')=='identity',
            lambda v:v['value']['binaries'][0].__setitem__('sha256','0'*64),'identity id changed|executable identity mismatch')

    def test_print_omissions_are_accounted_not_full_thread_coverage(self):
        self.assertEqual(self.result['app_context']['new_S/gather8']['thread_summary']['server']['omitted'],15)
        self.altered(lambda v:v.get('event')=='thread_population',
            lambda v:v['v'].__setitem__(2,0),'thread print population')

    def test_short_spin_cpu_improves_multi_but_small_tradeoff_remains(self):
        multi=self.result['comparisons']['multi/gather8_to_gather8-spin8us']
        self.assertEqual(multi['metrics']['qps']['ranges'],'overlap_or_missing')
        self.assertTrue(all(v['change_percent']['client_cpu_us_per_rpc']< -14 for v in multi['paired_by_repeat']))
        self.assertGreater(multi['metrics']['client_system_us_per_rpc']['change_percent'],18)
        small=self.result['comparisons']['small/gather8_to_gather8-spin8us']
        self.assertLess(small['metrics']['qps']['change_percent'],-39)
        self.assertGreater(small['metrics']['mean_us']['change_percent'],69)

    def test_same_request_handoff_and_sample_bias_not_full_rtt_partition(self):
        for arm in ('tcp','gather8'):
            g=self.result['groups']['app/multi/'+arm]
            self.assertGreater(g['population_notes']['sample_mean_change_percent'],2)
            self.assertGreater(g['population_notes']['server_handoff_fraction_of_process'],.98)
        self.assertNotIn('app/multi/gather12',self.result['groups'])
        self.assertNotIn('app/multi/gather8-spin8us',self.result['groups'])

    def test_arena_size_not_hugepage_size(self):
        for point,arena,connections in (('small',2097152,1),('multi',4194304,4)):
            d=self.result['groups']['cpu-candidates/'+point+'/gather8']['runs'][0]
            for role in a.ROLES:
                mem=d['actual_memory'][role][0]
                self.assertEqual(mem['hugepage_bytes'],2097152)
                self.assertEqual(mem['arena_mapped_bytes'],arena)
                self.assertEqual(mem['connection_summary_records'],connections)

    def test_execution_order_cannot_be_relabelled(self):
        self.altered(lambda v:v.get('event') is None and 'run_id' in v,
            lambda v:v['parameters'].__setitem__('convergence_point','multi'),'interleaved execution order')


if __name__=='__main__':unittest.main()
