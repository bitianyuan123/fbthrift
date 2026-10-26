#!/usr/bin/env python3
"""Evidence-integrity and denominator regressions, using the real P transcript."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location('p_results_analysis', HERE / 'analyze.py')
p = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(p)


class ResultsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = p.SOURCE.read_text()
        cls.evidence = p.analyze()

    def changed(self, predicate, change):
        lines = self.text.splitlines()
        for i, line in enumerate(lines):
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if predicate(record):
                change(record)
                lines[i] = json.dumps(record)
                break
        else:
            self.fail('test fixture target missing')
        with tempfile.TemporaryDirectory(dir=HERE) as directory:
            path = Path(directory) / 'terminal.txt'
            path.write_text('\n'.join(lines) + '\n')
            return p.analyze(path)

    def test_population_preserves_missing_three(self):
        checks = self.evidence['checks']
        self.assertEqual(checks['P0_saved_completed_runs'], 30)
        self.assertEqual(checks['P0_printed_metric_runs'], 27)
        self.assertEqual(checks['P0_missing_metric_conditions'], [
            {'point': 'multi', 'arm': 'timer', 'repeats': [0, 1, 2]}])
        self.assertNotIn('control/multi/timer', self.evidence['groups'])
        self.assertEqual(checks['all_printed_metric_runs'], 41)
        self.assertEqual(checks['new_process_pair_runs_reported'], 79)

    def test_mechanism_and_gain_are_both_present(self):
        evidence = self.evidence
        result = evidence['comparisons']['multi_gather1_to_8']['metrics']
        self.assertAlmostEqual(result['qps']['change_percent'], 49.17523911272524)
        self.assertEqual(result['qps']['range_separation'], 'after_above_before')
        self.assertAlmostEqual(result['client_total_us_per_rpc']['change_percent'], -30.408646870032218)
        for run in evidence['groups']['gather/multi/gather8']['runs']:
            for role in p.ROLES:
                self.assertGreater(run['transport'][role]['batching_counters']['gathered_send_wrs'], 400000)
        for run in evidence['groups']['gather/small/gather8']['runs']:
            self.assertEqual(run['transport']['client']['batching_counters']['gathered_send_wrs'], 1)
            self.assertEqual(run['transport']['server']['batching_counters']['gathered_send_wrs'], 0)

    def test_app_semantics_not_mislabelled_network(self):
        for arm, n in [('tcp', 2514), ('shared', 1825)]:
            stage = self.evidence['groups']['app/multi/' + arm]['runs'][0]['application_stages']
            check = stage['independent_recalculation']['client'][0]
            self.assertEqual(check['same_sample_count'], n)
            self.assertLess(check['request_sent_to_reply_mean_ns'], 50)
            self.assertGreater(check['start_to_request_sent_fraction'], .999)
            self.assertIn('response-delivery', check['interpretation'])
        self.assertNotIn('app/multi/gather8', self.evidence['groups'])

    def test_qps_denominator_tamper_rejected(self):
        with self.assertRaisesRegex(ValueError, 'QPS denominator'):
            self.changed(lambda r: r.get('event') == 'run',
                         lambda r: r['windows'][0]['rpc'].__setitem__(3, 42))

    def test_cpu_partition_tamper_rejected(self):
        with self.assertRaisesRegex(ValueError, 'CPU partition'):
            self.changed(lambda r: r.get('event') == 'run',
                         lambda r: r['windows'][0]['cpu'].__setitem__(2, 42))

    def test_identity_tamper_rejected(self):
        with self.assertRaisesRegex(ValueError, 'identity (differs|redefinition)'):
            self.changed(lambda r: r.get('event') == 'identity',
                         lambda r: r['value']['binaries'][0].__setitem__('sha256', '0' * 64))

    def test_post_histogram_population_tamper_rejected(self):
        with self.assertRaisesRegex(ValueError, 'histogram population'):
            self.changed(lambda r: r.get('event') == 'run' and 'batching' in r.get('transport', {}).get('client', {}),
                lambda r: r['transport']['client']['batching']['accepted_post_wrs_histogram']['sum'].__setitem__(0, 0))

    def test_stage_sum_tamper_rejected(self):
        with self.assertRaisesRegex(ValueError, 'client stage sums differ'):
            self.changed(lambda r: r.get('event') == 'run' and 'application_stages' in r,
                lambda r: r['application_stages']['client'][0]['stages']['request_sent_to_reply_received'].__setitem__('sum_ns', 0))

    def test_server_stage_coverage_tamper_rejected(self):
        with self.assertRaisesRegex(ValueError, 'server stage population'):
            self.changed(lambda r: r.get('event') == 'run' and 'application_stages' in r,
                lambda r: r['application_stages']['server_local']['coverage'][0].__setitem__('records_dropped', 1))

    def test_repeated_run_id_rejected(self):
        ids = [r['run_id'] for r in self.evidence['groups']['control/small/busy']['runs']]
        with self.assertRaisesRegex(ValueError, 'duplicate run identity'):
            self.changed(lambda r: r.get('event') == 'run' and r['run_id'] == ids[1],
                         lambda r: r.__setitem__('run_id', ids[0]))

    def test_ratio_summary_does_not_divide_lifetime_counts_by_rpc(self):
        run = self.evidence['groups']['gather/multi/gather8']['runs'][0]
        for role in p.ROLES:
            detail = run['transport'][role]
            counters = detail['batching_counters']
            self.assertEqual(detail['ratios']['accepted_WR_per_post'],
                             counters['accepted_batch_wrs'] / counters['accepted_batch_posts'])
            self.assertNotIn('send_cqe_per_rpc', detail['ratios'])
            self.assertNotIn('post_per_rpc', detail['ratios'])

    def test_malformed_json_is_not_silently_dropped(self):
        with self.assertRaisesRegex(ValueError, 'malformed JSON'):
            p.decode('{"event":"run",\n')


if __name__ == '__main__':
    unittest.main()
