"""Independent evidence-contract tests: no perf workload or external tools."""
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import profile_focus as focus


def elf_fixture(path, buildid='11' * 20):
    """An ELF64 ET_EXEC whose executable file offset differs from its VA."""
    data = bytearray(0x700)
    ident = b'\x7fELF\x02\x01\x01' + b'\0' * 9
    data[:64] = ident + struct.pack(
        '<HHIQQQIHHHHHH', 2, 183, 1, 0, 64, 0x500, 0, 64, 56, 2, 64, 4, 0)
    data[64:120] = struct.pack(
        '<IIQQQQQQ', 1, 5, 0x200, 0x400200, 0, 0x100, 0x100, 0x1000)
    note = struct.pack('<III', 4, 20, 3) + b'GNU\0' + bytes.fromhex(buildid)
    data[120:176] = struct.pack('<IIQQQQQQ', 4, 4, 0x100, 0, 0, len(note), len(note), 4)
    data[0x100:0x100 + len(note)] = note
    names = b'\0hot\0alias\0zero_size\0'
    data[0x400:0x400 + len(names)] = names
    symbols = b'\0' * 24
    symbols += struct.pack('<IBBHQQ', 1, 0x12, 0, 1, 0x400220, 16)
    symbols += struct.pack('<IBBHQQ', 5, 0x12, 0, 1, 0x400220, 16)
    symbols += struct.pack('<IBBHQQ', 11, 0x12, 0, 1, 0x400250, 0)
    data[0x450:0x450 + len(symbols)] = symbols
    sections = [(0,) * 10,
        (0, 1, 6, 0x400200, 0x200, 0x100, 0, 0, 16, 0),
        (0, 3, 0, 0, 0x400, len(names), 0, 0, 1, 0),
        (0, 2, 0, 0, 0x450, len(symbols), 2, 1, 8, 24)]
    for i, section in enumerate(sections):
        data[0x500 + 64 * i:0x500 + 64 * (i + 1)] = struct.pack('<IIQQQQIIQQ', *section)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class ProfileFocusReviewTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def aggregator(self, terms=('timerfd', 'urmalab::')):
        return focus.Aggregator(focus.Resolver({}, self.root), terms)

    @staticmethod
    def sample(aggregation, event, period, symbols, tid=4):
        aggregation.line(f'9/{tid} {period} {event}:')
        for index, symbol in enumerate(symbols):
            aggregation.line(f'  {0x100 + index:x} {symbol} (/absent/review-DSO+0x{0x200 + index:x})')
        aggregation.line('')

    def test_events_keep_separate_period_denominators_and_sample_counts(self):
        aggregation = self.aggregator()
        self.sample(aggregation, 'cycles:P', 10, ['unselected', 'root'])
        self.sample(aggregation, 'cycles:P', 30, ['timerfd_settime', 'root'])
        self.sample(aggregation, 'instructions', 7, ['timerfd_settime', 'root'], tid=5)
        events = {event['event']: event for event in aggregation.result(True, 12, 12)}
        self.assertEqual((events['cycles:P']['samples'], events['cycles:P']['period_sum']), (2, 40))
        self.assertEqual((events['instructions']['samples'], events['instructions']['period_sum']), (1, 7))
        self.assertEqual(events['cycles:P']['direct_callers'][0]['percent_of_complete_event_period'], 75)
        self.assertEqual(events['instructions']['direct_callers'][0]['percent_of_complete_event_period'], 100)
        self.assertEqual(events['cycles:P']['tids'], [4])
        self.assertEqual(events['instructions']['tids'], [5])

    def test_leaf_to_root_direction_and_recursion_deduplicates_per_sample(self):
        aggregation = self.aggregator()
        self.sample(aggregation, 'cycles:P', 9,
                    ['urmalab::A', 'urmalab::B', 'urmalab::A', 'urmalab::B', 'root'])
        event = aggregation.result(True, 12, 12)[0]
        edges = {(edge['callee'], edge['caller']): edge for edge in event['direct_callers']}
        self.assertEqual(set(edges), {('urmalab::A', 'urmalab::B'),
                                     ('urmalab::B', 'urmalab::A'), ('urmalab::B', 'root')})
        self.assertEqual(edges['urmalab::A', 'urmalab::B']['samples'], 1)
        self.assertEqual(edges['urmalab::A', 'urmalab::B']['leaf_period'], 9)
        self.assertEqual(edges['urmalab::B', 'urmalab::A']['leaf_period'], 0)
        self.assertEqual(event['matched_period'], 9)
        # Inclusive caller edges overlap: their sum intentionally exceeds the
        # event denominator. It must not become a normalized module budget.
        self.assertEqual(sum(edge['period'] for edge in edges.values()), 27)

    def test_partial_stream_never_emits_full_event_percentages(self):
        aggregation = self.aggregator()
        self.sample(aggregation, 'cycles:P', 100, ['[unknown]', 'timerfd_settime', 'root'])
        event = aggregation.result(False, 12, 12)[0]
        self.assertFalse(event['complete_event_period_denominator'])
        for row in event['unknown_addresses'] + event['direct_callers']:
            self.assertIsNone(row['percent_of_complete_event_period'])
        self.assertEqual(event['unknown_addresses'][0]['resolution']['status'],
                         'recorded_buildid_missing_or_ambiguous')

    def test_zero_period_cannot_produce_valid_weight_percentages(self):
        aggregation = self.aggregator()
        self.sample(aggregation, 'cycles:P', 0, ['timerfd_settime', 'root'])
        event = aggregation.result(True, 12, 12)[0]
        self.assertEqual(event['zero_period_samples'], 1)
        self.assertFalse(event['complete_event_period_denominator'])
        self.assertIsNone(event['direct_callers'][0]['percent_of_complete_event_period'])

    def test_invalid_frame_marks_sample_incomplete_without_inventing_edge(self):
        aggregation = self.aggregator()
        aggregation.line('9/4 7 cycles:P:')
        aggregation.line('  100 timerfd_settime (/absent/review-DSO+0x220)')
        aggregation.line('not a stack frame')
        aggregation.line('')
        event = aggregation.result(True, 12, 12)[0]
        self.assertEqual((event['samples'], event['invalid_samples']), (1, 1))
        self.assertFalse(event['complete_event_period_denominator'])
        self.assertEqual(event['direct_callers'], [])

    def test_top_budget_keeps_timer_group_and_accounts_for_omitted_edges(self):
        aggregation = self.aggregator()
        for index in range(10):
            self.sample(aggregation, 'cycles:P', 100, [f'urmalab::A{index}', 'root'])
        self.sample(aggregation, 'cycles:P', 1, ['timerfd_settime', 'root'])
        event = aggregation.result(True, 12, 2)[0]
        self.assertEqual(len(event['direct_callers']), 2)
        self.assertIn('timerfd_settime', {row['callee'] for row in event['direct_callers']})
        self.assertEqual(event['omitted_direct_callers'], 9)
        self.assertEqual(event['omitted_edge_period'], 900)

    def test_elf_file_offset_mapping_is_not_a_virtual_address_or_nearest_symbol(self):
        elf = focus.Elf(elf_fixture(self.root / 'app'))
        self.assertEqual(elf.lookup(0x220)['elf_vaddr'], '0x400220')
        self.assertEqual(elf.lookup(0x22f)['symbols'], ['alias', 'hot'])
        self.assertEqual(elf.lookup(0x230)['status'], 'no_sized_function_interval')
        self.assertEqual(elf.lookup(0x250)['status'], 'no_sized_function_interval')
        self.assertEqual(elf.lookup(0x1ff)['status'], 'offset_not_in_unique_executable_segment')
        self.assertEqual(elf.lookup(0x400220)['status'], 'offset_not_in_unique_executable_segment')

    def test_overlapping_executable_segments_are_not_guessed(self):
        elf = focus.Elf(elf_fixture(self.root / 'app'))
        elf.segments.append((0x210, 0x80, 0x900210))
        self.assertEqual(elf.lookup(0x220)['status'], 'offset_not_in_unique_executable_segment')

    def test_cache_location_does_not_prove_matching_buildid(self):
        ident = '22' * 20
        path = elf_fixture(self.root / '.build-id' / ident[:2] / ident[2:] / 'elf')
        before = path.read_bytes()
        resolver = focus.Resolver({'/captured/app': {ident}}, self.root)
        result = resolver.resolve('/captured/app', 0x220)
        self.assertEqual(result['status'], 'matching_ELF_missing')
        self.assertNotIn('symbols', result)
        self.assertIn('buildid_mismatch', {row['reason'] for row in result['rejected_candidates']})
        self.assertEqual(path.read_bytes(), before)

    def test_old_cached_elf_can_resolve_but_new_same_path_native_name_remains_mismatch(self):
        recorded = '22' * 20
        current = elf_fixture(self.root / 'current-app', '11' * 20)
        cached = elf_fixture(self.root / '.build-id' / recorded[:2] / recorded[2:] / 'elf', recorded)
        before = (current.read_bytes(), cached.read_bytes())
        resolver = focus.Resolver({str(current): {recorded}}, self.root)
        self.assertEqual(resolver.native_identity(str(current))['status'], 'current_DSO_buildid_mismatch')
        result = resolver.resolve(str(current), 0x220)
        self.assertEqual(result['status'], 'matched_sized_function_interval')
        self.assertEqual(result['symbols'], ['alias', 'hot'])
        self.assertEqual(result['recorded_buildid'], recorded)
        self.assertEqual((current.read_bytes(), cached.read_bytes()), before)

    def test_ambiguous_recorded_identity_is_not_resolved(self):
        path = elf_fixture(self.root / 'app')
        resolver = focus.Resolver({str(path): {'11' * 20, '22' * 20}}, self.root)
        self.assertEqual(resolver.resolve(str(path), 0x220)['status'], 'recorded_buildid_missing_or_ambiguous')
        self.assertEqual(resolver.native_identity(str(path))['status'], 'recorded_buildid_missing_or_ambiguous')

    def test_truncated_elf_is_rejected_without_inventing_intervals(self):
        path = elf_fixture(self.root / 'app')
        path.write_bytes(path.read_bytes()[:90])
        with self.assertRaises(ValueError):
            focus.Elf(path)


if __name__ == '__main__':
    unittest.main()
