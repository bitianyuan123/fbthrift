#!/usr/bin/env python3
"""Regression checks against real Q evidence, not a fabricated workload."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

HERE=Path(__file__).resolve().parent
SPEC=importlib.util.spec_from_file_location('q_evidence',HERE/'analyze.py')
q=importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(q)


class EvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text=q.SOURCE.read_text()
        cls.result=q.analyze()

    def changed(self,predicate,change):
        lines=self.text.splitlines()
        for i,line in enumerate(lines):
            try:r=json.loads(line)
            except ValueError:continue
            if predicate(r):
                change(r)
                lines[i]=json.dumps(r)
                break
        else:self.fail('fixture target missing')
        with tempfile.TemporaryDirectory(dir=HERE) as folder:
            path=Path(folder)/'terminal.txt'
            path.write_text('\n'.join(lines)+'\n')
            return q.analyze(path)

    def test_old_readout_is_not_new_execution(self):
        checks=self.result['checks']
        self.assertEqual(checks['new_process_pairs'],2)
        self.assertEqual(checks['old_control_metrics_now_complete'],30)
        self.assertEqual(checks['old_control_and_gather_cpu_pairs'],42)
        self.assertEqual(checks['record_roles'],4)
        self.assertEqual(checks['profile_samples'],3930)

    def test_completed_tail_numerics(self):
        tail=self.result['control_tail']
        self.assertEqual([r['repeat_index'] for r in tail['runs']],[0,1,2])
        self.assertAlmostEqual(tail['summary']['qps']['median'],74984.53333333334)
        self.assertAlmostEqual(tail['summary']['client_cpu_us_per_rpc']['median'],5.121344217836887)
        self.assertNotEqual(tail['runs'][0]['rpc']['success'],tail['runs'][0]['rpc']['latency_count'])

    def test_page_is_not_arena_capacity(self):
        for name,entry in self.result['arena_capacity_correction']['conditions'].items():
            small='/small/' in name
            for role in q.ROLES:
                p=entry['roles'][role]
                self.assertEqual(p['total_connection_arena_mapped_bytes'],2097152 if small else 16777216)
                self.assertTrue(all(x['hugepage_bytes']==2097152 for x in p['actual_profiles']))
                self.assertTrue(all(x['arena_mapped_bytes']==(2097152 if small else 4194304) for x in p['actual_profiles']))

    def test_server_cpu_not_normalized_by_remote_success(self):
        for group in self.result['process_cpu'].values():
            for run in group['runs']:
                bound=run['roles']['server']['client_clock_cpu_bounds']
                self.assertEqual(bound['status'],'not_computed')
                self.assertIsNone(bound['cpu_seconds_per_successful_rpc_lower'])
                self.assertIsNone(bound['success_denominator'])

    def test_record_ratio_and_low_sample_coverage(self):
        comp=self.result['comparisons']['record_tcp_to_gather8']['metrics']
        self.assertAlmostEqual(comp['client_cpu_us_per_rpc']['change_percent'],93.78152163940567)
        samples={run['parameters']['transport']:run['profile']['roles']['client']['decode']['thread_coverage']['sample_count']
                 for run in self.result['new_record']}
        self.assertEqual(samples,{'tcp':369,'urma':803})
        self.assertEqual(self.result['checks']['thread_rows_omitted_in_old_app'],21)

    def test_cpu_denominator_tamper_rejected(self):
        with self.assertRaisesRegex(ValueError,'resource denominator'):
            self.changed(lambda r:r.get('event')=='resource',lambda r:r['v'].__setitem__(5,0))

    def test_process_average_tamper_rejected(self):
        with self.assertRaisesRegex(ValueError,'proc average cores'):
            self.changed(lambda r:r.get('event')=='proc',lambda r:r['v'].__setitem__(2,0))

    def test_wrong_server_clock_attribution_rejected(self):
        with self.assertRaisesRegex(ValueError,'server clock-domain'):
            self.changed(lambda r:r.get('event')=='cpu_bounds' and r['side']=='server',
                         lambda r:r['v'].__setitem__(1,'bounded'))

    def test_old_supplement_metric_mutation_rejected(self):
        with self.assertRaisesRegex(ValueError,'system QPS denominator'):
            self.changed(lambda r:r.get('event')=='rpc',lambda r:r['v'].__setitem__(4,0))

    def test_binary_change_rejected(self):
        with self.assertRaisesRegex(ValueError,'identity changed'):
            self.changed(lambda r:r.get('event')=='identity',
                         lambda r:r['value']['binaries'][0].__setitem__('sha256','f'*64))

    def test_incomplete_decode_rejected(self):
        with self.assertRaisesRegex(ValueError,'decode coverage incomplete'):
            self.changed(lambda r:r.get('event')=='profile_decode',
                         lambda r:r['thread_coverage'].__setitem__('inventory_complete',False))

    def test_inclusive_and_self_columns_cannot_swap(self):
        with self.assertRaisesRegex(ValueError,'self/children column confusion'):
            self.changed(lambda r:r.get('event')=='perf_symbols' and r['report']=='self',
                         lambda r:r['rows'][0].__setitem__(2,{'Children':r['rows'][0][2]['Overhead']}))

    def test_omitted_symbols_not_claimed_printed(self):
        with self.assertRaisesRegex(ValueError,'printed symbol population'):
            self.changed(lambda r:r.get('event')=='perf_thread',lambda r:r.__setitem__('omitted_symbols',0))


if __name__=='__main__':
    unittest.main()
