import contextlib
import io
import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import convergence_supplement as supplement
import convergence_workflow as workflow
import report_guidance as guidance


class GuidanceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "result ' quoted $(touch NEVER)"
        self.root.mkdir()

    def index(self, phase):
        index = {'convergence_phase': phase, 'capture_status': 'completed',
                 'performance_acceptance': 'pending',
                 'plans': [{'id': 'convergence-' + phase, 'result_relative': 'results/run'}]}
        (self.root / 'workflow-index.json').write_text(json.dumps(index))

    def call(self, function, *args, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            code = function(*args, **kwargs)
        return code, [json.loads(line) for line in out.getvalue().splitlines()], err.getvalue()

    @staticmethod
    def metrics_complete(*args, **kwargs):
        kwargs['output'](json.dumps({'event': 'baseline_end', 'complete': True,
                                    'population_error_count': 0, 'next_condition': None}))

    def test_copyable_command_preserves_hostile_path_without_shell_expansion(self):
        marker = self.root / 'must-not-exist'
        value = "space ' ; $(touch " + str(marker) + ") `touch other`"
        action = guidance.command_action('print', [sys.executable, '-c',
            'import sys; print(sys.argv[1])', value], 'read_only_print', '只打印')
        self.assertEqual(shlex.split(action['command']), action['argv'])
        result = subprocess.run(['bash', '-c', action['command']], capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.rstrip('\n'), value)
        self.assertFalse(marker.exists())
        with self.assertRaises(ValueError):
            guidance.command_action('bad', ['echo', 'x\ny'], 'read_only_print', 'bad')

    def test_quality_partial_is_not_pagination_and_complete_is_only_summary(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()) as machine:
            result = guidance.emit_guidance('profile', 'completed',
                [{'section': 'focus', 'summary_complete': True, 'evidence_errors': 476,
                  'detail_omissions': {'top_addresses': 172}}], stream=out)
        self.assertTrue(result['summary_complete'])
        self.assertEqual(result['evidence_error_count'], 476)
        self.assertEqual(result['detail_status'], 'known_omissions')
        self.assertEqual(result['actions'], [])
        self.assertIn('与输出分页不同', out.getvalue())
        self.assertEqual(json.loads(machine.getvalue())['acceptance'], 'not_established_by_printing')

    def test_guidance_budget_does_not_cut_shell_commands_or_hide_omitted_actions(self):
        actions = [guidance.command_action(str(i), ['printf', '%s', 'x' * 7000],
                   'read_only_print', 'large') for i in range(16)]
        value = guidance.build_guidance('bounded', 'completed',
            [{'section': 'all', 'summary_complete': False}], actions)
        self.assertLessEqual(len(json.dumps(value, ensure_ascii=False).encode()), 32768)
        self.assertGreater(value['omitted_actions'], 0)
        self.assertEqual(len(value['actions']) + value['omitted_actions'], 16)
        for action in value['actions']:
            self.assertEqual(shlex.split(action['command']), action['argv'])
        stream = io.StringIO()
        guidance.human_guidance(value, stream)
        self.assertIn('当前建议清单也不完整', stream.getvalue())

    def test_inventory_missing_or_invalid_index_never_runs_capture(self):
        with mock.patch.object(subprocess, 'Popen') as start:
            code, rows, _ = self.call(guidance.inspect_workflow, self.root)
        self.assertEqual(code, 2)
        self.assertEqual(rows[0]['status'], 'unavailable')
        start.assert_not_called()
        (self.root / 'workflow-index.json').write_text('{"plans": null}')
        code, rows, _ = self.call(guidance.inspect_workflow, self.root)
        self.assertEqual(code, 2)
        self.assertEqual(rows[0]['status'], 'unavailable')

    def test_metric_budget_is_pagination_not_evidence_error_and_resumes_exact_cursor(self):
        self.index('control')
        def page(*args, **kwargs):
            kwargs['output'](json.dumps({'event': 'baseline_end', 'complete': False,
                'next_condition': 7, 'population_error_count': 0, 'error_count': 1,
                'errors': [{'reason': 'stdout_budget_exhausted'}]}))
        with mock.patch.object(workflow, 'print_metrics', side_effect=page):
            code, rows, human = self.call(workflow.print_results, self.root, max_pages=1)
        end = rows[-1]
        self.assertEqual(code, 2)
        self.assertEqual(end['guidance']['evidence_error_count'], 0)
        action = end['guidance']['actions'][0]
        self.assertEqual(action['kind'], 'read_only_print')
        self.assertIn('--print-section metrics --start-condition 7', action['command'])
        self.assertIn(action['command'], human)
        self.assertNotIn('--execute', action['argv'])

    def test_profile_resume_does_not_repeat_completed_metrics(self):
        self.index('perf-record')
        def page(*args, **kwargs):
            kwargs['output'](json.dumps({'event': 'profile_end', 'status': 'page_complete',
                'read_errors': 0, 'next_offset': kwargs['offset'] + 1}))
        with mock.patch.object(workflow, 'print_metrics', side_effect=self.metrics_complete), \
                mock.patch.object(workflow, 'print_profile', side_effect=page):
            code, rows, _ = self.call(workflow.print_results, self.root, max_pages=2)
        action = rows[-1]['guidance']['actions'][0]
        self.assertEqual(code, 2)
        self.assertIn('--print-section profile --profile-offset 2', action['command'])
        def final(*args, **kwargs):
            self.assertEqual(kwargs['offset'], 2)
            kwargs['output'](json.dumps({'event': 'profile_end', 'status': 'page_complete',
                                        'read_errors': 0, 'next_offset': None}))
        with mock.patch.object(workflow, 'print_metrics') as metrics, \
                mock.patch.object(workflow, 'print_profile', side_effect=final):
            code, rows, _ = self.call(workflow.main, action['argv'][3:])
        metrics.assert_not_called()
        self.assertEqual(code, 0)
        self.assertTrue(rows[-1]['guidance']['summary_complete'])

    def test_synthetic_profile_detail_rows_count_each_page_once_without_recapture(self):
        self.index('perf-record')
        # Distinct omission counts make double-counting a prior page visible.
        # These are formatter inputs, not profile samples or real TIDs.
        pages = [
            [
                {'event': 'profile_thread_selection', 'role': 'server', 'omitted_tids': 1},
                {'event': 'profile_thread_selection', 'role': 'client', 'omitted_tids': 2},
                {'event': 'perf_thread', 'report': 'self', 'omitted_symbols': 3},
                {'event': 'perf_thread', 'report': 'self', 'omitted_symbols': 5},
                {'event': 'perf_thread', 'report': 'children', 'omitted_symbols': 7},
                {'event': 'perf_thread', 'report': 'children', 'omitted_symbols': 11},
                {'event': 'profile_end', 'status': 'page_complete',
                 'read_errors': 0, 'next_offset': 1},
            ],
            [
                {'event': 'profile_thread_selection', 'role': 'server', 'omitted_tids': 4},
                {'event': 'profile_thread_selection', 'role': 'client', 'omitted_tids': 6},
                {'event': 'perf_thread', 'report': 'self', 'omitted_symbols': 13},
                {'event': 'perf_thread', 'report': 'self', 'omitted_symbols': 17},
                {'event': 'perf_thread', 'report': 'children', 'omitted_symbols': 19},
                {'event': 'perf_thread', 'report': 'children', 'omitted_symbols': 23},
                {'event': 'profile_end', 'status': 'page_complete',
                 'read_errors': 0, 'next_offset': None},
            ],
        ]
        def profile_page(*args, **kwargs):
            for row in pages[kwargs['offset']]:
                kwargs['output'](json.dumps(row))
        with mock.patch.object(workflow, 'print_metrics', side_effect=self.metrics_complete), \
                mock.patch.object(workflow, 'print_profile', side_effect=profile_page):
            code, rows, human = self.call(workflow.print_results, self.root)
        self.assertEqual(code, 0)
        state = rows[-1]['guidance']
        self.assertTrue(state['summary_complete'])
        self.assertEqual(state['detail_status'], 'known_omissions')
        self.assertEqual(state['sections'][1]['detail_omissions'], {
            'profile_omitted_tids': 13, 'profile_omitted_self_symbol_rows': 38,
            'profile_omitted_children_symbol_rows': 60})
        self.assertEqual(state['actions'], [])
        self.assertIn('60', human)
        with mock.patch.object(workflow, 'print_metrics') as metrics, \
                mock.patch.object(workflow, 'print_profile', side_effect=profile_page):
            code, rows, _ = self.call(workflow.print_results, self.root,
                sections=['profile'], profile_offset=1, max_pages=1)
        metrics.assert_not_called()
        self.assertEqual(code, 0)
        self.assertEqual(rows[-1]['guidance']['sections'][0]['detail_omissions'], {
            'profile_omitted_tids': 10, 'profile_omitted_self_symbol_rows': 30,
            'profile_omitted_children_symbol_rows': 42})
        self.assertEqual(rows[-1]['guidance']['actions'], [])

    def test_cpu_atomic_page_grows_budget_without_skipping_and_stops_at_cap(self):
        self.index('reply-retest')
        def page(*args, **kwargs):
            kwargs['output'](json.dumps({'event': 'end', 'error_count': 0,
                'next_offset': kwargs['offset'], 'stop_reason': 'next_complete_condition_exceeds_remaining_budget'}))
        with mock.patch.object(workflow, 'print_system', side_effect=page), \
                mock.patch.object(workflow, 'print_metrics') as metrics:
            code, rows, _ = self.call(workflow.print_results, self.root, max_bytes=32768,
                                     sections=['cpu'], cpu_offset=4)
        metrics.assert_not_called()
        action = rows[-1]['guidance']['actions'][0]
        self.assertIn('--cpu-offset 4 --max-bytes 65536', action['command'])
        with mock.patch.object(workflow, 'print_system', side_effect=page):
            _, rows, _ = self.call(workflow.print_results, self.root, max_bytes=1048576, sections=['cpu'])
        self.assertEqual(rows[-1]['guidance']['actions'][0]['kind'], 'read_only_diagnose')

    def test_workflow_missing_evidence_and_printer_failure_only_diagnose(self):
        self.index('control')
        before = (self.root / 'workflow-index.json').read_bytes()
        for side_effect in (OSError('missing original'), ValueError('broken decoder')):
            with self.subTest(error=side_effect), mock.patch.object(workflow, 'print_metrics', side_effect=side_effect):
                code, rows, _ = self.call(workflow.print_results, self.root)
            self.assertEqual(code, 2)
            self.assertEqual(rows[-1]['guidance']['evidence_error_count'], 1)
            self.assertEqual({a['kind'] for a in rows[-1]['guidance']['actions']}, {'read_only_diagnose'})
        self.assertEqual((self.root / 'workflow-index.json').read_bytes(), before)
        code, rows, _ = self.call(workflow.main, ['--print-existing', str(self.root / 'missing')])
        self.assertEqual(code, 2)
        self.assertEqual(rows[-1]['event'], 'convergence_error')
        self.assertEqual(rows[-1]['guidance']['actions'][0]['kind'], 'read_only_diagnose')

    def test_existing_completed_output_failure_suggests_printing_not_recapture(self):
        self.index('reply-retest')
        before = (self.root / 'workflow-index.json').read_bytes()
        with mock.patch.object(workflow, 'prepare', side_effect=FileExistsError('existing output')), \
                mock.patch.object(workflow, 'execute') as execute:
            code, rows, _ = self.call(workflow.main, ['--phase', 'reply-retest',
                                                    '--output', str(self.root), '--execute'])
        self.assertEqual(code, 2)
        execute.assert_not_called()
        self.assertEqual(rows[-1]['guidance']['capture_status'], 'completed')
        action = rows[-1]['guidance']['actions'][0]
        self.assertEqual(action['kind'], 'read_only_print')
        self.assertIn('--print-existing', action['argv'])
        self.assertNotIn('--execute', action['argv'])
        self.assertEqual((self.root / 'workflow-index.json').read_bytes(), before)

    def test_supplement_top_threads_are_explicit_not_claimed_full(self):
        def page(*args, **kwargs):
            kwargs['output'](json.dumps({'event': 'end', 'error_count': 0, 'next_offset': None,
                'stop_reason': None, 'omissions': {'threads': 34}}))
        with mock.patch.object(supplement, 'print_system', side_effect=page):
            code, rows, human = self.call(supplement.print_supplement, self.root.parent,
                sections=['app-threads'], thread_limit=4, app_directory=self.root)
        end = rows[-1]
        self.assertEqual(code, 0)  # The selected Top4 summary is complete.
        self.assertEqual(end['guidance']['detail_status'], 'known_omissions')
        action = end['guidance']['actions'][0]
        self.assertIn('--thread-limit 128', action['command'])
        self.assertEqual(action['argv'][-2:], ['--app-directory', str(self.root)])
        self.assertIn('34', human)

    def test_supplement_missing_section_does_not_hide_other_sections(self):
        calls = []
        def page(*args, **kwargs):
            calls.append(kwargs['section'])
            if kwargs['section'] == 'app':
                raise FileNotFoundError('missing.json')
            kwargs['output'](json.dumps({'event': 'end', 'error_count': 0, 'next_offset': None,
                                        'stop_reason': None, 'omissions': {}}))
        with mock.patch.object(supplement, 'print_system', side_effect=page):
            code, rows, _ = self.call(supplement.print_supplement, self.root,
                                      sections=['app', 'app-cpu'])
        self.assertEqual(code, 2)
        self.assertEqual(calls, ['app', 'cpu'])
        self.assertEqual(rows[-1]['sections'][1]['status'], 'complete')
        self.assertEqual(rows[-1]['guidance']['actions'][0]['kind'], 'read_only_diagnose')

    def test_supplement_pagination_uses_section_and_override_not_historical_default(self):
        def page(*args, **kwargs):
            kwargs['output'](json.dumps({'event': 'end', 'error_count': 0,
                'next_offset': kwargs['offset'] + 2, 'stop_reason': None}))
        with mock.patch.object(supplement, 'print_system', side_effect=page):
            code, rows, _ = self.call(supplement.print_supplement, self.root.parent,
                sections=['app-cpu'], offset=3, max_pages=2, app_directory=self.root)
        action = rows[-1]['guidance']['actions'][0]
        self.assertEqual(code, 2)
        self.assertIn('--section app-cpu --offset 7', action['command'])
        self.assertEqual(action['argv'][-1], str(self.root))


if __name__ == '__main__':
    unittest.main()
