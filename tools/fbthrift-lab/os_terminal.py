#!/usr/bin/env python3
"""Print numeric OS evidence from saved proc.jsonl files; never sample a host."""
from __future__ import annotations

import argparse
from collections import Counter
import json
import math
from pathlib import Path
import re

MAX_FILE_BYTES = 256 * 1024 * 1024
MAX_LINE_BYTES = 16 * 1024 * 1024
MAX_SEGMENTS = 32
MAX_SERIES = 512
MAX_DEVICES = 4096
DEVICE_LIMIT = 16
MAX_NET_INTERFACES = 1024
NET_INTERFACE_LIMIT = 16
IO = ('rchar', 'wchar', 'syscr', 'syscw', 'read_bytes', 'write_bytes')
CPU = ('user', 'nice', 'system', 'idle', 'iowait', 'irq', 'softirq', 'steal', 'guest', 'guest_nice')
MEMORY = ('VmRSS', 'VmHWM', 'RssAnon', 'RssFile', 'RssShmem', 'VmSwap', 'HugetlbPages')
SMAPS = ('Rss', 'Pss', 'Private_Hugetlb', 'Shared_Hugetlb', 'AnonHugePages', 'Swap')
HOST_MEMORY = ('MemTotal', 'MemAvailable', 'MemFree', 'Cached', 'SwapTotal', 'SwapFree', 'Hugetlb')
NET = ('rx_bytes', 'rx_packets', 'rx_errors', 'rx_drops', 'tx_bytes', 'tx_packets', 'tx_errors', 'tx_drops')
PARAMETERS = ('transport', 'transfer_mode', 'method', 'payload_bytes', 'request_bytes',
              'response_bytes', 'inflight', 'connections', 'poll_mode', 'idle_fallback',
              'process_pool', 'slot_bytes', 'tx_slots', 'rx_slots')
IP = frozenset(('InReceives', 'InHdrErrors', 'InAddrErrors', 'ForwDatagrams', 'InUnknownProtos',
                'InDiscards', 'InDelivers', 'OutRequests', 'OutDiscards', 'OutNoRoutes',
                'ReasmReqds', 'ReasmOKs', 'ReasmFails', 'FragOKs', 'FragFails', 'FragCreates', 'OutTransmits'))
TCP = frozenset(('ActiveOpens', 'PassiveOpens', 'AttemptFails', 'EstabResets', 'CurrEstab',
                 'InSegs', 'OutSegs', 'RetransSegs', 'InErrs', 'OutRsts', 'InCsumErrors'))
TCP_EXT = re.compile(r'Retrans|Drop|Discard|Errors?|Fail|Loss|Lost|Listen|Rcv|Recv|Sent|Timeout|Delivered')


def number(value):
    return (type(value) is int and value >= 0 or
            type(value) is float and math.isfinite(value) and value >= 0)


def safe_path(root, relative):
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError('artifact_path_outside_selected_root')
    return path


def small_json(path):
    if path.stat().st_size > 16 * 1024 * 1024:
        raise ValueError('metadata_exceeds_16MiB')
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise ValueError('metadata_not_object')
    return value


class Series:
    def __init__(self, unit, counter):
        self.unit, self.counter = unit, counter
        self.count = self.resets = 0

    def add(self, timestamp, value):
        if not self.count:
            self.first, self.first_ns = value, timestamp
            self.minimum = self.maximum = value
        else:
            self.resets += int(self.counter and value < self.last)
        self.count += 1
        self.last, self.last_ns = value, timestamp
        self.minimum, self.maximum = min(self.minimum, value), max(self.maximum, value)

    def report(self, verified):
        out = {'unit': self.unit, 'samples': self.count,
               'begin_ns': self.first_ns, 'end_ns': self.last_ns}
        if not self.counter:
            out.update(status='sampled_range', minimum=self.minimum, maximum=self.maximum,
                       first=self.first, last=self.last)
        elif not verified:
            out.update(status='identity_unverified')
        elif self.count < 2 or self.last_ns <= self.first_ns:
            out.update(status='insufficient_samples')
        elif self.resets:
            out.update(status='counter_decreased', decreases=self.resets)
        else:
            out.update(status='valid_delta', delta=self.last - self.first)
        return out


def file_text(files, name, availability):
    value = files.get(name, {})
    if not isinstance(value, dict):
        availability[name + ':invalid_record'] += 1
        return None
    status = value.get('status', 'not_sampled')
    availability[name + ':' + str(status)] += 1
    if status != 'valid' or value.get('truncated'):
        return None
    text = value.get('text')
    if not isinstance(text, str):
        availability[name + ':missing_text'] += 1
        return None
    return text


def key_numbers(text):
    values = {}
    for line in text.splitlines():
        key, sep, rest = line.partition(':')
        if sep:
            parts = rest.split()
            if parts and parts[0].isdigit() and (len(parts) == 1 or parts[1] == 'kB'):
                values[key] = int(parts[0]) * (1024 if len(parts) > 1 else 1)
    return values


def boot_time(host):
    source = host.get('files', {}).get('/proc/stat', {})
    if isinstance(source, dict) and source.get('status') == 'valid':
        match = re.search(r'^btime ([0-9]+)$', source.get('text', ''), re.M)
        if match:
            return int(match[1])
    return None


class Segment:
    def __init__(self, identity, reason):
        self.identity, self.reason = identity, reason
        self.series, self.availability = {}, Counter()
        self.samples = self.omitted_series = 0
        self.omitted_series_by_prefix = Counter()
        self.last_clock = None
        self.devices = {'disk': {}, 'irq': {}, 'network': {}}
        self.omitted_device_observations = Counter()

    def device(self, kind, name, identity, timestamp, fields, components=None):
        devices = self.devices[kind]
        if name not in devices:
            if len(devices) >= (MAX_NET_INTERFACES if kind == 'network' else MAX_DEVICES):
                self.omitted_device_observations[kind] += 1
                return
            devices[name] = {'identity': identity, 'changed': False, 'fields': {},
                             'components': None, 'component_decreases': 0}
        entry = devices[name]
        entry['changed'] |= identity != entry['identity']
        if components is not None:
            if entry['components'] is not None and len(components) == len(entry['components']):
                entry['component_decreases'] += int(any(a < b for a, b in zip(components, entry['components'])))
            entry['components'] = components
        for field, (value, unit) in fields.items():
            if field not in entry['fields']:
                entry['fields'][field] = Series(unit, True)
            entry['fields'][field].add(timestamp, value)

    def device_report(self, kind, verified):
        rows = []
        for name, device in self.devices[kind].items():
            fields = {key: series.report(verified) for key, series in device['fields'].items()}
            if device['changed']:
                for field in fields.values():
                    field.pop('delta', None)
                    field['status'] = 'device_identity_changed'
            elif device['component_decreases']:
                for field in fields.values():
                    field.pop('delta', None)
                    field.update(status='counter_decreased',
                                 decreases=max(field.get('decreases', 0), device['component_decreases']),
                                 reason='individual_cpu_counter_decreased')
            score_fields = (('interrupts',) if kind == 'irq' else
                            ('rx_bytes', 'tx_bytes') if kind == 'network' else
                            ('reads_completed', 'writes_completed'))
            score = sum(fields[key].get('delta', 0) for key in score_fields if key in fields)
            valid = all(fields.get(key, {}).get('status') == 'valid_delta' for key in score_fields)
            rows.append({'name': name, 'identity': device['identity'], 'metrics': fields,
                         'ranking_delta': score if valid else None})
        rows.sort(key=lambda row: (row['ranking_delta'] is None, -(row['ranking_delta'] or 0), row['name']))
        issues = sum(any(field['status'] != 'valid_delta' for field in row['metrics'].values()) for row in rows)
        limit = NET_INTERFACE_LIMIT if kind == 'network' else DEVICE_LIMIT
        return {'records': rows[:limit], 'records_total_observed': len(rows),
                'omitted_records': max(0, len(rows) - limit), 'records_limit': limit,
                'records_with_incomplete_deltas': issues,
                'omitted_observations_due_to_identity_limit': self.omitted_device_observations[kind],
                'ordering': 'descending valid interrupt delta' if kind == 'irq' else
                            'descending valid rx_bytes+tx_bytes delta' if kind == 'network' else
                            'descending valid reads_completed+writes_completed delta',
                'scope': 'Host-shared; identity is saved CPU columns/IRQ label or disk major:minor/name, '
                         'not hardware lifetime proof. Missing/reset records are not zero; no RPC attribution.'}

    def add(self, key, timestamp, value, unit, counter=True):
        if not number(value) or type(timestamp) is not int or timestamp < 0:
            self.availability['invalid_numeric_field'] += 1
            return
        if key not in self.series:
            if len(self.series) >= MAX_SERIES:
                self.omitted_series += 1
                self.omitted_series_by_prefix['.'.join(key.split('.')[:2])] += 1
                return
            self.series[key] = Series(unit, counter)
        self.series[key].add(timestamp, value)

    def process(self, process):
        t = process.get('monotonic_begin_ns')
        files = process.get('files') or {}
        stat = files.get('stat', {})
        values = stat.get('values', {}) if stat.get('status') == 'valid' else {}
        for key in ('user_ticks', 'system_ticks'):
            if key in values:
                self.add('process.cpu.' + key, t, values[key], 'USER_HZ_ticks')
        if number(values.get('resident_pages')) and number(process.get('page_size')):
            self.add('process.stat.rss_bytes', t, values['resident_pages'] * process['page_size'], 'bytes', False)
        text = file_text(files, 'io', self.availability)
        if text is not None:
            values = key_numbers(text)
            for name in IO:
                if name in values:
                    self.add('process.io.' + name, t, values[name], 'calls' if name in ('syscr', 'syscw') else 'bytes')
                else:
                    self.availability['io:missing_or_invalid_' + name] += 1
        for filename, fields in [('status', MEMORY), ('smaps_rollup', SMAPS)]:
            text = file_text(files, filename, self.availability)
            if text is not None:
                values = key_numbers(text)
                for name in fields:
                    if name in values:
                        self.add('process.' + filename + '.' + name, t, values[name], 'bytes', False)
        text = file_text(files, 'numa_maps', self.availability)
        if text is not None:
            nodes = Counter()
            for line in text.splitlines():
                size = re.search(r'(?:^|\s)kernelpagesize_kB=([0-9]+)(?:\s|$)', line)
                size = str(int(size[1]) * 1024) if size else 'unknown'
                for node, pages in re.findall(r'(?:^|\s)N([0-9]+)=([0-9]+)(?=\s|$)', line):
                    nodes[(node, size)] += int(pages)
            for (node, size), pages in nodes.items():
                self.add('process.numa_pages.node' + node + '.kernel_page_bytes_' + size,
                         t, pages, 'pages_as_reported', False)

    def host(self, host):
        t = host.get('monotonic_begin_ns')
        files = host.get('files') or {}
        text = file_text(files, '/proc/stat', self.availability)
        if text is not None:
            for line in text.splitlines():
                parts = line.split()
                if parts and parts[0] == 'cpu':
                    for key, raw in zip(CPU, parts[1:]):
                        if raw.isdigit():
                            self.add('host.cpu_ticks.' + key, t, int(raw), 'USER_HZ_ticks')
                elif len(parts) > 1 and parts[0] in ('ctxt', 'intr', 'softirq', 'processes') and parts[1].isdigit():
                    self.add('host.' + parts[0], t, int(parts[1]), 'events')
        text = file_text(files, '/proc/meminfo', self.availability)
        if text is not None:
            values = key_numbers(text)
            for key in HOST_MEMORY:
                if key in values:
                    self.add('host.memory.' + key, t, values[key], 'bytes', False)
        text = file_text(files, '/proc/net/dev', self.availability)
        if text is not None:
            for line in text.splitlines():
                name, sep, raw = line.rpartition(':')
                if not sep:
                    continue
                parts = raw.split()
                if len(parts) != 16 or not all(value.isdigit() for value in parts):
                    self.availability['netdev:malformed_interface'] += 1
                    continue
                # Interface cardinality must not consume the core VM/TCP/CPU
                # budget. Keep bounded complete series, then select by observed
                # byte delta, never by lifetime bytes or arrival order.
                name = name.strip()
                self.device('network', name, {'interface_name': name}, t,
                    {key: (int(value), 'bytes' if key.endswith('bytes') else 'packets')
                     for key, value in zip(NET, parts[:4] + parts[8:12])})
        for kind in ('cpu', 'memory', 'io'):
            text = file_text(files, '/proc/pressure/' + kind, self.availability)
            if text is None:
                continue
            for line in text.splitlines():
                parts = line.split()
                if not parts or parts[0] not in ('some', 'full'):
                    continue
                for item in parts[1:]:
                    key, sep, raw = item.partition('=')
                    if sep and key in ('total', 'avg10', 'avg60', 'avg300'):
                        try:
                            value = int(raw) if key == 'total' else float(raw)
                        except ValueError:
                            self.availability['psi:invalid_numeric'] += 1
                            continue
                        self.add('host.psi.' + kind + '.' + parts[0] + '.' + key, t, value,
                                 'microseconds' if key == 'total' else 'percent', key == 'total')
        self.vmstat(files, t)
        for filename in ('/proc/net/snmp', '/proc/net/netstat'):
            self.protocols(files, filename, t)
        self.disks(files, t)
        self.interrupts(files, t)

    def vmstat(self, files, timestamp):
        text = file_text(files, '/proc/vmstat', self.availability)
        if text is None:
            return
        for line in text.splitlines():
            parts = line.split()
            if not parts:
                continue
            key = parts[0]
            if key not in ('pgfault', 'pgmajfault', 'pswpin', 'pswpout') and not key.startswith(('pgscan', 'pgsteal', 'allocstall')):
                continue
            if len(parts) != 2 or not parts[1].isdigit():
                self.availability['vmstat:malformed_counter'] += 1
                continue
            unit = ('events' if key in ('pgfault', 'pgmajfault', 'pgscan_direct_throttle')
                    or key.startswith('allocstall') else 'pages_as_reported')
            self.add('host.vmstat.' + key, timestamp, int(parts[1]), unit)

    def protocols(self, files, filename, timestamp):
        text = file_text(files, filename, self.availability)
        if text is None:
            return
        lines, seen = text.splitlines(), set()
        for index in range(0, len(lines), 2):
            header = lines[index].split()
            if not header or header[0] not in ('Ip:', 'IpExt:', 'Tcp:', 'TcpExt:'):
                continue
            group = header[0][:-1]
            values = lines[index + 1].split() if index + 1 < len(lines) else []
            if len(values) != len(header) or not values or values[0] != header[0] or group in seen:
                self.availability[filename + ':malformed_protocol_pair'] += 1
                continue
            seen.add(group)
            for key, raw in zip(header[1:], values[1:]):
                selected = (group == 'Ip' and key in IP or group == 'Tcp' and key in TCP or
                            group == 'TcpExt' and TCP_EXT.search(key) is not None or
                            group == 'IpExt' and key in ('InOctets', 'OutOctets', 'InNoRoutes', 'InTruncatedPkts', 'InCsumErrors'))
                if not selected:
                    continue
                if not raw.isdigit():
                    self.availability[filename + ':invalid_counter'] += 1
                    continue
                unit = ('bytes' if key.endswith('Octets') else 'segments' if key.endswith('Segs') else
                        'connections' if key == 'CurrEstab' else 'kernel_counter_units')
                self.add('host.' + group + '.' + key, timestamp, int(raw), unit, key != 'CurrEstab')

    def disks(self, files, timestamp):
        text = file_text(files, '/proc/diskstats', self.availability)
        if text is None:
            return
        fields = {'reads_completed': (0, 'operations'), 'sectors_read': (2, 'sectors_as_reported'),
                  'writes_completed': (4, 'operations'), 'sectors_written': (6, 'sectors_as_reported'),
                  'io_ms': (9, 'milliseconds'), 'weighted_io_ms': (10, 'milliseconds')}
        for line in text.splitlines():
            parts = line.split()
            if len(parts) < 14 or not all(value.isdigit() for value in parts[:2] + parts[3:14]):
                self.availability['diskstats:unsupported_or_malformed_row'] += 1
                continue
            identity = {'major': int(parts[0]), 'minor': int(parts[1]), 'device': parts[2]}
            self.device('disk', parts[2], identity, timestamp,
                        {key: (int(parts[3 + column]), unit) for key, (column, unit) in fields.items()})

    def interrupts(self, files, timestamp):
        saved = files.get('/proc/interrupts', {})
        if isinstance(saved, dict) and 'representation' in saved:
            self.sparse_interrupts(saved, timestamp)
            return
        text = file_text(files, '/proc/interrupts', self.availability)
        if text is None:
            return
        lines = text.splitlines()
        cpus = lines[0].split() if lines else []
        if not cpus or not all(re.fullmatch(r'CPU[0-9]+', value) for value in cpus):
            self.availability['interrupts:cpu_header_missing'] += 1
            return
        for line in lines[1:]:
            name, sep, tail = line.partition(':')
            values = tail.split()
            if not sep or len(values) < len(cpus) or not all(value.isdigit() for value in values[:len(cpus)]):
                self.availability['interrupts:unsupported_or_malformed_row'] += 1
                continue
            label = ' '.join(values[len(cpus):])
            identity = {'cpu_columns': cpus, 'label': label}
            self.device('irq', name.strip(), identity, timestamp,
                        {'interrupts': (sum(int(value) for value in values[:len(cpus)]), 'interrupts')},
                        tuple(int(value) for value in values[:len(cpus)]))

    def sparse_interrupts(self, saved, timestamp):
        status = saved.get('status', 'not_sampled')
        self.availability['/proc/interrupts:' + str(status)] += 1
        if status != 'valid' or saved.get('truncated'):
            reason = saved.get('reason')
            if isinstance(reason, str):
                self.availability['interrupts:reason:' + reason[:128]] += 1
            return
        cpus, rows = saved.get('cpu_columns'), saved.get('rows')
        if (saved.get('representation') != 'interrupts_sparse_v1'
                or not isinstance(cpus, list) or not 0 < len(cpus) <= 4096
                or any(not isinstance(cpu, str) or not re.fullmatch(r'CPU[0-9]+', cpu) for cpu in cpus)
                or len(set(cpus)) != len(cpus) or not isinstance(rows, list) or len(rows) > 16384):
            self.availability['interrupts:invalid_sparse_capture'] += 1
            return
        # Validate the complete capture before producing any device observations.
        names, count = set(), 0
        for row in rows:
            if (not isinstance(row, dict) or not isinstance(row.get('name'), str)
                    or not row['name'] or row['name'] in names
                    or not isinstance(row.get('label'), str) or not isinstance(row.get('counts'), list)):
                self.availability['interrupts:invalid_sparse_capture'] += 1
                return
            names.add(row['name'])
            previous = -1
            for pair in row['counts']:
                if (not isinstance(pair, list) or len(pair) != 2
                        or type(pair[0]) is not int or not previous < pair[0] < len(cpus)
                        or type(pair[1]) is not int or pair[1] <= 0):
                    self.availability['interrupts:invalid_sparse_capture'] += 1
                    return
                previous = pair[0]
                count += 1
                if count > 262144:
                    self.availability['interrupts:invalid_sparse_capture'] += 1
                    return
        for row in rows:
            components = [0] * len(cpus)
            for index, value in row['counts']:
                components[index] = value
            self.device('irq', row['name'], {'cpu_columns': cpus, 'label': row['label']}, timestamp,
                        {'interrupts': (sum(components), 'interrupts')}, tuple(components))
        scalars = saved.get('scalar_counters', {})
        if isinstance(scalars, dict):
            self.availability['interrupts:non_per_cpu_scalar_rows'] += len(scalars)

    def report(self):
        verified = self.identity['host_id'] is not None and self.identity['btime'] is not None
        process_verified = verified and self.identity['pid'] is not None and self.identity['start_ticks'] is not None
        network = self.device_report('network', verified)
        selected = network.pop('records')
        network.update(prefix='host.net',
            selection_status='top_interfaces' if network['omitted_records'] else 'all_observed_interfaces',
            selected_interfaces=[{'name': row['name'], 'ranking_delta': row['ranking_delta']} for row in selected],
            selection_reason='bounded_terminal_projection; core_metrics_use_an_independent_budget',
            identity_limit_reason='interface_tracking_budget_exhausted' if
                network['omitted_observations_due_to_identity_limit'] else None,
            scope='Host namespace interfaces. Ranking is rx+tx byte delta per interface window; '
                  'virtual and physical interfaces may account for the same packets. '
                  'No RPC/UB attribution, no sum across interfaces, no replacement proof from names. '
                  'Tracking overflow prevents a claim of the globally most active interfaces.')
        metrics = {key: value.report(process_verified if key.startswith('process.') else verified)
                   for key, value in sorted(self.series.items())}
        for row in selected:
            metrics.update({'host.net.' + row['name'] + '.' + key: value
                            for key, value in row['metrics'].items()})
        return {'identity': self.identity, 'segment_reason': self.reason, 'samples': self.samples,
                'identity_status': 'btime_checked_per_snapshot' if verified else 'identity_unverified',
                'availability': dict(self.availability), 'omitted_metric_observations': self.omitted_series,
                'omitted_metric_observations_by_prefix': dict(self.omitted_series_by_prefix),
                'network': network,
                'disks': self.device_report('disk', verified), 'irqs': self.device_report('irq', verified),
                'metrics': metrics}


def run_report(directory, root):
    metadata, errors = {}, Counter()
    run = {}
    try:
        run = small_json(safe_path(root, str((directory / 'run.json').relative_to(root))))
    except (OSError, ValueError, TypeError):
        errors['run_metadata_missing_or_invalid'] += 1
    for role in ('server', 'client'):
        try:
            metadata[role] = small_json(safe_path(root, str((directory / (role + '-host.json')).relative_to(root)))).get('metadata', {})
        except (OSError, ValueError, TypeError):
            errors[role + ':host_metadata_missing_or_invalid'] += 1
            metadata[role] = {}
    segments, active = [], {}
    read_bytes = read_lines = omitted_snapshots = 0
    read_truncated = False
    path = safe_path(root, str((directory / 'proc.jsonl').relative_to(root)))
    try:
        with path.open('rb') as stream:
            while read_bytes < MAX_FILE_BYTES:
                line = stream.readline(min(MAX_LINE_BYTES, MAX_FILE_BYTES - read_bytes) + 1)
                if not line:
                    break
                read_bytes += len(line)
                read_lines += 1
                if len(line) > MAX_LINE_BYTES or read_bytes > MAX_FILE_BYTES:
                    errors['input_read_budget_exceeded'] += 1
                    read_truncated = True
                    break
                try:
                    row = json.loads(line)
                    role, host_id = row.get('role'), row.get('host_id')
                    if role not in ('server', 'client') or not isinstance(host_id, (str, type(None))):
                        raise ValueError('role_or_host_id')
                    host = row.get('host') or {}
                    process = (row.get('processes') or {}).get(role, {})
                    stream_key = (role, host_id)
                    prior = active.get(stream_key)
                    exited = process.get('status') == 'process_exited'
                    stat = process.get('files', {}).get('stat', {})
                    values = stat.get('values', {}) if stat.get('status') == 'valid' else {}
                    meta = metadata[role]
                    boot = meta.get('files', {}).get('/proc/sys/kernel/random/boot_id', {})
                    boot_id = boot.get('text', '').strip() if boot.get('status') == 'valid' else None
                    identity = {'role': role, 'host_id': host_id, 'hostname': meta.get('hostname'),
                                'metadata_boot_id': boot_id, 'btime': boot_time(host),
                                'pid': values.get('pid'), 'start_ticks': values.get('start_ticks'),
                                'clock_ticks_per_second': process.get('clock_ticks_per_second')}
                    for key in ('pid', 'start_ticks'):
                        if type(identity[key]) is not int or identity[key] < 0:
                            identity[key] = None
                    if exited and prior is not None:
                        for key in ('pid', 'start_ticks', 'clock_ticks_per_second'):
                            identity[key] = prior.identity[key]
                    clocks = (host.get('monotonic_begin_ns'),
                              None if exited else process.get('monotonic_begin_ns'))
                    if not all(type(t) is int and t >= 0 for t in clocks[:1 if exited else 2]):
                        errors['snapshot_missing_clock'] += 1
                        continue
                    reason = ('first_observation' if prior is None else 'identity_changed'
                              if prior.identity != identity else 'identity_unverified'
                              if any(identity[key] is None for key in ('host_id', 'btime', 'pid', 'start_ticks'))
                              else 'clock_nonincreasing'
                              if any(t is not None and old is not None and t <= old
                                     for t, old in zip(clocks, prior.last_clock)) else None)
                    if reason:
                        if len(segments) >= MAX_SEGMENTS:
                            omitted_snapshots += 1
                            continue
                        prior = Segment(identity, reason)
                        segments.append(prior)
                        active[stream_key] = prior
                    prior.last_clock = clocks
                    prior.samples += 1
                    if exited:
                        prior.availability['process:process_exited'] += 1
                    else:
                        prior.process(process)
                    prior.host(host)
                except (ValueError, TypeError, AttributeError, KeyError):
                    errors['invalid_snapshot'] += 1
            else:
                read_truncated = bool(stream.read(1))
                if read_truncated:
                    errors['input_read_budget_exceeded'] += 1
    except OSError as error:
        errors['proc_' + type(error).__name__] += 1
    parameters = run.get('parameters') if isinstance(run.get('parameters'), dict) else {}
    return {'event': 'os_run', 'run_id': directory.name, 'source': str(path),
            'saved_run_status': run.get('status'),
            'parameters': {key: parameters[key] for key in PARAMETERS if key in parameters},
            'read_bytes': read_bytes, 'read_lines': read_lines, 'read_truncated': read_truncated,
            'read_errors': dict(errors), 'omitted_snapshots': omitted_snapshots,
            'segments': [segment.report() for segment in segments]}


def discover(root):
    if (root / 'run.json').is_file() or (root / 'proc.jsonl').is_file():
        return [root]
    paths = root.glob('results/*/*/run.json') if (root / 'results').is_dir() else root.glob('*/run.json')
    return sorted({safe_path(root, str(path.parent.relative_to(root))) for path in paths})


def compact_run(record):
    """Lossless metric projection: row columns and zero-based shared dictionaries."""
    units, statuses, windows = [], [], []
    window_ids = {}

    def intern(values, value):
        if value not in values:
            values.append(value)
        return values.index(value)

    def tables(metrics):
        grouped = {}
        for name, original in metrics.items():
            fields = dict(original)
            fields['unit_id'] = intern(units, fields.pop('unit'))
            fields['status_id'] = intern(statuses, fields.pop('status'))
            window = (fields.pop('begin_ns'), fields.pop('end_ns'))
            if window not in window_ids:
                window_ids[window] = len(windows)
                windows.append(list(window))
            fields['window_id'] = window_ids[window]
            order = ('unit_id', 'window_id', 'status_id', 'samples', 'delta',
                     'minimum', 'maximum', 'first', 'last', 'decreases', 'reason')
            columns = tuple(key for key in order if key in fields)
            columns += tuple(sorted(set(fields) - set(columns)))
            prefix, _, leaf = name.rpartition('.')
            grouped.setdefault((prefix, columns), []).append([leaf, *(fields[key] for key in columns)])
        return [{'prefix': prefix, 'columns': ['name', *columns], 'rows': rows}
                for (prefix, columns), rows in grouped.items()]

    result = {**record, 'segments': []}
    for segment in record['segments']:
        value = {**segment, 'metric_tables': tables(segment['metrics'])}
        del value['metrics']
        for kind in ('disks', 'irqs'):
            devices = []
            for device in segment[kind]['records']:
                entry = {**device, 'metric_tables': tables(device['metrics'])}
                del entry['metrics']
                devices.append(entry)
            value[kind] = {**segment[kind], 'records': devices}
        result['segments'].append(value)
    result['metric_dictionary'] = {
        'schema_version': 1, 'indexing': 'zero_based', 'units': units, 'statuses': statuses,
        'window_columns': ['begin_ns', 'end_ns'], 'windows': windows,
        'scope': 'Each row follows its table columns. unit_id/status_id/window_id index this dictionary. '
                 'Metric name is prefix + dot + name, or name for an empty prefix. '
                 'Window endpoints use the owning segment clock; equal dictionary IDs do not align different hosts. '
                 'Missing columns mean absent original fields, never zero. All detailed metrics and diagnostics are retained.'}
    return result


def print_report(root, offset=0, limit=2, max_bytes=32768, output=print, compact=False):
    root = root.resolve()
    used = printed = 0
    budget_limited = False
    errors = []
    def emit(value):
        nonlocal used
        text = json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        size = len(text.encode()) + 1
        if used + size > max_bytes - 1024:
            return False
        output(text)
        used += size
        return True
    emit({'event': 'os_scope', 'directory': str(root), 'offset': offset,
          'metric_format': 'columns_rows' if compact else 'detailed_objects',
          'scope': 'Saved first/last available observations in each identity segment; local monotonic ns only. '
                   'Not the RPC window. Host/namespace counters include other workloads; role snapshots of one '
                   'host overlap and must not be summed. Memory ranges are sampled values, not allocation totals. '
                   'NUMA pages remain split by reported kernel page size; no assumed byte conversion. '
                   'CPU guest ticks overlap user/nice; no CPU-total sum. net/dev does not establish UB device traffic. '
                   'Interface detail is a bounded Top16 projection by valid rx+tx byte delta, independent of '
                   'core metric capacity. Unprinted interface detail is not a lost raw capture; selection and '
                   'tracking overflow are reported separately. Virtual/physical interface bytes may overlap. '
                   'Boot UUID is initialization metadata; btime is checked per snapshot, not a per-snapshot UUID. '
                   'Absent metrics are unavailable, not zero. TCP/IP kernel_counter_units retain original field '
                   'semantics; they are not uniformly packets. Disk sectors are not converted to physical bytes. '
                   'Disk partitions/whole devices and shared IRQs must not be summed as RPC costs.',
          'limits': {'file_bytes': MAX_FILE_BYTES, 'line_bytes': MAX_LINE_BYTES,
                     'metadata_bytes': 16 * 1024 * 1024,
                     'segments_per_run': MAX_SEGMENTS,
                     'metrics_per_segment': MAX_SERIES + NET_INTERFACE_LIMIT * len(NET),
                     'core_metrics_per_segment': MAX_SERIES,
                     'network_tracked_interfaces_per_segment': MAX_NET_INTERFACES,
                     'network_printed_interfaces_per_segment': NET_INTERFACE_LIMIT,
                     'device_identities_per_kind_segment': MAX_DEVICES, 'device_records_per_kind_segment': DEVICE_LIMIT},
          'not_reported': ['unselected vmstat/TCP fields', 'thread CPU (use system_report)',
                           'UB port counters', 'interface/disk replacement with unchanged saved identifiers']})
    try:
        directories = discover(root)
        for directory in directories[offset:offset + limit]:
            record = run_report(directory, root)
            if not emit(compact_run(record) if compact else record):
                errors.append('run_exceeds_remaining_stdout_budget; increase --max-bytes or use --limit 1')
                budget_limited = True
                break
            printed += 1
            if (record['read_errors'] or record['read_truncated'] or record['omitted_snapshots'] or
                    any(segment['omitted_metric_observations'] or
                        segment['network']['omitted_observations_due_to_identity_limit'] or any(
                        segment[kind]['omitted_observations_due_to_identity_limit'] for kind in ('disks', 'irqs'))
                        for segment in record['segments'])):
                errors.append('run_partial:' + directory.name[:80])
    except (OSError, ValueError, TypeError) as error:
        errors.append(type(error).__name__)
        directories = []
    if not directories:
        errors.append('no_runs')
    next_offset = offset + printed
    output(json.dumps({'event': 'os_end', 'runs': len(directories), 'printed_runs': printed,
                       'next_offset': next_offset if next_offset < len(directories) else None,
                       'remaining_runs': max(0, len(directories) - next_offset),
                       'errors': errors[:8], 'omitted_errors': max(0, len(errors) - 8),
                       'budget_limited': budget_limited,
                       'budget_blocked_index': next_offset if budget_limited else None,
                       'read_errors': sum(not error.startswith('run_exceeds_remaining_stdout_budget') for error in errors),
                       'stdout_budget_bytes': max_bytes}, separators=(',', ':')))
    return 2 if errors else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--offset', type=int, default=0)
    parser.add_argument('--limit', type=int, default=2)
    parser.add_argument('--max-bytes', type=int, default=32768)
    parser.add_argument('--compact', action='store_true',
                        help='lossless metric tables with shared units, statuses and time windows')
    args = parser.parse_args()
    if args.offset < 0 or not 1 <= args.limit <= 100 or not 2048 <= args.max_bytes <= 1048576:
        parser.error('offset >= 0; limit 1..100; max-bytes 2048..1048576')
    return print_report(args.directory, args.offset, args.limit, args.max_bytes, compact=args.compact)


if __name__ == '__main__':
    raise SystemExit(main())
