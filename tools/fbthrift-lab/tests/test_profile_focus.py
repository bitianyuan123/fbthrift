#!/usr/bin/env python3
import contextlib
import hashlib
import io
import json
import os
import shlex
from pathlib import Path
import struct
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import profile_focus as focus

ID = '1234567890abcdef1234567890abcdef12345678'


def elf_fixture(path, ident=ID, order='<'):
    data = bytearray(0x600)
    data[:16] = b'\x7fELF' + bytes((2, 1 if order == '<' else 2, 1)) + bytes(9)
    struct.pack_into(order + 'HHIQQQIHHHHHH', data, 16,
                     3, 183, 1, 0, 64, 0x400, 0, 64, 56, 2, 64, 4, 0)
    struct.pack_into(order + 'IIQQQQQQ', data, 64, 1, 5, 0x100, 0x1100, 0, 0x80, 0x100, 0x1000)
    struct.pack_into(order + 'IIQQQQQQ', data, 120, 4, 4, 0x200, 0x200, 0, 36, 36, 4)
    struct.pack_into(order + 'III', data, 0x200, 4, 20, 3)
    data[0x20c:0x210] = b'GNU\0'
    data[0x210:0x224] = bytes.fromhex(ident)
    names = b'\0clock_gettime\0alias\0zero\0undefined\0'
    data[0x2d0:0x2d0 + len(names)] = names
    entries = [(0, 0, 0, 0, 0, 0), (1, 2, 0, 1, 0x1110, 16),
               (15, 2, 0, 1, 0x1110, 16), (21, 2, 0, 1, 0x1120, 0),
               (26, 2, 0, 0, 0x1110, 16)]
    # Derive offsets rather than assume spelling lengths.
    entries[2] = (names.index(b'alias'), 2, 0, 1, 0x1110, 16)
    entries[3] = (names.index(b'zero'), 2, 0, 1, 0x1120, 0)
    entries[4] = (names.index(b'undefined'), 2, 0, 0, 0x1110, 16)
    for index, entry in enumerate(entries):
        struct.pack_into(order + 'IBBHQQ', data, 0x240 + index * 24, *entry)
    struct.pack_into(order + 'IIQQQQIIQQ', data, 0x440, 0, 2, 0, 0, 0x240, len(entries) * 24, 2, 0, 8, 24)
    struct.pack_into(order + 'IIQQQQIIQQ', data, 0x480, 0, 3, 0, 0, 0x2d0, len(names), 0, 0, 1, 0)
    struct.pack_into(order + 'IIQQQQIIQQ', data, 0x4c0, 0, 7, 0, 0, 0x200, 36, 0, 0, 4, 0)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


class FocusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def resolver(self):
        return focus.Resolver({}, self.root)

    def aggregate(self, text, terms=('urmalab::', 'clock_gettime', 'timerfd')):
        result = focus.Aggregator(self.resolver(), terms)
        for line in text.splitlines():
            result.line(line)
        result.flush()
        return result

    def test_ELF_file_offset_not_virtual_address_and_alias_bounds(self):
        for order in ('<', '>'):
            path = self.root / ('lib' + order)
            elf_fixture(path, order=order)
            elf = focus.Elf(path)
            self.assertEqual(elf.buildids, {ID})
            self.assertEqual(elf.machine, 183)
            self.assertEqual(elf.lookup(0x11f)['symbols'], ['alias', 'clock_gettime'])
            self.assertEqual(elf.lookup(0x120)['status'], 'no_sized_function_interval')
            self.assertEqual(elf.lookup(0x180)['status'], 'offset_not_in_unique_executable_segment')
            self.assertEqual(elf.lookup(0x1110)['status'], 'offset_not_in_unique_executable_segment')

    def test_wrong_buildid_rejected_even_if_name_matches(self):
        current = self.root / 'lib.so'
        elf_fixture(current, 'abcdef1234567890abcdef1234567890abcdef12')
        resolver = focus.Resolver({str(current): {ID}}, self.root / 'cache')
        self.assertEqual(resolver.native_identity(str(current))['status'], 'current_DSO_buildid_mismatch')
        self.assertEqual(resolver.resolve(str(current), 0x110)['status'], 'matching_ELF_missing')
        cached = self.root / 'other' / '.build-id' / ID[:2] / ID[2:] / 'elf'
        elf_fixture(cached)
        resolver = focus.Resolver({str(current): {ID}}, self.root / 'other')
        self.assertEqual(resolver.resolve(str(current), 0x110)['symbols'], ['alias', 'clock_gettime'])
        self.assertEqual(resolver.native_identity(str(current))['status'], 'current_DSO_buildid_mismatch')

    def test_vdso_cache_and_ambiguous_identity_no_guess(self):
        cached = self.root / '.build-id' / ID[:2] / ID[2:] / 'vdso'
        elf_fixture(cached)
        resolver = focus.Resolver({'[vdso]': {ID}}, self.root)
        self.assertEqual(resolver.resolve('[vdso]', 0x110)['status'], 'matched_sized_function_interval')
        self.assertEqual(resolver.native_identity('[vdso]')['status'], 'native_symbol_source_unverified')
        resolver = focus.Resolver({'[vdso]': {ID, 'aaaa'}}, self.root)
        self.assertEqual(resolver.resolve('[vdso]', 0x110)['status'], 'recorded_buildid_missing_or_ambiguous')

    def test_malformed_ELF_and_shared_budget(self):
        path = self.root / 'elf'
        elf_fixture(path)
        data = bytearray(path.read_bytes())
        struct.pack_into('<Q', data, 32, 10**9)
        path.write_bytes(data)
        with self.assertRaises(ValueError):
            focus.Elf(path)
        resolver = self.resolver()
        resolver.total_elf_read_bytes = 128 * 1024 * 1024
        with self.assertRaisesRegex(ValueError, 'total ELF'):
            resolver.consume(1)
        resolver.deadline = time.monotonic() - 1
        with self.assertRaisesRegex(ValueError, 'deadline'):
            resolver.consume(0)

    def test_multi_event_weights_remain_separate_and_leaf_kernel_not_caller(self):
        a = self.aggregate(''' 1/2 90 cycles:P:
 ffffffff schedule (/proc/kcore+0x100)
 100 clock_gettime (/lib.so+0x110)
 200 urmalab::Core::pump() (/app+0x200)

 1/2 10 cycles:P:
 200 urmalab::Core::pump() (/app+0x200)
 300 app (/app+0x300)

 1/3 3 cpu-clock:
 100 clock_gettime (/lib.so+0x110)
 300 app (/app+0x300)
''')
        events = {e['event']: e for e in a.result(True, 12, 12)}
        self.assertEqual(events['cycles:P']['period_sum'], 100)
        self.assertEqual(events['cpu-clock']['period_sum'], 3)
        clock = next(e for e in events['cycles:P']['direct_callers'] if e['callee'] == 'clock_gettime')
        self.assertEqual(clock['caller'], 'urmalab::Core::pump()')
        self.assertEqual(clock['period'], 90)
        self.assertEqual(clock['leaf_period'], 0)
        self.assertEqual(clock['percent_of_complete_event_period'], 90)

    def test_recursion_once_per_sample_and_partial_has_no_percent(self):
        a = self.aggregate(''' 1/2 20 cycles:P:
 100 urmalab::pump (/app+0x100)
 100 urmalab::pump (/app+0x100)
 100 urmalab::pump (/app+0x100)
''')
        event = a.result(False, 12, 12)[0]
        edge = next(e for e in event['direct_callers'] if e['caller'] == 'urmalab::pump')
        self.assertEqual(edge['samples'], 1)
        self.assertEqual(edge['period'], 20)
        self.assertEqual(edge['leaf_period'], 20)
        self.assertIsNone(edge['percent_of_complete_event_period'])

    def test_round_robin_caller_selection_keeps_clock_among_large_URMA(self):
        text = ''.join(f' 1/2 {100+i} cycles:P:\n 100 urmalab::{i} (/app+0x100)\n 200 caller (/app+0x200)\n\n' for i in range(10))
        text += ' 1/2 1 cycles:P:\n 100 clock_gettime (/lib.so+0x110)\n 200 caller (/app+0x200)\n'
        event = self.aggregate(text).result(True, 2, 2)[0]
        self.assertEqual(len(event['direct_callers']), 2)
        self.assertIn('clock_gettime', [r['callee'] for r in event['direct_callers']])
        self.assertEqual(event['omitted_direct_callers'], 9)

    def test_unknown_offset_preserved_and_dso_path_parentheses(self):
        parsed = focus.frame(' 123 [unknown] (/dir/(test)/lib.so+0x110)')
        self.assertEqual(parsed['dso'], '/dir/(test)/lib.so')
        self.assertEqual(parsed['offset'], 0x110)
        a = self.aggregate(' 1/2 5 cycles:P:\n 100 [unknown] ([vdso]+0x110)\n 200 caller (/app+0x200)\n')
        event = a.result(True, 12, 12)[0]
        self.assertEqual(event['unknown_leaf_period'], 5)
        self.assertEqual(event['unknown_addresses'][0]['file_offset'], '0x110')
        self.assertIn('+file:0x110', event['direct_callers'][0]['callee'])
        self.assertEqual(event['direct_callers'][0]['callee_identity'], 'recorded_buildid_missing_or_ambiguous')

    def fake_perf(self, body, help_text=None):
        program = self.root / 'perf'
        if help_text is None:
            help_text = ('    -F, --fields <str> Fields: pid,tid,event,period,ip,sym,dso,dsoff\n'
                         '        --inline Show inline function\n'
                         '        --demangle Enable symbol demangling\n'
                         '        --addr2line <path> external tool\n'
                         '        --max-stack <n> depth\n')
        preamble = ('import sys\n'
                    'if "-h" in sys.argv:\n'
                    f' print({help_text!r}, file=sys.stderr)\n'
                    ' raise SystemExit(129)\n')
        program.write_text('#!/usr/bin/env python3\n' + preamble + body)
        program.chmod(0o755)
        return mock.patch.dict(os.environ, {'PATH': str(self.root) + os.pathsep + os.environ['PATH']})

    def test_perf66_parser_without_addr2line_uses_blocked_PATH(self):
        help_text = (' -F, --fields <str> Fields: pid,tid,event,period,ip,sym,dso,dsoff\n'
                     ' --inline inline\n --demangle demangle\n --max-stack <n> depth\n')
        body = ("import os,shutil,sys\n"
                "assert '--addr2line' not in sys.argv\n"
                "assert os.path.realpath(shutil.which('addr2line'))=='/usr/bin/false' or os.path.realpath(shutil.which('addr2line'))=='/bin/false'\n"
                "assert '--no-inline' in sys.argv\n"
                "print(' 1/2 1 cycles:P:\\n 100 clock (/lib+0x10)\\n')\n")
        with self.fake_perf(body, help_text):
            a, state = focus.decode(self.root / 'data', self.resolver(), ('clock',), 2)
        self.assertEqual(state['status'], 'complete')
        self.assertEqual(state['capability_probe']['optional_flags_omitted'], ['addr2line'])
        self.assertEqual(a.events['cycles:P']['samples'], 1)

    def test_missing_dsoff_keeps_callers_but_never_maps_runtime_ip(self):
        help_text = (' -F, --fields <str> Fields: pid,tid,event,period,ip,sym,dso\n'
                     ' --inline inline\n --demangle demangle\n --max-stack <n> depth\n')
        body = ("import sys\n"
                "if '--header-only' in sys.argv:\n print('Invalid field requested: dsoff', file=sys.stderr); raise SystemExit(129)\n"
                "assert 'dsoff' not in sys.argv[-1]\n"
                "print(' 1/2 1 cycles:P:\\n 100 [unknown] ([vdso])\\n 200 caller (/app)\\n')\n")
        with self.fake_perf(body, help_text):
            a, state = focus.decode(self.root / 'data', self.resolver(), ('clock',), 2)
        self.assertEqual(state['status'], 'complete')
        event = a.result(True, 12, 12)[0]
        self.assertIsNone(event['unknown_addresses'][0]['file_offset'])
        self.assertEqual(event['unknown_addresses'][0]['resolution']['status'], 'dso_file_offset_missing')
        self.assertEqual(state['capability_probe']['file_offset_status'], 'unverified_no_address_resolution')
        self.assertFalse(state['capability_probe']['dsoff_parser_probe']['accepted'])

    def test_perf66_help_dsoffaddr_typo_requires_successful_field_parser_probe(self):
        help_text = (' -F, --fields <str> Fields: pid,tid,event,period,ip,sym,dso,dsoffaddr\n'
                     ' --inline inline\n --demangle demangle\n --max-stack <n> depth\n')
        marker = self.root / 'field-probe-accepted'
        body = ("import sys\nfrom pathlib import Path\n"
                "assert sys.argv[-1]=='pid,tid,event,period,ip,sym,dso,dsoff'\n"
                "if '--header-only' in sys.argv:\n"
                f" Path({str(marker)!r}).write_text('accepted'); print('# data header'); raise SystemExit(0)\n"
                f"assert Path({str(marker)!r}).exists()\n"
                "print(' 1/2 1 cycles:P:\\n 100 [unknown] (/lib+0x10)\\n')\n")
        with self.fake_perf(body, help_text):
            a, state = focus.decode(self.root / 'data', self.resolver(), ('clock',), 2)
        self.assertEqual(state['status'], 'complete')
        probe = state['capability_probe']
        self.assertFalse(probe['dsoff_advertised'])
        self.assertTrue(probe['dsoff_parser_probe']['accepted'])
        self.assertEqual(probe['file_offset_status'], 'available')
        self.assertEqual(a.result(True, 12, 12)[0]['unknown_addresses'][0]['file_offset'], '0x10')

    def test_dsoff_parser_probe_uses_total_deadline_and_never_starts_decode_after_timeout(self):
        help_text = (' -F, --fields <str> Fields: pid,tid,event,period,ip,sym,dso,dsoffaddr\n'
                     ' --inline inline\n')
        marker = self.root / 'must-not-decode'
        body = ("import sys,time\n"
                "if '--header-only' in sys.argv:\n time.sleep(10); raise SystemExit(0)\n"
                f"open({str(marker)!r},'w').write('bad')\n")
        with self.fake_perf(body, help_text):
            a, state = focus.decode(self.root / 'data', self.resolver(), ('clock',), .2)
        self.assertEqual(state['status'], 'timeout')
        self.assertEqual(state['capability_probe']['dsoff_parser_probe']['status'], 'probe_timeout')
        self.assertFalse(state['capability_probe']['dsoff_parser_probe']['accepted'])
        self.assertFalse(marker.exists())
        self.assertFalse(a.events)
        self.assertLess(state['elapsed_seconds'], 3)

    def test_dsoff_parser_probe_output_limit_does_not_certify_field_acceptance(self):
        help_text = (' -F, --fields <str> Fields: pid,tid,event,period,ip,sym,dso,dsoffaddr\n'
                     ' --inline inline\n')
        body = ("import sys\n"
                "if '--header-only' in sys.argv:\n print('x'*70000); raise SystemExit(0)\n"
                "assert 'dsoff' not in sys.argv[-1]\n"
                "print(' 1/2 1 cycles:P:\\n 100 clock (/lib)\\n')\n")
        with self.fake_perf(body, help_text):
            _, state = focus.decode(self.root / 'data', self.resolver(), ('clock',), 2)
        probe = state['capability_probe']['dsoff_parser_probe']
        self.assertEqual(probe['status'], 'probe_output_limit')
        self.assertFalse(probe['accepted'])
        self.assertLessEqual(probe['bytes'], 65536 + 4096)

    def test_no_inline_guard_missing_refuses_decode(self):
        help_text = ' -F, --fields <str> Fields: pid,tid,event,period,ip,sym,dso,dsoff\n'
        marker = self.root / 'unexpected-decode'
        with self.fake_perf(f"open({str(marker)!r},'w').write('bad')\n", help_text):
            a, state = focus.decode(self.root / 'data', self.resolver(), ('clock',), 2)
        self.assertEqual(state['status'], 'required_capability_missing')
        self.assertFalse(marker.exists())
        self.assertFalse(a.events)

    def test_error_head_preserved_with_large_usage_tail(self):
        body = "import sys\nsys.stderr.write('Error: unknown option first line\\n' + 'help\\n'*2000 + 'last usage line\\n')\nraise SystemExit(129)\n"
        with self.fake_perf(body):
            a, state = focus.decode(self.root / 'data', self.resolver(), ('clock',), 2)
        self.assertEqual(state['status'], 'perf_failed')
        self.assertIn('Error: unknown option first line', state['stderr_head'])
        self.assertTrue(state['stderr_tail'].endswith('last usage line\n'))
        self.assertGreater(state['stderr_omitted_bytes'], 0)
        self.assertEqual(state['stderr_excerpt_overlap_bytes'], 0)
        self.assertFalse(a.events)

    def test_help_probe_is_bounded_before_data_decode(self):
        marker = self.root / 'must-not-decode'
        with self.fake_perf(f"open({str(marker)!r},'w').write('bad')\n", 'x'*70000):
            a, state = focus.decode(self.root / 'data', self.resolver(), ('clock',), 2)
        self.assertEqual(state['status'], 'probe_output_limit')
        self.assertFalse(marker.exists())
        self.assertFalse(a.events)
        self.assertLessEqual(state['capability_probe']['bytes'], 65536 + 4096)

    def test_hanging_help_probe_ends_within_total_timeout(self):
        with self.fake_perf('pass\n'):
            (self.root / 'perf').write_text('#!/usr/bin/env python3\nimport time\ntime.sleep(10)\n')
            a, state = focus.decode(self.root / 'data', self.resolver(), ('clock',), .1)
        self.assertEqual(state['status'], 'probe_timeout')
        self.assertFalse(a.events)
        self.assertLess(state['elapsed_seconds'], 3)

    def test_timeout_discards_partial_sample_and_child_exits(self):
        with self.fake_perf("import time\nprint(' 1/2 1 cycles:P:', flush=True)\ntime.sleep(10)\n"):
            a, state = focus.decode(self.root / 'data', self.resolver(), ('clock',), .1)
        self.assertEqual(state['status'], 'timeout')
        self.assertEqual(a.events, {})
        self.assertLess(state['elapsed_seconds'], 3)

    def test_stream_no_newline_incomplete_and_no_addr2line_config(self):
        with self.fake_perf("import os,sys\nassert os.environ['DEBUGINFOD_URLS']==''\nassert os.environ['PERF_CONFIG']=='/dev/null'\nassert '--no-inline' in sys.argv\nassert sys.argv[sys.argv.index('--addr2line')+1]=='/bin/false'\nassert '--demangle' in sys.argv\nsys.stdout.write(' 1/2 1 cycles:P:\\n 100 clock (/lib+0x10)')\n"):
            a, state = focus.decode(self.root / 'data', self.resolver(), ('clock',), 2)
        self.assertEqual(state['status'], 'unterminated_output')
        self.assertEqual(a.events, {})

    def test_bad_frame_does_not_join_nonadjacent_frames_or_validate_period(self):
        a = self.aggregate(' 1/2 10 cycles:P:\n 100 clock (/lib+0x10)\n BAD FRAME\n 200 caller (/app+0x20)\n')
        event = a.result(True, 12, 12)[0]
        self.assertEqual(event['invalid_samples'], 1)
        self.assertFalse(event['complete_event_period_denominator'])
        self.assertEqual(event['direct_callers'], [])

    def test_empty_malformed_and_depth_exceeded_samples_remain_distinct_and_partial(self):
        text = ' 1/2 10 cycles:P:\n\n 1/2 20 cycles:P:\n BAD FRAME\n\n'
        text += ' 1/2 30 cycles:P:\n' + ' 100 clock (/lib+0x10)\n' * 129 + '\n'
        text += ' 1/2 40 cycles:P:\n' + ' 100 clock (/lib+0x10)\n' * 127 + '\n'
        a = self.aggregate(text, ('clock',))
        event = a.result(True, 12, 12)[0]
        self.assertEqual((event['samples'], event['period_sum']), (4, 100))
        self.assertEqual((event['invalid_samples'], event['invalid_sample_period']), (3, 60))
        self.assertEqual((event['empty_stack_samples'], event['empty_stack_period']), (2, 30))
        self.assertEqual((event['malformed_frame_samples'], event['malformed_frame_period']), (1, 20))
        self.assertEqual((event['depth_limit_exceeded_samples'], event['depth_limit_exceeded_period']), (1, 30))
        self.assertEqual(event['stack_at_depth_limit'], 1)
        self.assertEqual(a.invalid_line_reasons, {'malformed_frame': 1, 'depth_limit_exceeded': 2})
        self.assertFalse(event['complete_event_period_denominator'])
        self.assertTrue(all(edge['percent_of_complete_event_period'] is None for edge in event['direct_callers']))
        self.assertEqual({edge['period'] for edge in event['direct_callers']}, {40})

    def test_bad_line_diagnostics_are_bounded_and_do_not_join_across_unknown_lines(self):
        text = 'unowned text\n 1/2 20 cycles:P:\n' + (' BAD ' + 'x' * 1000 + '\n') * 8
        a = self.aggregate(text)
        self.assertEqual(a.invalid_lines, 9)
        self.assertEqual(a.invalid_line_reasons, {'outside_sample': 1, 'malformed_frame': 8})
        self.assertEqual(len(a.invalid_line_examples), 4)
        self.assertEqual(a.invalid_line_examples[0]['line_number'], 1)
        self.assertIsNone(a.invalid_line_examples[0]['sample_header_number'])
        self.assertEqual(a.invalid_line_examples[1]['sample_header_number'], 1)
        self.assertEqual(a.invalid_line_examples[1]['omitted_chars'], 765)
        self.assertTrue(all(len(row['text']) <= 240 for row in a.invalid_line_examples))
        self.assertEqual(a.result(False, 12, 12)[0]['direct_callers'], [])

    def test_end_to_end_source_unchanged_inventory_and_output_budget(self):
        directory = self.root / '0000-test'
        role = directory / 'server'
        role.mkdir(parents=True)
        (directory / 'run.json').write_text(json.dumps({'run_id':'0000-test', 'effective_plan':{'profile':{'mode':'perf-record'}}}))
        (role / 'server.perf-record.data').write_bytes(b'raw fixture')
        (role / 'server.perf-record.buildids.txt').write_text('')
        (role / 'server.perf-record.self.txt').write_text("# Samples: 1 of event 'cycles:P'\n# Overhead\tSamples\tPid:Command\tShared Object\tSymbol\n100.00%\t1\t2:IO\tlib\t[.] clock\n")
        (role / 'server.perf-record.decode.json').write_text(json.dumps({'thread_coverage':{'sample_count':1}}))
        def hashes():
            return {str(p):hashlib.sha256(p.read_bytes()).hexdigest() for p in directory.rglob('*') if p.is_file()}
        before = hashes()
        with self.fake_perf("print(' 1/2 10 cycles:P:\\n 100 clock_gettime (/lib.so+0x110)\\n 200 caller (/app+0x200)\\n')\n"):
            result = focus.focus(self.root, '0000-test', 'server')
        self.assertEqual(result['status'], 'complete')
        self.assertTrue(result['inventory']['matches'])
        self.assertEqual(before, hashes())
        with mock.patch.object(focus, 'focus', return_value=dict(result, padding='a'*40000)), contextlib.redirect_stdout(io.StringIO()) as out:
            code = focus.main([str(self.root), '--run-id','0000-test','--role','server'])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out.getvalue())['status'], 'output_budget_exceeded')
        self.assertLess(len(out.getvalue().encode()), 32768)

    def printed_focus(self, result, extra=()):
        with mock.patch.object(focus, 'focus', return_value=result), \
                contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            code = focus.main([str(self.root), '--run-id', '0000-test', '--role', 'client', *extra])
        return code, json.loads(out.getvalue()), err.getvalue()

    def quality_fixture(self):
        return {'event': 'profile_focus', 'status': 'partial', 'raw_stat_unchanged': True,
                'decode': {'status': 'complete', 'invalid_lines': 0},
                'inventory': {'matches': True}, 'events': [
                    {'event': 'cycles:P', 'invalid_samples': 476, 'empty_stack_samples': 476,
                     'omitted_direct_callers': 257, 'omitted_unknown_addresses': 172}]}

    def test_empty_stacks_are_quality_gap_not_pagination_or_automatic_recapture(self):
        code, result, text = self.printed_focus(self.quality_fixture())
        self.assertEqual(code, 2)
        guide = result['guidance']
        self.assertTrue(guide['summary_complete'])
        self.assertGreater(guide['evidence_error_count'], 0)
        self.assertEqual(guide['actions'], [])
        self.assertIsNone(guide['sections'][0]['cursor'])
        self.assertIn('空栈', text)
        self.assertIn('重复打印同一文件不能补齐', text)
        self.assertEqual(guide['sections'][0]['detail_omissions']['omitted_direct_callers'], 257)

    def test_budget_recovery_preserves_cache_filters_and_safe_argument_boundaries(self):
        result = dict(self.quality_fixture(), padding='x' * 40000)
        term = "malloc'; $(touch BAD); #"
        cache = self.root / "cache with ' quote"
        code, output, text = self.printed_focus(result, ['--symbol-contains', term, '--buildid-cache', str(cache)])
        self.assertEqual(code, 2)
        self.assertEqual(output['status'], 'output_budget_exceeded')
        self.assertFalse(output['guidance']['summary_complete'])
        action = output['guidance']['actions'][0]
        self.assertEqual(shlex.split(action['command']), action['argv'])
        self.assertIn(term, action['argv'])
        self.assertIn(str(cache), action['argv'])
        self.assertEqual(action['kind'], 'read_only_print')
        self.assertNotIn('--execute', action['argv'])
        self.assertEqual(action['argv'][action['argv'].index('--max-bytes') + 1], '65536')
        self.assertIn('尚未打印完整', text)

    def test_maximum_budget_recovers_by_explicit_smaller_top_not_unbounded_limit(self):
        _, output, _ = self.printed_focus(dict(self.quality_fixture(), padding='x' * 100000), ['--max-bytes', '65536'])
        argv = output['guidance']['actions'][0]['argv']
        self.assertEqual(argv[argv.index('--top-callers') + 1], '1')
        self.assertEqual(argv[argv.index('--top-addresses') + 1], '1')
        self.assertEqual(argv[argv.index('--max-bytes') + 1], '65536')

    def test_complete_decode_top_selection_is_not_missing_sample_evidence(self):
        result = self.quality_fixture()
        result['status'] = 'complete'
        result['events'][0]['invalid_samples'] = result['events'][0]['empty_stack_samples'] = 0
        code, output, text = self.printed_focus(result)
        self.assertEqual(code, 0)
        self.assertEqual(output['guidance']['evidence_error_count'], 0)
        self.assertEqual(output['guidance']['detail_status'], 'known_omissions')
        self.assertIn('仍有省略', text)

    def test_decode_timeout_offers_diagnosis_without_rerunning_rpc(self):
        result = self.quality_fixture()
        result['decode']['status'] = 'timeout'
        _, output, _ = self.printed_focus(result)
        action = output['guidance']['actions'][0]
        self.assertEqual(action['kind'], 'read_only_diagnose')
        self.assertIn('--inspect', action['argv'])
        self.assertNotIn('--execute', action['argv'])

    def test_unavailable_focus_prints_copyable_diagnostic(self):
        with mock.patch.object(focus, 'focus', side_effect=FileNotFoundError('missing raw')), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            code = focus.main([str(self.root), '--run-id', '0000-test', '--role', 'client'])
        output = json.loads(out.getvalue())
        self.assertEqual(code, 2)
        self.assertEqual(output['status'], 'unavailable')
        self.assertEqual(output['guidance']['actions'][0]['kind'], 'read_only_diagnose')

    def test_budget_fallback_is_bounded_even_with_sixteen_event_quality_tables(self):
        result = self.quality_fixture()
        result['events'] = [dict(result['events'][0], event='event-' + str(i),
            malformed_frame_samples=7, depth_limit_exceeded_samples=9, zero_period_samples=2)
            for i in range(16)]
        result['padding'] = 'x' * 20000
        _, output, text = self.printed_focus(result, ['--max-bytes', '8192'])
        self.assertLessEqual(len(json.dumps(output, ensure_ascii=False, separators=(',', ':')).encode()) + 1, 8192)
        self.assertEqual(output['status'], 'output_budget_exceeded')
        self.assertGreater(output['guidance']['sections'][0]['omitted_error_details'], 16)
        self.assertIn('--max-bytes', text)


if __name__ == '__main__':
    unittest.main()
