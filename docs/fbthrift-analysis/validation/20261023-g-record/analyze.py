#!/usr/bin/env python3
"""Compare G.2 saved record expansion with F.2's original terminal projection.

No target access, profiler execution, source changes, or synthetic zero values.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / 'tools/fbthrift-lab'))
from campaign_terminal_analysis import terminal_objects


def event_key(row):
    return tuple(row.get(k) for k in ('run_id', 'role', 'report', 'tid', 'event_name'))


def symbol_key(row):
    return tuple(row[k] for k in ('run_id', 'role', 'report', 'tid', 'rank'))


def compare(original, expanded, run_ids):
    unchanged, differences = {}, []
    for event in ('profile_run', 'profile_capture', 'profile_decode', 'perf_table', 'perf_tid_share'):
        old = {event_key(r): (line, r) for line, r in original
               if r.get('event') == event and r.get('run_id') in run_ids}
        new = {event_key(r): (line, r) for line, r in expanded if r.get('event') == event}
        same = 0
        for key in old.keys() | new.keys():
            a, b = old.get(key), new.get(key)
            if a and b and a[1] == b[1]:
                same += 1
            else:
                differences.append({'event': event, 'key': key,
                    'old_line': a[0] if a else None, 'new_line': b[0] if b else None})
        unchanged[event] = same
    old = {symbol_key(r): (line, r) for line, r in original
           if r.get('event') == 'perf_symbol' and r.get('run_id') in run_ids}
    new = {symbol_key(r): (line, r) for line, r in expanded if r.get('event') == 'perf_symbol'}
    common = []
    for key, (line, row) in old.items():
        later = new.get(key)
        changed = sorted(k for k in set(row) | set(later[1]) if row.get(k) != later[1].get(k)) if later else ['missing']
        only_name_expanded = bool(later and changed == ['symbol', 'symbol_truncated'] and
                                  row.get('symbol_truncated') and not later[1].get('symbol_truncated') and
                                  later[1]['symbol'].startswith(row['symbol']) and
                                  row.get('symbol_original_chars') == later[1].get('symbol_original_chars'))
        common.append({'key': key, 'original_line': line, 'expanded_line': later[0] if later else None,
            'changed_fields': changed, 'name_expanded': only_name_expanded})
        if changed and not only_name_expanded:
            differences.append({'event': 'perf_symbol', 'key': key, 'old_line': line,
                'new_line': later[0] if later else None, 'changed_fields': changed})
    return {'identical_event_counts': unchanged, 'original_symbols': len(old), 'expanded_symbols': len(new),
        'additional_symbol_rows': len(new.keys()-old.keys()),
        'expanded_previously_truncated_names': sum(r['name_expanded'] for r in common),
        'common_symbols': common, 'differences': differences,
        'scope': 'Identical histogram/capture metadata and preserved numeric symbol rows establish '
                 'a wider print of the same saved capture, not new profiling or a version comparison.'}


def summarize_run(row, source_line, records):
    rid = row['run_id']
    selected = [(n, r) for n, r in records if r.get('run_id') == rid]
    result = {'source_line': source_line, 'run_id': rid, 'parameters': row['parameters'],
              'source': row['source'], 'configured_timing': row['configured_timing'],
              'profile_options': row['profile_options'], 'roles': {}}
    for role in ('server', 'client'):
        per_role = [(n, r) for n, r in selected if r.get('role') == role]
        shares = [(n, r) for n, r in per_role if r['event'] == 'perf_tid_share']
        strongest = max(shares, key=lambda item: item[1]['self_overhead_percent_sum'])
        thread_selection = next((n, r) for n, r in per_role if r['event'] == 'profile_thread_selection')
        symbols = [(n, r) for n, r in per_role if r['event'] == 'perf_symbol']
        result['roles'][role] = {'largest_sampled_tid': {'source_line': strongest[0], **strongest[1]},
            'thread_selection': {'source_line': thread_selection[0], **thread_selection[1]},
            'printed_self_unresolved_address_rows': sum(r['report'] == 'self' and r['unresolved_address'] for n, r in symbols),
            'printed_children_unresolved_address_rows': sum(r['report'] == 'children' and r['unresolved_address'] for n, r in symbols),
            'self': [{'source_line': n, **r} for n, r in symbols if r['report'] == 'self'],
            'children': [{'source_line': n, **r} for n, r in symbols if r['report'] == 'children']}
    return result


def generate(original_path, expanded_path):
    original, old_errors = terminal_objects(original_path)
    expanded, new_errors = terminal_objects(expanded_path)
    events = {'profile_scope', 'profile_run', 'profile_capture', 'profile_decode', 'profile_stderr',
              'profile_thread_selection', 'perf_table', 'perf_tid_share', 'perf_thread',
              'perf_symbol', 'profile_end', 'focused_saved_run', 'focused_saved_end'}
    records = [(line, row) for line, row in expanded if row.get('event') in events]
    runs = [(line, row) for line, row in records if row['event'] == 'profile_run']
    ids = {r['run_id'] for line, r in runs}
    identities = [{'source_line': n, **r} for n, r in original if r.get('event') == 'identity_group'
                  and r.get('layers', {}).get('focus-perf-record')]
    lines = expanded_path.read_text().splitlines()
    shell_markers = [{'source_line': n, 'text': line} for n, line in enumerate(lines, 1)
                     if line.startswith('FOCUSED_RECORD_PRINT_EXIT=') or re.fullmatch('[0-9a-f]{40}', line)]
    scopes = [r for n, r in records if r['event'] == 'profile_scope']
    tables = [r for n, r in records if r['event'] == 'perf_table']
    decodes = [r for n, r in records if r['event'] == 'profile_decode']
    captures = [r for n, r in records if r['event'] == 'profile_capture']
    ends = [r for n, r in records if r['event'] == 'profile_end']
    return {'schema_version': 1,
        'scope': 'G.2 only. Seven old F.2 record runs; no G.1 retirement or G.3 timer observations '
                 'are merged. Report weights remain original cycles:P event-cost percentages; '
                 'they are not wall time, utilization, or thread-normalized percentages. '
                 'Cumulative children rows overlap and cannot be added as latency.',
        'sources': [{'path': str(p.relative_to(ROOT)), 'sha256': hashlib.sha256(p.read_bytes()).hexdigest(),
                     'bytes': p.stat().st_size} for p in (original_path, expanded_path)],
        'parse_issues': {'original': old_errors, 'expanded': new_errors},
        'captured_binary_identity': {'source': '1400-013', 'groups': identities,
            'note': 'F.2 after identity covers these saved record runs. G.1/G.3 new binaries '
                    'in 1500-015 must not replace this captured-binary identity.'},
        'session_shell_markers': shell_markers,
        'comparison': compare(original, expanded, ids),
        'coverage': {'runs': len(runs), 'unique_run_ids': len(ids),
            'offsets': [s['offset'] for s in scopes], 'top': sorted({s['top'] for s in scopes}),
            'thread_limits': sorted({s['thread_limit'] for s in scopes}),
            'capture_statuses': dict(Counter(r['status'] for r in captures)),
            'decode_statuses': dict(Counter(r['status'] for r in decodes)),
            'thread_coverage_statuses': dict(Counter(r['thread_coverage']['status'] for r in decodes)),
            'page_end_statuses': dict(Counter(r['status'] for r in ends)),
            'page_read_errors': sum(r['read_errors'] for r in ends),
            'tables': len(tables), 'table_invalid_rows': sum(r['invalid_rows'] for r in tables),
            'source_tables_truncated': sum(r['source_state']['truncated'] for r in tables),
            'tables_with_reported_lost_samples': sum(bool(r['metadata'].get('lost_samples_as_reported')) for r in tables),
            'unprinted_tid_selections': sum(r['omitted_tids'] for n, r in records if r['event'] == 'profile_thread_selection'),
            'unprinted_symbol_rows': sum(r['omitted_symbols'] for n, r in records if r['event'] == 'perf_thread'),
            'printed_symbol_names_truncated': sum(r['symbol_truncated'] for n, r in records if r['event'] == 'perf_symbol'),
            'callchains_printed': False},
        'runs': [summarize_run(row, n, records) for n, row in runs],
        'metadata_and_omissions': [{'source_line': n, **r} for n, r in records if r['event'] != 'perf_symbol']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    result = generate(ROOT / 'tmp_log/20261023/1400-013', ROOT / 'tmp_log/20261023/1500-015')
    text = json.dumps(result, ensure_ascii=False, separators=(',', ':'), allow_nan=False) + '\n'
    if args.output:
        args.output.write_text(text)
    else:
        print(text, end='')


if __name__ == '__main__':
    main()
