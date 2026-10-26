import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


SPEC = importlib.util.spec_from_file_location(
    'baseline_v1', Path(__file__).resolve().parents[1] / 'baseline_v1.py')
b = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(b)


class BaselineV1Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.l = b.load_analyzer(b.ANALYZERS[0], 'test_baseline_v1_l')
        cls.batch = b.read_batch(cls.l)
        cls.result = b.build()

    def edited(self, event, predicate=lambda row: True):
        batch = copy.deepcopy(self.batch)
        row = next(row for _, row in batch if row['event'] == event and predicate(row))
        return batch, row

    def test_frozen_artifact_reproduces_and_keeps_all_measured_rows(self):
        b.check_artifact(self.result)
        self.assertEqual(self.result['status'], 'frozen_measured_reference')
        self.assertEqual(len(self.result['runs']), 48)
        self.assertEqual(len({r['run_id'] for r in self.result['runs']}), 48)
        self.assertEqual(len(self.result['conditions']), 16)
        for condition in self.result['conditions']:
            self.assertEqual(len(condition['run_ids']), 3)
            for metric in condition['metrics'].values():
                self.assertEqual((metric['n'], metric['missing']), (3, 0))
                self.assertEqual(len(metric['values']), 3)

    def test_unfavorable_small_packet_comparison_is_retained(self):
        condition = next(c for c in self.result['conditions']
                         if c['parameters']['transport'] == 'urma'
                         and c['parameters']['transfer_mode'] == 'send'
                         and c['parameters']['inflight'] == 64)
        comparison = next(c for c in self.result['same_batch_tcp_comparison']
                          if c['condition'] == condition['c'])
        self.assertLess(comparison['metrics']['qps']['urma_over_tcp'], 0.5)
        self.assertGreater(comparison['metrics']['mean_us']['urma_over_tcp'], 2)
        self.assertEqual(len(self.result['same_batch_tcp_comparison']), 12)
        self.assertIsNone(self.result['acceptance']['performance_thresholds'])

    def test_reference_is_old_measured_binary_not_new_checkout(self):
        ids = self.result['identities']
        for role in b.BINARY_SHA256:
            self.assertEqual(ids[role]['value']['binaries'][0]['sha256'], b.BINARY_SHA256[role])
        self.assertEqual(ids['server']['value']['repositories'][0]['head'],
                         '26f85d7eeee3a2a40648ed526c7dccf0aebcb617')
        self.assertEqual(ids['client']['value']['repositories'], [])
        tuned = self.result['separate_attachments']['K_functional_and_shared_timer']
        self.assertEqual(len(tuned['run_ids']), 6)
        self.assertFalse(set(tuned['run_ids']) & {r['run_id'] for r in self.result['runs']})

    def test_resource_offsets_and_actual_memory_preserved(self):
        self.assertTrue(all(r['window']['time']['end_offset_ns'] is not None
                            for r in self.result['runs']))
        for c in self.result['conditions']:
            if c['parameters']['transport'] != 'urma':
                continue
            for role in ('client', 'server'):
                self.assertTrue(all(v['memory_mode'] == 'hugetlb' for v in c['actual_memory'][role]))
                self.assertIn('registration_calls', c['transport_summary'][role]['counters'])
        self.assertTrue(all(c['client']['flags']['urma_shared_poll_timer'] is None
                            for c in self.result['contracts']))

    def test_raw_source_tampering_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / b.INITIAL
            path.parent.mkdir(parents=True)
            path.write_bytes((b.ROOT / b.INITIAL).read_bytes() + b'changed')
            with self.assertRaisesRegex(ValueError, 'pinned source changed'):
                b.verify_sources(root)

    def test_saved_artifact_tampering_rejected(self):
        changed = copy.deepcopy(self.result)
        changed['conditions'][0]['metrics']['qps']['median'] += 1
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / 'baseline.json'
            output.write_text(b.serialized(changed))
            with self.assertRaisesRegex(ValueError, 'differs from recomputation'):
                b.check_artifact(self.result, output)

    def test_missing_run_rejected(self):
        batch, row = self.edited('run')
        batch = [(line, value) for line, value in batch if value is not row]
        with self.assertRaisesRegex(ValueError, '16 conditions and 48'):
            b.validate_batch(batch, self.l)

    def test_duplicate_run_rejected(self):
        batch, row = self.edited('run')
        batch.append((9999, copy.deepcopy(row)))
        with self.assertRaisesRegex(ValueError, 'duplicate baseline record'):
            b.validate_batch(batch, self.l)

    def test_duplicate_repeat_rejected(self):
        batch, row = self.edited('run', lambda r: r['repeat_index'] == 1)
        row['repeat_index'] = 0
        with self.assertRaisesRegex(ValueError, 'duplicate repeat'):
            b.validate_batch(batch, self.l)

    def test_profiled_condition_cannot_enter_baseline(self):
        for field, value in [('layer', 'perf-record'), ('profile', {'mode': 'perf-record'})]:
            with self.subTest(field=field):
                batch, row = self.edited('condition')
                row['measurement_profile'][field] = value
                with self.assertRaisesRegex(ValueError, 'mixed profiling layer'):
                    b.validate_batch(batch, self.l)

    def test_profiled_run_path_cannot_enter_baseline(self):
        batch, row = self.edited('run')
        row['source'] = 'results/focus-diagnostic-perf-record/' + row['run_id']
        with self.assertRaisesRegex(ValueError, 'another profiling layer'):
            b.validate_batch(batch, self.l)

    def test_application_samples_cannot_enter_baseline(self):
        batch, row = self.edited('condition')
        row['measurement_profile']['application']['server']['profile_every'] = 100
        with self.assertRaisesRegex(ValueError, 'application profiling enabled'):
            b.validate_batch(batch, self.l)

    def test_mixed_collector_contract_rejected(self):
        batch, row = self.edited('condition', lambda r: r['c'] == 1)
        row['measurement_profile']['collector']['interval_ms'] = 10
        with self.assertRaisesRegex(ValueError, 'mixed measurement profiles'):
            b.validate_batch(batch, self.l)

    def test_changed_poll_flags_rejected(self):
        batch, row = self.edited('contract')
        columns = next(v['columns'] for _, v in batch if v['event'] == 'scope')
        row['client']['flags'][columns['contract_flags'].index('urma_idle_poll_max_ns')] = '10000'
        with self.assertRaisesRegex(ValueError, 'polling or IO thread flags changed'):
            b.validate_batch(batch, self.l)

    def test_invalid_identity_rejected(self):
        batch, row = self.edited('identity')
        row['value']['binaries'][0]['sha256'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'identity hash differs'):
            b.validate_batch(batch, self.l)

    def test_nonzero_business_error_rejected(self):
        batch, row = self.edited('run')
        columns = next(v['columns'] for _, v in batch if v['event'] == 'scope')
        row['windows'][0]['rpc'][columns['rpc'].index('error')] = 1
        with self.assertRaisesRegex(ValueError, 'nonzero business errors'):
            b.validate_batch(batch, self.l)

    def test_mismatched_summary_rejected(self):
        batch, row = self.edited('summary')
        row['v'][0][0] += 1
        with self.assertRaisesRegex(ValueError, 'summary differs'):
            b.validate_batch(batch, self.l)

    def test_truncated_counter_coverage_rejected(self):
        batch, row = self.edited('run', lambda r: 'n' in r['transport']['client'])
        row['transport']['client']['n'][0] = 0
        with self.assertRaisesRegex(ValueError, 'incomplete transport counter coverage'):
            b.validate_batch(batch, self.l)

    def test_new_target_runs_not_created(self):
        self.assertTrue(all(item['sha256'] == b.PINNED[item['path']]
                            for item in self.result['provenance']['inputs']))
        self.assertEqual(self.result['acceptance']['unique_control_runs'], 48)
        self.assertIn('No target execution', self.result['provenance']['method'])


if __name__ == '__main__':
    unittest.main()
