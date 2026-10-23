#!/usr/bin/env python3
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import os_terminal as report
import collect


def source(text):
    return {'status': 'valid', 'text': text}


def snapshot(role='server', host='host-a', time=100, counter=10, pid=20, start=2, boot=1):
    """collect.process_snapshot/host_snapshot field layout, in saved JSONL envelope."""
    return {'role': role, 'host_id': host, 'processes': {role: {
        'record_type': 'proc_snapshot', 'monotonic_begin_ns': time,
        'monotonic_end_ns': time + 1, 'pid': pid, 'page_size': 4096,
        'clock_ticks_per_second': 100,
        'files': {
            'stat': {'status': 'valid', 'values': {'pid': pid, 'start_ticks': start,
                     'resident_pages': counter, 'user_ticks': counter, 'system_ticks': counter // 2}},
            'io': source('\n'.join(f'{key}: {counter}' for key in report.IO)),
            'status': source(f'VmRSS: {counter} kB\nVmSwap: 0 kB\n'),
            'smaps_rollup': source(f'Rss: {counter} kB\nPss: 5 kB\nPrivate_Hugetlb: 2048 kB\nShared_Hugetlb: 0 kB\n'),
            'numa_maps': source('abc default N0=2 kernelpagesize_kB=4\ndef huge N0=3 N1=1 kernelpagesize_kB=2048\n'),
        }}}, 'host': {'record_type': 'host_snapshot', 'monotonic_begin_ns': time + 2,
        'monotonic_end_ns': time + 3, 'files': {
            '/proc/stat': source(f'cpu {counter} 0 3 20 1 2 3 0 0 0\nctxt {counter}\nintr {counter} 0 0\nsoftirq {counter} 0\nbtime {boot}\n'),
            '/proc/meminfo': source('MemAvailable: 500 kB\n'),
            '/proc/net/dev': source('Inter-| Receive | Transmit\n face |bytes packets errs drop fifo frame compressed multicast|bytes packets errs drop fifo colls carrier compressed\n' +
                                    ' eth0: ' + ' '.join([str(counter)] * 16) + '\n'),
            '/proc/pressure/cpu': source(f'some avg10=1.25 avg60=0.50 avg300=0.20 total={counter}\n'),
        }}}


def expand_compact(value):
    """Independent reader of the public table format; verify lossless projection."""
    result = json.loads(json.dumps(value))
    dictionary = result.pop('metric_dictionary')

    def expand(owner):
        metrics = {}
        for table in owner.pop('metric_tables'):
            for row in table['rows']:
                assert len(row) == len(table['columns'])
                fields = dict(zip(table['columns'], row))
                name = fields.pop('name')
                if table['prefix']:
                    name = table['prefix'] + '.' + name
                assert name not in metrics
                fields['unit'] = dictionary['units'][fields.pop('unit_id')]
                fields['status'] = dictionary['statuses'][fields.pop('status_id')]
                window = dictionary['windows'][fields.pop('window_id')]
                fields.update(zip(dictionary['window_columns'], window))
                metrics[name] = fields
        owner['metrics'] = metrics

    for segment in result['segments']:
        expand(segment)
        for kind in ('disks', 'irqs'):
            for device in segment[kind]['records']:
                expand(device)
    return result


class OsTerminalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_sparse_and_raw_irqs_have_identical_deltas_resets_and_identity_checks(self):
        texts = ['CPU0 CPU1\n1: 100 0 queue\n2: 0 0 idle\n3: 1 2 old\n',
                 'CPU0 CPU1\n1: 0 200 queue\n2: 0 20 idle\n3: 2 3 new\n']
        results = []
        for sparse in (False, True):
            rows = [snapshot(time=100), snapshot(time=200, counter=20)]
            for row, text in zip(rows, texts):
                path = self.root / 'interrupts'
                path.write_text(text)
                row['host']['files']['/proc/interrupts'] = collect.read_interrupts(path) if sparse else source(text)
            path = self.save(rows, name='sparse' if sparse else 'raw')
            results.append(report.run_report(path, self.root)['segments'][0]['irqs'])
        self.assertEqual(results[0], results[1])
        metrics = {row['name']: row['metrics']['interrupts'] for row in results[1]['records']}
        self.assertEqual(metrics['1']['status'], 'counter_decreased')
        self.assertEqual(metrics['2']['delta'], 20)
        self.assertEqual(metrics['3']['status'], 'device_identity_changed')

    def test_sparse_invalid_or_partial_capture_never_produces_device_observations(self):
        path = self.root / 'interrupts'
        path.write_text('CPU0 CPU1\n1: 1 0 valid\n2: 0 1 valid\n')
        good = collect.read_interrupts(path)
        bad_records = []
        for field, value in (('status', 'partial'), ('truncated', True),
                             ('representation', 'unknown'), ('cpu_columns', ['CPU0', 'CPU0'])):
            bad_records.append(dict(good, **{field: value}))
        for counts in ([[2, 1]], [[0, -1]], [[0, 1], [0, 2]], [[True, 1]], [[0, 0]], 'bad'):
            bad = json.loads(json.dumps(good))
            bad['rows'][1]['counts'] = counts
            bad_records.append(bad)
        for index, bad in enumerate(bad_records):
            row = snapshot()
            row['host']['files']['/proc/interrupts'] = bad
            saved = self.save([row], name=f'bad-{index}')
            result = report.run_report(saved, self.root)['segments'][0]
            self.assertEqual(result['irqs']['records_total_observed'], 0)

    def test_partial_irq_reason_survives_without_invented_delta(self):
        row = snapshot()
        row['host']['files']['/proc/interrupts'] = {
            'status':'partial', 'representation':'interrupts_sparse_v1',
            'reason':'malformed_per_cpu_counts', 'rows':[], 'cpu_columns':['CPU0','CPU1']}
        result = report.run_report(self.save([row]),self.root)['segments'][0]
        self.assertEqual(result['availability']['interrupts:reason:malformed_per_cpu_counts'],1)
        self.assertEqual(result['irqs']['records_total_observed'],0)


    def save(self, rows, name='0000-abc', workflow=False):
        directory = self.root / ('results/layer' if workflow else '') / name
        directory.mkdir(parents=True)
        (directory / 'run.json').write_text('{}')
        (directory / 'proc.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in rows))
        for role in ('server', 'client'):
            (directory / (role + '-host.json')).write_text(json.dumps({'metadata': {
                'hostname': role + '-host', 'files': {
                    '/proc/sys/kernel/random/boot_id': source(role + '-boot')}}}))
        return directory

    def output(self, root=None, **kwargs):
        lines = []
        code = report.print_report(root or self.root, output=lines.append, **kwargs)
        return code, [json.loads(line) for line in lines], '\n'.join(lines) + '\n'

    def test_real_layout_io_memory_cpu_net_psi_and_page_units(self):
        path = self.save([snapshot(), snapshot(time=200, counter=30)])
        value = report.run_report(path, self.root)
        self.assertFalse(value['read_errors'])
        segment = value['segments'][0]
        m = segment['metrics']
        self.assertEqual(m['process.io.read_bytes']['delta'], 20)
        self.assertEqual(m['process.io.syscr']['unit'], 'calls')
        self.assertEqual(m['process.status.VmRSS']['maximum'], 30 * 1024)
        self.assertEqual(m['process.smaps_rollup.Private_Hugetlb']['minimum'], 2 * 1024 * 1024)
        self.assertEqual(m['process.stat.rss_bytes']['maximum'], 30 * 4096)
        self.assertEqual(m['host.cpu_ticks.user']['delta'], 20)
        self.assertEqual(m['host.net.eth0.tx_bytes']['delta'], 20)
        self.assertEqual(m['host.psi.cpu.some.total']['unit'], 'microseconds')
        self.assertEqual(m['host.psi.cpu.some.avg10']['maximum'], 1.25)
        for size, count in [(4096, 2), (2097152, 3)]:
            metric = m[f'process.numa_pages.node0.kernel_page_bytes_{size}']
            self.assertEqual(metric['maximum'], count)
            self.assertEqual(metric['unit'], 'pages_as_reported')

    def test_two_hosts_keep_independent_clocks_and_role_windows(self):
        path = self.save([snapshot(time=100), snapshot('client', 'host-b', 10000, 100),
                          snapshot(time=200, counter=30), snapshot('client', 'host-b', 10200, 107)])
        rows = report.run_report(path, self.root)['segments']
        self.assertEqual(len(rows), 2)
        self.assertEqual([x['metrics']['process.io.rchar']['delta'] for x in rows], [20, 7])
        self.assertEqual([x['metrics']['process.io.rchar']['begin_ns'] for x in rows], [100, 10000])
        self.assertEqual([x['identity']['metadata_boot_id'] for x in rows], ['server-boot', 'client-boot'])

    def test_interleaved_host_ids_do_not_break_independent_series(self):
        path = self.save([snapshot(time=100), snapshot(host='host-b', time=10000),
                          snapshot(time=200, counter=30), snapshot(host='host-b', time=10100, counter=40)])
        rows = report.run_report(path, self.root)['segments']
        self.assertEqual(len(rows), 2)
        self.assertEqual([x['metrics']['process.io.rchar']['delta'] for x in rows], [20, 30])

    def test_counter_decrease_inside_window_never_becomes_positive_total(self):
        path = self.save([snapshot(counter=100), snapshot(time=200, counter=2), snapshot(time=300, counter=150)])
        m = report.run_report(path, self.root)['segments'][0]['metrics']['process.io.read_bytes']
        self.assertEqual(m['status'], 'counter_decreased')
        self.assertEqual(m['decreases'], 1)
        self.assertNotIn('delta', m)

    def test_vmstat_and_tcp_original_names_units_and_gauge(self):
        rows = [snapshot(), snapshot(time=200)]
        for i, row in enumerate(rows):
            files = row['host']['files']
            files['/proc/vmstat'] = source(f'pgfault {10+i}\npgmajfault {2+i}\npswpin {3+i}\npswpout {4+i}\npgscan_kswapd {5+i}\npgscan_direct_throttle {6+i}\npgsteal_direct {7+i}\nallocstall_normal {8+i}\nnr_free_pages 123\n')
            files['/proc/net/snmp'] = source(f'Ip: InReceives InDiscards DefaultTTL\nIp: {10+i} {1+i} 64\nTcp: InSegs RetransSegs CurrEstab RtoMin\nTcp: {20+i} {3+i} {5-i} 200\n')
            files['/proc/net/netstat'] = source(f'TcpExt: ListenDrops TCPLossProbes TCPMemoryPressuresChrono\nTcpExt: {1+i} {10+i} 200\nIpExt: InOctets InCsumErrors\nIpExt: {100+i} {2+i}\n')
        path = self.save(rows)
        m = report.run_report(path, self.root)['segments'][0]['metrics']
        self.assertEqual(m['host.vmstat.pgscan_kswapd']['unit'], 'pages_as_reported')
        self.assertEqual(m['host.vmstat.pgscan_direct_throttle']['unit'], 'events')
        self.assertEqual(m['host.vmstat.allocstall_normal']['delta'], 1)
        self.assertNotIn('host.vmstat.nr_free_pages', m)
        self.assertEqual(m['host.Tcp.RetransSegs']['delta'], 1)
        self.assertEqual(m['host.Tcp.RetransSegs']['unit'], 'segments')
        self.assertEqual(m['host.Tcp.CurrEstab']['minimum'], 4)
        self.assertEqual(m['host.TcpExt.TCPLossProbes']['delta'], 1)
        self.assertNotIn('host.TcpExt.TCPMemoryPressuresChrono', m)
        self.assertEqual(m['host.IpExt.InOctets']['unit'], 'bytes')

    def test_disk_and_irq_top16_with_all_observed_omissions_and_units(self):
        rows = [snapshot(), snapshot(time=200)]
        for step, row in enumerate(rows):
            files = row['host']['files']
            disks, irqs = [], [' CPU0 CPU1']
            for i in range(20):
                count = step * (i + 1)
                disks.append(f'8 {i} disk{i} {count} 0 {count*2} 0 {count} 0 {count*3} 0 0 {count*4} {count*5}')
                irqs.append(f'{i}: {count} {count*2} driver queue{i}')
            files['/proc/diskstats'] = source('\n'.join(disks))
            files['/proc/interrupts'] = source('\n'.join(irqs))
        path = self.save(rows)
        s = report.run_report(path, self.root)['segments'][0]
        for kind in ('disks', 'irqs'):
            self.assertEqual(s[kind]['records_total_observed'], 20)
            self.assertEqual(s[kind]['omitted_records'], 4)
            self.assertEqual(len(s[kind]['records']), 16)
        disk = s['disks']['records'][0]
        self.assertEqual(disk['name'], 'disk19')
        self.assertEqual(disk['ranking_delta'], 40)
        self.assertEqual(disk['metrics']['sectors_written']['unit'], 'sectors_as_reported')
        self.assertEqual(disk['metrics']['weighted_io_ms']['delta'], 100)
        irq = s['irqs']['records'][0]
        self.assertEqual(irq['name'], '19')
        self.assertEqual(irq['metrics']['interrupts']['delta'], 60)

    def test_device_identity_changes_and_individual_irq_cpu_reset(self):
        rows = [snapshot(), snapshot(time=200)]
        for step, row in enumerate(rows):
            row['host']['files']['/proc/diskstats'] = source(f'8 {step} same 1 0 2 0 3 0 4 0 0 5 6')
        rows[0]['host']['files']['/proc/interrupts'] = source(' CPU0 CPU1\n7: 100 0 queue\n8: 2 3 old\n')
        rows[1]['host']['files']['/proc/interrupts'] = source(' CPU0 CPU1\n7: 1 200 queue\n8: 4 5 changed\n')
        s = report.run_report(self.save(rows), self.root)['segments'][0]
        self.assertEqual(s['disks']['records'][0]['metrics']['reads_completed']['status'], 'device_identity_changed')
        irqs = {row['name']: row['metrics']['interrupts'] for row in s['irqs']['records']}
        self.assertEqual(irqs['7']['status'], 'counter_decreased')
        self.assertNotIn('delta', irqs['7'])
        self.assertEqual(irqs['8']['status'], 'device_identity_changed')

    def test_partial_irq_disk_and_malformed_protocol_are_not_deltas(self):
        row = snapshot()
        row['host']['files']['/proc/interrupts'] = {'status': 'partial', 'truncated': True, 'text': 'CPU0\n7: 100 queue'}
        row['host']['files']['/proc/diskstats'] = {'status': 'partial', 'text': '8 0 disk 1 0 2 0 3 0 4 0 0 5 6'}
        row['host']['files']['/proc/net/snmp'] = source('Tcp: InSegs OutSegs\nTcp: 100\n')
        value = report.run_report(self.save([row]), self.root)['segments'][0]
        self.assertEqual(value['irqs']['records_total_observed'], 0)
        self.assertEqual(value['disks']['records_total_observed'], 0)
        self.assertEqual(value['availability']['/proc/interrupts:partial'], 1)
        self.assertEqual(value['availability']['/proc/net/snmp:malformed_protocol_pair'], 1)
        self.assertNotIn('host.Tcp.InSegs', value['metrics'])

    def test_irq_cpu_column_change_and_device_limit_are_explicit(self):
        rows = [snapshot(), snapshot(time=200)]
        rows[0]['host']['files']['/proc/interrupts'] = source('CPU0 CPU1\n1: 1 2 irq\n2: 1 2 irq2\n')
        rows[1]['host']['files']['/proc/interrupts'] = source('CPU0 CPU2\n1: 2 3 irq\n2: 3 4 irq2\n')
        path = self.save(rows)
        with mock.patch.object(report, 'MAX_DEVICES', 1):
            value = report.run_report(path, self.root)['segments'][0]['irqs']
        self.assertEqual(value['records_total_observed'], 1)
        self.assertEqual(value['omitted_observations_due_to_identity_limit'], 2)
        self.assertEqual(value['records'][0]['metrics']['interrupts']['status'], 'device_identity_changed')

    def test_pid_reuse_boot_change_and_clock_reset_start_new_segments(self):
        for changed in [snapshot(time=300, start=3), snapshot(time=300, boot=2),
                        snapshot(time=50), snapshot(time=300, host='new-host')]:
            with self.subTest(changed=changed):
                path = self.save([snapshot(), snapshot(time=200, counter=20), changed], name='case' + str(len(list(self.root.iterdir()))))
                segments = report.run_report(path, self.root)['segments']
                self.assertEqual(len(segments), 2)
                self.assertEqual(segments[0]['metrics']['process.io.rchar']['delta'], 10)
                self.assertEqual(segments[1]['metrics']['process.io.rchar']['status'], 'insufficient_samples')

    def test_missing_boot_cannot_compute_delta(self):
        rows = [snapshot(), snapshot(time=200, counter=20)]
        for row in rows:
            row['host']['files']['/proc/stat'] = source('cpu 1 2 3 4\n')
        path = self.save(rows)
        values = report.run_report(path, self.root)['segments']
        self.assertEqual(len(values), 2)
        for value in values:
            self.assertEqual(value['metrics']['process.io.rchar']['status'], 'identity_unverified')
            self.assertNotIn('delta', value['metrics']['process.io.rchar'])

    def test_missing_files_and_sparse_fields_are_not_zero(self):
        row = snapshot()
        row['processes']['server']['files']['io'] = source('rchar: 2\n')
        row['processes']['server']['files']['smaps_rollup'] = {'status': 'permission_denied'}
        path = self.save([row])
        value = report.run_report(path, self.root)['segments'][0]
        self.assertNotIn('process.io.read_bytes', value['metrics'])
        self.assertNotIn('process.smaps_rollup.Pss', value['metrics'])
        self.assertEqual(value['availability']['io:missing_or_invalid_read_bytes'], 1)
        self.assertEqual(value['availability']['smaps_rollup:permission_denied'], 1)

    def test_process_exit_keeps_final_host_snapshot_without_extending_process_window(self):
        end = snapshot(time=300, counter=30)
        end['processes']['server'] = {'status': 'process_exited', 'returncode': 0}
        path = self.save([snapshot(), snapshot(time=200, counter=20), end])
        value = report.run_report(path, self.root)
        self.assertFalse(value['read_errors'])
        self.assertEqual(len(value['segments']), 1)
        m = value['segments'][0]['metrics']
        self.assertEqual(m['process.io.rchar']['end_ns'], 200)
        self.assertEqual(m['host.ctxt']['end_ns'], 302)
        self.assertEqual(m['host.ctxt']['delta'], 20)

    def test_paging_workflow_layer_and_single_run(self):
        for i in range(3):
            self.save([snapshot(), snapshot(time=200)], name=f'{i:04d}-abc', workflow=True)
        code, rows, _ = self.output(limit=1)
        self.assertEqual(code, 0)
        self.assertEqual(rows[-1]['next_offset'], 1)
        code, rows, _ = self.output(offset=2, limit=1)
        self.assertEqual(rows[1]['run_id'], '0002-abc')
        self.assertIsNone(rows[-1]['next_offset'])
        self.assertEqual(len(report.discover(self.root / 'results/layer')), 3)
        self.assertEqual(len(report.discover(self.root / 'results/layer/0000-abc')), 1)

    def test_output_and_input_limits_report_omissions(self):
        path = self.save([snapshot(), snapshot(time=200)])
        code, rows, text = self.output(max_bytes=2048)
        self.assertEqual(code, 2)
        self.assertLessEqual(len(text.encode()), 2048)
        self.assertEqual(rows[-1]['next_offset'], 0)
        self.assertTrue(rows[-1]['budget_limited'])
        self.assertEqual(rows[-1]['budget_blocked_index'], 0)
        self.assertEqual(rows[-1]['read_errors'], 0)
        with mock.patch.object(report, 'MAX_LINE_BYTES', 64):
            result = report.run_report(path, self.root)
        self.assertTrue(result['read_truncated'])
        self.assertEqual(result['read_errors']['input_read_budget_exceeded'], 1)

    def test_segment_and_metric_budgets_are_explicit(self):
        path = self.save([snapshot(), snapshot(time=200, start=3), snapshot(time=300, start=4)])
        with mock.patch.object(report, 'MAX_SEGMENTS', 1), mock.patch.object(report, 'MAX_SERIES', 3):
            value = report.run_report(path, self.root)
        self.assertEqual(value['omitted_snapshots'], 2)
        self.assertEqual(len(value['segments']), 1)
        self.assertEqual(len([name for name in value['segments'][0]['metrics']
                              if not name.startswith('host.net.')]), 3)
        self.assertGreater(value['segments'][0]['omitted_metric_observations'], 0)
        self.assertEqual(sum(value['segments'][0]['omitted_metric_observations_by_prefix'].values()),
                         value['segments'][0]['omitted_metric_observations'])

    def test_many_interfaces_do_not_evict_vm_tcp_process_or_cpu_metrics(self):
        rows = [snapshot(), snapshot(time=200, counter=30)]
        for step, row in enumerate(rows):
            files = row['host']['files']
            # Late physical interface has the highest observed traffic; the
            # early interface has huge lifetime counters but no new traffic.
            lines = ['veth0: ' + ' '.join(['999999999'] * 16)]
            lines += [f'veth{i}: ' + ' '.join([str(step * i)] * 16) for i in range(1, 500)]
            lines += ['enp43s0: ' + ' '.join([str(step * 10000)] * 16)]
            files['/proc/net/dev'] = source('\n'.join(lines))
            files['/proc/vmstat'] = source(f'pgfault {10+step}\npgmajfault 0\npswpin 0\n')
            files['/proc/net/snmp'] = source(f'Tcp: RetransSegs CurrEstab\nTcp: {step} 2\n')
            files['/proc/interrupts'] = source(f'CPU0\n1: {step} ceq\n')
        self.save(rows)
        code, output, _ = self.output(compact=True)
        self.assertEqual(code, 0)
        segment = expand_compact(output[1])['segments'][0]
        self.assertEqual(segment['omitted_metric_observations'], 0)
        for name in ('host.vmstat.pgfault', 'host.Tcp.RetransSegs', 'process.cpu.user_ticks',
                     'host.cpu_ticks.user', 'process.smaps_rollup.Private_Hugetlb'):
            self.assertIn(name, segment['metrics'])
        network = segment['network']
        self.assertEqual((network['records_total_observed'], network['omitted_records']), (501, 485))
        self.assertEqual(network['selected_interfaces'][0], {'name': 'enp43s0', 'ranking_delta': 20000})
        self.assertNotIn('host.net.veth0.tx_bytes', segment['metrics'])
        self.assertEqual(segment['metrics']['host.net.enp43s0.tx_bytes']['delta'], 10000)
        self.assertEqual(segment['irqs']['records'][0]['metrics']['interrupts']['delta'], 1)

    def test_network_tracking_overflow_is_partial_not_silent_top_selection(self):
        rows = [snapshot(), snapshot(time=200)]
        for step, row in enumerate(rows):
            row['host']['files']['/proc/net/dev'] = source('\n'.join(
                name + ': ' + ' '.join([str(step * rate)] * 16)
                for name, rate in [('first', 1), ('later', 100)]))
        self.save(rows)
        with mock.patch.object(report, 'MAX_NET_INTERFACES', 1):
            code, output, _ = self.output()
        self.assertEqual(code, 2)
        network = output[1]['segments'][0]['network']
        self.assertEqual(network['omitted_observations_due_to_identity_limit'], 2)
        self.assertEqual(network['identity_limit_reason'], 'interface_tracking_budget_exhausted')
        self.assertEqual(output[-1]['errors'], ['run_partial:0000-abc'])

    def test_network_counter_reset_and_late_arrival_keep_exact_status_and_window(self):
        rows = [snapshot(), snapshot(time=200), snapshot(time=300)]
        for step, row in enumerate(rows):
            row['host']['files']['/proc/net/dev'] = source(
                'reset: ' + ' '.join([str([100, 2, 150][step])] * 16) + '\n' +
                ('late: ' + ' '.join(['20'] * 16) if step == 2 else ''))
        segment = report.run_report(self.save(rows), self.root)['segments'][0]
        self.assertEqual(segment['metrics']['host.net.reset.rx_bytes']['status'], 'counter_decreased')
        self.assertNotIn('delta', segment['metrics']['host.net.reset.rx_bytes'])
        late = segment['metrics']['host.net.late.tx_bytes']
        self.assertEqual(late['status'], 'insufficient_samples')
        self.assertEqual((late['begin_ns'], late['end_ns']), (302, 302))
        self.assertEqual(segment['network']['records_with_incomplete_deltas'], 2)

    def test_source_parameters_and_status_are_preserved_without_commands(self):
        path = self.save([snapshot()])
        (path / 'run.json').write_text(json.dumps({'status': 'failed', 'parameters': {
            'transport': 'urma', 'inflight': 16, 'payload_bytes': 64, 'secret': 'NOT_OUTPUT'},
            'effective_plan': {'argv': ['NOT_OUTPUT']}}))
        value = report.run_report(path, self.root)
        self.assertEqual(value['saved_run_status'], 'failed')
        self.assertEqual(value['parameters']['inflight'], 16)
        self.assertNotIn('NOT_OUTPUT', json.dumps(value))

    def test_compact_losslessly_preserves_windows_resets_missing_and_device_identity(self):
        rows = [snapshot(counter=100), snapshot(time=200, counter=2), snapshot(time=300, counter=150)]
        rows[1]['processes']['server']['files']['smaps_rollup'] = {'status': 'permission_denied'}
        rows[2]['processes']['server']['files']['io'] = source('rchar: 150\n')
        for index, row in enumerate(rows):
            row['host']['files']['/proc/diskstats'] = source(f'8 {index} disk 1 0 2 0 3 0 4 0 0 5 6')
            row['host']['files']['/proc/interrupts'] = source(f'CPU0 CPU1\n1: {10+index} {20+index} device\n')
        detailed = report.run_report(self.save(rows), self.root)
        before = json.dumps(detailed, sort_keys=True)
        compact = report.compact_run(detailed)
        self.assertEqual(expand_compact(compact), detailed)
        self.assertEqual(json.dumps(detailed, sort_keys=True), before)
        dictionary = compact['metric_dictionary']
        self.assertGreater(len(dictionary['windows']), 1)
        self.assertIn('counter_decreased', dictionary['statuses'])
        self.assertIn('device_identity_changed', dictionary['statuses'])
        self.assertIn('sampled_range', dictionary['statuses'])
        self.assertEqual(compact['segments'][0]['availability'], detailed['segments'][0]['availability'])
        self.assertEqual(compact['segments'][0]['disks']['omitted_records'], detailed['segments'][0]['disks']['omitted_records'])

    def test_compact_cli_keeps_detailed_default_and_paging_contract(self):
        self.save([snapshot(), snapshot(time=200)])
        self.save([snapshot(), snapshot(time=200)], name='0001-abc')
        detailed_code, detailed, _ = self.output(limit=1)
        compact_code, compact, _ = self.output(limit=1, compact=True)
        self.assertEqual((detailed_code, compact_code), (0, 0))
        self.assertEqual(detailed[-1]['next_offset'], compact[-1]['next_offset'])
        self.assertEqual(expand_compact(compact[1]), detailed[1])
        self.assertIn('metrics', detailed[1]['segments'][0])
        command = [sys.executable, '-B', report.__file__, str(self.root), '--compact', '--limit', '1']
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout.splitlines()[0])['metric_format'], 'columns_rows')

    def test_symlink_escape_is_rejected_without_reading_target(self):
        path = self.save([snapshot()])
        (path / 'proc.jsonl').unlink()
        (path / 'proc.jsonl').symlink_to('/proc/stat')
        code, rows, text = self.output()
        self.assertEqual(code, 2)
        self.assertEqual(rows[-1]['printed_runs'], 0)
        self.assertNotIn('cpu ', text)

    def test_invalid_json_is_counted_and_good_snapshots_survive(self):
        path = self.save([snapshot(), snapshot(time=200, counter=20)])
        with (path / 'proc.jsonl').open('a') as stream:
            stream.write('{invalid}\n')
        value = report.run_report(path, self.root)
        self.assertEqual(value['read_errors']['invalid_snapshot'], 1)
        self.assertEqual(value['segments'][0]['metrics']['process.io.rchar']['delta'], 10)

    def test_cli_compatible_options_and_invalid_arguments(self):
        self.save([snapshot(), snapshot(time=200)])
        script = Path(report.__file__)
        command = [sys.executable, '-B', str(script), str(self.root)]
        result = subprocess.run(command + ['--offset', '0', '--limit', '1'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout.splitlines()[-1])['printed_runs'], 1)
        result = subprocess.run(command + ['--limit', '0'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)

    def test_existing_local_real_capture_when_available(self):
        root = Path(__file__).resolve().parents[4] / '.build-fbthrift-lab/results/tcp-perf-stat'
        paths = list(root.glob('*/proc.jsonl'))
        if not paths:
            self.skipTest('optional previously recorded local fixture is not present')
        value = report.run_report(paths[0].parent, root)
        self.assertFalse(value['read_errors'])
        self.assertEqual({s['identity']['role'] for s in value['segments']}, {'server', 'client'})
        self.assertTrue(all(s['identity']['metadata_boot_id'] for s in value['segments']))
        for segment in value['segments']:
            self.assertEqual(segment['metrics']['process.io.rchar']['status'], 'valid_delta')
            self.assertEqual(segment['metrics']['process.smaps_rollup.Pss']['unit'], 'bytes')
        compact = report.compact_run(value)
        self.assertEqual(expand_compact(compact), value)
        self.assertLess(len(json.dumps(compact, separators=(',', ':')).encode()), 30000)


if __name__ == '__main__':
    unittest.main()
