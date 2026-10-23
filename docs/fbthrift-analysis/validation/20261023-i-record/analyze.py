#!/usr/bin/env python3
"""Reproduce I's two saved record projections; never execute a profiler or RPC."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / 'tools/fbthrift-lab'))
from campaign_terminal_analysis import terminal_objects
LOG = ROOT / 'tmp_log/20261023/1619-017'
OUTPUT = ROOT / 'docs/fbthrift-analysis/evidence/20261023-i-record.json'


def require(ok, message):
    if not ok:
        raise ValueError(message)


def ref(pair):
    n, row = pair
    return {'source_line': n, **row}


def one(rows, event, **fields):
    found = [(n, r) for n, r in rows if r.get('event') == event and
             all(r.get(k) == v for k, v in fields.items())]
    require(len(found) == 1, f'duplicate/missing {event}: {fields}')
    return found[0]


def analyze(rows):
    run_rows = [(n, r) for n, r in rows if r.get('event') == 'profile_run']
    require(len(run_rows) == 2 and len({r['run_id'] for _, r in run_rows}) == 2,
            'expected exactly two unique profile runs')
    plan = one(rows, 'focused_plan')
    require(plan[1]['runs'] == 2 and plan[1]['layers'] == ['perf-record'], 'wrong focused plan')
    end = one(rows, 'focused_end')[1]
    require(end['capture_status'] == 'completed' and end['print_returncode'] == 0,
            'focused capture/identity did not complete')
    page = one(rows, 'profile_end')
    require(page[1]['status'] == 'page_complete' and page[1]['completed_run_records'] == 2
            and page[1]['remaining_runs'] == 0 and page[1]['read_errors'] == 0
            and page[1]['partial_run_offset'] is None, 'incomplete profile page')
    scope = one(rows, 'profile_scope')
    require(scope[1]['matching_runs'] == 2 and scope[1]['top'] == 8 and
            scope[1]['thread_limit'] == 4, 'unexpected projection scope')
    identities = [(n, r) for n, r in rows if r.get('event') == 'identity_group' and
                  r.get('layers') == {'focus-perf-record': 2}]
    require(len(identities) == 2 and {r['identity']['role'] for _, r in identities} ==
            {'server', 'client'} and all(r['records'] == 2 for _, r in identities),
            'identity coverage')
    identity_end = [(n, r) for n, r in rows if r.get('event') == 'identity_end' and
                    r.get('expected_host_records') == 4]
    require(len(identity_end) == 1 and identity_end[0][1]['read_host_records'] == 4
            and identity_end[0][1]['missing_host_records'] == 0
            and identity_end[0][1]['read_errors'] == 0, 'identity read failure')
    executions = [(n, r) for n, r in rows if 'event' not in r and
                  r.get('run_id') in {r['run_id'] for _, r in run_rows}]
    require(len(executions) == 2 and len({r['run_id'] for _, r in executions}) == 2,
            'duplicate/missing execution')
    parameters = [r['parameters'] for _, r in executions]
    require({p['idle_poll_max_ns'] for p in parameters} == {10000, 1000000}, 'wrong caps')
    normalized = [{k: v for k, v in p.items() if k != 'idle_poll_max_ns'} for p in parameters]
    require(normalized[0] == normalized[1], 'non-cap resource/workload drift')
    require(normalized[0]['idle_poll_min_ns'] == 10000 and normalized[0]['poll_mode'] == 'adaptive'
            and normalized[0]['idle_fallback'] == 'timer', 'wrong baseline policy')
    results = []
    for run_pair in run_rows:
        n, run = run_pair
        rid = run['run_id']
        executed = next((ln, r) for ln, r in executions if r['run_id'] == rid)
        require(run['status'] == run['workload_status'] == executed[1]['status'] == 'completed',
                'failed workload')
        require(all(executed[1]['parameters'].get(k) == v for k, v in run['parameters'].items()),
                'display/execution parameters differ')
        require(run['transport_validation'] == run['urma_feature_validation'] == 'valid',
                'transport validation incomplete')
        require(run['configured_timing'] == run_rows[0][1]['configured_timing'] and
                run['profile_options'] == run_rows[0][1]['profile_options'], 'capture contract drift')
        result = {**ref(run_pair), 'execution_line': executed[0], 'roles': {}}
        for role in ('server', 'client'):
            per = [(ln, r) for ln, r in rows if r.get('run_id') == rid and r.get('role') == role]
            capture = one(per, 'profile_capture')
            decode = one(per, 'profile_decode')
            require(capture[1]['status'] == 'valid_tool_exit' and capture[1]['returncode'] == 0,
                    'capture failed')
            d = decode[1]
            require(d['status'] == 'valid' and d['thread_coverage']['status'] == 'valid' and
                    d['thread_coverage']['inventory_complete'] and not d['failed_decode_steps'],
                    'decode/TID coverage incomplete')
            full = executed[1]['profile_decode'][role]
            require(full['thread_coverage']['sample_count'] == d['thread_coverage']['sample_count'],
                    'sample inventory differs')
            tables = [one(per, 'perf_table', report=name) for name in ('self', 'children')]
            require(all(r['status'] == 'parsed' and r['invalid_rows'] == 0 and
                        not r['source_state']['truncated'] and r['metadata']['event'] == 'cycles:P'
                        and r['metadata']['lost_samples_as_reported'] == 0 for _, r in tables),
                    'table loss/truncation/parse failure')
            selection = one(per, 'profile_thread_selection')
            shares = [(ln, r) for ln, r in per if r.get('event') == 'perf_tid_share']
            tids = {r['tid'] for _, r in shares}
            require(len(shares) == len(tids) == selection[1]['tids_read'] ==
                    d['thread_coverage']['sampled_tids_count'], 'missing/duplicate TID share')
            require(not selection[1]['report_event_mismatch'], 'event mismatch')
            symbols = [(ln, r) for ln, r in per if r.get('event') == 'perf_symbol']
            threads = [(ln, r) for ln, r in per if r.get('event') == 'perf_thread']
            require(len(threads) == len(selection[1]['tids']) * 2, 'missing thread table')
            for _, thread in threads:
                group = [r for _, r in symbols if r['tid'] == thread['tid'] and r['report'] == thread['report']]
                require(len(group) == min(8, thread['symbol_rows_read']) and
                        len({r['rank'] for r in group}) == len(group) and
                        len(group) + thread['omitted_symbols'] == thread['symbol_rows_read'],
                        'symbol omission/rank accounting')
            primary = max(shares, key=lambda p: p[1]['self_overhead_percent_sum'])
            primary_symbols = [ref(p) for p in symbols if p[1]['tid'] == primary[1]['tid']]
            result['roles'][role] = {
                'capture': ref(capture), 'stderr': ref(one(per, 'profile_stderr')),
                'decode': ref(decode), 'tables': [ref(p) for p in tables],
                'thread_selection': ref(selection), 'tid_shares': [ref(p) for p in shares],
                'primary_tid': ref(primary), 'primary_symbols': primary_symbols,
                'symbols': [ref(p) for p in symbols], 'threads': [ref(p) for p in threads],
                'omitted_symbol_rows_in_selected_tids': sum(r['omitted_symbols'] for _, r in threads),
                'printed_symbol_rows': len(symbols),
                'printed_unresolved_address_rows': sum(r['unresolved_address'] for _, r in symbols),
                'printed_symbol_names_truncated': sum(r['symbol_truncated'] for _, r in symbols),
            }
        results.append(result)
    results.sort(key=lambda r: -r['parameters']['idle_poll_max_ns'])
    comparisons = []
    for role, symbol in [('client', '[k] do_timerfd_settime.part.0'), ('client', '[k] el0_svc'),
                         ('client', '[.] bondp_poll_jfc'), ('server', '[k] el0_svc'),
                         ('server', '[.] bondp_poll_jfc')]:
        pair = []
        for r in results:
            matches = [s for s in r['roles'][role]['primary_symbols'] if
                       s['report'] == 'self' and s['symbol'] == symbol]
            pair.append(matches[0] if matches else None)
        comparisons.append({'role': role, 'symbol': symbol, 'baseline': pair[0], 'cap_10us': pair[1],
            'overhead_percentage_point_change': (pair[1]['percent_by_original_column']['Overhead'] -
                pair[0]['percent_by_original_column']['Overhead']) if all(pair) else None})
    all_roles = [v for r in results for v in r['roles'].values()]
    return {
        'schema_version': 1,
        'scope': 'I saved record only: two new captures, one per cap, no control throughput. '
                 'Self/Overhead is cycles:P period-weighted endpoint event cost; not CPU utilization, '
                 'wall time, or sample-count percentage. Children overlap and cannot be summed.',
        'focused_plan': ref(plan), 'profile_scope': ref(scope), 'profile_end': ref(page),
        'identity': [ref(p) for p in identities],
        'identity_limit': 'Same binary hashes across the two I captures. Server checkout is observed '
                          'metadata, not proof of compiled commit; client repository metadata absent. '
                          'DSO names/paths are not library-content fingerprints.',
        'coverage': {'runs': 2, 'endpoint_captures': 4, 'self_children_tables': 8,
            'captures_decode_and_tid_coverage_valid': True, 'reported_lost_samples': 0,
            'source_tables_truncated': 0, 'callchains_printed': False,
            'sample_count_by_run_role': {r['run_id']: {role: v['decode']['thread_coverage']['sample_count']
                for role, v in r['roles'].items()} for r in results},
            'printed_symbol_rows': sum(v['printed_symbol_rows'] for v in all_roles),
            'omitted_symbol_rows_in_selected_tids': sum(v['omitted_symbol_rows_in_selected_tids'] for v in all_roles),
            'unprinted_tid_details': sum(v['thread_selection']['omitted_tids'] for v in all_roles),
            'printed_symbol_names_truncated': sum(v['printed_symbol_names_truncated'] for v in all_roles),
            'printed_unresolved_address_rows': sum(v['printed_unresolved_address_rows'] for v in all_roles)},
        'runs': results, 'matched_primary_self_symbols': comparisons,
        'interpretation_limits': [
            'Top-eight omissions are unknown, never zero. Full-source read and valid decode do not mean all symbols were printed.',
            'Several 0.00%-weight threads have nonzero samples; rounded shares do not prove zero work.',
            'One 10-second capture per cap at 99 Hz: samples are sparse and periods differ. A 1-sample symbol may carry >1% weight.',
            'Unresolved vDSO/libc addresses remain unresolved; no address-to-clock/memcpy/memset attribution is assumed.',
            'el0_svc is a shared syscall entry; skb_queue_tail and pthread_spin_lock do not identify an SDK logging caller without stacks.',
            'I has different binary identities from H controls and G busy controls; do not normalize I percentages by H CPU/RPC.',
            'Timerfd cost is visible, but the print does not partition total system CPU among timer/read/epoll/logging.'],
    }


def generate(path=LOG):
    rows, issues = terminal_objects(path)
    require(not issues, f'parse issues: {issues}')
    result = analyze(rows)
    result['source'] = {'path': str(path.relative_to(ROOT)), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                        'bytes': path.stat().st_size, 'parse_issues': issues}
    result['prior_control_identity'] = []
    for name, filename in [('G', '1500-015'), ('H', '1548-016')]:
        p = ROOT / 'tmp_log/20261023' / filename
        old, errors = terminal_objects(p)
        require(not errors, f'{name} identity source parse issues')
        groups = [ref((n, r)) for n, r in old if r.get('event') == 'identity_group' and
                  r.get('layers') == {'focus-diagnostic-control': 6}]
        require(len(groups) == 2, f'{name} control identity missing')
        result['prior_control_identity'].append({'campaign': name,
            'source_path': str(p.relative_to(ROOT)), 'source_sha256': hashlib.sha256(p.read_bytes()).hexdigest(),
            'groups': groups, 'performance_numbers_merged': False})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    data = json.dumps(generate(), ensure_ascii=False, separators=(',', ':'), allow_nan=False) + '\n'
    if args.output:
        args.output.write_text(data)
    else:
        print(data, end='')


if __name__ == '__main__':
    main()
