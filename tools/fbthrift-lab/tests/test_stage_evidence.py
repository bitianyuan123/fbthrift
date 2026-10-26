import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import stage_evidence as stages


def histogram(count, total):
    return {'count': count, 'sum': total, 'min': 0, 'max': total,
            'buckets': [{'upper_bound': total, 'count': count}]}


def client():
    counts = dict(zip(stages.CLIENT_COUNTS, (8, 7, 4, 1, 1, 1, 1)))
    return {'client_stages': {**counts, 'population': 'retained sampled requests in measurement cohort',
        'stages_ns': {k: histogram(4, n) for k, n in zip(stages.CLIENT_STAGES, (40, 80, 120, 240))}}}


def server():
    return [{'record_type': 'server_stage_sample', 'sample_id': 1, 'completed_tid': 99,
             **dict(zip(stages.SERVER_TIMES, (100, 110, 130, 160, 200))), 'ordered_complete': True},
            {'record_type': 'server_summary', 'stage_samples': {'requested': True, 'capacity': 4096,
             'sampled_calls': 1, 'retained': 1, 'records_dropped': 0,
             'invalid_retained_timestamps': 0, 'complete': True}}]


class StageEvidenceTests(unittest.TestCase):
    def test_sampling_policy_is_emitted_identity_not_inferred_from_legacy_rate(self):
        legacy = client()
        legacy.update(sample_every=1000, samples_dropped=0)
        self.assertEqual(stages.client_summary(legacy)['sample_policy'], {'status': 'not_available'})
        legacy['sample_policy'] = {'name': 'splitmix64_threshold_v1', 'enabled': True,
            'selected_in_cohort': 10, 'retained': 8, 'max_samples_per_worker': 7,
            'seed_scope': 'fixed_base_worker_and_round', 'selection': 'expected 1/N',
            'scope': 'completed measurement-cohort attempts'}
        legacy['samples_dropped'] = 2
        value = stages.client_summary(legacy)['sample_policy']
        self.assertEqual(value['status'], 'valid')  # Aggregate can exceed per-worker cap.
        self.assertEqual(value['selected_in_cohort'], 10)
        self.assertEqual(value['retained'], 8)
        self.assertIn('do not prove representative', value['interpretation'])
        for key, bad_value in (('selected_in_cohort', 11), ('retained', 7), ('enabled', 1)):
            bad = copy.deepcopy(legacy)
            bad['sample_policy'][key] = bad_value
            self.assertEqual(stages.client_summary(bad)['sample_policy']['status'], 'incomplete')
        legacy['sample_policy']['scope'] = 'x' * 10000
        self.assertEqual(len(stages.client_summary(legacy)['sample_policy']['scope']), 240)

    def test_sampling_policy_malformed_values_are_bounded_and_unknown_semantics_unclaimed(self):
        summary = {'sample_every': ['x'] * 10000, 'samples_dropped': 'x' * 10000,
            'sample_policy': {'name': 'future_policy', 'enabled': ['x'] * 10000,
                'selected_in_cohort': ['x'] * 10000, 'retained': 'x' * 10000,
                'max_samples_per_worker': {str(n): n for n in range(1000)}}}
        value = stages.sampling_summary(summary)
        self.assertEqual(value['status'], 'incomplete')
        for key in ('enabled', 'sample_every', 'samples_dropped', 'selected_in_cohort',
                    'retained', 'max_samples_per_worker'):
            self.assertIsNone(value[key])
        self.assertIn('semantics are not validated', value['interpretation'])
        self.assertLess(len(str(value)), 800)

    def test_sampling_policy_disabled_and_absent_stages_do_not_invent_measurements(self):
        summary = {'sample_every': 0, 'samples_dropped': 0,
            'sample_policy': {'name': 'splitmix64_threshold_v1', 'enabled': False,
                'selected_in_cohort': 0, 'retained': 0, 'max_samples_per_worker': 0}}
        value = stages.client_summary(summary)
        self.assertEqual(value['status'], 'not_collected')
        self.assertEqual(value['sample_policy']['status'], 'valid')
        summary['sample_policy']['selected_in_cohort'] = 1
        self.assertEqual(stages.sampling_summary(summary)['status'], 'incomplete')

    def test_channel_timing_preserves_population_and_does_not_claim_network_partition(self):
        summary = client()
        summary['client_channel_timing'] = {'population': 'retained sampled requests',
            **dict(zip(stages.CHANNEL_COUNTS, (7, 4, 1, 1, 1, 2))),
            'stages_ns': {k: histogram(4, n) for k, n in zip(stages.CHANNEL_STAGES, (80, 120, 60))}}
        value = stages.client_summary(summary)['channel_timing']
        self.assertEqual(value['status'], 'valid')
        self.assertEqual(value['counts']['zero_first_frame'], 2)
        self.assertEqual(value['stages']['request_write']['mean_ns'], 20)
        self.assertIn('do not partition RPC RTT', value['scope'])
        self.assertIn('synthesize onWriteSuccess', value['scope'])
        for key, value in (('retained_samples', 8), ('zero_first_frame', 5), ('invalid', True)):
            bad = copy.deepcopy(summary)
            bad['client_channel_timing'][key] = value
            self.assertEqual(stages.channel_summary(bad)['status'], 'incomplete')
        bad = copy.deepcopy(summary)
        bad['client_channel_timing']['stages_ns']['first_response_payload_frame']['sum'] = 140
        self.assertEqual(stages.channel_summary(bad)['status'], 'incomplete')
        self.assertEqual(stages.client_summary(client())['channel_timing']['status'], 'not_available')

    def test_channel_timing_missing_and_zero_are_not_valid_observations(self):
        summary = {'client_channel_timing': {**dict.fromkeys(stages.CHANNEL_COUNTS, 0),
            'stages_ns': {k: histogram(0, 0) for k in stages.CHANNEL_STAGES}}}
        self.assertEqual(stages.channel_summary(summary)['status'], 'no_valid_samples')
        summary['client_channel_timing']['stages_ns'] = None
        self.assertEqual(stages.channel_summary(summary)['status'], 'incomplete')

    def test_client_partition_requires_same_population_counts_and_sums(self):
        good = client()
        value = stages.client_summary(good)
        self.assertEqual(value['status'], 'valid')
        self.assertEqual(value['partition_sum_check']['status'], 'valid')
        self.assertIn('synthesize requestSent', value['semantic_warning'])
        self.assertIn('not send-queue latency', value['semantic_warning'])
        for key in stages.CLIENT_COUNTS:
            bad = copy.deepcopy(good)
            bad['client_stages'][key] += 1
            self.assertEqual(stages.client_summary(bad)['status'], 'incomplete', key)
        for name in stages.CLIENT_STAGES:
            bad = copy.deepcopy(good)
            bad['client_stages']['stages_ns'][name]['sum'] += 10
            self.assertEqual(stages.client_summary(bad)['partition_sum_check']['status'], 'mismatch')
        bad = copy.deepcopy(good)
        bad['client_stages']['valid_samples'] = True
        self.assertEqual(stages.client_summary(bad)['status'], 'incomplete')

    def test_uncollected_zero_valid_and_malformed_are_not_successful_evidence(self):
        self.assertEqual(stages.client_summary({})['status'], 'not_collected')
        for value in (None, [], {'start_to_complete': None}):
            bad = client()
            bad['client_stages']['stages_ns'] = value
            self.assertEqual(stages.client_summary(bad)['status'], 'incomplete')
        zero = {'client_stages': {**{k: 0 for k in stages.CLIENT_COUNTS},
                 'stages_ns': {k: histogram(0, 0) for k in stages.CLIENT_STAGES}}}
        self.assertEqual(stages.client_summary(zero)['status'], 'no_valid_samples')

    def test_server_local_four_stages_partition_one_same_sample(self):
        value = stages.server_summary(server())
        self.assertEqual(value['status'], 'valid')
        means = [value['stages'][k]['mean_ns'] for k in stages.SERVER_STAGES]
        self.assertEqual(means, [10, 20, 30, 40, 100])
        self.assertEqual(sum(means[:4]), means[4])
        self.assertIn('not client request_id', value['scope'])

    def test_reply_ready_preserves_old_stages_and_marks_legacy_missing(self):
        legacy = stages.server_summary(server())
        self.assertEqual(legacy['status'], 'valid')
        split = legacy['process_split']
        self.assertEqual(split['status'], 'missing')
        self.assertEqual(split['counts']['missing'], 1)
        self.assertIsNone(split['stages']['reply_ready_to_process_end']['mean_ns'])
        self.assertIsNone(split['stages']['reply_ready_to_process_end']['sum_ns'])
        self.assertEqual(split['coverage_check'], 'not_available')
        for ready, expected in ((110, (0, 20, 20)), (120, (10, 10, 20)), (130, (20, 0, 20))):
            raw = server()
            raw[0]['reply_ready_ns'] = ready
            raw[1]['stage_samples']['reply_ready'] = dict(valid_samples=1, missing=0, invalid=0, excluded_invalid_base=0)
            value = stages.server_summary(raw)
            self.assertEqual(value['stages'], legacy['stages'])
            split = value['process_split']
            self.assertEqual(split['status'], 'valid')
            self.assertEqual(split['partition_sum_check'], 'valid')
            self.assertEqual([split['stages'][key]['sum_ns'] for key in stages.SERVER_PROCESS_SPLIT], list(expected))
            self.assertIn('not exclusive queue wait', split['scope'])

    def test_reply_ready_invalid_missing_and_subset_coverage_remain_explicit(self):
        for ready in (109, 131, True, None, '120', -1):
            raw = server()
            raw[0]['reply_ready_ns'] = ready
            raw[1]['stage_samples']['reply_ready'] = dict(valid_samples=0, missing=0, invalid=1, excluded_invalid_base=0)
            value = stages.server_summary(raw)
            self.assertEqual(value['status'], 'valid')  # Original four-stage semantics retained.
            self.assertEqual(value['process_split']['status'], 'incomplete')
            self.assertEqual(value['process_split']['counts']['invalid'], 1)
        raw = server()
        raw[0]['reply_ready_ns'] = 0
        raw[1]['stage_samples']['reply_ready'] = dict(valid_samples=0, missing=1, invalid=0, excluded_invalid_base=0)
        self.assertEqual(stages.server_summary(raw)['process_split']['status'], 'missing')
        raw[0]['reply_ready_ns'] = 120
        second = copy.deepcopy(raw[0])
        second.update(sample_id=2, reply_ready_ns=0)
        raw.insert(1, second)
        raw[-1]['stage_samples'].update(sampled_calls=2, retained=2,
            reply_ready=dict(valid_samples=1, missing=1, invalid=0, excluded_invalid_base=0))
        split = stages.server_summary(raw)['process_split']
        self.assertEqual(split['status'], 'incomplete')
        self.assertEqual(split['coverage_check'], 'valid')
        self.assertEqual(split['stages']['process_begin_to_process_end']['count'], 1)
        self.assertEqual(split['stages']['process_begin_to_process_end']['mean_ns'], 20)
        raw[-1]['stage_samples']['reply_ready']['missing'] = 0
        self.assertEqual(stages.server_summary(raw)['process_split']['coverage_check'], 'mismatch')

    def test_server_checks_raw_coverage_not_only_complete_claim(self):
        for key, value in (('requested', False), ('capacity', 0), ('sampled_calls', 2),
                           ('retained', 2), ('records_dropped', 1), ('invalid_retained_timestamps', 1),
                           ('capacity', True)):
            bad = server()
            bad[1]['stage_samples'][key] = value
            self.assertEqual(stages.server_summary(bad)['status'], 'incomplete', key)
        for modify in ('zero_id', 'duplicate', 'unordered', 'raw_missing'):
            bad = server()
            if modify == 'zero_id': bad[0]['sample_id'] = 0
            if modify == 'duplicate': bad.insert(0, copy.deepcopy(bad[0]))
            if modify == 'unordered': bad[0]['read_end_ns'] = 1000
            if modify == 'raw_missing': del bad[0]
            self.assertEqual(stages.server_summary(bad)['status'], 'incomplete', modify)

    def test_write_submission_preserves_original_stages_and_legacy_is_missing(self):
        legacy = stages.server_summary(server())
        split = legacy['write_split']
        self.assertEqual(split['status'], 'missing')
        self.assertEqual(split['counts']['missing'], 1)
        self.assertEqual(split['coverage_check'], 'not_available')
        for value in split['stages'].values():
            self.assertEqual(value['count'], 0)
            for key in ('sum_ns', 'mean_ns', 'p99_ns', 'max_ns'):
                self.assertIsNone(value[key])
        for submitted, expected in ((160, (0, 40, 40)), (180, (20, 20, 40)), (200, (40, 0, 40))):
            raw = server()
            raw[0]['write_submitted_ns'] = submitted
            raw[1]['stage_samples']['write_submitted'] = dict(
                valid_samples=1, missing=0, invalid=0, excluded_invalid_base=0)
            value = stages.server_summary(raw)
            self.assertEqual(value['stages'], legacy['stages'])
            self.assertEqual(value['process_split'], legacy['process_split'])
            split = value['write_split']
            self.assertEqual(split['status'], 'valid')
            self.assertEqual(split['partition_sum_check'], 'valid')
            self.assertEqual([split['stages'][k]['sum_ns'] for k in stages.SERVER_WRITE_SPLIT], list(expected))
            self.assertIn('not pure device or network time', split['scope'])
            self.assertIn('FD-split', split['scope'])

    def test_write_submission_invalid_missing_and_coverage_are_not_zero_time(self):
        for submitted in (159, 201, True, None, '180', -1):
            raw = server()
            raw[0]['write_submitted_ns'] = submitted
            raw[1]['stage_samples']['write_submitted'] = dict(
                valid_samples=0, missing=0, invalid=1, excluded_invalid_base=0)
            value = stages.server_summary(raw)
            self.assertEqual(value['status'], 'valid')
            self.assertEqual(value['write_split']['status'], 'incomplete')
            self.assertEqual(value['write_split']['counts']['invalid'], 1)
        raw = server()
        raw[0]['write_submitted_ns'] = 0
        raw[1]['stage_samples']['write_submitted'] = dict(
            valid_samples=0, missing=1, invalid=0, excluded_invalid_base=0)
        self.assertEqual(stages.server_summary(raw)['write_split']['status'], 'missing')
        raw[0]['write_submitted_ns'] = 180
        raw[-1]['stage_samples']['write_submitted'].update(valid_samples=1, missing=0)
        second = copy.deepcopy(raw[0])
        second.update(sample_id=2, write_submitted_ns=0)
        raw.insert(1, second)
        raw[-1]['stage_samples'].update(sampled_calls=2, retained=2)
        raw[-1]['stage_samples']['write_submitted']['missing'] = 1
        split = stages.server_summary(raw)['write_split']
        self.assertEqual(split['status'], 'incomplete')
        self.assertEqual(split['coverage_check'], 'valid')
        self.assertEqual(split['stages']['write_begin_to_write_end']['count'], 1)
        raw[-1]['stage_samples']['write_submitted']['missing'] = 0
        self.assertEqual(stages.server_summary(raw)['write_split']['coverage_check'], 'mismatch')
        raw[-1]['stage_samples']['write_submitted']['valid_samples'] = True
        self.assertEqual(stages.server_summary(raw)['write_split']['coverage_check'], 'mismatch')

    def test_server_split_subsets_are_independent_and_invalid_base_is_excluded(self):
        raw = server()
        raw[0]['reply_ready_ns'] = 120
        second = copy.deepcopy(raw[0])
        second.update(sample_id=2, reply_ready_ns=0, write_submitted_ns=180)
        invalid = copy.deepcopy(second)
        invalid.update(sample_id=3, read_end_ns=1000)
        raw[1:1] = [second, invalid]
        raw[-1]['stage_samples'].update(sampled_calls=3, retained=3,
            invalid_retained_timestamps=1, complete=False)
        for key in ('reply_ready', 'write_submitted'):
            raw[-1]['stage_samples'][key] = dict(
                valid_samples=1, missing=1, invalid=0, excluded_invalid_base=1)
        value = stages.server_summary(raw)
        self.assertEqual(value['status'], 'incomplete')
        for key in ('process_split', 'write_split'):
            split = value[key]
            self.assertEqual(split['status'], 'incomplete')
            self.assertEqual(split['coverage_check'], 'valid')
            self.assertEqual(split['counts']['excluded_invalid_base'], 1)
            self.assertEqual(split['counts']['valid_samples'], 1)
            self.assertEqual(split['partition_sum_check'], 'valid')

    def test_control_not_requested_is_distinct_from_requested_but_missing(self):
        self.assertEqual(stages.server_summary([])['status'], 'not_collected')
        self.assertEqual(stages.server_summary([{'record_type': 'server_summary',
            'stage_samples': {'requested': False}}])['status'], 'not_requested')
        self.assertEqual(stages.server_summary([server()[1]])['status'], 'incomplete')


if __name__ == '__main__':
    unittest.main()
