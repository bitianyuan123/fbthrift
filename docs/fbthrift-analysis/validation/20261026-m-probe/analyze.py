#!/usr/bin/env python3
"""Reproduce the 1106 probe review from terminal JSON; never run a workload."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[4]
PROBE_PATH = ROOT / 'tools/fbthrift-lab/urma_baseline_probe.py'
SPEC = importlib.util.spec_from_file_location('urma_baseline_probe_m_review', PROBE_PATH)
PROBE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PROBE)

COMMON_ARGV = ['-d', 'bonding_dev_0', '--eid_idx', '0', '-p', '1', '--ctp',
               '-J', '1', '-I', '0', '--order_type', '3', '-P', '22115']
LAT = ['-n', '10000', '-T', '1', '-R', '512', '-C', '1024',
       '-l', '1', '-r', '1', '-Q', '1']
SMALL_BW = ['-D', '10', '-T', '64', '-R', '512', '-C', '2048',
            '-l', '16', '-r', '16', '-Q', '16', '-N']
LARGE_BW = ['-D', '10', '-T', '16', '-R', '512', '-C', '2048',
            '-l', '1', '-r', '1', '-Q', '1', '-N']
CASES = [
    ['send_lat', '-s', '64', *LAT], ['send_bw', '-s', '64', *SMALL_BW],
    ['read_lat', '-s', '65536', *LAT], ['write_lat', '-s', '65536', *LAT],
    ['read_bw', '-s', '2097152', *LARGE_BW], ['write_bw', '-s', '2097152', *LARGE_BW],
]
MINIMUM_CAPS = {'max_jfs_sge': 1, 'max_jfs_rsge': 1, 'max_jfr_sge': 1,
                'max_msg_size': 64, 'max_read_size': 2097152, 'max_write_size': 2097152,
                'max_jfs_depth': 64, 'max_jfr_depth': 512, 'max_jfc_depth': 2048}


def device_caps(row):
    inventory = row.get('device_inventory', {})
    candidates = []
    for entry in inventory.get('devices', []):
        attrs = entry.get('attributes', {})
        if entry.get('name') != 'bonding_dev_0':
            continue
        values = {}
        for key in MINIMUM_CAPS:
            item = attrs.get(key, {})
            if item.get('status') == 'available':
                try:
                    values[key] = int(item['value'], 0)
                except (TypeError, ValueError):
                    pass
        if values:
            candidates.append((values, entry))
    if not candidates:
        return {}, None, ['no_capability_entry']
    values, entry = max(candidates, key=lambda item: len(item[0]))
    conflicts = [key for other, _ in candidates for key, value in other.items()
                 if key in values and value != values[key]]
    return values, entry, sorted(set(conflicts))


def endpoint(row, line):
    identity = row.get('binary', {})
    help_result = row.get('help', {})
    cli = PROBE.baseline_cli_features(help_result)
    version = PROBE.version_features(row.get('version', {}))
    caps, device, conflicts = device_caps(row)
    issues = []
    if (identity.get('status') != 'available' or not identity.get('executable') or
            not re.fullmatch(r'[0-9a-f]{64}', identity.get('sha256', ''))):
        issues.append('binary_identity_incomplete')
    if row.get('binary_unchanged_after_commands') is not True:
        issues.append('binary_changed_or_unverified')
    if (help_result.get('status') != 'complete' or
            not isinstance(help_result.get('returncode'), int) or help_result['returncode'] < 0 or
            cli['status'] != 'advertised'):
        issues.append('baseline_cli_not_complete')
    if version['content_status'] not in ('recognized', 'undefined', 'unsupported'):
        issues.append('version_query_unexplained_failure')
    if conflicts:
        issues.append('conflicting_sysfs_values')
    for key, minimum in MINIMUM_CAPS.items():
        if caps.get(key, -1) < minimum:
            issues.append('capability_below_required_or_unknown:' + key)
    eid = (device or {}).get('eid', {})
    if ((device or {}).get('eid_index') != 0 or eid.get('status') != 'available' or
            not eid.get('value') or set(eid.get('value', '').replace(':', '')) <= {'0'}):
        issues.append('eid_missing_or_wrong_index')
    return {'hostname': row.get('hostname'), 'source_line': line, 'binary': identity,
            'reported_inventory_status': row.get('status'),
            'corrected_version': version, 'version_capture_omitted_characters':
                row.get('version', {}).get('omitted_characters', 0),
            'baseline_cli': cli,
            'optional_not_advertised': [key for key in ('bond_mode', 'bond_level', 'bw_unit')
                                        if help_result.get('options', {}).get(key) == 'not_advertised'],
            'sysfs_capabilities': caps, 'capability_conflicts': conflicts,
            'device_directory': (device or {}).get('directory'), 'eid': eid,
            'issues': issues, 'eligible_to_attempt_baseline': not issues,
            'device_communication': 'not_tested'}


def analyze(raw, source_name='tmp_log/20261026/1106-004'):
    endpoints = []
    for line, text in enumerate(raw.decode('utf-8').splitlines(), 1):
        try:
            row = json.loads(text)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get('event') == 'urma_baseline_capability_probe':
            endpoints.append(endpoint(row, line))
    issues = []
    if len(endpoints) != 2 or {item['hostname'] for item in endpoints} != {'server1', 'agent1'}:
        issues.append('expected_one_capture_for_each_endpoint')
    hashes = {item['binary'].get('sha256') for item in endpoints}
    if len(hashes) != 1 or None in hashes:
        issues.append('endpoint_binary_hash_mismatch')
    if any(item['issues'] for item in endpoints):
        issues.append('endpoint_gate_failed')
    if len(endpoints) == 2 and endpoints[0]['eid'].get('value') == endpoints[1]['eid'].get('value'):
        issues.append('endpoint_eid_collision_or_missing')
    return {'schema_version': 1, 'event': 'urma_sdk_baseline_probe_review',
            'source': {'path': source_name, 'sha256': hashlib.sha256(raw).hexdigest(),
                       'bytes': len(raw), 'lines': len(raw.decode('utf-8').splitlines())},
            'scope': 'Recorded help and sysfs review only; no remote access or load. '
                     'Eligibility permits an attempt, not a claim that resources or communication pass.',
            'status': 'eligible_to_attempt_baseline' if not issues else 'incomplete',
            'issues': issues, 'endpoints': endpoints,
            'repeat_help_required': False if not issues else None,
            'baseline': {'cases': CASES, 'common_endpoint_argv': COMMON_ARGV,
                         'client_extra_argv': ['-S', '76.53.151.39'],
                         'repeats': 3, 'process_pairs': 18, 'execution_status': 'not_executed',
                         'first_pair': 'send_lat 64B is the first baseline run and resource/communication check',
                         'version_identity': 'unknown', 'bonding_mode_actual': 'unknown',
                         'bond_cli_override': 'none', 'bw_unit_override': 'none',
                         'ctpsend_max_reference_bytes': 4096,
                         'required_before_attempt': ['both hosts idle and CPU/NUMA sets verified',
                             'installed binary hash still matches capture',
                             'numactl exists and binding succeeds',
                             'owned paired processes, bounded runtime and original stdout/stderr',
                             'control port free; no extra TCP readiness connection'],
                         'required_after_pair': ['both exits and operation output valid',
                             'effective parameters and warnings retained',
                             'failures stop dependent sequence; no silent parameter downgrade'],
                         'units_policy': 'Preserve target raw headers; do not impose newer source BW conversion or D10 window'},
            'source_references': {
                'umdk': 'adcf6e5c624a633aeff9df423c3458c822a55e28',
                'pre_bond_flags_umdk': '3a844f14a20297120ebbbdafc90199e2d3f49184',
                'bond_flags_added_commit': '573b1c413218f7543f7f34cae769b5b36858d395',
                'older_bond_context': 'src/urma/tools/urma_perftest/perftest_resources.c:235-249; cfg->aggr_mode and single_path select user_ctl even without new bond flags',
                'redis_history': 'redis/docs/urma/history/documentation-perftest-archive.md; old successful RC/CTP SEND omitted new bond flags; not proof of current binary version'},
            'probe_source_sha256': hashlib.sha256(PROBE_PATH.read_bytes()).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('log', nargs='?', type=Path, default=ROOT / 'tmp_log/20261026/1106-004')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    result = analyze(args.log.read_bytes(), str(args.log.relative_to(ROOT))
                     if args.log.is_relative_to(ROOT) else str(args.log))
    text = json.dumps(result, ensure_ascii=False, indent=2) + '\n'
    if args.output:
        args.output.write_text(text)
    else:
        print(text, end='')
    return 0 if result['status'] == 'eligible_to_attempt_baseline' else 2


if __name__ == '__main__':
    raise SystemExit(main())
