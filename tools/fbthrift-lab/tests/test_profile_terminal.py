#!/usr/bin/env python3
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import profile_terminal as terminal


SELF = """# Total Lost Samples: 3
# Samples: 20  of event 'cpu-clock'
# Overhead\tSamples\tPid:Command\tShared Object\tSymbol
10.00%\t2\t101:ThriftIO0\tserver\t[.] folly::EventBase::loopMain(int)
25.00%\t5\t101:ThriftIO0\tlibc.so\t[.] 0x00001234
15.00%\t3\t102:ThriftSrv.N0\tserver\t[.] serialize_request()
"""
CHILDREN = """# Total Lost Samples: 3
# Samples: 20  of event 'cpu-clock'
# Children\tSelf\tSamples\tPid:Command\tShared Object\tSymbol
60.00%\t10.00%\t2\t101:ThriftIO0\tserver\t[.] folly::EventBase::loopMain(int)
40.00%\t15.00%\t3\t102:ThriftSrv.N0\tserver\t[.] serialize_request()
"""
SYSCALLS = """Attaching 3 probes...
target_pid=100
@owned[101]: 1
@calls[101, 202]: 9
@errors[101, 202]: 2
@wall_us[101, 202]:
[0] 3 |@@@|
[2, 4) 4 |@@@@|
[1K, 2K) 2 |@@|
@calls[101, 999999]: 1
@wall_us[101, 999999]:
[1] 1 |@|
"""
OFFCPU = """target_pid=100
runqueue_attribution=enabled preempt_mask=256
@offcpu_us[101, 1]:
[4, 8) 2 |@@|
@runqueue_us[101]:
[0] 1 |@|
[8, 16) 0 | |
"""


class ProfileTerminalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_default_cost_totals_do_not_filter_unmatched_leaf_rows(self):
        parsed = terminal.parse_perf(SELF + "1.00%\t1\t101:ThriftIO0\tlibc.so\t[.] malloc\n", 'self')
        result = terminal.self_totals(parsed, {'status': 'read', 'truncated': False})
        self.assertEqual(result['symbol_group_selection'], 'default_cost_groups_without_row_filtering')
        self.assertEqual(result['rows_read'], 4)
        self.assertEqual(result['reported_self_percent_sum'], 51)
        self.assertEqual(next(g for g in result['symbol_groups'] if g['contains'] == 'malloc')['self_percent'], 1)
        self.assertEqual(result['symbol_union']['self_percent'], 1)
        self.assertEqual(result['unresolved_addresses']['self_percent'], 25)

    def add_run(self, ident='0000-case', mode='perf-record', parent=None):
        directory = (parent or self.root) / ident
        directory.mkdir(parents=True)
        value = {'run_id': ident, 'repeat_index': 2, 'status': 'failed',
                 'workload_status': 'completed', 'parameters': {
                     'transport': 'urma', 'transfer_mode': 'send', 'method': 'serialize_cpu',
                     'payload_bytes': 65536, 'inflight': 4, 'connections': 1},
                 'effective_plan': {'profile': {'mode': mode}},
                 'profiles': {role: {'status': 'valid_tool_exit', 'returncode': 0}
                              for role in ('server', 'client')}}
        (directory / 'run.json').write_text(json.dumps(value))
        for role in ('server', 'client'):
            out = directory / role
            out.mkdir()
            (out / (role + '_profiler.stderr')).write_text('tool diagnostic\n')
            if mode == 'perf-record':
                (out / (role + '.perf-record.data')).write_bytes(b'raw-preserved')
                (out / (role + '.perf-record.self.txt')).write_text(SELF)
                (out / (role + '.perf-record.children.txt')).write_text(CHILDREN)
                (out / (role + '.perf-record.decode.json')).write_text(json.dumps({
                    'status': 'valid', 'detail': 'summary', 'inline': False,
                    'representation': {'callchains': 'raw_only'},
                    'thread_coverage': {'status': 'valid', 'sample_count': 20,
                                        'sampled_tids': [101, 102], 'reported_tids': [101, 102]},
                    'symbol_quality': {'status': 'not_assessed'}}))
            else:
                (out / (role + '.' + mode + '.txt')).write_text(
                    SYSCALLS if mode == 'bpf-syscalls' else OFFCPU)
        return directory

    def report(self, directory=None, mode='perf-record', **kwargs):
        lines = []
        code = terminal.print_report(directory or self.root, mode, output=lines.append, **kwargs)
        text = '\n'.join(lines) + '\n'
        return code, [json.loads(line) for line in lines], text

    def test_symbol_filter_preserves_original_percent_and_unfiltered_tid_rank(self):
        self.add_run()
        code, rows, _ = self.report(symbol_contains=['serialize_request'], thread_limit=1)
        self.assertEqual(code, 0)
        selections = [r for r in rows if r['event'] == 'profile_thread_selection']
        self.assertTrue(all(r['tids'] == [101] for r in selections))
        self.assertFalse(any(r['event'] == 'perf_symbol' for r in rows))
        filtered = [r for r in rows if r['event'] == 'perf_thread']
        self.assertTrue(all(r['symbol_filter']['matched_rows'] == 0 for r in filtered))
        self.assertIn('does not establish zero cost', filtered[0]['symbol_filter']['scope'])
        code, rows, _ = self.report(symbol_contains=['serialize_request'], thread_limit=2)
        symbols = [r for r in rows if r['event'] == 'perf_symbol']
        self.assertEqual(len(symbols), 4)
        self.assertTrue(all(r['tid'] == 102 for r in symbols))
        self.assertTrue(all(r['percent_by_original_column'] ==
            ({'Overhead': 15.0} if r['report'] == 'self' else {'Children': 40.0, 'Self': 15.0}) for r in symbols))

    def test_self_totals_include_unprinted_tids_and_do_not_double_count_filters(self):
        self.add_run()
        _, rows, _ = self.report(symbol_contains=['serialize', 'request'], thread_limit=1, top=1)
        totals = [r for r in rows if r['event'] == 'perf_self_totals']
        self.assertEqual(len(totals), 2)
        for r in totals:
            self.assertEqual(r['status'], 'observed_rows')
            self.assertEqual(r['reported_self_percent_sum'], 50)
            self.assertEqual(r['samples_column_sum'], 10)
            self.assertEqual([g['self_percent'] for g in r['symbol_groups']], [15, 15])
            self.assertEqual(r['symbol_union']['self_percent'], 15)
            self.assertEqual(r['unresolved_addresses']['self_percent'], 25)
            self.assertEqual(sum(d['self_percent'] for d in r['dsos']), 50)
        self.assertFalse(any(r['event'] == 'perf_symbol' for r in rows))

    def test_self_totals_keep_partial_unknown_and_multiple_event_boundaries(self):
        parsed = terminal.parse_perf(SELF, 'self')
        partial = terminal.self_totals(parsed, {'status': 'read', 'truncated': True}, ['absent'])
        self.assertEqual(partial['status'], 'partial_rows')
        self.assertFalse(partial['source_complete'])
        self.assertEqual(partial['reported_self_percent_sum'], 50)
        self.assertEqual(partial['symbol_union']['self_percent'], 0)
        self.assertIn('does not prove zero', partial['scope'])
        for text in (SELF.replace("# Samples: 20  of event 'cpu-clock'\n", ''),
                     SELF + SELF.replace("'cpu-clock'", "'cycles'"), SELF + SELF, ''):
            result = terminal.self_totals(terminal.parse_perf(text, 'self'), {'status': 'read'})
            self.assertEqual(result['status'], 'unavailable')
            self.assertIsNone(result['reported_self_percent_sum'])
        same_name_sections = terminal.parse_perf(SELF + SELF, 'self')
        self.assertEqual(same_name_sections['metadata']['event_sections'], 2)
        self.assertEqual(same_name_sections['metadata']['events'], ['cpu-clock'])
        self.assertEqual(same_name_sections['rows'], [])

    def test_self_totals_bound_dsos_and_never_merge_truncated_dso_names(self):
        text = SELF + ''.join(f'1.00%\t1\t103:worker\tlib{i}\t[.] item{i}\n' for i in range(20))
        text += '2.00%\t2\t103:worker\t' + 'x' * 200 + '\t[.] item_long\n'
        result = terminal.self_totals(terminal.parse_perf(text, 'self'), {'status': 'read'})
        self.assertEqual(len(result['dsos']), 12)
        self.assertEqual(result['omitted_dsos'], 10)
        self.assertEqual(result['ungrouped_truncated_dso']['self_percent'], 2)
        self.assertEqual(result['reported_self_percent_sum'], 72)
        self.assertEqual(sum(d['self_percent'] for d in result['dsos']) +
                         result['omitted_dso_self_percent'] + result['ungrouped_truncated_dso']['self_percent'], 72)

    def test_symbol_filter_matches_full_name_before_truncation_and_is_literal(self):
        self.add_run()
        _, rows, _ = self.report(symbol_contains=['loopMain(int)', 'serialize_request'],
                                  symbol_chars=8, compact=True)
        symbols = [r for r in rows if r['event'] == 'perf_symbols']
        self.assertEqual(len(symbols), 8)
        self.assertTrue(all(row[7] for r in symbols for row in r['rows']))
        _, rows, _ = self.report(symbol_contains=['.*'])
        self.assertFalse(any(r['event'] == 'perf_symbol' for r in rows))

    def test_symbol_filter_counts_all_omissions_and_keeps_input_unchanged(self):
        self.add_run()
        before = {str(p): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        _, rows, _ = self.report(symbol_contains=['[.]'], top=1)
        io = next(r for r in rows if r['event'] == 'perf_thread' and r['tid'] == 101 and r['report'] == 'self')
        self.assertEqual(io['symbol_rows_read'], 2)
        self.assertEqual(io['omitted_symbols'], 1)
        self.assertEqual(io['symbol_filter']['matched_rows_not_printed'], 1)
        self.assertEqual(before, {str(p): p.read_bytes() for p in self.root.rglob('*') if p.is_file()})

    def test_symbol_filter_rejects_invalid_configuration(self):
        for value in ('not-a-list', [''], ['a' * 161], ['a'] * 17, [None]):
            with self.assertRaises(ValueError):
                self.report(symbol_contains=value)
        with self.assertRaises(ValueError):
            self.report(mode='bpf-syscalls', symbol_contains=['poll'])

    def test_capture_failure_keeps_validation_reason_and_bounded_start_error(self):
        directory = self.add_run(mode='bpf-syscalls')
        path = directory / 'run.json'
        record = json.loads(path.read_text())
        record['profiles']['client'] = {
            'status': 'not_started', 'start_error': 'x' * 900,
            'capture_validation': {'status': 'incomplete', 'reason': 'not_installed',
                                   'scope': 'requested endpoint'}}
        path.write_text(json.dumps(record))
        _, rows, _ = self.report(mode='bpf-syscalls')
        capture = next(r for r in rows if r['event'] == 'profile_capture' and r['role'] == 'client')
        self.assertEqual(capture['capture_validation']['reason'], 'not_installed')
        self.assertEqual(capture['capture_validation']['status'], 'incomplete')
        self.assertEqual(len(capture['start_error']), 512)
        self.assertEqual(capture['start_error_omitted_chars'], 388)

    def test_actual_tab_columns_samples_lost_and_distinct_self_cumulative(self):
        parsed = terminal.parse_perf(SELF, 'self')
        self.assertEqual(parsed['status'], 'parsed')
        self.assertEqual(parsed['metadata'], {'lost_samples_as_reported': 3,
                                             'samples_as_reported': '20', 'event': 'cpu-clock'})
        self.assertEqual(parsed['rows'][1]['percent_by_original_column'], {'Overhead': 25})
        self.assertTrue(parsed['rows'][1]['unresolved_address'])
        parsed = terminal.parse_perf(CHILDREN, 'children')
        self.assertEqual(parsed['rows'][0]['percent_by_original_column'], {'Children': 60, 'Self': 10})

    def test_actual_command_pid_variant_and_legacy_tree_rows(self):
        text = SELF.replace('Pid:Command', 'Command:Pid').replace('101:ThriftIO0', 'ThriftIO0:101').replace(
            '102:ThriftSrv.N0', 'ThriftSrv.N0:102') + '            |--legacy callgraph drawing\n'
        parsed = terminal.parse_perf(text, 'self')
        self.assertEqual(parsed['status'], 'parsed')
        self.assertEqual(parsed['rows'][0]['tid'], 101)
        self.assertEqual(parsed['ignored_non_table_lines'], 1)

    def test_unsupported_and_malformed_perf_does_not_become_zero(self):
        self.assertEqual(terminal.parse_perf('unknown format\n', 'self')['status'], 'unsupported')
        parsed = terminal.parse_perf(SELF + '99%\tbad\t101:worker\tserver\t[.] broken\n', 'self')
        self.assertEqual(parsed['status'], 'partial_unsupported')
        self.assertEqual(parsed['invalid_rows'], 1)
        mixed = terminal.parse_perf(SELF + SELF.replace("'cpu-clock'", "'cycles'"), 'self')
        self.assertEqual(mixed['status'], 'unsupported_multiple_events')
        self.assertEqual(mixed['rows'], [])

    def test_syscalls_keep_numeric_id_count_errors_and_original_microsecond_buckets(self):
        data = terminal.parse_bpf(SYSCALLS, 'bpf-syscalls')
        self.assertEqual(data['status'], 'parsed')
        first, second = data['rows']
        self.assertEqual((first['tid'], first['syscall_id'], first['calls'], first['errors']), (101, 202, 9, 2))
        self.assertEqual(first['histograms']['wall_us'][-1], {'bucket': '[1K, 2K)', 'count': 2, 'unit': 'us'})
        self.assertEqual(second['syscall_id'], 999999)
        self.assertNotIn('errors', second)
        self.assertIn('not_collected', data['total_duration_ns'])
        self.assertNotIn('futex', json.dumps(data))

    def test_offcpu_keeps_raw_state_and_runqueue_as_separate_maps(self):
        data = terminal.parse_bpf(OFFCPU, 'bpf-offcpu')
        self.assertEqual(data['metadata']['runqueue_attribution'], 'enabled')
        self.assertEqual(data['rows'][0]['raw_prev_state'], 1)
        self.assertEqual([row['kind'] for row in data['rows']], ['offcpu_us', 'runqueue_us'])
        self.assertEqual(data['rows'][1]['histograms']['runqueue_us'][1]['count'], 0)

    def test_empty_bookkeeping_invalid_duplicate_and_unknown_bpf_formats(self):
        for text in ('', '@owned[101]: 1\n', '@errors[101, 202]: 2\n', '@calls[101, 202]: 0\n'):
            self.assertEqual(terminal.parse_bpf(text, 'bpf-syscalls')['status'], 'empty_aggregate')
        for text in ('@calls[101]: 1\n', '@calls[101, 202]: -1\n',
                     '@wall_us[101, 202]:\n[bad] 2 |@@|\n', '@total_ns[101, 202]: 17\n'):
            self.assertEqual(terminal.parse_bpf(text, 'bpf-syscalls')['status'], 'unsupported')
        data = terminal.parse_bpf('@calls[101, 202]: 1\n@calls[101, 202]: 2\n', 'bpf-syscalls')
        self.assertEqual(data['status'], 'partial_unsupported')
        self.assertEqual(data['rows'][0]['calls'], 1)

    def test_terminal_prints_real_top_symbols_per_tid_not_only_metadata(self):
        self.add_run()
        code, rows, text = self.report(top=1, thread_limit=1)
        self.assertEqual(code, 0)
        symbols = [row for row in rows if row['event'] == 'perf_symbol']
        self.assertEqual(len(symbols), 4)  # self and children for both endpoints.
        self.assertEqual(symbols[0]['percent_by_original_column']['Overhead'], 25)
        self.assertEqual(symbols[1]['percent_by_original_column'], {'Children': 60, 'Self': 10})
        self.assertEqual(rows[1]['parameters']['payload_bytes'], 65536)
        self.assertEqual(rows[1]['status'], 'failed')
        self.assertEqual(rows[1]['repeat_index'], 2)
        self.assertIn('raw_only', text)
        self.assertLess(len(text.encode()), 32768)
        self.assertTrue(all(len(line.encode()) < 4096 for line in text.splitlines()))
        selections = [row for row in rows if row['event'] == 'profile_thread_selection']
        self.assertTrue(all(row['omitted_tids'] == 1 for row in selections))

    def test_compact_symbols_preserve_exact_columns_shares_and_truncation(self):
        self.add_run()
        _, normal, _ = self.report(top=2, symbol_chars=12)
        code, packed, text = self.report(top=2, symbol_chars=12, compact=True)
        self.assertEqual(code, 0)
        symbols = [r for r in normal if r['event'] == 'perf_symbol']
        restored = []
        for group in packed:
            if group['event'] != 'perf_symbols':
                continue
            for raw in group['rows']:
                row = dict(zip(group['columns'], raw))
                row['comm'] = group['comms'][row.pop('comm_index')]
                row['dso'] = group['dsos'][row.pop('dso_index')]
                row.update({key: group[key] for key in ('run_id', 'role', 'report', 'tid', 'event_name')})
                row['event'] = 'perf_symbol'
                restored.append(row)
        self.assertEqual(restored, symbols)
        for event in ('profile_decode', 'perf_table', 'profile_thread_selection', 'perf_tid_share', 'perf_thread'):
            self.assertEqual([r for r in normal if r['event'] == event],
                             [r for r in packed if r['event'] == event])
        self.assertLessEqual(len(text.encode()), 32768)

    def test_n1_sized_long_symbol_reports_make_progress_with_64KiB_pages(self):
        # N.1 actually sampled13 server and6 client TIDs. Fill all selected
        # TIDs with long C++ names to exercise the old atomic-run budget failure.
        for ident in ('0000-6b2e541fdd', '0001-93be66d2c4'):
            directory = self.add_run(ident)
            for role, count in (('server', 13), ('client', 6)):
                for kind in ('self', 'children'):
                    lines = ["# Samples: 990 of event 'cpu-clock'",
                        '# ' + ('Overhead' if kind == 'self' else 'Children\tSelf') +
                        '\tSamples\tPid:Command\tShared Object\tSymbol']
                    for tid in range(100, 100 + count):
                        for rank in range(20):
                            symbol = '[.] apache::thrift::' + ('LongTemplateArgument,' * 28) + str(rank)
                            percentages = ('1.00%' if kind == 'self' else '20.00%\t1.00%')
                            lines.append(percentages + f'\t10\t{tid}:ThriftIO0\tfbthrift_transport_lab_{role}\t' + symbol)
                    (directory / role / (role + '.perf-record.' + kind + '.txt')).write_text('\n'.join(lines) + '\n')
        code, rows, _ = self.report(limit=2, top=12, thread_limit=4, max_bytes=65536)
        self.assertEqual(code, 2)
        self.assertEqual(rows[-1]['completed_run_records'], 0)
        self.assertEqual(rows[-1]['next_offset'], 0)
        seen, offset = [], 0
        before = {str(p): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        while offset is not None:
            code, rows, text = self.report(offset=offset, limit=2, top=8, thread_limit=4,
                symbol_chars=160, compact=True, max_bytes=65536)
            self.assertEqual(code, 0)
            self.assertGreater(rows[-1]['completed_run_records'], 0)
            self.assertLessEqual(len(text.encode()), 65536)
            seen.extend(r['run_id'] for r in rows if r['event'] == 'profile_run')
            shares = [r for r in rows if r['event'] == 'perf_tid_share']
            self.assertEqual(len(shares), 19 * rows[-1]['completed_run_records'])
            for row in rows:
                if row['event'] == 'perf_thread':
                    self.assertEqual(row['omitted_symbols'], 12)
                elif row['event'] == 'perf_symbols':
                    self.assertEqual(len(row['rows']), 8)
                    self.assertTrue(all(v[-2] for v in row['rows']))
            offset = rows[-1]['next_offset']
        self.assertEqual(seen, ['0000-6b2e541fdd', '0001-93be66d2c4'])
        self.assertEqual(before, {str(p): p.read_bytes() for p in self.root.rglob('*') if p.is_file()})

    def test_terminal_prints_actual_bpf_counts_and_bucket_rows(self):
        self.add_run(mode='bpf-syscalls')
        code, rows, _ = self.report(mode='bpf-syscalls', top=1)
        self.assertEqual(code, 0)
        counts = [row for row in rows if row['event'] == 'bpf_aggregate']
        self.assertEqual(counts[0]['calls'], 9)
        self.assertEqual(counts[0]['errors'], 2)
        buckets = [row for row in rows if row['event'] == 'bpf_bucket']
        self.assertEqual(len(buckets), 6)
        self.assertEqual(buckets[2]['bucket'], '[1K, 2K)')

    def test_two_timer_profiles_print_the_actual_cap_without_run_id_guessing(self):
        for ident, cap in (('0000-baseline', 1000000), ('0001-candidate', 10000)):
            directory = self.add_run(ident)
            path = directory / 'run.json'
            record = json.loads(path.read_text())
            record['parameters'].update(poll_mode='adaptive', idle_fallback='timer',
                                        idle_poll_min_ns=10000, idle_poll_max_ns=cap)
            path.write_text(json.dumps(record))
        code, rows, _ = self.report(limit=2, max_bytes=524288, top=8,
                                    thread_limit=4, symbol_chars=1024)
        self.assertEqual(code, 0)
        printed = [row for row in rows if row['event'] == 'profile_run']
        self.assertEqual(len(printed), 2)
        self.assertEqual([r['parameters']['idle_poll_max_ns'] for r in printed], [1000000, 10000])
        for row in printed:
            self.assertEqual(row['parameters']['idle_poll_min_ns'], 10000)
            self.assertEqual(row['parameters']['poll_mode'], 'adaptive')
            self.assertNotIn('idle_poll_max_ns', row['omitted_parameter_keys'])
            self.assertNotIn('idle_poll_min_ns', row['omitted_parameter_keys'])
        self.assertEqual(rows[-1]['completed_run_records'], 2)
        self.assertEqual(rows[-1]['remaining_runs'], 0)

    def test_profile_shared_timer_label_does_not_merge_with_independent_timer(self):
        for enabled in (0, 1):
            directory = self.add_run(str(enabled))
            path = directory / 'run.json'
            record = json.loads(path.read_text())
            record['parameters'].update(shared_poll_timer=enabled, idle_poll_min_ns=10000,
                                        idle_poll_max_ns=10000)
            path.write_text(json.dumps(record))
        code, rows, _ = self.report(limit=2, max_bytes=524288)
        self.assertEqual(code, 0)
        profiles = [r for r in rows if r['event'] == 'profile_run']
        self.assertEqual([r['parameters']['shared_poll_timer'] for r in profiles], [0, 1])
        self.assertTrue(all('shared_poll_timer' not in r['omitted_parameter_keys'] for r in profiles))

    def test_paging_layer_workflow_and_single_run(self):
        layer = self.root / 'results/v2-perf-record'
        first = self.add_run('0000-a', parent=layer)
        self.add_run('0001-b', parent=layer)
        code, rows, _ = self.report(limit=1, top=1)
        self.assertEqual(code, 0)
        self.assertEqual(rows[-1]['next_offset'], 1)
        _, rows, _ = self.report(directory=layer, offset=1, limit=1, top=1)
        self.assertEqual(rows[1]['run_id'], '0001-b')
        self.assertIsNone(rows[-1]['next_offset'])
        _, rows, _ = self.report(directory=first, top=1)
        self.assertEqual(rows[0]['matching_runs'], 1)

    def test_oversized_first_run_is_not_partially_printed_and_keeps_cursor(self):
        self.add_run()
        code, rows, text = self.report(max_bytes=4096)
        self.assertEqual(code, 2)
        self.assertEqual(rows[0]['event'], 'profile_scope')
        self.assertEqual(rows[-1]['event'], 'profile_end')
        self.assertEqual(rows[-1]['next_offset'], 0)
        self.assertEqual(rows[-1]['completed_run_records'], 0)
        self.assertEqual([row['event'] for row in rows], ['profile_scope', 'profile_end'])
        self.assertEqual(rows[-1]['budget_blocked_run_offset'], 0)
        self.assertEqual(rows[-1]['stop_reason'], 'next_complete_run_exceeds_remaining_budget')
        self.assertEqual(rows[-1]['read_errors'], 0)
        self.assertIsNone(rows[-1]['partial_run_offset'])
        self.assertLessEqual(len(text.encode()), 4096)

    def test_first_run_fits_second_does_not_and_next_page_does_not_repeat(self):
        self.add_run('0000-first')
        self.add_run('0001-second')
        _, _, one_page = self.report(limit=1, top=1)
        budget = len(one_page.encode()) + 1536
        code, rows, text = self.report(limit=2, top=1, max_bytes=budget)
        self.assertEqual(code, 0)
        self.assertEqual(rows[-1]['completed_run_records'], 1)
        self.assertEqual(rows[-1]['next_offset'], 1)
        self.assertEqual(rows[-1]['budget_blocked_run_offset'], 1)
        self.assertEqual(rows[-1]['stop_reason'], 'next_complete_run_exceeds_remaining_budget')
        self.assertEqual({row['run_id'] for row in rows if 'run_id' in row}, {'0000-first'})
        self.assertLessEqual(len(text.encode()), budget)
        code, rows, _ = self.report(offset=1, limit=2, top=1, max_bytes=budget)
        self.assertEqual(code, 0)
        self.assertEqual({row['run_id'] for row in rows if 'run_id' in row}, {'0001-second'})
        self.assertIsNone(rows[-1]['next_offset'])

    def test_perf_thread_ranking_uses_self_leaf_share_and_prints_all_tids(self):
        directory = self.add_run()
        for role in ('server', 'client'):
            path = directory / role / (role + '.perf-record.self.txt')
            path.write_text(SELF.replace('102:', '999:').replace('15.00%', '45.00%'))
        code, rows, _ = self.report(top=1, thread_limit=1)
        self.assertEqual(code, 0)
        selections = [row for row in rows if row['event'] == 'profile_thread_selection']
        self.assertTrue(all(row['tids'] == [999] for row in selections))
        shares = [row for row in rows if row['event'] == 'perf_tid_share' and row['role'] == 'server']
        self.assertEqual([(row['tid'], row['self_overhead_percent_sum']) for row in shares],
                         [(999, 45), (101, 35), (102, None)])
        self.assertEqual(sum(row['selected_for_symbols'] for row in shares), 1)

    def test_missing_self_explicit_fallback_never_uses_children_sum(self):
        directory = self.add_run()
        (directory / 'server/server.perf-record.self.txt').unlink()
        (directory / 'server/server.perf-record.children.txt').write_text(
            CHILDREN.replace('102:', '999:').replace('40.00%', '99.00%'))
        _, rows, _ = self.report(top=1, thread_limit=1)
        selection = next(row for row in rows if row['event'] == 'profile_thread_selection' and row['role'] == 'server')
        self.assertEqual(selection['tids'], [101])
        self.assertIn('fallback', selection['ordering'])
        self.assertTrue(all(row['self_overhead_percent_sum'] is None for row in rows
                            if row['event'] == 'perf_tid_share' and row['role'] == 'server'))

    def test_cross_report_events_remain_separate_and_rank_only_self_event(self):
        directory = self.add_run()
        (directory / 'server/server.perf-record.children.txt').write_text(
            CHILDREN.replace("'cpu-clock'", "'cycles'").replace('40.00%', '99.00%'))
        _, rows, _ = self.report(top=1, thread_limit=1)
        selection = next(row for row in rows if row['event'] == 'profile_thread_selection' and row['role'] == 'server')
        self.assertTrue(selection['report_event_mismatch'])
        self.assertEqual(selection['ranking_event'], 'cpu-clock')
        self.assertEqual(selection['tids'], [101])
        symbols = [row for row in rows if row['event'] == 'perf_symbol' and row['role'] == 'server']
        self.assertEqual([row['event_name'] for row in symbols], ['cpu-clock', 'cycles'])

    def test_bpf_threads_rank_by_counts_with_all_tid_counts_and_no_time_sum(self):
        directory = self.add_run(mode='bpf-syscalls')
        (directory / 'server/server.bpf-syscalls.txt').write_text(SYSCALLS + '@calls[999, 1]: 30\n')
        _, rows, _ = self.report(mode='bpf-syscalls', thread_limit=1)
        selection = next(row for row in rows if row['event'] == 'profile_thread_selection' and row['role'] == 'server')
        self.assertEqual(selection['tids'], [999])
        self.assertEqual(selection['ranking_keys'], ['calls'])
        counts = [row for row in rows if row['event'] == 'bpf_tid_counts' and row['role'] == 'server']
        self.assertEqual([(row['tid'], row['calls']) for row in counts], [(999, 30), (101, 10)])
        directory = self.add_run(ident='offcpu', mode='bpf-offcpu')
        (directory / 'server/server.bpf-offcpu.txt').write_text(
            OFFCPU + '@offcpu_us[999, 1]:\n[1] 3 |@@@|\n@runqueue_us[101]:\n[1] 9 |@@@|\n')
        # Duplicate runqueue is rejected, not silently added; offcpu counts rank independently.
        _, rows, _ = self.report(mode='bpf-offcpu', thread_limit=1)
        selection = next(row for row in rows if row['event'] == 'profile_thread_selection' and row['role'] == 'server')
        self.assertEqual(selection['tids'], [999])
        counts = [row for row in rows if row['event'] == 'bpf_tid_counts' and row['role'] == 'server']
        self.assertEqual(counts[0]['offcpu_us_samples'], 3)
        self.assertEqual(counts[1]['offcpu_us_samples'], 2)
        self.assertEqual(counts[1]['runqueue_us_samples'], 1)

    def test_long_symbol_preserved_for_configurable_display(self):
        symbol = '[.] folly::Function<' + 'template_argument, ' * 100 + '>::operator()'
        text = SELF.replace('[.] 0x00001234', symbol)
        self.assertEqual(terminal.parse_perf(text, 'self')['rows'][1]['symbol'], symbol)
        directory = self.add_run()
        (directory / 'server/server.perf-record.self.txt').write_text(text)
        _, rows, _ = self.report(top=1, thread_limit=1)
        row = next(row for row in rows if row['event'] == 'perf_symbol' and row['role'] == 'server')
        self.assertTrue(row['symbol_truncated'])
        self.assertEqual(len(row['symbol']), 320)
        self.assertEqual(row['symbol_original_chars'], len(symbol))
        _, rows, _ = self.report(top=1, thread_limit=1, symbol_chars=4096)
        row = next(row for row in rows if row['event'] == 'perf_symbol' and row['role'] == 'server')
        self.assertFalse(row['symbol_truncated'])
        self.assertEqual(row['symbol'], symbol)

    def test_file_read_limit_partial_line_missing_and_symlink_outside(self):
        path = self.root / 'text'
        path.write_bytes(b'first\nsecond-long-row\n')
        text, source = terminal.read_text(self.root, path, 12)
        self.assertEqual(text, 'first')
        self.assertTrue(source['truncated'])
        self.assertEqual(terminal.read_text(self.root, self.root / 'missing', 12)[1]['status'], 'missing')
        with tempfile.TemporaryDirectory() as external:
            secret = Path(external) / 'text'
            secret.write_text('SECRET')
            path.unlink(); path.symlink_to(secret)
            text, source = terminal.read_text(self.root, path, 12)
            self.assertEqual(source['status'], 'read_error')
            self.assertEqual(text, '')

    def test_bad_json_schema_source_truncation_and_absent_reports_are_visible(self):
        directory = self.add_run()
        (directory / 'server/server.perf-record.self.txt').unlink()
        with mock.patch.object(terminal, 'REPORT_LIMIT', 256):
            _, rows, _ = self.report(top=1)
        tables = [row for row in rows if row['event'] == 'perf_table']
        self.assertEqual(tables[0]['source_state']['status'], 'missing')
        self.assertTrue(any(row['source_state'].get('truncated') for row in tables))
        (directory / 'run.json').write_text('{broken')
        code, rows, _ = self.report()
        self.assertEqual(code, 2)
        self.assertEqual(rows[-1]['read_errors'], 1)
        (directory / 'run.json').write_text('{"effective_plan":{"profile":[]}}')
        code, rows, _ = self.report()
        self.assertEqual(code, 2)
        self.assertEqual(rows[-1]['error_examples'][0]['status'], 'invalid_profile_schema')

    def test_reports_do_not_write_or_modify_input_tree(self):
        self.add_run()
        def identity():
            return {str(p.relative_to(self.root)): hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in self.root.rglob('*') if p.is_file()}
        before = identity()
        self.report(top=2)
        self.assertEqual(identity(), before)


if __name__ == '__main__':
    unittest.main()
