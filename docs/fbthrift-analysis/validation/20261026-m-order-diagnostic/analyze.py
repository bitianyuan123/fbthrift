#!/usr/bin/env python3
"""Recompute the 1250 SDK order diagnostic from terminal JSON, without load."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[4]
SOURCE = ROOT / 'tmp_log/20261026/1250-006'
EVIDENCE = ROOT / 'docs/fbthrift-analysis/evidence/20261026-m-order-diagnostic.json'
EXPECTED_HASH = '3bafd1548899a3e9fc2d8d5de85ef131945811bac3f8f072bc2e7558a8f67724'
IOCTL = re.compile(r'ioctl failed, ret=(-?\d+), errno=(\d+), cmd=(\d+), kdrv_err=(\d+)\.')


def records(raw):
    found, issues = [], []
    for number, line in enumerate(raw.decode().splitlines(), 1):
        if not line.startswith('{'):
            continue
        try:
            record = json.loads(line)
        except ValueError:
            issues.append('invalid_json_line:' + str(number))
            continue
        if isinstance(record, dict):
            found.append((number, record))
    return found, issues


def stripped_argv(argv, remove_order=False):
    result = list(argv)
    at = result.index('-P')
    del result[at:at + 2]
    if remove_order:
        at = result.index('--order_type')
        if result[at + 1] != '3':
            raise ValueError('explicit order was not 3')
        del result[at:at + 2]
    return result


def summarize_endpoint(endpoint, successful):
    table = endpoint.get('table', {})
    tables = table.get('tables', [])
    journal = endpoint.get('failure_journal', {})
    raw = journal.get('stdout', {})
    text = raw.get('text', '')
    ioctls = [{'ret': int(m[1]), 'errno': int(m[2]), 'cmd': int(m[3]), 'kdrv_err': int(m[4])}
              for m in IOCTL.finditer(text)]
    context = re.findall(r'bonding_model is (\d+), bonding_level is (\d+)', text)
    return {
        'binary_sha256': endpoint.get('binary_sha256'),
        'exit': endpoint.get('exit'),
        'table_status': table.get('status'),
        'original_tables': tables,
        'latency_columns_us': (dict(zip(('minimum', 'maximum', 'median', 'average', 'stdev',
                                         'p99', 'p999', 'p9999', 'p99999'), tables[0]['values'][2:]))
                               if successful and len(tables) == 1 else None),
        'stderr': endpoint.get('stderr'),
        'stdout_notices': endpoint.get('stdout_notices'),
        'actual_configuration_stdout': endpoint.get('stdout') if successful else None,
        'journal': {'status': journal.get('status', 'not_requested'), 'pid': journal.get('pid'),
                    'start_realtime_ns': journal.get('start_realtime_ns'),
                    'end_realtime_ns': journal.get('end_realtime_ns'),
                    'captured_bytes': raw.get('included_bytes'), 'omitted_bytes': raw.get('omitted_bytes'),
                    'query_entry_limit': 40 if '--lines=40' in journal.get('argv', []) else None,
                    'ioctl_errors': ioctls,
                    'physical_bind_error_observed': 'udma_u_bind_jetty_ex' in text and
                                                   'bind JETTY in export failed, ret = -1.' in text,
                    'context_numeric_configuration': [{'bonding_model': int(mode), 'bonding_level': int(level)}
                                                       for mode, level in context],
                    'selected_lines': [line for line in text.splitlines() if
                                       IOCTL.search(line) or 'udma_u_bind_jetty_ex' in line or
                                       'bonding_model is ' in line],
                    'scope': 'Retained-PID/time-window candidates, last40 entries, not a complete kernel trace.'},
        'linked_libraries': endpoint.get('linked_libraries'),
    }


def analyze(raw, source_name='tmp_log/20261026/1250-006'):
    parsed, issues = records(raw)
    plans = [(n, r) for n, r in parsed if r.get('event') == 'sdk_bind_plan']
    runs = [(n, r) for n, r in parsed if r.get('event') == 'sdk_bind_run']
    ends = [(n, r) for n, r in parsed if r.get('event') == 'sdk_bind_end']
    summaries = [r for _, r in parsed if r.get('event') == 'sdk_bind_summary']
    if len(plans) != 1 or len(runs) != 2 or len(ends) != 1 or len(summaries) != 3:
        issues.append('unexpected_plan_run_or_summary_count')
    by_variant = {r.get('variant'): (n, r) for n, r in runs}
    a = by_variant.get('minimal_default_order', (None, {}))
    b = by_variant.get('minimal_order_3', (None, {}))
    if a[1].get('status') != 'completed' or b[1].get('status') != 'failed':
        issues.append('unexpected_variant_outcome')
    isolated = {}
    extracted = {}
    for variant, (line, run) in (('minimal_default_order', a), ('minimal_order_3', b)):
        endpoints = {}
        for role in ('server', 'client'):
            endpoint = run.get('endpoints', {}).get(role, {})
            successful = variant == 'minimal_default_order'
            endpoint_summary = endpoints[role] = summarize_endpoint(endpoint, successful)
            if endpoint.get('binary_sha256') != EXPECTED_HASH:
                issues.append(variant + ':' + role + ':binary_identity_mismatch')
            if endpoint.get('exit', {}).get('returncode') != (0 if successful else 255):
                issues.append(variant + ':' + role + ':unexpected_exit')
            if successful:
                tables = endpoint_summary['original_tables']
                if (endpoint_summary['table_status'] != 'valid' or len(tables) != 1 or
                        tables[0].get('values', [])[:2] != [64, 10000]):
                    issues.append(variant + ':' + role + ':missing_complete_latency_table')
            else:
                journal = endpoint_summary['journal']
                if (journal['status'] != 'recorded' or
                        {'ret': -1, 'errno': 1, 'cmd': 49, 'kdrv_err': 0} not in journal['ioctl_errors'] or
                        not journal['physical_bind_error_observed']):
                    issues.append(variant + ':' + role + ':missing_bind_ioctl_evidence')
                if endpoint.get('failure_evidence', {}).get('stage') != 'bind_jetty':
                    issues.append(variant + ':' + role + ':missing_exact_tool_bind_error')
        extracted[variant] = {'source_line': line, 'status': run.get('status'),
            'index': run.get('index'), 'port': run.get('port'), 'argv': run.get('argv'),
            'execution_seconds': run.get('execution_seconds'), 'endpoints': endpoints}
    for role in ('server', 'client'):
        try:
            left, right = a[1]['argv'][role], b[1]['argv'][role]
            equal = '--order_type' not in left and stripped_argv(left) == stripped_argv(right, True)
        except (KeyError, ValueError, IndexError):
            equal = False
        isolated[role] = equal
        if not equal:
            issues.append(role + ':order_was_not_isolated')
    end = ends[0][1] if ends else {}
    if any(end.get(key) != value for key, value in {'started': 2, 'completed': 1, 'expected': 3}.items()):
        issues.append('unexpected_execution_totals')
    if not any(r.get('variant') == 'configured_order_3' and r.get('status') == 'not_started' for r in summaries):
        issues.append('configured_variant_not_proven_unexecuted')
    return {
        'schema_version': 1, 'event': 'urma_sdk_order_diagnostic_review',
        'status': 'verified_order_parameter_sensitivity' if not issues else 'incomplete',
        'issues': issues,
        'source': {'path': source_name, 'sha256': hashlib.sha256(raw).hexdigest(),
                   'bytes': len(raw), 'lines': len(raw.decode().splitlines())},
        'scope': 'Offline terminal review; no hardware access, no new workload, no reconstructed missing samples.',
        'binary_sha256': EXPECTED_HASH,
        'order_isolation': {'endpoint_checks': isolated, 'excluded_change': 'unique TCP control port',
                            'added_parameter': ['--order_type', '3']},
        'variants': extracted, 'execution': end, 'summaries': summaries,
        'confirmed': [
            'Two-host default-order RC/CTP SEND64, inline128 completed10000 iterations on both endpoints.',
            'Adding order_type3 was the only application parameter change; both endpoints then failed at bind.',
            'Both captured journals identify ioctl ret=-1 errno=1 cmd=49 and the UDMA bind_jetty_ex failure.',
            'The configured inline0/explicit-queue variant was not executed.',
            'Priority7, shared-JFR adjustment and allocated jetty IDs also appear on the successful pair.'],
        'not_established': [
            'The effective order selected by target default policy or its equivalence to RPC OL.',
            'A specific target SDK version, ABI mismatch, driver defect, permission deficiency or exact kernel rejection branch.',
            'Successful default-order operation with inline0 and the explicit baseline queue settings.',
            'A repeated SDK performance baseline, RPC RTT, software-only latency, or whole-RPC zero-copy benefit.'],
        'reference_source_interpretation': {
            'umdk_revision': 'adcf6e5c624a633aeff9df423c3458c822a55e28',
            'target_source_match': 'unknown',
            'cmd49': {'reference_name': 'URMA_CMD_BIND_JETTY_EX',
                      'source': 'umdk/src/urma/lib/urma/core/include/urma_cmd.h:66'},
            'kdrv_err0': {'meaning': 'Boolean test errno == URMA_KERNEL_DRV_ERRNO was false; not kernel success.',
                         'source': 'umdk/src/urma/lib/urma/core/urma_cmd_tlv.c:45'},
            'errno1': 'EPERM is observed at ioctl; it does not identify privilege/ownership/unsupported-state root cause.',
            'default_order': {'reference_rc_mapping': 'default0 -> OL3',
                              'introduced_by': '48f7e8639ffe7867339d1b909a922afd73917377',
                              'source': 'umdk/src/urma/lib/urma/core/urma_cp_api.c:633',
                              'target_mapping': 'unknown'},
            'failed_context': 'Both journals report bonding_model0 and bonding_level0. Reference enums map to standalone/IODIE; target source identity remains unknown.',
            'rpc_policy': {'order': 'explicit URMA_OL on JFR/JFS/import; keep unchanged',
                           'source': 'thrift/transport/urmalab/NativeProvider.cpp:766'}},
        'proposed_next_contract': {
            'name': 'tool-default-order baseline', 'execution_status': 'not_executed',
            'process_pairs': 18, 'repetitions_per_condition': 3,
            'change_from_original_18': 'Remove only --order_type 3. Keep inline0, sizes, queues, batching, affinity and durations.',
            'first_pair_gate': 'send_lat64 with inline0 and original explicit queues; failure stops remaining17.',
            'comparison_scope': 'SDK default-order contract; never silently pool with explicit-OL or RPC results.',
            'rpc_validation': 'RPC OL unchanged; independent RPC acceptance is documented in 1200 runtime evidence; no rerun implied.'}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=SOURCE)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    result = analyze(args.source.read_bytes(), str(args.source.relative_to(ROOT))
                     if args.source.is_relative_to(ROOT) else str(args.source))
    if args.check:
        if json.loads(EVIDENCE.read_text()) != result:
            raise SystemExit('saved evidence differs from terminal recomputation')
        print('verified evidence matches terminal; no workload executed')
    elif args.output:
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if not result['issues'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
