#!/usr/bin/env python3
"""Bounded two-host SDK baseline or bind diagnostic; plan-only unless --execute."""
from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
import fcntl
import hashlib
import ipaddress
import json
import math
from pathlib import Path
import random
import re
import signal
import statistics
import sys
import time
import uuid

from collect import dump_json
from run import Host
from sdk_resources import summarize as resource_summary
from urma_baseline_probe import baseline_cli_features, version_features

HERE = Path(__file__).resolve().parent
LAT_FLAGS = ['-n', '10000', '-T', '1', '-R', '512', '-C', '1024', '-l', '1', '-r', '1', '-Q', '1']
CASES = [
    ('send_lat', 64, LAT_FLAGS),
    ('send_bw', 64, ['-D', '10', '-T', '64', '-R', '512', '-C', '2048', '-l', '16', '-r', '16', '-Q', '16', '-N']),
    ('read_lat', 65536, LAT_FLAGS),
    ('write_lat', 65536, LAT_FLAGS),
    ('read_bw', 2097152, ['-D', '10', '-T', '16', '-R', '512', '-C', '2048', '-l', '1', '-r', '1', '-Q', '1', '-N']),
    ('write_bw', 2097152, ['-D', '10', '-T', '16', '-R', '512', '-C', '2048', '-l', '1', '-r', '1', '-Q', '1', '-N']),
]


def load_probe(path):
    data = json.loads(Path(path).read_text())
    binary = data.get('binary', {})
    help_data = data.get('help', {})
    if (data.get('event') != 'urma_baseline_capability_probe'
            or binary.get('status') != 'available' or not binary.get('executable')
            or not re.fullmatch(r'[0-9a-f]{64}', binary.get('sha256', ''))
            or not Path(binary.get('path', '')).is_absolute()
            or data.get('binary_unchanged_after_commands') is not True
            or help_data.get('status') != 'complete'
            or type(help_data.get('returncode')) is not int or help_data['returncode'] < 0
            or help_data.get('recognized_complete_help') is not True):
        raise ValueError('probe lacks stable executable identity or complete option help')
    if baseline_cli_features(help_data)['status'] != 'advertised':
        raise ValueError('required help advertisement missing')
    # Version support is optional. Complete, explicit rejection is different
    # from a loader failure, signal, timeout or an arbitrarily incomplete probe.
    version = data.get('version', {})
    if version_features(version)['content_status'] not in ('recognized', 'undefined', 'unsupported'):
        raise ValueError('version probe failed for a reason other than unsupported --version')
    inventory = data.get('device_inventory', {})
    matches = [item for item in inventory.get('devices', [])
               if item.get('name') == inventory.get('requested_device')
               and item.get('attributes', {}).get('max_jfs_sge', {}).get('status') == 'available']
    if len(matches) != 1:
        raise ValueError('one usable device capability record required')
    device = matches[0]
    caps = {}
    for key in ('max_jfs_sge', 'max_jfs_rsge', 'max_jfr_sge', 'max_msg_size',
                'max_read_size', 'max_write_size', 'max_jfs_depth', 'max_jfr_depth', 'max_jfc_depth'):
        entry = device.get('attributes', {}).get(key, {})
        if entry.get('status') != 'available':
            raise ValueError('missing capability ' + key)
        caps[key] = int(entry['value'], 0)
    inline = device.get('attributes', {}).get('max_jfs_inline_size', {})
    caps['max_jfs_inline_size'] = (int(inline['value'], 0)
                                   if inline.get('status') == 'available' else None)
    eid = device.get('eid', {})
    if eid.get('status') != 'available' or not eid.get('value'):
        raise ValueError('requested EID missing')
    for key, minimum in {'max_jfs_sge': 1, 'max_jfs_rsge': 1, 'max_jfr_sge': 1,
                         'max_msg_size': 64, 'max_read_size': 2097152, 'max_write_size': 2097152,
                         'max_jfs_depth': 64, 'max_jfr_depth': 512, 'max_jfc_depth': 2048}.items():
        if caps[key] < minimum:
            raise ValueError('baseline exceeds ' + key)
    return {'binary': binary, 'hostname': data.get('hostname'), 'kernel': data.get('kernel'),
            'device': device['name'], 'eid_index': device['eid_index'], 'eid': eid['value'],
            'capabilities': caps, 'version_identity': data.get('readout_summary', {}).get('version_identity', 'unknown'),
            'source_sha256': hashlib.sha256(Path(path).read_bytes()).hexdigest(),
            'source': str(Path(path).resolve())}


def make_plan(server_probe, client_probe, peer, server_address, output, port=22115, bind_check=False,
              order_policy='explicit-ol', selected_case=None, sample_resources=False):
    if order_policy not in ('explicit-ol', 'tool-default'):
        raise ValueError('order policy must be explicit-ol or tool-default')
    if bind_check and order_policy != 'explicit-ol':
        raise ValueError('bind check has fixed diagnostic variants; do not combine it with tool-default')
    if selected_case not in (None, 'send_bw') or (bind_check and selected_case is not None):
        raise ValueError('focused selection supports send_bw only and cannot combine with bind check')
    if sample_resources and selected_case != 'send_bw':
        raise ValueError('resource observations require explicit --case send_bw')
    if not peer or peer.startswith('-') or any(c.isspace() for c in peer):
        raise ValueError('peer must be one SSH destination')
    ipaddress.IPv4Address(server_address)
    if type(port) is not int or not 1024 <= port <= 65518:
        raise ValueError('base port must be1024..65518')
    probes = {'server': load_probe(server_probe), 'client': load_probe(client_probe)}
    if probes['server']['binary']['sha256'] != probes['client']['binary']['sha256']:
        raise ValueError('two endpoint perftest binaries differ')
    if probes['server']['eid'] == probes['client']['eid']:
        raise ValueError('server/client EIDs must differ')
    cases = []
    for repeat in range(3):
        order = list(range(6))
        if repeat:
            random.Random(20261026 + repeat).shuffle(order)
        for index in order:
            name, size, flags = CASES[index]
            current = {'index': len(cases), 'repeat': repeat, 'case': name, 'bytes': size, 'argv': {},
                       'order_policy': order_policy}
            for role, probe in probes.items():
                cpu, numa = ('48-51', '1') if role == 'server' else ('0-3', '0')
                args = ['numactl', '--physcpubind=' + cpu, '--membind=' + numa,
                        probe['binary']['path'], name, '-s', str(size), *flags,
                        '-d', probe['device'], '--eid_idx', str(probe['eid_index']),
                        '-p', '1', '--ctp', '-J', '1', '-I', '0']
                if order_policy == 'explicit-ol':
                    args += ['--order_type', '3']
                args += ['-P', str(port + len(cases))]
                if role == 'client':
                    args += ['-S', server_address]
                current['argv'][role] = args
            current['port'] = port + len(cases)
            cases.append(current)
    plan = {'schema_version': 1, 'kind': 'urma_sdk_baseline', 'output': str(Path(output).resolve()),
            'order_policy': order_policy,
            'order_contract': {'requested': 'explicit --order_type 3' if order_policy == 'explicit-ol'
                               else 'tool default, --order_type omitted',
                               'effective_default_order': 'unknown',
                               'comparison_scope': 'Do not combine different order policies or assume equivalence to RPC OL.'},
            'probes': probes, 'hosts': {'server': {}, 'client': {'ssh': peer,
                'agent_dir': '/home/bty/dev_fbthrift/tools/fbthrift-lab'}},
            'cases': cases, 'pair_timeout_seconds': 90, 'ready_timeout_seconds': 15,
            'lifetime_scope': '90s covers start/readiness/execution after identity collection; '
                              'initialization, stopping, log retrieval and agent closure have separate limits. '
                              'Readiness/execution RPCs use at most 5s and the remaining deadline; '
                              'each log read uses at most 10s after both endpoints have been stopped.',
            'scope': '18 SDK process pairs; first send_lat64 is the initial execution gate. '
                     'No SDK upgrade, bond-mode override, profiler or RPC rerun. Unsupported version retained. '
                     'CPU sets are affinity sets, not worker counts. Reported table units are not converted; '
                     'reference SEND/WRITE latency is halfRTT, READ is local completion; target source match unknown.'}
    if bind_check:
        for role, probe in probes.items():
            inline = probe['capabilities']['max_jfs_inline_size']
            if inline is None or inline < 128:
                raise ValueError(role + ' bind check requires advertised max_jfs_inline_size >= 128')
        configured = cases[0]
        diagnostic = []
        for index, variant in enumerate(('minimal_default_order', 'minimal_order_3', 'configured_order_3')):
            current = {'index': index, 'variant': variant, 'case': 'send_lat', 'bytes': 64,
                       'order_policy': 'tool-default' if index == 0 else 'explicit-ol',
                       'port': port + index, 'argv': {}, 'comparison': (
                           'Historical localhost success shape with one fixed size and current two-host affinity; '
                           'does not prove current two-host connectivity or actual default order.' if index == 0 else
                           'Only --order_type 3 is added to step 0, apart from the unique control port.' if index == 1 else
                           'Original baseline first case: inline becomes 0 and explicit queue/batch options return; '
                           'this is a combined configuration change, not an isolated inline experiment.')}
            for role, probe in probes.items():
                if index < 2:
                    # Preserve affinity and executable identity; intentionally
                    # leave order, queue and aggregation defaults to the tool.
                    args = configured['argv'][role][:4] + [
                        'send_lat', '-d', probe['device'], '--eid_idx', str(probe['eid_index']),
                        '-p', '1', '--ctp', '-s', '64', '-I', '128', '-n', '10000']
                    if index == 1:
                        args += ['--order_type', '3']
                    args += ['-P', str(port + index)]
                    if role == 'client':
                        args += ['-S', server_address]
                else:
                    args = list(configured['argv'][role])
                    args[args.index('-P') + 1] = str(port + index)
                current['argv'][role] = args
            diagnostic.append(current)
        plan.update(kind='urma_sdk_bind_check', cases=diagnostic, order_policy='diagnostic-variants',
                    order_contract={'requested': 'fixed per-variant default then explicit3 then configured explicit3',
                                    'effective_default_order': 'unknown',
                                    'comparison_scope': 'Each variant is independent; no performance aggregation.'},
                    scope='At most 3 sequential send_lat64 process pairs, 10000 iterations each. '
                          'Stop at the first failure. No automatic baseline run or configuration rewrite. '
                          'Variants are connectivity diagnostics, not performance repetitions. '
                          'Historical minimal success was localhost; default-order equivalence to RPC OL is unproven.')
    if bind_check or order_policy == 'tool-default':
        plan['lifetime_scope'] += (' Failed endpoints also request one owned-child journal read '
                                  '(5s command budget, 10s control RPC budget) after both children stop.')
    if selected_case:
        plan['cases'] = [case for case in plan['cases'] if case['case'] == selected_case]
        plan['selected_case'] = selected_case
        plan['scope'] = ('Exactly3 send_bw64 process pairs from the original18; original case indices, '
                         'ports, argv, affinity, NUMA, queue and order policy preserved. '
                         'No parameter scan, automatic retry, SDK/driver change or RPC rerun. '
                         'Stop after the first execution failure; original tool units retained.')
    if sample_resources:
        plan['resource_sampling'] = {'mode': 'owned-proc', 'interval_seconds': 1.0,
            'maximum_samples_per_endpoint': 12, 'rpc_timeout_seconds': 5.0,
            'scope': 'Bounded read-only observations across the child lifetime, not exact tool measurement window; '
                     'no perf/BPF, global host trace or CPU/operation normalization.'}
        plan['lifetime_scope'] += (' Resource observations share the existing90s pair deadline, '
                                  'at most12 RPCs per endpoint, at most5s each and no post-deadline sampling.')
    return plan


def table_readout(text, case):
    """Keep the target header and numbers; never silently convert its units."""
    headers, rows = [], []
    is_bw = case['case'].endswith('_bw')
    expected = 5 if is_bw else 11
    for line in text.splitlines():
        if ('bytes' in line and 'iterations' in line
                and ('BW average[' in line if is_bw else 't_avg[' in line)):
            headers.append(line.strip())
        tokens = line.split()
        if len(tokens) != expected or not headers:
            continue
        try:
            values = [float(value) for value in tokens]
        except ValueError:
            continue
        if (all(math.isfinite(v) and v >= 0 for v in values)
                and values[0] == case['bytes'] and values[1] > 0 and values[1].is_integer()
                and (is_bw or values[1] == 10000)):
            rows.append({'header': headers[-1], 'values': values})
    return {'status': 'valid' if len(rows) == 1 else 'missing_or_ambiguous',
            'tables': rows, 'headers': list(dict.fromkeys(headers)),
            'scope': 'Original tool columns and units; no RPC RTT or binary-SI conversion inferred'}


def bounded_text(data, limit):
    data = data or b''
    return {'text': data[:limit].decode(errors='replace'), 'bytes': len(data),
            'omitted_bytes': max(0, len(data) - limit)}


def rpc_before_deadline(host, deadline, phase, op, **kwargs):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError(phase + ' deadline exceeded before ' + op)
    result = host.rpc(op, rpc_timeout=min(5.0, remaining), **kwargs)
    # A successful but late response must not certify readiness or completion.
    if time.monotonic() >= deadline:
        raise TimeoutError(phase + ' deadline exceeded after ' + op)
    return result


def read_output(host, name, limit=1048576):
    result = host.rpc('read', name=name, limit=limit, rpc_timeout=10)
    return base64.b64decode(result['data_b64'], validate=True) if result['status'] == 'valid' else None


def stderr_failure_evidence(text):
    """Classify only an exact tool diagnostic, never its preceding warnings."""
    for line in text.splitlines():
        if re.fullmatch(r'Failed to bind jetty: [0-9]+!', line.strip()):
            return {'stage': 'bind_jetty', 'text': line.strip(),
                    'scope': 'Tool reported bind failure; number is jetty index, not return code or errno.'}
    return None


def execute_pair(plan, case, output, host_factory=Host):
    """Every child is retained by a host agent; only owned PIDs are stopped."""
    directory = output / ('%02d-%s' % (case['index'], case['case']))
    directory.mkdir()
    record = {'event': 'sdk_bind_run' if plan['kind'] == 'urma_sdk_bind_check' else 'sdk_run',
              **case, 'status': 'starting', 'endpoints': {},
              'scope': 'Process completion plus a client result table, not independent data-integrity certification'}
    if plan.get('selected_case'):
        record['selected_case'] = plan['selected_case']
    hosts = {}
    token = uuid.uuid4().hex
    started = None
    resource_samples = {role: [] for role in ('server', 'client')}
    resource_errors = {role: [] for role in ('server', 'client')}
    sampling = plan.get('resource_sampling')
    collect_failure_journal = (plan['kind'] == 'urma_sdk_bind_check' or
                               plan.get('order_policy') == 'tool-default')
    try:
        for role in ('server', 'client'):
            host = hosts[role] = host_factory(plan['hosts'][role])
            root = str(output / 'agents' / (token + '-' + role))
            binary = plan['probes'][role]['binary']
            info = host.initialize(root, [], [binary['path']], False)
            dump_json(directory / (role + '-identity.json'), info)
            actual = info['metadata']['binaries'].get(binary['path'], {})
            if actual.get('status') != 'valid' or actual.get('sha256') != binary['sha256']:
                raise ValueError(role + ' binary differs from captured probe')
            record['endpoints'][role] = {'binary_sha256': actual['sha256']}
            if plan['kind'] == 'urma_sdk_bind_check':
                linked = info.get('metadata', {}).get('binary_linked_libraries', {}).get(binary['path'])
                record['endpoints'][role]['linked_libraries'] = {
                    'status': 'available' if linked is not None else 'unavailable',
                    'scope': 'ldd from initialization, not proof of libraries actually loaded or provider selection.',
                    **bounded_text(json.dumps(linked, ensure_ascii=False).encode() if linked is not None else b'', 2048)}
        started = time.monotonic()
        deadline = started + plan['pair_timeout_seconds']
        ready_deadline = min(deadline, started + plan['ready_timeout_seconds'])
        rpc_before_deadline(hosts['server'], ready_deadline, 'readiness', 'start',
                            role='server', argv=case['argv']['server'])
        while True:
            ready = rpc_before_deadline(hosts['server'], ready_deadline, 'readiness', 'listening',
                                        role='server', port=case['port'])
            if ready['status'] == 'listening':
                record['server_ready'] = ready
                break
            if ready['status'] == 'exited':
                raise RuntimeError('server exited before listening')
            time.sleep(min(0.05, max(0, ready_deadline - time.monotonic())))
        rpc_before_deadline(hosts['client'], deadline, 'execution', 'start',
                            role='client', argv=case['argv']['client'])
        next_sample = time.monotonic()
        while True:
            if sampling and time.monotonic() >= next_sample:
                for role, host in hosts.items():
                    if (not resource_errors[role] and
                            len(resource_samples[role]) < sampling['maximum_samples_per_endpoint']):
                        try:
                            observation = rpc_before_deadline(host, deadline, 'resource observation',
                                                             'sdk_snapshot', role=role)
                            resource_samples[role].append(observation)
                            if observation.get('status') not in ('valid', 'process_exited', 'process_exited_during_snapshot'):
                                resource_errors[role].append('snapshot_' + str(observation.get('status', 'unknown')))
                        except Exception as error:
                            resource_errors[role].append((type(error).__name__ + ': ' + str(error))[:256])
                next_sample = time.monotonic() + sampling['interval_seconds']
            states = {r: rpc_before_deadline(h, deadline, 'execution', 'poll')[r]
                      for r, h in hosts.items()}
            if any(v['returncode'] not in (None, 0) for v in states.values()):
                raise RuntimeError('perftest endpoint returned nonzero: ' + str(states))
            if all(v['returncode'] == 0 for v in states.values()):
                record['status'] = 'completed'
                break
            time.sleep(min(0.1, max(0, deadline - time.monotonic())))
    except (Exception, KeyboardInterrupt) as error:
        record.update(status='failed', error=(type(error).__name__ + ': ' + str(error))[:2048])
    finally:
        if started is not None:
            record['execution_seconds'] = time.monotonic() - started
        # Stop every endpoint before reading any artifact. A slow server log
        # retrieval must not leave the client's failed workload running.
        stop_failed = set()
        for role, host in hosts.items():
            endpoint = record['endpoints'].setdefault(role, {})
            try:
                if role in host.rpc('poll', rpc_timeout=5):
                    endpoint['exit'] = host.rpc('stop', role=role, grace_seconds=3, rpc_timeout=10)
            except (Exception, KeyboardInterrupt) as error:
                record['status'] = 'failed'
                endpoint['stop_error'] = (type(error).__name__ + ': ' + str(error))[:1024]
                stop_failed.add(role)
        # A broken control channel cannot service stop or reads. Closing it
        # gives the owning agent its EOF cleanup path, before any retrieval.
        for role in stop_failed:
            try:
                hosts[role].close()
            except (Exception, KeyboardInterrupt) as error:
                record['endpoints'][role]['close_error'] = (type(error).__name__ + ': ' + str(error))[:1024]
            record['endpoints'][role]['collection_error'] = 'not attempted after stop/control-channel failure'
        for role, host in hosts.items():
            if role in stop_failed:
                continue
            endpoint = record['endpoints'][role]
            try:
                for stream in ('stdout', 'stderr'):
                    raw = read_output(host, role + '.' + stream)
                    if raw is None:
                        record['status'] = 'failed'
                        endpoint.setdefault('missing_streams', []).append(stream)
                        continue
                    (directory / (role + '.' + stream)).write_bytes(raw)
                    endpoint[stream] = bounded_text(raw, 1024 if stream == 'stderr' else
                                                    8192 if plan['kind'] == 'urma_sdk_bind_check' else 2048)
                    if stream == 'stderr':
                        evidence = stderr_failure_evidence(raw.decode(errors='replace'))
                        if evidence:
                            endpoint['failure_evidence'] = evidence
                    if len(raw) >= 1048576:
                        raise ValueError('raw output exceeds retrieval limit; original retained on endpoint')
                    if stream == 'stdout':
                        text = raw.decode(errors='replace')
                        endpoint['table'] = table_readout(text, case)
                        notices = [line for line in text.splitlines()
                                   if re.search(r'warn|error|fail|adjust|chang', line, re.I)]
                        endpoint['stdout_notices'] = notices[:8]
                        endpoint['omitted_stdout_notices'] = max(0, len(notices) - 8)
                        endpoint['stdout_sha256'] = hashlib.sha256(raw).hexdigest()
            except (Exception, KeyboardInterrupt) as error:
                record.update(status='failed')
                endpoint['collection_error'] = (type(error).__name__ + ': ' + str(error))[:1024]
            finally:
                if (collect_failure_journal and endpoint.get('exit') is not None
                        and (record['status'] != 'completed' or
                             (role == 'client' and endpoint.get('table', {}).get('status') != 'valid'))):
                    try:
                        endpoint['failure_journal'] = host.rpc('child_journal', role=role, rpc_timeout=10)
                    except (Exception, KeyboardInterrupt) as error:
                        endpoint['failure_journal'] = {'status': 'unavailable',
                            'error': (type(error).__name__ + ': ' + str(error))[:1024]}
                try:
                    host.close()
                except (Exception, KeyboardInterrupt) as error:
                    record['status'] = 'failed'
                    endpoint['close_error'] = (type(error).__name__ + ': ' + str(error))[:1024]
        if record['status'] != 'completed':
            record['status'] = 'failed'
        elif record['endpoints'].get('client', {}).get('table', {}).get('status') != 'valid':
            record.update(status='failed', error='client result table missing or ambiguous; raw output retained')
        # Artifact failures must never bypass owned-child stop/close above or
        # replace a primary workload error. Sampling has its own status.
        if sampling:
            for role in ('server', 'client'):
                endpoint = record['endpoints'].setdefault(role, {})
                observations = {'contract': sampling, 'observations': resource_samples[role],
                                'errors': resource_errors[role]}
                try:
                    endpoint['resources'] = resource_summary(resource_samples[role], resource_errors[role])
                except Exception as error:
                    endpoint['resources'] = {'status': 'summary_error', 'delta': None,
                        'error': (type(error).__name__ + ': ' + str(error))[:256]}
                try:
                    dump_json(directory / (role + '.resources.json'), observations)
                    endpoint['resources']['saved_file'] = role + '.resources.json'
                except Exception as error:
                    endpoint['resources'].update(status='save_error',
                        save_error=(type(error).__name__ + ': ' + str(error))[:256])
        record['failure_stage'] = (None if record['status'] == 'completed' else
            'bind_jetty' if any(endpoint.get('failure_evidence', {}).get('stage') == 'bind_jetty'
                                for endpoint in record['endpoints'].values()) else 'unknown')
        dump_json(directory / 'run.json', record)
    return record


def compact_run(record):
    result = {key: value for key, value in record.items() if key not in ('argv', 'endpoints')}
    result['endpoints'] = {}
    if record.get('variant') or record.get('selected_case'):
        result['argv'] = record['argv']
    for role, source in record['endpoints'].items():
        entry = {k: v for k, v in source.items() if k not in ('stdout', 'stderr')}
        entry['stderr'] = source.get('stderr')
        # Normal configuration is printed once per condition in plan.json;
        # preserve actual stdout as raw files and show tables + warnings.
        if record['status'] != 'completed' or record.get('variant'):
            entry['stdout'] = source.get('stdout')
        else:
            entry['stdout_saved_bytes'] = source.get('stdout', {}).get('bytes')
            if record['repeat'] == 0:
                entry['configuration_excerpt'] = source.get('stdout')
            entry['configuration_scope'] = 'argv in plan; actual tool stdout saved locally, table header preserved'
        result['endpoints'][role] = entry
    return result


def summaries(records, planned_order_policy=None, selected_case=None):
    result = []
    for name, size, _ in CASES:
        if selected_case is not None and name != selected_case:
            continue
        runs = [r for r in records if r['case'] == name and r['status'] == 'completed' and not r.get('variant')]
        tables = [r['endpoints']['client']['table']['tables'][0] for r in runs]
        headers = {tuple(r['header'].split()) for r in tables}
        policies = {r.get('order_policy', 'unknown') for r in runs}
        policy_valid = len(policies) == 1 and policies <= {'explicit-ol', 'tool-default'}
        comparable = len(headers) == 1 and policy_valid
        result.append({'event': 'sdk_summary', 'case': name, 'bytes': size, 'completed': len(runs),
                       'expected': 3,
                       'planned_order_policy': planned_order_policy,
                       'order_policy': (next(iter(policies)) if len(policies) == 1 else
                                        planned_order_policy if not policies else None),
                       'observed_order_policies': sorted(policies),
                       'status': ('inconsistent_order_policies' if len(policies) > 1 else
                                  'unknown_order_policy' if policies and not policy_valid else
                                  'inconsistent_headers' if len(headers) > 1 else
                                  'valid' if len(runs) == 3 and len(headers) == 1 else 'incomplete'),
                       'observed_headers': list(dict.fromkeys(r['header'] for r in tables)),
                       'header': tables[0]['header'] if len(headers) == 1 else None,
                       'columns_median_min_max': [[statistics.median(col), min(col), max(col)]
                           for col in zip(*(r['values'] for r in tables))] if comparable else None,
                       'scope': 'One order policy only; each original column independently summarized; no cross-layer subtraction'})
    return result


def bind_summaries(plan, records):
    by_index = {record['index']: record for record in records}
    return [{'event': 'sdk_bind_summary', 'index': case['index'], 'variant': case['variant'],
             'order_policy': case['order_policy'],
             'status': by_index.get(case['index'], {}).get('status', 'not_started'),
             'failure_stage': by_index.get(case['index'], {}).get('failure_stage'),
             'scope': 'One configuration, no averaging across diagnostic variants.'}
            for case in plan['cases']]


def emit(record):
    print(json.dumps(record, ensure_ascii=False, separators=(',', ':'), allow_nan=False), flush=True)


@contextmanager
def execution_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a') as stream:
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError('another SDK baseline owns this checkout execution lock') from error
        try:
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def execute_plan(plan, output):
    from next_step import active_runners
    if active_runners(HERE):
        raise ValueError('RPC runner active; wait before using shared test resources')
    records = []
    bind_check = plan['kind'] == 'urma_sdk_bind_check'
    expected = len(plan['cases'])
    try:
        for case in plan['cases']:
            emit({'event': 'sdk_bind_begin' if bind_check else 'sdk_begin',
                  **{key: case[key] for key in ('index', 'case', 'repeat', 'variant', 'port', 'order_policy')
                     if key in case}})
            record = execute_pair(plan, case, output)
            if record.get('order_policy') != case['order_policy']:
                record.update(status='failed', failure_stage='contract_validation',
                              error='result order policy differs from planned condition',
                              expected_order_policy=case['order_policy'])
            records.append(record)
            emit(compact_run(record))
            if record['status'] != 'completed':
                break
            if plan.get('resource_sampling') and any(
                    record.get('endpoints', {}).get(role, {}).get('resources', {}).get('status')
                    not in ('valid', 'partial') for role in ('server', 'client')):
                # A completed workload does not make a failed observation
                # usable. Do not run another pair after unsupported sampling.
                break
    finally:
        summary = bind_summaries(plan, records) if bind_check else summaries(
            records, plan['order_policy'], plan.get('selected_case'))
        for row in summary:
            emit(row)
        valid_summary_status = 'completed' if bind_check else 'valid'
        result = {'event': 'sdk_bind_end' if bind_check else 'sdk_end',
                  'order_policy': plan['order_policy'], 'order_contract': plan['order_contract'],
                  'completed': sum(r['status'] == 'completed' for r in records),
                  'started': len(records), 'expected': expected, 'output': str(output),
                  'status': 'completed' if len(records) == expected and
                            all(r['status'] == 'completed' for r in records) and
                            all(row['status'] == valid_summary_status for row in summary) else 'incomplete',
                  'summary_issues': [{('variant' if bind_check else 'case'):
                                     row['variant' if bind_check else 'case'], 'status': row['status']}
                                     for row in summary if row['status'] != valid_summary_status],
                  'scope': ('No automatic 18-pair baseline or baseline configuration change; '
                            'remaining variants stay unexecuted after failure.' if bind_check else
                            'No automatic rerun or RPC profiling; remaining cases stay unexecuted after failure')}
        if plan.get('selected_case'):
            result['selected_case'] = plan['selected_case']
        if plan.get('resource_sampling'):
            result['resource_status'] = ('valid' if len(records) == expected and all(
                record.get('endpoints', {}).get(role, {}).get('resources', {}).get('status') == 'valid'
                for record in records for role in ('server', 'client')) else 'incomplete')
            result['resource_scope'] = plan['resource_sampling']['scope']
        dump_json(output / 'summary.json', {'end': result, 'conditions': summary})
        emit(result)
    return 0 if result['status'] == 'completed' and result.get('resource_status', 'valid') == 'valid' else 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--server-probe', type=Path, required=True)
    parser.add_argument('--client-probe', type=Path, required=True)
    parser.add_argument('--peer', required=True)
    parser.add_argument('--server-address', default='76.53.151.39')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--base-port', type=int, default=22115)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--bind-check', action='store_true',
                        help='Plan at most three gated bind diagnostics; never continue to the 18-pair baseline')
    parser.add_argument('--order-policy', choices=('explicit-ol', 'tool-default'), default='explicit-ol',
                        help='Explicit OL preserves the original baseline; tool-default omits only --order_type 3')
    parser.add_argument('--case', choices=('send_bw',), dest='selected_case',
                        help='Run only the three original SEND64 bandwidth cases; no new configuration')
    parser.add_argument('--sample-resources', action='store_true',
                        help='With --case send_bw, observe owned-process CPU/scheduling/placement at most12 times per endpoint')
    args = parser.parse_args(argv)
    plan = make_plan(args.server_probe, args.client_probe, args.peer, args.server_address,
                     args.output, args.base_port, bind_check=args.bind_check, order_policy=args.order_policy,
                     selected_case=args.selected_case, sample_resources=args.sample_resources)
    output = args.output.resolve()
    if output.exists():
        raise ValueError('output must be new; never overwrite or resume unknown partial runs')
    output.mkdir(parents=True)
    dump_json(output / 'plan.json', plan)
    emit({'event': 'sdk_bind_plan' if args.bind_check else 'sdk_plan', 'output': str(output),
          'cases': 3 if args.bind_check else len({case['case'] for case in plan['cases']}),
          'process_pairs': len(plan['cases']),
          'order_policy': plan['order_policy'], 'order_contract': plan['order_contract'],
          'execute': args.execute, 'probes': plan['probes'], 'scope': plan['scope'],
          'lifetime_scope': plan['lifetime_scope'],
          **({'resource_sampling': plan['resource_sampling']} if args.sample_resources else {})})
    if not args.execute:
        return 0
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    with execution_lock(HERE.parents[1] / '.fbthrift-lab-results/sdk-baseline.lock'):
        return execute_plan(plan, output)


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError, KeyError) as error:
        emit({'event': 'sdk_bind_refused' if '--bind-check' in sys.argv[1:] else 'sdk_refused',
              'error': str(error)[:2048]})
        raise SystemExit(2)
