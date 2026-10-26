import copy
import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import urma_perftest_terminal as terminal

ROOT = Path(__file__).resolve().parents[3]


class SDKTerminalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        log = ROOT / 'tmp_log/20261026/1403-007'
        records = [json.loads(line) for line in log.read_text().splitlines() if line.startswith('{')]
        self.runs = [r for r in records if r.get('event') == 'sdk_run' and r['case'] == 'send_bw']
        plan = {'kind': 'urma_sdk_baseline', 'order_policy': 'tool-default',
                'order_contract': {'effective_default_order': 'unknown'}, 'cases': []}
        for source in self.runs:
            row = copy.deepcopy(source)
            row['argv'] = {}
            child = self.root / ('%02d-send_bw' % row['index'])
            child.mkdir()
            for role in ('server', 'client'):
                argv = ['numactl', '--physcpubind=' + ('48-51' if role == 'server' else '0-3'),
                    '--membind=' + ('1' if role == 'server' else '0'), '/usr/bin/urma_perftest',
                    'send_bw', '-s', '64', '-D', '10', '-T', '64', '-R', '512', '-C', '2048',
                    '-l', '16', '-r', '16', '-Q', '16', '-N', '-I', '0', '-P', str(row['port'])]
                row['argv'][role] = argv
                endpoint = row['endpoints'][role]
                if row['repeat'] == 0:
                    text = endpoint['configuration_excerpt']['text']
                    self.assertEqual(hashlib.sha256(text.encode()).hexdigest(), endpoint['stdout_sha256'])
                else:
                    # The terminal deliberately omitted these configurations.
                    # Reconstruct test-only saved files from first-run config
                    # and each recorded result table, with NEW fixture hashes.
                    first = self.runs[0]['endpoints'][role]['configuration_excerpt']['text']
                    header = endpoint['table']['tables'][0]['header']
                    text = first.split(' bytes   iterations')[0] + header + '\n' + ' '.join(
                        str(v) for v in endpoint['table']['tables'][0]['values']) + '\n'
                raw = text.encode()
                (child / (role + '.stdout')).write_bytes(raw)
                endpoint['stdout'] = {'text': text[:128], 'bytes': len(raw), 'omitted_bytes': max(0, len(raw) - 128)}
                endpoint['stdout_sha256'] = hashlib.sha256(raw).hexdigest()
            self.write_json(child / 'run.json', row)
            plan['cases'].append({k: row[k] for k in ('index', 'case', 'bytes', 'repeat', 'port', 'order_policy', 'argv')})
        self.write_json(self.root / 'plan.json', plan)

    def tearDown(self):
        self.temp.cleanup()

    @staticmethod
    def write_json(path, value):
        path.write_text(json.dumps(value))

    def run_path(self, index=1):
        return self.root / ('%02d-send_bw' % index) / 'run.json'

    def test_recovers_complete_configuration_of_omitted_repeats_without_execution(self):
        before = {str(p): (p.read_bytes(), p.stat().st_mtime_ns) for p in self.root.rglob('*') if p.is_file()}
        page = terminal.page(self.root)
        self.assertEqual(page[-1]['status'], 'complete')
        self.assertEqual(page[-1]['printed_runs'], 3)
        self.assertIsNone(page[-1]['next_offset'])
        self.assertLessEqual(sum(len(terminal.encoded(row)) for row in page), 32768)
        for row in page[1:-1]:
            for role in ('server', 'client'):
                endpoint = row['endpoints'][role]
                self.assertTrue(endpoint['planned_recorded_argv_equal'])
                stdout = endpoint['stdout']
                self.assertEqual(stdout['evidence_status'], 'complete_and_matches_record')
                self.assertIn('CQ Moderation', stdout['text'])
                self.assertIn('MB/sec', stdout['text'])
        after = {str(p): (p.read_bytes(), p.stat().st_mtime_ns) for p in self.root.rglob('*') if p.is_file()}
        self.assertEqual(before, after)

    def test_mismatched_recorded_argv_and_order_remain_separate(self):
        path = self.run_path(11)
        row = json.loads(path.read_text())
        row['argv']['client'] += ['--order_type', '3']
        row['order_policy'] = 'explicit-ol'
        self.write_json(path, row)
        result = terminal.page(self.root)
        changed = result[2]
        self.assertIn('planned_recorded_identity_mismatch', changed['issues'])
        self.assertIn('client:argv_missing_or_mismatch', changed['issues'])
        self.assertNotEqual(changed['endpoints']['client']['planned_argv'], changed['endpoints']['client']['recorded_argv'])
        self.assertEqual(result[-1]['status'], 'incomplete_or_mismatch')

    def test_missing_stdout_does_not_use_cached_excerpt_or_hash(self):
        (self.run_path(11).parent / 'server.stdout').unlink()
        stdout = terminal.page(self.root)[2]['endpoints']['server']['stdout']
        self.assertEqual(stdout['status'], 'missing')
        self.assertIsNone(stdout['text'])
        self.assertIsNone(stdout['sha256_matches_record'])
        self.assertIsNotNone(stdout['recorded_sha256'])
        self.assertEqual(stdout['evidence_status'], 'incomplete_or_mismatch')

    def test_modified_stdout_is_printed_with_hash_mismatch(self):
        path = self.run_path().parent / 'client.stdout'
        path.write_text(path.read_text().replace('JFS depth           : 64', 'JFS depth           : 32'))
        stdout = terminal.page(self.root)[1]['endpoints']['client']['stdout']
        self.assertEqual(stdout['status'], 'complete')
        self.assertFalse(stdout['sha256_matches_record'])
        self.assertIn('JFS depth           : 32', stdout['text'])
        self.assertEqual(stdout['evidence_status'], 'incomplete_or_mismatch')

    def test_truncated_stdout_never_claims_full_hash(self):
        path = self.run_path().parent / 'server.stdout'
        path.write_bytes(b'x' * (terminal.STDOUT_LIMIT + 100))
        row = terminal.run_context(self.root, json.loads((self.root / 'plan.json').read_text())['cases'][0], 'tool-default')
        stdout = row['endpoints']['server']['stdout']
        self.assertEqual(stdout['status'], 'read_limit')
        self.assertNotIn('sha256', stdout)
        self.assertIsNone(stdout['sha256_matches_record'])
        self.assertEqual(stdout['omitted_bytes'], 100)

    def test_invalid_metadata_and_oversized_plan_fail_bounded(self):
        self.run_path().write_text('{broken')
        page = terminal.page(self.root)
        self.assertEqual(page[1]['run_metadata']['status'], 'invalid_json')
        self.assertEqual(page[-1]['status'], 'incomplete_or_mismatch')
        (self.root / 'plan.json').write_bytes(b' ' * (terminal.PLAN_LIMIT + 1))
        with self.assertRaisesRegex(ValueError, 'read_limit'):
            terminal.page(self.root)

    def test_budget_never_splits_record_or_advances_past_unprinted_run(self):
        full = terminal.page(self.root)
        first_bytes = len(terminal.encoded(full[1]))
        metadata_bytes = len(terminal.encoded(full[0])) + len(terminal.encoded(full[-1]))
        budget = metadata_bytes + first_bytes + 200
        first = terminal.page(self.root, max_bytes=budget)
        self.assertEqual(first[-1]['printed_runs'], 1)
        self.assertEqual(first[-1]['next_offset'], 1)
        self.assertLessEqual(sum(len(terminal.encoded(row)) for row in first), budget)
        rest = terminal.page(self.root, offset=1)
        self.assertEqual([r['index'] for r in first[1:-1] + rest[1:-1]], [1, 11, 12])
        blocked = terminal.page(self.root, max_bytes=metadata_bytes + 200)
        self.assertEqual(blocked[-1]['next_offset'], 0)
        self.assertEqual(blocked[-1]['status'], 'blocked_by_output_budget')
        self.assertEqual(blocked[-1]['blocking_record_bytes'], first_bytes)

    def test_limit_and_cursor_do_not_repeat_first_runs(self):
        one = terminal.page(self.root, limit=1)
        self.assertEqual(one[-1]['next_offset'], 1)
        last = terminal.page(self.root, offset=2, limit=1)
        self.assertEqual([r['index'] for r in last[1:-1]], [12])
        self.assertTrue(last[-1]['page_complete'])
        with self.assertRaises(ValueError): terminal.page(self.root, offset=4)
        with self.assertRaises(ValueError): terminal.page(self.root, limit=4)

    def test_path_metadata_cannot_escape_result_directory(self):
        plan_path = self.root / 'plan.json'
        plan = json.loads(plan_path.read_text())
        plan['cases'][0]['case'] = '../../elsewhere'
        self.write_json(plan_path, plan)
        with self.assertRaisesRegex(ValueError, 'malformed'):
            terminal.page(self.root)

    def test_no_follow_stdout_symlink(self):
        path = self.run_path().parent / 'server.stdout'
        path.unlink()
        path.symlink_to(self.root / 'plan.json')
        stdout = terminal.page(self.root)[1]['endpoints']['server']['stdout']
        self.assertEqual(stdout['status'], 'unreadable')
        self.assertIsNone(stdout['text'])

    def test_cli_returns_two_when_all_printed_but_corrupt(self):
        path = self.run_path(11)
        row = json.loads(path.read_text())
        row['endpoints'] = []
        row['argv'] = []
        self.write_json(path, row)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            rc = terminal.main([str(self.root), '--case', 'send_bw', '--max-bytes', '32768'])
        rows = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(rc, 2)
        self.assertEqual(rows[-1]['printed_runs'], 3)
        self.assertTrue(rows[-1]['page_complete'])
        self.assertEqual(rows[-1]['status'], 'incomplete_or_mismatch')
        self.assertLessEqual(len(output.getvalue().encode()), 32768)


if __name__ == '__main__':
    unittest.main()
