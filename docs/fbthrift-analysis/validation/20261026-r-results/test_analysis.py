#!/usr/bin/env python3
"""Evidence arithmetic, populations and negative tests; no target workloads."""
import copy
import importlib.util
import json
from pathlib import Path
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('r_analysis', HERE/'analyze.py')
a = importlib.util.module_from_spec(spec)
spec.loader.exec_module(a)


class EvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = a.q.decode(a.SOURCE)
        cls.result = a.analyze()

    def altered(self, choose, change, message):
        rows = copy.deepcopy(self.rows)
        target = next(r for _,r in rows if choose(r))
        change(target)
        with mock.patch.object(a.q, 'decode', return_value=rows), self.assertRaisesRegex(ValueError, message):
            a.analyze()

    def test_exact_reproduction(self):
        self.assertEqual(a.OUTPUT.read_text(), json.dumps(self.result,indent=2,ensure_ascii=False,allow_nan=False)+'\n')

    def test_execution_and_reprints_not_double_counted(self):
        self.assertEqual(self.result['checks']['new_process_pairs'],57)
        self.assertEqual(self.result['checks']['new_record_pairs'],0)
        self.assertEqual(self.result['checks']['old_record_pairs_reprinted'],2)
        self.assertEqual(self.result['checks']['old_record_sample_count'],3930)
        self.assertEqual(sum(len(g['runs']) for g in self.result['groups'].values()),20)

    def test_observed_identity_is_not_current_checkout(self):
        servers=[v for v in self.result['identities'].values() if v['role']=='server']
        self.assertEqual(len(servers),1)
        self.assertEqual(servers[0]['repositories'][0]['head'],'e2a0fd296e582baedba16d1383d77f8f50c4e332')
        self.assertFalse(servers[0]['repositories'][0]['dirty'])

    def test_page_limit_was_resumed_without_losing_controls(self):
        pages=self.result['execution']['pages']['candidate/metrics']
        self.assertEqual([p['printed_runs'] for p in pages],[12,6])
        self.assertEqual(pages[0]['errors'][0]['reason'],'stdout_budget_exhausted')
        self.assertTrue(pages[-1]['complete'])
        self.assertIsNone(self.result['execution']['pages']['candidate/cpu'][-1]['next_offset'])

    def test_business_qps_denominator_rejects_corruption(self):
        self.altered(lambda r:r.get('event')=='run' and 'windows' in r,
            lambda r:r['windows'][0]['rpc'].__setitem__(3,1),'QPS denominator')

    def test_process_cpu_window_rejects_wrong_denominator(self):
        self.altered(lambda r:r.get('event')=='proc',lambda r:r['v'].__setitem__(2,999),'process CPU denominator')

    def test_disabled_yield_counter_is_not_accepted(self):
        self.altered(lambda r:r.get('event')=='run' and 'windows' in r and
            r.get('transport',{}).get('client',{}).get('rx_yield',{}).get('yield_after_rx')=={'false':1},
            lambda r:r['transport']['client']['rx_yield']['rx_progress_yields'].__setitem__('sum',1),'disabled RX yield')

    def test_unmatched_configuration_is_not_mechanism_proof(self):
        self.altered(lambda r:r.get('event')=='run' and 'windows' in r and
            r.get('transport',{}).get('client',{}).get('rx_yield',{}).get('yield_after_rx')=={'true':1},
            lambda r:r['transport']['client']['rx_yield'].__setitem__('yield_after_rx',{'false':1}),'yield configuration')

    def test_missing_channel_observation_stays_missing(self):
        self.altered(lambda r:'application_stages' in r,
            lambda r:r['application_stages']['client'][0]['channel_timing']['counts'].__setitem__('missing',1),'channel coverage')

    def test_invalid_client_same_sample_partition_rejected(self):
        def change(r):
            h=r['application_stages']['client'][0]['stages']['start_to_complete']
            h['sum_ns']+=100000
            h['mean_ns']=h['sum_ns']/h['count']
        self.altered(lambda r:'application_stages' in r,change,'same-sample partition')

    def test_invalid_server_stage_partition_rejected(self):
        self.altered(lambda r:'application_stages' in r,
            lambda r:r['application_stages']['server_local']['stages']['read_end_to_write_end'].__setitem__('mean_ns',1),'server same-sample partition')

    def test_server_cpu_is_not_cross_host_normalized(self):
        for r in self.result['process_cpu'].values():
            self.assertEqual(r['roles']['server']['cpu_bounds']['status'],'not_computed')
        self.altered(lambda r:r.get('event')=='cpu_bounds' and r['side']=='server',
            lambda r:r['v'].__setitem__(1,'bounded'),'server unsynchronized window')

    def test_profile_reprint_must_match_old_capture(self):
        self.altered(lambda r:r.get('event')=='profile_decode',
            lambda r:r['thread_coverage'].__setitem__('sample_count',999),'old decode changed')

    def test_flat_children_and_self_kept_separate(self):
        profiles=self.result['old_Q_filtered_profiles']['profiles']
        client=profiles['0001-eb42ecdace']['roles']['client']
        d={s['report']:s['rows'] for s in client['symbols']}
        drive=next(s for s in d['children'] if s['symbol'].endswith('UrmaAsyncTransport::drive(int)'))
        self.assertEqual(drive['percent'],{'Children':45.75,'Self':0.63})
        self.assertEqual(sum(s['percent']['Overhead'] for s in d['self'] if s['symbol'].endswith('bondp_poll_jfc')),5.38)

    def test_yield_repeat_direction_does_not_hide_cpu_or_tail_regression(self):
        v=self.result['comparisons']['multi/gather8_to_gather8-rx-yield']
        self.assertEqual(v['metrics']['qps']['ranges'],'overlap_or_missing')
        self.assertTrue(all(r['change_percent']['qps']>0 for r in v['paired_by_repeat']))
        self.assertGreater(v['paired_by_repeat'][0]['change_percent']['client_cpu_us_per_rpc'],0)
        self.assertGreater(v['paired_by_repeat'][2]['change_percent']['max_ms'],0)

    def test_sample_population_differs_from_cohort(self):
        for arm in ('tcp','gather8'):
            r=self.result['groups']['app/multi/'+arm]['sample_RTT_vs_full_cohort']
            self.assertGreater(r['retained_mean_us'],r['full_cohort_mean_us'])
        self.assertAlmostEqual(self.result['groups']['app/multi/tcp']['sample_RTT_vs_full_cohort']['change_percent'],6.4890611,places=6)


if __name__=='__main__':unittest.main()
