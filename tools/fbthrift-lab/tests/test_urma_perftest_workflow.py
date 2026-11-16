import base64
import copy
import json
from pathlib import Path
import socket
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import urma_perftest_workflow as sdk
from host_agent import Agent
from synthetic_sdk_fixtures import capability_probes


def probes():
    return capability_probes()


class SdkWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.paths = []
        for i, value in enumerate(probes()):
            path = self.root / ('probe%d.json' % i)
            path.write_text(json.dumps(value))
            self.paths.append(path)

    def tearDown(self):
        self.temp.cleanup()

    def plan(self):
        return sdk.make_plan(*self.paths, 'root@host', '76.53.151.39', self.root / 'out')

    def bind_plan(self):
        return sdk.make_plan(*self.paths, 'root@host', '76.53.151.39', self.root / 'out', bind_check=True)

    def default_order_plan(self):
        return sdk.make_plan(*self.paths, 'root@host', '76.53.151.39', self.root / 'out',
                             order_policy='tool-default')

    def focused_plan(self, observe=False):
        return sdk.make_plan(*self.paths, 'root@host', '76.53.151.39', self.root / 'out',
                             order_policy='tool-default', selected_case='send_bw', sample_resources=observe)

    def test_focused_send_bw_is_original_three_cases_without_argv_change(self):
        full, focused = self.default_order_plan(), self.focused_plan()
        self.assertEqual(focused['cases'], [case for case in full['cases'] if case['case'] == 'send_bw'])
        self.assertEqual([case['index'] for case in focused['cases']], [1, 11, 12])
        self.assertEqual([case['repeat'] for case in focused['cases']], [0, 1, 2])
        self.assertNotIn('resource_sampling', full)
        self.assertNotIn('resource_sampling', focused)
        self.assertEqual(self.focused_plan(True)['resource_sampling']['maximum_samples_per_endpoint'], 12)
        for kwargs in ({'selected_case': 'read_bw'}, {'sample_resources': True},
                       {'bind_check': True, 'selected_case': 'send_bw'}):
            with self.assertRaises(ValueError):
                sdk.make_plan(*self.paths, 'root@host', '76.53.151.39', self.root / 'out', **kwargs)

    def test_focused_main_is_plan_only_and_reports_three_not18(self):
        output = self.root / 'focused'
        argv = ['--server-probe', str(self.paths[0]), '--client-probe', str(self.paths[1]),
                '--peer', 'root@host', '--output', str(output), '--case', 'send_bw',
                '--sample-resources', '--order-policy', 'tool-default']
        with patch.object(sdk, 'execute_plan', side_effect=AssertionError('load attempted')), \
             patch.object(sdk, 'emit') as emit:
            self.assertEqual(sdk.main(argv), 0)
        self.assertEqual(emit.call_args.args[0]['cases'], 1)
        self.assertEqual(emit.call_args.args[0]['process_pairs'], 3)
        self.assertIn('resource_sampling', emit.call_args.args[0])

    def test_focused_execution_summarizes_only_selected_condition(self):
        plan = self.focused_plan()
        records = [self.finished_record(case) for case in plan['cases']]
        with patch('next_step.active_runners', return_value=[]), \
             patch.object(sdk, 'execute_pair', side_effect=records) as execute, patch.object(sdk, 'emit'):
            self.assertEqual(sdk.execute_plan(plan, self.root), 0)
        self.assertEqual(execute.call_count, 3)
        saved = json.loads((self.root / 'summary.json').read_text())
        self.assertEqual(saved['end']['expected'], 3)
        self.assertEqual([r['case'] for r in saved['conditions']], ['send_bw'])

    def test_resource_failure_stops_remaining_focused_runs_without_relabeling_workload(self):
        plan = self.focused_plan(True)
        record = self.finished_record(plan['cases'][0])
        record['endpoints']['client']['resources'] = {'status': 'insufficient_samples', 'delta': None}
        record['endpoints']['server'] = {'resources': {'status': 'insufficient_samples', 'delta': None}}
        with patch('next_step.active_runners', return_value=[]), \
             patch.object(sdk, 'execute_pair', return_value=record) as execute, patch.object(sdk, 'emit'):
            self.assertEqual(sdk.execute_plan(plan, self.root), 2)
        self.assertEqual(execute.call_count, 1)
        self.assertEqual(record['status'], 'completed')
        saved = json.loads((self.root / 'summary.json').read_text())
        self.assertEqual(saved['end']['resource_status'], 'incomplete')

    def test_resource_sampling_is_bounded_and_unsupported_does_not_invent_counts(self):
        from test_sdk_resources import sample
        for unsupported in (False, True):
            with self.subTest(unsupported=unsupported):
                output = self.root / str(unsupported); output.mkdir()
                plan = self.focused_plan(True)
                factory, created = self.fake_host()
                original = factory.rpc
                clock, counts = [1.0], {'server': 0, 'client': 0}
                def rpc(host, op, **kwargs):
                    if op == 'sdk_snapshot':
                        self.assertLessEqual(kwargs['rpc_timeout'], 5)
                        counts[host.role] += 1
                        if unsupported:
                            raise ValueError('unsupported operation')
                        return sample(clock[0], int(clock[0] * 100))
                    if op == 'poll' and host.started and clock[0] < 16:
                        return {host.role: {'returncode': None}}
                    return original(host, op, **kwargs)
                factory.rpc = rpc
                factory.read = lambda host, path, limit: (b'' if path.endswith('stderr') else
                    b'bytes iterations BW peak[MB/sec] BW average[MB/sec] MsgRate[Mpps]\n64 10000 0 100 1\n')
                with patch.object(sdk.time, 'monotonic', side_effect=lambda: clock[0]), \
                     patch.object(sdk.time, 'sleep', side_effect=lambda delay: clock.__setitem__(0, clock[0] + delay)):
                    result = sdk.execute_pair(plan, plan['cases'][0], output, factory)
                self.assertEqual(result['status'], 'completed')
                self.assertTrue(all(host.closed and host.stopped for host in created))
                self.assertEqual(sdk.compact_run(result)['argv'], plan['cases'][0]['argv'])
                for role in ('server', 'client'):
                    self.assertEqual(counts[role], 1 if unsupported else 12)
                    summary = result['endpoints'][role]['resources']
                    self.assertEqual(summary['status'], 'insufficient_samples' if unsupported else 'valid')
                    if unsupported:
                        self.assertIsNone(summary['delta'])
                        self.assertIn('unsupported operation', summary['errors'][0])
                    saved = json.loads((output / '01-send_bw' / (role + '.resources.json')).read_text())
                    self.assertEqual(len(saved['observations']), 0 if unsupported else 12)

    def test_resource_artifact_failure_cannot_skip_cleanup_or_replace_workload_error(self):
        for failed_load in (False, True):
            for failure in ('save', 'summary'):
                with self.subTest(failed_load=failed_load, failure=failure):
                    output = self.root / (failure + str(failed_load)); output.mkdir()
                    plan = self.focused_plan(True)
                    factory, created = self.fake_host({'exit': failed_load})
                    original_rpc = factory.rpc
                    def rpc(host, op, **kwargs):
                        if op == 'sdk_snapshot':
                            return {'status': 'unavailable'}
                        return original_rpc(host, op, **kwargs)
                    factory.rpc = rpc
                    factory.read = lambda host, path, limit: (b'' if path.endswith('stderr') else
                        b'bytes iterations BW peak[MB/sec] BW average[MB/sec] MsgRate[Mpps]\n64 10000 0 100 1\n')
                    real_dump, real_summary = sdk.dump_json, sdk.resource_summary
                    def dump(path, value):
                        if path.name.endswith('.resources.json'):
                            self.assertTrue(all(host.closed and host.stopped for host in created))
                            if failure == 'save': raise OSError('resource write failed')
                        return real_dump(path, value)
                    def summarize(*args):
                        self.assertTrue(all(host.closed and host.stopped for host in created))
                        if failure == 'summary': raise ValueError('resource summary failed')
                        return real_summary(*args)
                    with patch.object(sdk, 'dump_json', side_effect=dump), \
                         patch.object(sdk, 'resource_summary', side_effect=summarize):
                        result = sdk.execute_pair(plan, plan['cases'][0], output, factory)
                    self.assertEqual(result['status'], 'failed' if failed_load else 'completed')
                    self.assertTrue(all(host.closed and host.stopped for host in created))
                    if failed_load:
                        self.assertIn('perftest endpoint returned nonzero', result['error'])
                    for role in ('server', 'client'):
                        self.assertEqual(result['endpoints'][role]['resources']['status'],
                                         'save_error' if failure == 'save' else 'summary_error')

    def test_missing_endpoint_resources_prevents_focused_continuation(self):
        plan = self.focused_plan(True)
        record = self.finished_record(plan['cases'][0])
        record['endpoints']['client']['resources'] = {'status': 'valid'}
        with patch('next_step.active_runners', return_value=[]), \
             patch.object(sdk, 'execute_pair', return_value=record) as execute, patch.object(sdk, 'emit'):
            self.assertEqual(sdk.execute_plan(plan, self.root), 2)
        self.assertEqual(execute.call_count, 1)

    def test_tool_default_changes_only_order_option_in_all_18_conditions(self):
        original, changed = self.plan(), self.default_order_plan()
        self.assertEqual(original['order_policy'], 'explicit-ol')
        self.assertEqual(changed['order_policy'], 'tool-default')
        self.assertEqual(changed['order_contract']['effective_default_order'], 'unknown')
        self.assertEqual(len(changed['cases']), 18)
        for left, right in zip(original['cases'], changed['cases']):
            self.assertEqual(right['order_policy'], 'tool-default')
            for role in ('server', 'client'):
                argv = list(left['argv'][role])
                at = argv.index('--order_type')
                self.assertEqual(argv[at + 1], '3')
                del argv[at:at + 2]
                self.assertEqual(argv, right['argv'][role])
                self.assertEqual(argv[argv.index('-I') + 1], '0')
            self.assertEqual({key: value for key, value in left.items() if key not in ('argv', 'order_policy')},
                             {key: value for key, value in right.items() if key not in ('argv', 'order_policy')})

    def test_fixed_bind_variants_reject_tool_default_override(self):
        with self.assertRaisesRegex(ValueError, 'fixed diagnostic variants'):
            sdk.make_plan(*self.paths, 'root@host', '76.53.151.39', self.root / 'out',
                          bind_check=True, order_policy='tool-default')
        with self.assertRaisesRegex(ValueError, 'order policy must'):
            sdk.make_plan(*self.paths, 'root@host', '76.53.151.39', self.root / 'out', order_policy='guess')

    def test_bind_variants_are_exactly_three_gated_configurations(self):
        plan = self.bind_plan()
        self.assertEqual(plan['kind'], 'urma_sdk_bind_check')
        self.assertEqual(len(plan['cases']), 3)
        self.assertEqual(len({case['port'] for case in plan['cases']}), 3)
        first, second, third = plan['cases']
        for role in ('server', 'client'):
            a, b, c = [list(case['argv'][role]) for case in plan['cases']]
            self.assertEqual(a[:4], self.plan()['cases'][0]['argv'][role][:4])
            self.assertEqual(a[a.index('-I') + 1], '128')
            self.assertEqual(a[a.index('-n') + 1], '10000')
            for flag in ('--order_type', '-T', '-R', '-C', '-Q', '-l', '-r', '-J', '--aggr_mode'):
                self.assertNotIn(flag, a)
            b[b.index('-P') + 1] = a[a.index('-P') + 1]
            at = b.index('--order_type')
            self.assertEqual(b[at + 1], '3')
            del b[at:at + 2]
            self.assertEqual(a, b)
            c[c.index('-P') + 1] = self.plan()['cases'][0]['argv'][role][self.plan()['cases'][0]['argv'][role].index('-P') + 1]
            self.assertEqual(c, self.plan()['cases'][0]['argv'][role])
        self.assertIn('combined configuration change', third['comparison'])
        self.assertTrue(all('repeat' not in case for case in plan['cases']))

    def test_bind_inline_capacity_is_required_without_changing_formal_baseline(self):
        for change in ({'status': 'missing'}, {'status': 'available', 'value': '127'}):
            for role in (0, 1):
                with self.subTest(change=change, role=role):
                    for i, value in enumerate(probes()):
                        if i == role:
                            value['device_inventory']['devices'][0]['attributes']['max_jfs_inline_size'] = change
                        self.paths[i].write_text(json.dumps(value))
                    with self.assertRaisesRegex(ValueError, 'max_jfs_inline_size >= 128'):
                        self.bind_plan()
                    self.assertEqual(len(self.plan()['cases']), 18)

    def test_recorded_help_is_enough_without_supported_version_or_bond_flags(self):
        plan = self.plan()
        self.assertEqual(len(plan['cases']), 18)
        self.assertEqual(plan['cases'][0]['case'], 'send_lat')
        self.assertEqual(len({c['port'] for c in plan['cases']}), 18)
        for name, _, _ in sdk.CASES:
            self.assertEqual(sum(c['case'] == name for c in plan['cases']), 3)
        for case in plan['cases']:
            for role in ('server', 'client'):
                argv = case['argv'][role]
                self.assertIn('--ctp', argv)
                self.assertNotIn('--bond_mode', argv)
                self.assertNotIn('--bond_level', argv)
                self.assertNotIn('--bw_unit', argv)
                self.assertNotIn('-e', argv)
                self.assertEqual(argv[argv.index('-I') + 1], '0')
            self.assertNotIn('-S', case['argv']['server'])
            self.assertIn('-S', case['argv']['client'])
        self.assertEqual(plan['probes']['server']['version_identity'], 'unknown')

    def test_missing_required_option_and_small_device_capability_refused(self):
        for mutate in (lambda p: p['help']['options'].update(ctp='not_advertised'),
                       lambda p: p['device_inventory']['devices'][0]['attributes']['max_jfs_depth'].update(value='16'),
                       lambda p: p.update(binary_unchanged_after_commands=False)):
            value = probes()[0]; mutate(value); self.paths[0].write_text(json.dumps(value))
            with self.assertRaises(ValueError): self.plan()

    def test_loader_failure_never_waived_as_unsupported_version(self):
        value = probes()[0]
        value['version']['text'] = "loader: error opening shared library\nunrecognized option '--version'"
        self.paths[0].write_text(json.dumps(value))
        with self.assertRaisesRegex(ValueError, 'version probe failed'): self.plan()

    def test_saved_complete_help_flag_does_not_override_failure_status(self):
        for change in ({'status': 'timeout'}, {'status': 'output_limit'},
                       {'returncode': -15}, {'returncode': None}, {'returncode': True}):
            with self.subTest(change=change):
                value = probes()[0]
                value['help'].update(change)
                self.paths[0].write_text(json.dumps(value))
                with self.assertRaisesRegex(ValueError, 'complete option help'):
                    self.plan()

    def test_binary_mismatch_and_duplicate_eid_refused(self):
        for mutate in (lambda p: p['binary'].update(sha256='a' * 64),
                       lambda p: p['device_inventory']['devices'][0]['eid'].update(value=probes()[0]['device_inventory']['devices'][0]['eid']['value'])):
            value = probes()[1]; mutate(value); self.paths[1].write_text(json.dumps(value))
            with self.assertRaises(ValueError): self.plan()

    def test_argv_and_ports_cannot_inject_extra_arguments(self):
        for peer in ('-oProxyCommand=bad', 'host extra', ''):
            with self.assertRaises(ValueError):
                sdk.make_plan(*self.paths, peer, '76.53.151.39', self.root / 'out')
        with self.assertRaises(ValueError):
            sdk.make_plan(*self.paths, 'host', '76.53.151.39;id', self.root / 'out')
        with self.assertRaises(ValueError):
            sdk.make_plan(*self.paths, 'host', '76.53.151.39', self.root / 'out', 65530)

    def test_table_preserves_units_and_refuses_nan_or_duplicate(self):
        case = {'case': 'send_bw', 'bytes': 64}
        header = ' bytes iterations BW peak[MB/sec] BW average[MB/sec] MsgRate[Mpps]\n'
        row = '64 10000 0 512.5 8.125\n'
        result = sdk.table_readout(header + row, case)
        self.assertEqual(result['status'], 'valid')
        self.assertEqual(result['tables'][0]['values'][3], 512.5)
        self.assertIn('MB/sec', result['tables'][0]['header'])
        for text in (row, header + row + row, header + row.replace('512.5', 'nan'),
                     header + row.replace('64 ', '65 ')):
            self.assertNotEqual(sdk.table_readout(text, case)['status'], 'valid')

    def test_latency_requires_exactly_10000_integer_iterations(self):
        header = ('bytes iterations t_min[us] t_max[us] t_median[us] t_avg[us] '
                  't_stdev[us] 99%[us] 99.9%[us] 99.99%[us] 99.999%[us]\n')
        for iterations in ('1', '9999', '10001', '10000.5', '0'):
            with self.subTest(iterations=iterations):
                text = header + '64 ' + iterations + ' 1 3 2 2 0.1 2 3 3 3\n'
                self.assertNotEqual(sdk.table_readout(text, {'case': 'send_lat', 'bytes': 64})['status'], 'valid')
        self.assertEqual(sdk.table_readout(header + '64 10000 1 3 2 2 0.1 2 3 3 3\n',
                                          {'case': 'send_lat', 'bytes': 64})['status'], 'valid')

    def fake_host(self, failures=None):
        failures = failures or {}
        created = []
        class FakeHost:
            def __init__(self, config):
                self.role = 'client' if config else 'server'
                self.started = False; self.stopped = False; self.closed = False
                created.append(self)
            def initialize(self, root, repos, binaries, probe):
                return {'metadata': {'binaries': {binaries[0]: {'status': 'valid',
                    'sha256': probes()[0]['binary']['sha256'] if not failures.get('hash') else 'a'*64}}}}
            def rpc(self, op, **kw):
                if op == 'start': self.started = True; return {'pid': 123, 'start_ticks': 1}
                if op == 'listening':
                    if failures.get('ready'): raise TimeoutError('readiness failure')
                    return {'status': 'listening'}
                if op == 'poll':
                    return {self.role: {'returncode': 1 if failures.get('exit') else 0}} if self.started else {}
                if op == 'stop': self.stopped = True; return {'returncode': 0}
                if op == 'read':
                    raw = self.read(kw['name'], kw['limit'])
                    return ({'status': 'valid', 'data_b64': base64.b64encode(raw).decode()}
                            if raw is not None else {'status': 'not_found'})
                if op == 'child_journal':
                    if failures.get('journal'): raise OSError('journal unavailable')
                    return {'status': 'empty', 'scope': 'owned stopped child'}
                raise AssertionError(op)
            def read(self, path, limit):
                if path.endswith('stderr'): return failures.get('stderr', b'')
                if failures.get('read'): raise OSError('read failed')
                if failures.get('table'): return b'no result\n'
                return b' bytes iterations t_min[us] t_max[us] t_median[us] t_avg[us] t_stdev[us] 99%[us] 99.9%[us] 99.99%[us] 99.999%[us]\n64 10000 1 3 2 2 0.1 2 3 3 3\n'
            def close(self): self.closed = True
        return FakeHost, created

    def test_owned_both_endpoints_finish_and_result_is_saved(self):
        factory, created = self.fake_host()
        result = sdk.execute_pair(self.plan(), self.plan()['cases'][0], self.root, factory)
        self.assertEqual(result['status'], 'completed')
        self.assertTrue(all(h.closed and h.stopped for h in created))
        self.assertEqual(result['endpoints']['client']['table']['status'], 'valid')
        self.assertTrue((self.root/'00-send_lat/run.json').is_file())

    def test_exact_bind_error_is_classified_without_guessing_from_warnings(self):
        warnings = (b'Warning: ctp should set priority to 7.\n'
                    b'Set jetty id 0, actually jetty id 2051\n')
        for suffix, stage in ((b'Failed to bind jetty: 0!\n', 'bind_jetty'),
                              (b'failed to bind unknown thing\n', 'unknown'), (b'', 'unknown')):
            with self.subTest(stage=stage, suffix=suffix):
                output = self.root / ('classification-' + str(len(list(self.root.iterdir())))); output.mkdir()
                factory, created = self.fake_host({'exit': True, 'stderr': warnings + suffix})
                plan = self.bind_plan()
                result = sdk.execute_pair(plan, plan['cases'][0], output, factory)
                self.assertEqual(result['failure_stage'], stage)
                self.assertEqual(result['event'], 'sdk_bind_run')
                self.assertTrue(all(host.stopped and host.closed for host in created))
                self.assertTrue(all(endpoint['failure_journal']['status'] == 'empty'
                                    for endpoint in result['endpoints'].values()))
                if stage == 'bind_jetty':
                    self.assertEqual(result['endpoints']['server']['failure_evidence']['text'],
                                     'Failed to bind jetty: 0!')

    def test_synthetic_multiline_bind_failure_preserves_index_not_errno(self):
        # Deliberately different endpoint indices; warnings alone are not an
        # error classification and an index must never become a return code.
        for index in (0, 7):
            text = ('Warning: ctp should set priority to 7.\n'
                    'Set jetty id 0, actually jetty id 2048\n'
                    f'  Failed to bind jetty: {index}!  \n'
                    'Failed to create resources.\n')
            evidence = sdk.stderr_failure_evidence(text)
            self.assertEqual(evidence['stage'], 'bind_jetty')
            self.assertEqual(evidence['text'], f'Failed to bind jetty: {index}!')
            self.assertIn('index, not return code', evidence['scope'])

    def test_bind_journal_failure_does_not_replace_original_endpoint_failure(self):
        factory, created = self.fake_host({'exit': True, 'journal': True,
                                           'stderr': b'Failed to bind jetty: 0!\n'})
        plan = self.bind_plan()
        result = sdk.execute_pair(plan, plan['cases'][0], self.root, factory)
        self.assertIn('perftest endpoint returned nonzero', result['error'])
        self.assertEqual(result['failure_stage'], 'bind_jetty')
        self.assertTrue(all(endpoint['failure_journal']['status'] == 'unavailable'
                            for endpoint in result['endpoints'].values()))
        self.assertTrue(all(host.closed for host in created))

    def test_bind_journal_is_after_both_stops_and_before_own_close(self):
        factory, created = self.fake_host({'exit': True})
        original = factory.rpc
        observed = []
        def ordered(host, op, **kwargs):
            if op == 'child_journal':
                self.assertTrue(all(item.stopped for item in created))
                self.assertFalse(host.closed)
                self.assertEqual(kwargs['role'], host.role)
                self.assertEqual(kwargs['rpc_timeout'], 10)
                observed.append(host.role)
            return original(host, op, **kwargs)
        factory.rpc = ordered
        plan = self.bind_plan()
        sdk.execute_pair(plan, plan['cases'][0], self.root, factory)
        self.assertEqual(observed, ['server', 'client'])

    def test_formal_baseline_never_requests_failure_journal(self):
        factory, _ = self.fake_host({'exit': True})
        original = factory.rpc
        def no_journal(host, op, **kwargs):
            self.assertNotEqual(op, 'child_journal')
            return original(host, op, **kwargs)
        factory.rpc = no_journal
        result = sdk.execute_pair(self.plan(), self.plan()['cases'][0], self.root, factory)
        self.assertTrue(all('failure_journal' not in endpoint for endpoint in result['endpoints'].values()))

    def test_default_order_failure_collects_journal_only_after_both_stops(self):
        factory, created = self.fake_host({'exit': True, 'stderr': b'Failed to bind jetty: 0!\n'})
        original = factory.rpc
        observed = []
        def checked(host, op, **kwargs):
            if op == 'child_journal':
                self.assertTrue(all(item.stopped for item in created))
                self.assertFalse(host.closed)
                self.assertEqual(kwargs['rpc_timeout'], 10)
                observed.append(host.role)
            return original(host, op, **kwargs)
        factory.rpc = checked
        plan = self.default_order_plan()
        result = sdk.execute_pair(plan, plan['cases'][0], self.root, factory)
        self.assertEqual(observed, ['server', 'client'])
        self.assertEqual(result['failure_stage'], 'bind_jetty')
        self.assertIn('perftest endpoint returned nonzero', result['error'])
        self.assertTrue(all(endpoint['failure_journal']['status'] == 'empty'
                            for endpoint in result['endpoints'].values()))

    def test_default_order_success_does_not_request_journal(self):
        factory, _ = self.fake_host()
        original = factory.rpc
        def no_journal(host, op, **kwargs):
            self.assertNotEqual(op, 'child_journal')
            return original(host, op, **kwargs)
        factory.rpc = no_journal
        plan = self.default_order_plan()
        result = sdk.execute_pair(plan, plan['cases'][0], self.root, factory)
        self.assertEqual(result['status'], 'completed')
        self.assertTrue(all('failure_journal' not in endpoint for endpoint in result['endpoints'].values()))

    def test_default_order_journal_error_preserves_workload_error(self):
        factory, created = self.fake_host({'exit': True, 'journal': True})
        plan = self.default_order_plan()
        result = sdk.execute_pair(plan, plan['cases'][0], self.root, factory)
        self.assertEqual(result['status'], 'failed')
        self.assertIn('perftest endpoint returned nonzero', result['error'])
        self.assertTrue(all(endpoint['failure_journal']['status'] == 'unavailable'
                            for endpoint in result['endpoints'].values()))
        self.assertTrue(all(host.stopped and host.closed for host in created))

    def test_bind_output_retains_each_argv_table_and_complete_short_configuration(self):
        factory, _ = self.fake_host()
        original = factory.read
        configuration = b'URMA_SEND Latency Test\n' + b' Device setting : captured\n' * 100
        def with_config(host, path, limit):
            return (configuration if path.endswith('stdout') else b'') + original(host, path, limit)
        factory.read = with_config
        plan = self.bind_plan()
        record = sdk.execute_pair(plan, plan['cases'][1], self.root, factory)
        compact = sdk.compact_run(record)
        self.assertEqual(record['failure_stage'], None)
        self.assertEqual(compact['argv'], plan['cases'][1]['argv'])
        for endpoint in compact['endpoints'].values():
            self.assertEqual(endpoint['stdout']['omitted_bytes'], 0)
            self.assertIn('Device setting : captured', endpoint['stdout']['text'])
            self.assertEqual(endpoint['table']['status'], 'valid')
            self.assertNotIn('failure_journal', endpoint)
            self.assertIn('not proof', endpoint['linked_libraries']['scope'])

    def test_failure_stops_only_owned_processes_harvests_and_never_accepts_no_table(self):
        for failure in ('hash', 'ready', 'exit', 'read', 'table'):
            output = self.root / failure; output.mkdir()
            factory, created = self.fake_host({failure: True})
            result = sdk.execute_pair(self.plan(), self.plan()['cases'][0], output, factory)
            self.assertEqual(result['status'], 'failed', failure)
            self.assertTrue(all(h.closed for h in created), failure)
            self.assertTrue(all(h.stopped for h in created if h.started), failure)

    def test_missing_output_is_not_an_empty_successful_file(self):
        for role in ('server', 'client'):
            for stream in ('stdout', 'stderr'):
                with self.subTest(role=role, stream=stream):
                    output = self.root / (role + '-' + stream); output.mkdir()
                    factory, created = self.fake_host()
                    original_read = factory.read
                    def missing(host, path, limit):
                        return None if path == role + '.' + stream else original_read(host, path, limit)
                    factory.read = missing
                    result = sdk.execute_pair(self.plan(), self.plan()['cases'][0], output, factory)
                    self.assertEqual(result['status'], 'failed')
                    self.assertIn(stream, result['endpoints'][role]['missing_streams'])
                    self.assertFalse((output / '00-send_lat' / (role + '.' + stream)).exists())
                    self.assertTrue(all(host.closed and host.stopped for host in created))

    def test_late_server_start_cannot_certify_ready_or_completed(self):
        factory, created = self.fake_host()
        original_rpc = factory.rpc
        clock = [0.0]
        starts = []
        def late(host, op, **kw):
            if op == 'start':
                starts.append(host.role)
                self.assertLessEqual(kw['rpc_timeout'], 5)
                clock[0] += 100
            return original_rpc(host, op, **kw)
        factory.rpc = late
        with patch.object(sdk.time, 'monotonic', side_effect=lambda: clock[0]):
            result = sdk.execute_pair(self.plan(), self.plan()['cases'][0], self.root, factory)
        self.assertEqual(result['status'], 'failed')
        self.assertIn('readiness deadline exceeded after start', result['error'])
        self.assertEqual(result['execution_seconds'], 100)
        self.assertEqual(starts, ['server'])
        self.assertTrue(all(host.closed for host in created))
        self.assertTrue(created[0].stopped)

    def test_poll_uses_remaining_budget_and_late_zero_exit_is_rejected(self):
        factory, created = self.fake_host()
        original_rpc = factory.rpc
        clock = [0.0]
        first_poll = [True]
        def late(host, op, **kw):
            if op == 'start' and host.role == 'client':
                clock[0] = 89.75
            if op == 'poll' and first_poll[0]:
                first_poll[0] = False
                self.assertAlmostEqual(kw['rpc_timeout'], 0.25)
                clock[0] = 90.01
            return original_rpc(host, op, **kw)
        factory.rpc = late
        with patch.object(sdk.time, 'monotonic', side_effect=lambda: clock[0]):
            result = sdk.execute_pair(self.plan(), self.plan()['cases'][0], self.root, factory)
        self.assertEqual(result['status'], 'failed')
        self.assertIn('execution deadline exceeded after poll', result['error'])
        self.assertTrue(all(host.closed and host.stopped for host in created))

    def test_expired_deadline_never_sends_an_rpc(self):
        factory, _ = self.fake_host()
        host = factory({})
        with patch.object(sdk.time, 'monotonic', return_value=10), patch.object(host, 'rpc') as rpc:
            with self.assertRaisesRegex(TimeoutError, 'before start'):
                sdk.rpc_before_deadline(host, 10, 'readiness', 'start')
        rpc.assert_not_called()

    def test_both_endpoints_stop_before_first_read_even_when_read_fails(self):
        factory, created = self.fake_host({'read': True})
        original_rpc = factory.rpc
        read_roles = []
        def checked(host, op, **kw):
            if op == 'read':
                self.assertTrue(all(item.stopped for item in created))
                self.assertEqual(kw['rpc_timeout'], 10)
                read_roles.append(host.role)
            return original_rpc(host, op, **kw)
        factory.rpc = checked
        result = sdk.execute_pair(self.plan(), self.plan()['cases'][0], self.root, factory)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(read_roles, ['server', 'client'])
        self.assertTrue(all(host.closed for host in created))

    def test_one_stop_failure_does_not_prevent_other_stop_or_cleanup(self):
        factory, created = self.fake_host()
        original_rpc = factory.rpc
        events = []
        def failing(host, op, **kw):
            if op in ('stop', 'read'):
                events.append((host.role, op))
            if host.role == 'server' and op == 'stop':
                raise TimeoutError('server control channel failed')
            if op == 'read':
                self.assertTrue(created[0].closed)
                self.assertTrue(created[1].stopped)
            return original_rpc(host, op, **kw)
        factory.rpc = failing
        result = sdk.execute_pair(self.plan(), self.plan()['cases'][0], self.root, factory)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(events[:2], [('server', 'stop'), ('client', 'stop')])
        self.assertNotIn(('server', 'read'), events)
        self.assertIn('stop_error', result['endpoints']['server'])
        self.assertTrue(all(host.closed for host in created))

    def test_interrupt_during_first_stop_still_stops_the_other_endpoint(self):
        factory, created = self.fake_host()
        original_rpc = factory.rpc
        def interrupted(host, op, **kw):
            if host.role == 'server' and op == 'stop':
                raise KeyboardInterrupt()
            return original_rpc(host, op, **kw)
        factory.rpc = interrupted
        result = sdk.execute_pair(self.plan(), self.plan()['cases'][0], self.root, factory)
        self.assertEqual(result['status'], 'failed')
        self.assertTrue(created[1].stopped)
        self.assertTrue(all(host.closed for host in created))
        self.assertIn('KeyboardInterrupt', result['endpoints']['server']['stop_error'])

    def test_execution_lock_rejects_overlap_and_releases_after_failure(self):
        lock = self.root / 'sdk.lock'
        with self.assertRaisesRegex(RuntimeError, 'test failure'):
            with sdk.execution_lock(lock):
                with self.assertRaisesRegex(ValueError, 'another SDK baseline'):
                    with sdk.execution_lock(lock):
                        self.fail('overlapping lock unexpectedly acquired')
                raise RuntimeError('test failure')
        with sdk.execution_lock(lock):
            pass

    def test_main_defaults_to_plan_only_and_never_creates_a_host(self):
        output = self.root / 'plan-only'
        args = ['--server-probe', str(self.paths[0]), '--client-probe', str(self.paths[1]),
                '--peer', 'root@host', '--output', str(output)]
        with patch.object(sdk, 'execute_plan', side_effect=AssertionError('load attempted')), \
             patch.object(sdk, 'Host', side_effect=AssertionError('host attempted')), \
             patch.object(sdk, 'execution_lock', side_effect=AssertionError('execution lock attempted')), \
             patch.object(sdk, 'emit') as emit:
            self.assertEqual(sdk.main(args), 0)
        self.assertEqual(len(json.loads((output / 'plan.json').read_text())['cases']), 18)
        self.assertEqual(emit.call_args.args[0]['event'], 'sdk_plan')
        self.assertFalse(emit.call_args.args[0]['execute'])

    def test_bind_main_remains_plan_only_until_execute_is_explicit(self):
        output = self.root / 'bind-plan-only'
        args = ['--server-probe', str(self.paths[0]), '--client-probe', str(self.paths[1]),
                '--peer', 'root@host', '--output', str(output), '--bind-check']
        with patch.object(sdk, 'execute_plan', side_effect=AssertionError('execution attempted')), \
             patch.object(sdk, 'execution_lock', side_effect=AssertionError('lock attempted')), \
             patch.object(sdk, 'emit') as emit:
            self.assertEqual(sdk.main(args), 0)
        self.assertEqual(json.loads((output / 'plan.json').read_text())['kind'], 'urma_sdk_bind_check')
        self.assertEqual(emit.call_args.args[0]['event'], 'sdk_bind_plan')
        self.assertEqual(emit.call_args.args[0]['process_pairs'], 3)

    def test_main_tool_default_option_is_explicit_and_plan_only(self):
        output = self.root / 'default-order-plan-only'
        args = ['--server-probe', str(self.paths[0]), '--client-probe', str(self.paths[1]),
                '--peer', 'root@host', '--output', str(output), '--order-policy', 'tool-default']
        with patch.object(sdk, 'execute_plan', side_effect=AssertionError('execution attempted')), \
             patch.object(sdk, 'emit') as emit:
            self.assertEqual(sdk.main(args), 0)
        plan = json.loads((output / 'plan.json').read_text())
        self.assertEqual(plan['order_policy'], 'tool-default')
        self.assertEqual(len(plan['cases']), 18)
        self.assertEqual(emit.call_args.args[0]['order_policy'], 'tool-default')

    def finished_record(self, case, unit='MB'):
        header = ('bytes iterations BW peak[' + unit + '/sec] BW average[' + unit +
                  '/sec] MsgRate[Mpps]' if case['case'].endswith('_bw') else
                  'bytes iterations t_min[us] t_max[us] t_median[us] t_avg[us] '
                  't_stdev[us] 99%[us] 99.9%[us] 99.99%[us] 99.999%[us]')
        return {'event': 'sdk_run', **case, 'status': 'completed', 'endpoints': {'client': {
            'table': {'status': 'valid', 'tables': [{'header': header,
                'values': [case['bytes'], 10000, 1, 2, 3] +
                          ([] if case['case'].endswith('_bw') else [2, .1, 2, 3, 3, 3])}]}}}}

    def test_execute_plan_stops_at_first_failure_and_saves_incomplete_summary(self):
        plan = self.plan()
        record = {'event': 'sdk_run', **plan['cases'][0], 'status': 'failed',
                  'error': 'test failure', 'endpoints': {}}
        with patch('next_step.active_runners', return_value=[]), \
             patch.object(sdk, 'execute_pair', return_value=record) as execute, patch.object(sdk, 'emit'):
            self.assertEqual(sdk.execute_plan(plan, self.root), 2)
        execute.assert_called_once()
        saved = json.loads((self.root / 'summary.json').read_text())
        self.assertEqual(saved['end']['status'], 'incomplete')
        self.assertEqual(saved['end']['started'], 1)
        self.assertEqual(saved['end']['completed'], 0)

    def test_default_order_first_pair_remains_gate_for_other_17(self):
        plan = self.default_order_plan()
        record = {'event': 'sdk_run', **plan['cases'][0], 'status': 'failed',
                  'error': 'I0 original queues failed', 'endpoints': {}}
        with patch('next_step.active_runners', return_value=[]), \
             patch.object(sdk, 'execute_pair', return_value=record) as execute, patch.object(sdk, 'emit') as emit:
            self.assertEqual(sdk.execute_plan(plan, self.root), 2)
        execute.assert_called_once()
        saved = json.loads((self.root / 'summary.json').read_text())
        self.assertEqual(saved['end']['order_policy'], 'tool-default')
        self.assertEqual(saved['end']['expected'], 18)
        self.assertEqual(saved['end']['started'], 1)
        self.assertTrue(all(row['order_policy'] == 'tool-default' and row['observed_order_policies'] == []
                            for row in saved['conditions']))
        begin = next(call.args[0] for call in emit.call_args_list if call.args[0]['event'] == 'sdk_begin')
        self.assertEqual(begin['order_policy'], 'tool-default')

    def test_record_policy_must_match_its_planned_policy(self):
        plan = self.default_order_plan()
        wrong = self.finished_record(plan['cases'][0])
        wrong['order_policy'] = 'explicit-ol'
        with patch('next_step.active_runners', return_value=[]), \
             patch.object(sdk, 'execute_pair', return_value=wrong) as execute, patch.object(sdk, 'emit'):
            self.assertEqual(sdk.execute_plan(plan, self.root), 2)
        execute.assert_called_once()
        self.assertEqual(wrong['status'], 'failed')
        self.assertEqual(wrong['failure_stage'], 'contract_validation')

    def test_bind_plan_stops_on_each_possible_first_failure_and_never_runs_baseline(self):
        for failed_index in range(3):
            output = self.root / ('gated-%d' % failed_index); output.mkdir()
            plan = self.bind_plan()
            records = [self.finished_record(case) for case in plan['cases']]
            for record in records:
                record['event'] = 'sdk_bind_run'
            records[failed_index].update(status='failed', failure_stage='bind_jetty')
            with patch('next_step.active_runners', return_value=[]), \
                 patch.object(sdk, 'execute_pair', side_effect=records) as execute, \
                 patch.object(sdk, 'summaries', side_effect=AssertionError('baseline aggregation attempted')), \
                 patch.object(sdk, 'emit') as emit:
                self.assertEqual(sdk.execute_plan(plan, output), 2)
            self.assertEqual(execute.call_count, failed_index + 1)
            saved = json.loads((output / 'summary.json').read_text())
            self.assertEqual(saved['end']['expected'], 3)
            self.assertEqual(saved['end']['started'], failed_index + 1)
            self.assertEqual(saved['end']['completed'], failed_index)
            self.assertEqual(saved['conditions'][failed_index]['failure_stage'], 'bind_jetty')
            self.assertTrue(all(row['status'] == 'not_started'
                                for row in saved['conditions'][failed_index + 1:]))
            self.assertTrue(all(call.args[0]['event'].startswith('sdk_bind_') for call in emit.call_args_list))

    def test_three_bind_successes_are_not_baseline_repetitions(self):
        plan = self.bind_plan()
        records = [self.finished_record(case) for case in plan['cases']]
        for record in records:
            record['event'] = 'sdk_bind_run'
        with patch('next_step.active_runners', return_value=[]), \
             patch.object(sdk, 'execute_pair', side_effect=records) as execute, \
             patch.object(sdk, 'summaries', side_effect=AssertionError('baseline aggregation attempted')), \
             patch.object(sdk, 'emit'):
            self.assertEqual(sdk.execute_plan(plan, self.root), 0)
        self.assertEqual(execute.call_count, 3)
        saved = json.loads((self.root / 'summary.json').read_text())
        self.assertEqual(saved['end']['event'], 'sdk_bind_end')
        self.assertEqual(saved['end']['status'], 'completed')
        self.assertTrue(all('columns_median_min_max' not in row for row in saved['conditions']))
        self.assertEqual(sdk.summaries(records)[0]['completed'], 0)

    def test_execute_plan_refuses_to_certify_mixed_units_as_complete(self):
        plan = self.plan()
        records = [self.finished_record(case, 'MiB' if case['repeat'] == 1 else 'MB')
                   for case in plan['cases']]
        with patch('next_step.active_runners', return_value=[]), \
             patch.object(sdk, 'execute_pair', side_effect=records), patch.object(sdk, 'emit'):
            self.assertEqual(sdk.execute_plan(plan, self.root), 2)
        saved = json.loads((self.root / 'summary.json').read_text())
        self.assertEqual(saved['end']['completed'], 18)
        self.assertEqual(saved['end']['status'], 'incomplete')
        for row in saved['conditions']:
            self.assertEqual(row['status'], 'inconsistent_headers' if row['case'].endswith('_bw') else 'valid')
            if row['case'].endswith('_bw'):
                self.assertIsNone(row['columns_median_min_max'])

    def test_execute_plan_certifies_all_18_consistent_completed_records(self):
        plan = self.plan()
        records = [self.finished_record(case) for case in plan['cases']]
        with patch('next_step.active_runners', return_value=[]), \
             patch.object(sdk, 'execute_pair', side_effect=records) as execute, patch.object(sdk, 'emit'):
            self.assertEqual(sdk.execute_plan(plan, self.root), 0)
        self.assertEqual(execute.call_count, 18)
        saved = json.loads((self.root / 'summary.json').read_text())
        self.assertEqual(saved['end']['status'], 'completed')
        self.assertEqual(saved['end']['summary_issues'], [])
        self.assertTrue(all(row['status'] == 'valid' and row['completed'] == 3
                            for row in saved['conditions']))

    def test_summary_ignores_header_spacing_but_retains_original_headers(self):
        case = self.plan()['cases'][0]
        records = [self.finished_record(case) for _ in range(3)]
        records[1]['endpoints']['client']['table']['tables'][0]['header'] = \
            records[1]['endpoints']['client']['table']['tables'][0]['header'].replace(' ', '   ')
        summary = sdk.summaries(records)[0]
        self.assertEqual(summary['status'], 'valid')
        self.assertEqual(len(summary['observed_headers']), 2)
        self.assertEqual(summary['columns_median_min_max'][0], [64, 64, 64])

    def test_summary_never_averages_different_or_unknown_order_policies(self):
        case = self.plan()['cases'][0]
        records = [self.finished_record(case) for _ in range(3)]
        records[1]['order_policy'] = 'tool-default'
        row = sdk.summaries(records)[0]
        self.assertEqual(row['status'], 'inconsistent_order_policies')
        self.assertIsNone(row['columns_median_min_max'])
        self.assertIsNone(row['order_policy'])
        for record in records: record.pop('order_policy')
        row = sdk.summaries(records)[0]
        self.assertEqual(row['status'], 'unknown_order_policy')
        self.assertIsNone(row['columns_median_min_max'])

    def test_completed_default_order_baseline_retains_contract_on_every_summary(self):
        plan = self.default_order_plan()
        records = [self.finished_record(case) for case in plan['cases']]
        with patch('next_step.active_runners', return_value=[]), \
             patch.object(sdk, 'execute_pair', side_effect=records) as execute, patch.object(sdk, 'emit') as emit:
            self.assertEqual(sdk.execute_plan(plan, self.root), 0)
        self.assertEqual(execute.call_count, 18)
        for call in emit.call_args_list:
            self.assertEqual(call.args[0]['order_policy'], 'tool-default')
        saved = json.loads((self.root / 'summary.json').read_text())
        self.assertTrue(all(row['order_policy'] == 'tool-default' for row in saved['conditions']))

    def test_actual_owned_listener_check_does_not_connect_or_accept_other_socket(self):
        agent = Agent()
        agent.request({'op': 'initialize', 'artifact_dir': str(self.root/'agent')})
        code = "import socket,time; s=socket.socket(); s.bind(('127.0.0.1',0)); s.listen(1); print(s.getsockname()[1],flush=True); time.sleep(10)"
        agent.request({'op': 'start', 'role': 'server', 'argv': [sys.executable, '-u', '-c', code]})
        try:
            deadline = time.monotonic()+3
            while not (self.root/'agent/server.stdout').read_text().strip():
                if time.monotonic() > deadline: self.fail('child not ready')
                time.sleep(0.01)
            port = int((self.root/'agent/server.stdout').read_text())
            self.assertEqual(agent.request({'op':'listening','role':'server','port':port})['status'], 'listening')
            with socket.socket() as other:
                other.bind(('127.0.0.1',0)); other.listen(1)
                self.assertEqual(agent.request({'op':'listening','role':'server','port':other.getsockname()[1]})['status'], 'not_listening')
            with self.assertRaises(ValueError): agent.request({'op':'listening','role':'server','port':0})
        finally:
            agent.close()


if __name__ == '__main__':
    unittest.main()
