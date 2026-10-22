#!/usr/bin/env python3
"""Select never-started profile cases without running or modifying a workload."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
from pathlib import Path
import re
import sys

from run import matrix, validate_plan
from host_agent import bpf_capture_evidence


STATUSES = ('captured', 'redecode_existing', 'not_started', 'review_required')
MODES = ('perf-record', 'perf-stat', 'bpf-syscalls', 'bpf-offcpu')


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def strict_json(text):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('duplicate JSON key: ' + key)
            result[key] = value
        return result
    def invalid(value):
        raise ValueError('non-finite JSON value: ' + value)
    return json.loads(text, object_pairs_hook=pairs, parse_constant=invalid)


def load(path):
    if path.is_symlink():
        raise ValueError('symlinked evidence is not supported: ' + str(path))
    try:
        return strict_json(path.read_text())
    except (ValueError, OSError) as exc:
        raise ValueError(str(path) + ': ' + str(exc)) from exc


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def same_plan(left, right):
    return canonical(left) == canonical(right) and matrix(left) == matrix(right)


def decoded_capture_complete(profile, directory, role):
    decoded = profile.get('decode', {})
    coverage = decoded.get('thread_coverage', {})
    sampled, reported = coverage.get('sampled_tids'), coverage.get('reported_tids')
    if (decoded.get('status') != 'valid' or coverage.get('status') != 'valid'
            or not isinstance(sampled, list) or not sampled or not isinstance(reported, list)
            or any(type(tid) is not int or tid < 0 for tid in sampled + reported)
            or len(set(sampled)) != len(sampled) or len(set(reported)) != len(reported)
            or set(sampled) != set(reported) or type(coverage.get('omitted_due_to_limit')) is not int
            or coverage['omitted_due_to_limit'] != 0):
        return False
    names = ['header', 'buildids', 'self', 'children', 'script']
    if decoded.get('detail') == 'full':
        names.append('inventory')
    return all((path := directory / role / (role + '.perf-record.' + name + '.txt')).is_file()
               and not path.is_symlink() and path.stat().st_size > 0 for name in names)


def classify(run, directory, plan):
    """Conservative evidence checks, without rewriting previous acceptance."""
    reasons, raw = [], {}
    if run.get('workload_status') != 'completed':
        reasons.append('workload_not_confirmed_completed')
    failures = run.get('failures', [])
    if not isinstance(failures, list) or any(
            not isinstance(item, dict) or item.get('stage') not in ('profile_decode', 'profile_retrieval')
            for item in failures):
        reasons.append('non_decode_failure')
    if run['status'] == 'failed' and not failures:
        reasons.append('failure_stage_unavailable')
    if run.get('cleanup_errors'):
        reasons.append('cleanup_errors')
    if run.get('transport_validation', {}).get('status') != 'valid':
        reasons.append('transport_not_validated')
    if run.get('urma_feature_validation', {}).get('status') not in ('valid', 'not_requested'):
        reasons.append('urma_features_not_validated')
    mode = plan['profile']['mode']
    roles = plan['profile'].get('roles', ['server', 'client'])
    if mode != 'perf-record' and run['status'] != 'completed':
        reasons.append('existing_failed_profile_run')
    for role in ('server', 'client'):
        if (directory / role).is_symlink():
            raise ValueError('symlinked endpoint evidence: ' + str(directory / role))
        endpoint = run.get(role + '_exit', {})
        if (type(endpoint.get('returncode')) is not int or endpoint['returncode'] != 0
                or endpoint.get('termination', {}).get('forced_kill')):
            reasons.append(role + ':unclean_or_unknown_exit')
        if run.get('artifact_retrieval', {}).get(role, {}).get('status') != 'recorded':
            reasons.append(role + ':raw_retrieval_not_confirmed')
        records = directory / role / (role + '.jsonl')
        if records.is_symlink():
            raise ValueError('symlinked endpoint records: ' + str(records))
        summaries = []
        if records.is_file():
            with records.open() as stream:
                for number, line in enumerate(stream, 1):
                    if not line.strip():
                        continue
                    try:
                        record = strict_json(line)
                    except ValueError as exc:
                        raise ValueError(f'{records}:{number}: invalid JSONL') from exc
                    if not isinstance(record, dict):
                        raise ValueError(f'{records}:{number}: record must be an object')
                    if (role == 'client' and record.get('record_type') == 'summary'
                            and record.get('phase') == 'measure') or (
                            role == 'server' and record.get('record_type') == 'server_summary'):
                        summaries.append(record)
        if not summaries:
            reasons.append(role + ':endpoint_summary_missing')
        if role == 'client':
            for record in summaries:
                if type(record.get('success')) is not int or record['success'] <= 0 or any(
                        type(record.get(key)) is not int or record[key] != 0
                        for key in ('error', 'timeout', 'cancelled')):
                    reasons.append('client:business_counters_not_successful')
                    break
    decode_needed = []
    for role in roles:
        profile = run.get('profiles', {}).get(role, {})
        if (profile.get('status') != 'valid_tool_exit' or type(profile.get('returncode')) is not int
                or profile['returncode'] != 0):
            reasons.append(role + ':collector_not_valid')
        suffix = '.data' if mode == 'perf-record' else '.txt'
        path = directory / role / (role + '.' + mode + suffix)
        present = path.is_file() and not path.is_symlink() and path.stat().st_size > 0
        raw[role] = {'path': str(path), 'present': present,
                     'bytes': path.stat().st_size if path.is_file() else None,
                     'scope': 'file presence/size; contents and symbols not revalidated'}
        host_name = plan[role].get('host', 'local')
        raw[role]['source_host'] = host_name
        raw[role]['source_destination'] = plan.get('hosts', {}).get(host_name, {}).get('ssh', 'local')
        host_record = directory / (role + '-host.json')
        if host_record.is_file():
            metadata = load(host_record)
            raw[role]['source_artifact_dir'] = metadata.get('artifact_dir')
            raw[role]['source_host_record'] = {'path': str(host_record), 'sha256': sha256(host_record)}
        if not present:
            reasons.append(role + ':capture_missing_or_empty')
        if present and mode.startswith('bpf'):
            with path.open('rb') as stream:
                data = stream.read(1024 * 1024)
                truncated = bool(stream.read(1))
            evidence = bpf_capture_evidence(data.decode(errors='replace'), mode)
            raw[role]['aggregate_evidence'] = {**evidence, 'source_truncated': truncated}
            if (evidence['status'] != 'recorded' or truncated or
                    evidence['unrecognized_aggregate_rows'] or evidence['oversized_lines']):
                reasons.append(role + ':bpf_aggregate_not_verified')
        if mode == 'perf-record' and not decoded_capture_complete(profile, directory, role):
            decode_needed.append(role)
    if reasons:
        return 'review_required', sorted(set(reasons)), raw, []
    if mode == 'perf-record' and (decode_needed or run['status'] == 'failed'):
        return 'redecode_existing', ['saved_raw_capture_requires_decode'], raw, decode_needed or roles
    return 'captured', [], raw, []


def prepare(result_dir, output, plan_path=None):
    if Path(result_dir).is_symlink():
        raise ValueError('symlinked result directories are not supported')
    if Path(output).is_symlink() or (plan_path and Path(plan_path).is_symlink()):
        raise ValueError('symlinked output or supplied plan is not supported')
    result_dir, output = Path(result_dir).resolve(), Path(output).resolve()
    if output.exists():
        raise ValueError('output must be a new directory')
    if result_dir.exists() and not result_dir.is_dir():
        raise ValueError('result directory is not a directory')
    if (result_dir / 'selection.json').exists() or (result_dir / 'selection.json').is_symlink():
        raise ValueError('selected retry directories are unsupported; inspect the original layer only, not a multi-round resume')
    saved = result_dir / 'plan.json'
    provided = Path(plan_path).resolve() if plan_path else None
    source = saved if saved.is_file() else provided or saved
    if not source.is_file():
        raise ValueError('saved plan missing; provide --plan with the original unmodified plan')
    plan = load(source)
    validate_plan(plan)
    if saved.is_file() and provided and not same_plan(plan, load(provided)):
        raise ValueError('--plan differs from saved result plan.json')
    if plan.get('profile', {}).get('mode') not in MODES:
        raise ValueError('a perf/BPF profile plan is required')
    roles = plan['profile'].get('roles', ['server', 'client'])
    if not isinstance(roles, list) or not roles or len(set(roles)) != len(roles) or any(
            role not in ('server', 'client') for role in roles):
        raise ValueError('profile.roles must contain distinct server/client roles')
    points = matrix(plan)
    by_key = {}
    for index, (repeat, parameters) in enumerate(points):
        key = (repeat, canonical(parameters))
        if key in by_key:
            raise ValueError('ambiguous duplicate parameters/repeat in original plan')
        by_key[key] = index
    found, source_runs = {}, []
    if result_dir.exists():
        for directory in sorted(result_dir.iterdir()):
            if not directory.is_dir():
                continue
            if directory.is_symlink():
                raise ValueError('symlinked child directory is unsupported: ' + str(directory))
            record = directory / 'run.json'
            match = re.fullmatch(r'(\d+)-[0-9a-f]{10}', directory.name)
            if not record.exists():
                if match:
                    index = int(match.group(1))
                    if index >= len(points) or index in found:
                        raise ValueError('ambiguous or out-of-range run directory: ' + str(directory))
                    found[index] = {'missing_record': True, 'directory': directory}
                continue
            run = load(record)
            if not isinstance(run, dict) or not match or run.get('run_id') != directory.name:
                raise ValueError('invalid run identity: ' + str(record))
            if run.get('status') not in ('completed', 'failed'):
                raise ValueError('running or nonterminal run record: ' + str(record))
            repeat, parameters = run.get('repeat_index'), run.get('parameters')
            if type(repeat) is not int or not isinstance(parameters, dict):
                raise ValueError('missing repeat_index/parameters: ' + str(record))
            index = by_key.get((repeat, canonical(parameters)))
            if index is None or index != int(match.group(1)) or index in found:
                raise ValueError('run index/parameters/repeat mismatch or duplicate: ' + str(record))
            if not isinstance(run.get('effective_plan'), dict) or not same_plan(run['effective_plan'], plan):
                raise ValueError('run effective_plan differs from source plan: ' + str(record))
            found[index] = {'run': run, 'directory': directory}
            source_runs.append({'index': index, 'path': str(record), 'sha256': sha256(record)})
    rows = []
    for index, (repeat, parameters) in enumerate(points):
        row = {'index': index, 'repeat_index': repeat, 'parameters': parameters}
        evidence = found.get(index)
        if evidence is None:
            row.update(status='not_started', reasons=['no_run_record_or_run_directory'])
        elif evidence.get('missing_record'):
            row.update(status='review_required', reasons=['run_directory_without_run_json'],
                       directory=str(evidence['directory']))
        else:
            status, reasons, raw, decode_roles = classify(evidence['run'], evidence['directory'], plan)
            row.update(status=status, reasons=reasons, directory=str(evidence['directory']),
                       run_id=evidence['run']['run_id'], captures=raw, redecode_roles=decode_roles)
        rows.append(row)
    retry = copy.deepcopy(plan)
    overrides = {}
    if retry['profile']['mode'] == 'perf-record':
        for key, value in [('detail', 'summary'), ('inline', False)]:
            overrides[key] = {'old': retry['profile'].get(key), 'new': value}
            retry['profile'][key] = value
        if 'decode_timeout_seconds' not in retry['profile']:
            retry['profile']['decode_timeout_seconds'] = 300
            overrides['decode_timeout_seconds'] = {'old': None, 'new': 300}
    indices = [row['index'] for row in rows if row['status'] == 'not_started']
    summary = {status: sum(row['status'] == status for row in rows) for status in STATUSES}
    recovery = {'schema_version': 1, 'source_result_directory': str(result_dir),
                'source_plan': str(source), 'source_plan_sha256': sha256(source),
                'source_run_records': source_runs, 'total_planned': len(points), 'counts': summary,
                'ordering': 'original_matrix_order', 'retry_indices': indices,
                'decode_overrides': overrides, 'items': rows,
                'scope': 'Offline selection of the original layer only; selected retry directories are rejected. '
                         'This is not multi-round resume. No workload, decoder, remote command, or acceptance rewrite.',
                'artifact_location_scope': {
                    'controller_results': 'The later run.py --output must name a new results directory; '
                                          'this preparation directory contains selection/provenance only.',
                    'configured_artifact_roots': {name: host.get('artifact_root')
                                                  for name, host in plan.get('hosts', {'local': {}}).items()},
                    'agent_raw_outputs': 'Original host artifact_root settings are preserved. Each selected run '
                                         'creates <original_index>-<fresh_uuid>-<role> below its expanded root. '
                                         'Without artifact_root the default is <new_run_output>/.agent.',
                    'existing_data': 'Remote/configured roots can receive new child directories. Existing run/raw '
                                     'directories are not overwritten (agent mkdir uses exist_ok=False). '
                                     'New business results are not merged into the original workflow.'},
                'review_policy': 'Existing failures/missing evidence are never selected for automatic rerun.',
                'next_action': 'Run retry-plan.json with --indices-file retry-indices.json only if the list is nonempty; '
                               'redecode_existing uses saved raw files; review_required needs separate investigation. '
                               'Do not repeatedly execute this list or automatically merge later retry outputs.'}
    output.mkdir(parents=True, exist_ok=False)
    for filename, value in [('retry-plan.json', retry), ('retry-indices.json', indices)]:
        (output / filename).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
    recovery['retry_plan_sha256'] = sha256(output / 'retry-plan.json')
    recovery['retry_indices_sha256'] = sha256(output / 'retry-indices.json')
    (output / 'recovery.json').write_text(json.dumps(recovery, ensure_ascii=False, indent=2) + '\n')
    return recovery


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('result_dir', type=Path, help='existing per-layer result directory; never modified')
    parser.add_argument('--plan', type=Path, help='saved original plan when result directory/plan.json is absent')
    parser.add_argument('--output', type=Path, required=True, help='new directory for selection/provenance only')
    args = parser.parse_args()
    try:
        result = prepare(args.result_dir, args.output, args.plan)
    except (ValueError, OSError, TypeError, KeyError, AttributeError) as exc:
        print('profile recovery refused: ' + str(exc), file=sys.stderr)
        return 2
    print(json.dumps({'output': str(args.output.resolve()), 'total_planned': result['total_planned'],
                      'counts': result['counts'], 'retry_count': len(result['retry_indices']),
                      'executed_workloads': 0, 'recovery': str(args.output.resolve() / 'recovery.json')}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
