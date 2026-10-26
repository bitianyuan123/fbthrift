#!/usr/bin/env python3
"""Print bounded saved SDK context. Read-only: no SSH, execution or decoding."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat

CASES = ('send_lat', 'send_bw', 'read_lat', 'write_lat', 'read_bw', 'write_bw')
PLAN_LIMIT = 1024 * 1024
RUN_LIMIT = 256 * 1024
STDOUT_LIMIT = 64 * 1024


def encoded(row):
    return (json.dumps(row, ensure_ascii=False, separators=(',', ':'), allow_nan=False) + '\n').encode()


def read_bounded(path, limit):
    """Never follow the final symlink, block on a FIFO, or read unlimited bytes."""
    info = {'path': str(path), 'read_limit_bytes': limit}
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, 'rb') as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode):
                return {**info, 'status': 'not_regular_file'}, None
            raw = stream.read(limit + 1)
            after = os.fstat(stream.fileno())
        included = raw[:limit]
        info.update(bytes=before.st_size, included_bytes=len(included),
                    omitted_bytes=max(0, before.st_size - len(included)))
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            return {**info, 'status': 'changed_during_read'}, None
        if len(raw) > limit or len(raw) != before.st_size:
            return {**info, 'status': 'read_limit',
                    'prefix_sha256': hashlib.sha256(included).hexdigest()}, included
        return {**info, 'status': 'complete', 'sha256': hashlib.sha256(raw).hexdigest()}, raw
    except FileNotFoundError:
        return {**info, 'status': 'missing'}, None
    except OSError as error:
        return {**info, 'status': 'unreadable', 'error': str(error)[:256]}, None


def read_json(path, limit):
    info, raw = read_bounded(path, limit)
    if info['status'] != 'complete':
        return info, None
    try:
        value = json.loads(raw, parse_constant=lambda text: (_ for _ in ()).throw(ValueError(text)))
        if not isinstance(value, dict):
            raise ValueError('expected JSON object')
        return info, value
    except (ValueError, UnicodeError, RecursionError) as error:
        return {**info, 'status': 'invalid_json', 'error': str(error)[:256]}, None


def stdout_context(path, endpoint):
    info, raw = read_bounded(path, STDOUT_LIMIT)
    expected_hash = endpoint.get('stdout_sha256')
    saved = endpoint.get('stdout', {})
    expected_bytes = saved.get('bytes') if isinstance(saved, dict) else None
    if expected_bytes is None:
        expected_bytes = endpoint.get('stdout_saved_bytes')
    info.update(recorded_sha256=expected_hash, recorded_bytes=expected_bytes,
                sha256_matches_record=(info.get('sha256') == expected_hash
                                       if info['status'] == 'complete' and isinstance(expected_hash, str) else None),
                bytes_match_record=(info.get('bytes') == expected_bytes
                                    if 'bytes' in info and type(expected_bytes) is int else None))
    if raw is not None:
        try:
            info['text'] = raw.decode('utf-8')
            info['text_encoding_status'] = 'valid_utf8'
        except UnicodeError:
            info['text'] = raw.decode('utf-8', errors='replace')
            info['text_encoding_status'] = 'replacement_characters'
    else:
        info['text'] = None
    info['evidence_status'] = ('complete_and_matches_record' if info['status'] == 'complete' and
        info.get('text_encoding_status') == 'valid_utf8' and info['sha256_matches_record'] is True and
        info['bytes_match_record'] is True else 'incomplete_or_mismatch')
    return info


def run_context(directory, planned, plan_policy):
    child = directory / ('%02d-%s' % (planned['index'], planned['case']))
    metadata, record = read_json(child / 'run.json', RUN_LIMIT)
    record = record or {}
    issues = []
    if metadata['status'] != 'complete':
        issues.append('run_metadata:' + metadata['status'])
    planned_identity = {key: planned.get(key) for key in ('index', 'case', 'bytes', 'repeat', 'port', 'order_policy')}
    recorded_identity = {key: record.get(key) for key in planned_identity}
    if planned_identity != recorded_identity:
        issues.append('planned_recorded_identity_mismatch')
    if planned.get('order_policy') != plan_policy:
        issues.append('plan_case_order_mismatch')
    recorded_endpoints = record.get('endpoints', {})
    planned_args, recorded_args = planned.get('argv', {}), record.get('argv', {})
    if not all(isinstance(value, dict) for value in (recorded_endpoints, planned_args, recorded_args)):
        issues.append('malformed_endpoint_or_argv_metadata')
    recorded_endpoints = recorded_endpoints if isinstance(recorded_endpoints, dict) else {}
    planned_args = planned_args if isinstance(planned_args, dict) else {}
    recorded_args = recorded_args if isinstance(recorded_args, dict) else {}
    endpoints = {}
    for role in ('server', 'client'):
        recorded_endpoint = recorded_endpoints.get(role, {})
        if not isinstance(recorded_endpoint, dict):
            issues.append(role + ':malformed_endpoint')
            recorded_endpoint = {}
        planned_argv = planned_args.get(role)
        recorded_argv = recorded_args.get(role)
        valid_argv = lambda value: isinstance(value, list) and bool(value) and all(isinstance(s, str) for s in value)
        argv_equal = valid_argv(planned_argv) and valid_argv(recorded_argv) and planned_argv == recorded_argv
        stdout = stdout_context(child / (role + '.stdout'), recorded_endpoint)
        if not argv_equal:
            issues.append(role + ':argv_missing_or_mismatch')
        if stdout['evidence_status'] != 'complete_and_matches_record':
            issues.append(role + ':stdout_incomplete_or_mismatch')
        endpoints[role] = {'planned_argv': planned_argv, 'recorded_argv': recorded_argv,
            'planned_recorded_argv_equal': argv_equal,
            'argv_scope': 'Saved plan and runner record; not a new /proc command-line or affinity observation.',
            'binary_sha256_recorded': recorded_endpoint.get('binary_sha256'),
            'exit_recorded': recorded_endpoint.get('exit'), 'stdout': stdout,
            'configuration_scope': 'Full saved tool stdout below; actual printed configuration is separate from requested argv.'}
    return {'event': 'sdk_context_run', 'index': planned['index'], 'case': planned['case'],
        'repeat': planned.get('repeat'), 'planned_identity': planned_identity,
        'recorded_identity': recorded_identity, 'recorded_status': record.get('status'),
        'run_metadata': metadata, 'endpoints': endpoints, 'issues': issues,
        'status': 'complete' if not issues else 'incomplete_or_mismatch'}


def page(directory, case='send_bw', offset=0, limit=3, max_bytes=32768):
    directory = Path(directory).resolve()
    if case not in CASES or type(offset) is not int or offset < 0 or not 1 <= limit <= 3:
        raise ValueError('case must be supported, offset nonnegative and limit1..3')
    if not 1024 <= max_bytes <= 1024 * 1024:
        raise ValueError('max-bytes must be1024..1048576')
    plan_info, plan = read_json(directory / 'plan.json', PLAN_LIMIT)
    if plan_info['status'] != 'complete':
        raise ValueError('plan.json unavailable: ' + plan_info['status'])
    cases = plan.get('cases')
    if (plan.get('kind') != 'urma_sdk_baseline' or not isinstance(cases, list) or len(cases) > 256 or
            any(not isinstance(c, dict) or type(c.get('index')) is not int or not 0 <= c['index'] <= 999999 or
                c.get('case') not in CASES for c in cases) or
            len({c['index'] for c in cases}) != len(cases)):
        raise ValueError('unsupported or malformed SDK plan')
    selected = sorted((c for c in cases if c['case'] == case), key=lambda item: item['index'])
    if not selected or offset > len(selected):
        raise ValueError('requested case or offset is absent from saved plan')
    begin = {'event': 'sdk_context_begin', 'directory': str(directory), 'case': case,
        'offset': offset, 'limit': limit, 'max_bytes': max_bytes, 'selected_runs': len(selected),
        'plan_metadata': plan_info, 'planned_order_policy': plan.get('order_policy'),
        'order_contract': plan.get('order_contract'),
        'scope': 'Read-only saved context; no execution, SSH, profile or decoding. No default-order inference.'}
    emitted, blocked = [], None

    def ending(blocking=None):
        next_offset = offset + len(emitted)
        return {'event': 'sdk_context_end', 'case': case, 'printed_runs': len(emitted),
            'offset': offset, 'next_offset': next_offset if next_offset < len(selected) else None,
            'remaining_runs': len(selected) - next_offset, 'blocking_record_bytes': blocking,
            'status': ('blocked_by_output_budget' if blocking is not None and not emitted else
                       'incomplete_or_mismatch' if any(r['issues'] for r in emitted) else 'complete'),
            'page_complete': next_offset == len(selected),
            'continuation': 'Use next_offset with this same directory/case; do not rerun SDK load.',
            'limits': {'plan_bytes': PLAN_LIMIT, 'run_metadata_bytes': RUN_LIMIT, 'stdout_bytes_per_endpoint': STDOUT_LIMIT}}

    if len(encoded(begin)) + len(encoded(ending())) > max_bytes:
        raise ValueError('max-bytes too small for page metadata; increase without rerunning load')
    for planned in selected[offset:offset + limit]:
        item = run_context(directory, planned, plan.get('order_policy'))
        emitted.append(item)
        required = sum(len(encoded(r)) for r in [begin, *emitted, ending()])
        if required > max_bytes:
            emitted.pop()
            blocked = len(encoded(item))
            break
    rows = [begin, *emitted, ending(blocked)]
    # The small blocking marker can itself add bytes to an otherwise tight page.
    while sum(len(encoded(r)) for r in rows) > max_bytes and emitted:
        blocked = len(encoded(emitted.pop()))
        rows = [begin, *emitted, ending(blocked)]
    if sum(len(encoded(r)) for r in rows) > max_bytes:
        raise ValueError('max-bytes too small for page metadata; increase without rerunning load')
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path, help='SDK result run directory containing plan.json')
    parser.add_argument('--case', choices=CASES, default='send_bw')
    parser.add_argument('--offset', type=int, default=0)
    parser.add_argument('--limit', type=int, default=3)
    parser.add_argument('--max-bytes', type=int, default=32768, help='Entire JSONL page budget, including begin/end')
    args = parser.parse_args(argv)
    try:
        rows = page(args.directory, args.case, args.offset, args.limit, args.max_bytes)
    except (ValueError, OSError, TypeError, KeyError) as error:
        print(encoded({'event': 'sdk_context_error', 'error': str(error)[:512],
                       'scope': 'No workload executed'}).decode(), end='')
        return 2
    for row in rows:
        print(encoded(row).decode(), end='')
    return 2 if rows[-1]['status'] != 'complete' else 0


if __name__ == '__main__':
    raise SystemExit(main())
