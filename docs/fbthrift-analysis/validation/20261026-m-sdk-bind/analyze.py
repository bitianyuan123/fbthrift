#!/usr/bin/env python3
"""Rebuild the recorded first-pair failure; never connect or run a workload."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
CAPTURE = ROOT / 'docs/fbthrift-analysis/evidence/20261026-m-sdk-bind-terminal.txt'
REFERENCES = HERE / 'reference-excerpts.json'


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def history_review(references, current_hash):
    issues = []
    by_name = {row['name']: row for row in references}
    for row in references:
        for part in row['excerpts']:
            if digest(part['text'].encode()) != part['sha256']:
                issues.append('reference_excerpt_hash_mismatch:' + row['name'])
    same_binary = by_name['redis_same_binary']
    text = '\n'.join(part['text'] for part in same_binary['excerpts'])
    hashes = re.findall(r'^([0-9a-f]{64})\s+/usr/local/bin/urma_perftest$', text, re.M)
    successful = [part for part in same_binary['excerpts'] if 'URMA_SEND Latency Test' in part['text']]
    warnings = ['Warning: ctp should set priority to 7.',
                'Warning: URMA_TRANSPORT_UB only support share_jfr.', 'Set jetty id 0, actually jetty id']
    counterexamples = []
    for part in successful:
        row64 = next((line.split() for line in part['text'].splitlines()
                      if re.match(r'^\s*64\s+10000\s+', line)), None)
        counterexamples.append({'start_line': part['start_line'], 'end_line': part['end_line'],
                               'warning_presence': {warning: warning in part['text'] for warning in warnings},
                               'raw_64_byte_table_row': row64})
    if (len(hashes) != 2 or set(hashes) != {current_hash} or len(counterexamples) != 2
            or any(not all(row['warning_presence'].values()) or row['raw_64_byte_table_row'] is None
                   for row in counterexamples)):
        issues.append('historical_same_binary_warning_counterexample_incomplete')
    reference_code = '\n'.join(part['text'] for part in by_name['reference_bind_message']['excerpts'])
    index_not_returncode = ('LOG_ERROR("Failed to bind jetty: %u!\\n", i);' in reference_code
                           and 'urma_status_t ret = urma_bind_jetty' in reference_code)
    if not index_not_returncode:
        issues.append('reference_bind_message_not_verified')
    return {'status': 'verified_from_archived_excerpts' if not issues else 'incomplete',
            'issues': issues, 'recorded_binary_hashes': hashes,
            'same_executable_sha256_as_current': len(hashes) == 2 and set(hashes) == {current_hash},
            'successful_warning_counterexamples': counterexamples,
            'reference_bind_message_zero_is_loop_index': index_not_returncode,
            'reference_source_commit': 'adcf6e5c624a633aeff9df423c3458c822a55e28',
            'target_source_match': 'unknown',
            'limits': ['Historical successful runs are localhost, not current cross-host results.',
                       'An executable hash does not identify dynamically loaded libraries or current device state.',
                       'Historical success and failure change several options; no single option is proven causal.',
                       'The reference print uses array index i, not ret or errno; current log does not expose the bind return value.'],
            'references': [{key: value for key, value in row.items() if key != 'excerpts'} |
                           {'line_ranges': [[part['start_line'], part['end_line']] for part in row['excerpts']]}
                           for row in references]}


def analyze(raw, references, source_name=None):
    events, issues = [], []
    for number, line in enumerate(raw.decode('utf-8').splitlines(), 1):
        if not line.startswith('{'):
            continue
        try:
            item = json.loads(line)
        except ValueError:
            issues.append('malformed_json_line:' + str(number))
            continue
        if not isinstance(item, dict) or not isinstance(item.get('event'), str):
            issues.append('unknown_json_line:' + str(number))
            continue
        events.append({'source_line': number, 'data': item})
    grouped = {}
    for item in events:
        grouped.setdefault(item['data']['event'], []).append(item)
    expected_counts = {'sdk_plan': 1, 'sdk_begin': 1, 'sdk_run': 1, 'sdk_summary': 6, 'sdk_end': 1}
    if {key: len(value) for key, value in grouped.items()} != expected_counts:
        issues.append('incomplete_or_duplicate_event_sequence')

    def first(name):
        return grouped.get(name, [{'data': {}}])[0]['data']

    plan, begin, run, end = (first(name) for name in ('sdk_plan', 'sdk_begin', 'sdk_run', 'sdk_end'))
    actual_completed = sum(item['data'].get('status') == 'completed' for item in grouped.get('sdk_run', []))
    actual_started = len(grouped.get('sdk_begin', []))
    expected = plan.get('process_pairs')
    if (expected != 18 or end.get('expected') != expected or end.get('started') != actual_started
            or end.get('completed') != actual_completed or end.get('status') != 'incomplete'
            or actual_started != 1 or actual_completed != 0):
        issues.append('run_count_or_terminal_status_mismatch')
    if (begin.get('index') != 0 or run.get('index') != 0 or begin.get('case') != 'send_lat'
            or run.get('case') != 'send_lat' or run.get('bytes') != 64
            or begin.get('repeat') != 0 or run.get('repeat') != 0
            or begin.get('port') != 22115 or run.get('port') != 22115
            or run.get('status') != 'failed'):
        issues.append('unexpected_first_pair')
    if run.get('server_ready', {}).get('status') != 'listening':
        issues.append('owned_listener_evidence_missing')
    endpoints = {}
    hashes = set()
    performance_tables = 0
    for role in ('server', 'client'):
        item = run.get('endpoints', {}).get(role, {})
        termination = item.get('exit', {}).get('termination', {})
        stderr = item.get('stderr', {})
        stdout = item.get('stdout', {})
        table = item.get('table', {})
        code = item.get('exit', {}).get('returncode')
        identity = item.get('binary_sha256')
        hashes.add(identity)
        if (code != 255 or termination.get('was_running') is not False
                or termination.get('term_sent') is not False or termination.get('forced_kill') is not False
                or termination.get('grace_expired') is not False):
            issues.append('unexpected_exit_or_cleanup:' + role)
        if (stderr.get('omitted_bytes') != 0 or stdout.get('omitted_bytes') != 0
                or 'Failed to bind jetty: 0!' not in stderr.get('text', '')):
            issues.append('bind_error_capture_missing_or_truncated:' + role)
        if (table.get('status') != 'missing_or_ambiguous' or table.get('tables') != []
                or table.get('headers') != []):
            issues.append('unexpected_performance_table:' + role)
        performance_tables += len(table.get('tables', []))
        if identity != plan.get('probes', {}).get(role, {}).get('binary', {}).get('sha256'):
            issues.append('binary_identity_changed:' + role)
        endpoints[role] = {'returncode': code, 'termination': termination,
                           'binary_sha256': identity, 'stderr': stderr, 'stdout': stdout,
                           'table': table, 'version_identity': plan.get('probes', {}).get(role, {}).get('version_identity'),
                           'eid': plan.get('probes', {}).get(role, {}).get('eid')}
    if len(hashes) != 1 or not all(isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) for value in hashes):
        issues.append('endpoint_binary_identity_mismatch')
    summaries = [item['data'] for item in grouped.get('sdk_summary', [])]
    if (len({row.get('case') for row in summaries}) != 6
            or any(row.get('completed') != 0 or row.get('status') != 'incomplete'
                   or row.get('columns_median_min_max') is not None for row in summaries)):
        issues.append('unexpected_successful_or_duplicate_summary')
    historical = history_review(references, endpoints.get('server', {}).get('binary_sha256'))
    if historical['issues']:
        issues.append('historical_reference_incomplete')
    return {'schema_version': 1, 'event': 'urma_sdk_first_pair_bind_failure_review',
            'status': 'recorded_bind_failure' if not issues else 'evidence_incomplete', 'issues': issues,
            'source': {'path': source_name or str(CAPTURE.relative_to(ROOT)), 'sha256': digest(raw),
                       'bytes': len(raw), 'lines': len(raw.decode().splitlines())},
            'scope': 'Read-only review of pasted terminal output; no remote access, workload, or performance estimate.',
            'execution': {'checkout': '84c0d0c80ecd1a4ac5966e8d05b394dfd42dbb3e',
                          'output': end.get('output'), 'planned_pairs': expected,
                          'started_pairs': actual_started, 'completed_pairs': actual_completed,
                          'unstarted_pairs': expected - actual_started if isinstance(expected, int) else None,
                          'first_case': run.get('case'), 'bytes': run.get('bytes'),
                          'execution_seconds': run.get('execution_seconds'),
                          'execution_seconds_scope': 'Runner execution interval; not SDK operation latency, handshake latency, or total script lifetime.',
                          'server_ready': run.get('server_ready'), 'endpoints': endpoints},
            'performance': {'new_valid_tables': performance_tables, 'new_valid_measurements': 0,
                            'qps': None, 'latency_us': None, 'bandwidth': None,
                            'interpretation': 'Binding failed before a result table; no new SDK or RPC performance baseline.'},
            'historical_review': historical,
            'conclusions': ['Both owned endpoint processes exited 255 before cleanup; no TERM or KILL was needed.',
                            'The remaining 17 pairs were not started; stop-on-failure behaved as designed.',
                            'CLI advertisement and sysfs limits did not prove that this configuration could bind.',
                            'Priority adjustment, shared-JFR, and automatically assigned Jetty-ID notices also occur in historical successful runs.',
                            'Current evidence does not establish order_type, priority, Jetty ID, resource exhaustion, or provider internals as the cause.',
                            'The previous second-context RX EID fault happened after successful binding and is not a diagnosis of this first-pair failure.'],
            'events': events}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--log', type=Path, default=CAPTURE)
    parser.add_argument('--references', type=Path, default=REFERENCES)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--verify-external-sources', action='store_true')
    args = parser.parse_args()
    refs = json.loads(args.references.read_text())
    if args.verify_external_sources:
        for row in refs:
            path = ROOT.parent / row['path']
            if digest(path.read_bytes()) != row['source_sha256']:
                raise SystemExit('Source changed: ' + str(path))
    result = analyze(args.log.read_bytes(), refs)
    rendered = json.dumps(result, ensure_ascii=False, indent=2) + '\n'
    if args.output:
        args.output.write_text(rendered)
    else:
        print(rendered, end='')
    return 0 if not result['issues'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
