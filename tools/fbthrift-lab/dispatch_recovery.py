#!/usr/bin/env python3
"""Repair only the AA nested-requirements analysis defect; optionally run its untouched 15 controls.

Default reanalyzes saved five byte checks, preserves original evidence and never
starts RPC. This is not a generic retry tool. Partial/failed controls are refused.
"""
from __future__ import annotations
import argparse
import copy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys

import convergence_workflow as w
from next_step import persist
from overview_report import local_path
from report_guidance import emit_guidance, command_action, diagnostic_action

ARCHIVE = 'recovery-nested-requirements'
TEMPLATES = {role: '{' + role + '_shared_timer_dispatch_limit}' for role in ('server', 'client')}
ERROR = re.compile(r'^(client|server)\[\d+\]: invalid requested shared_timer_dispatch_limit$')


def require(ok, why):
    if not ok: raise ValueError(why)


def sha(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''): value.update(chunk)
    return value.hexdigest()


def replace_copy(source, destination):
    temporary = Path(str(destination) + '.recovery-copying')
    with temporary.open('xb') as out, Path(source).open('rb') as inp:
        shutil.copyfileobj(inp, out)
        out.flush()
        os.fsync(out.fileno())
    os.replace(temporary, destination)


def entries(root, index):
    require(index.get('convergence_phase') == 'dispatch-limit', 'only dispatch-limit recovery is supported')
    plans = index.get('plans', [])
    require(len(plans) == 2 and all(e.get('selected') is True for e in plans), 'expected selected byte/control entries')
    byte, control = plans
    require((byte.get('suite'), byte.get('process_pair_runs'), control.get('suite'), control.get('process_pair_runs')) ==
            ('functional', 5, 'diagnostic-control', 15), 'expected exactly five byte checks and fifteen controls')
    w.assert_gate_unchanged(index['functional_gate'])
    require(index['functional_gate'].get('runs') == 31, '31 standard functional gate required')
    w.assert_retest_reference_unchanged(index.get('retest_reference'))
    require(control.get('plan_relative') == 'plan.json', 'control plan must be the original plan.json')
    plan = w.load(local_path(root, control['plan_relative']))
    require(plan['binary_requirements'] == index['functional_gate']['binary_requirements'], 'control binary gate differs')
    require(len(w.run.matrix(plan)) == 15, 'saved control matrix count differs')
    import closeout_decision as closeout
    cases = plan.get('cases', [])
    require(plan.get('repeats') == 3 and not plan.get('randomize') and len(cases) == 5 and
            tuple(c.get('convergence_arm') for c in cases) == closeout.ARMS, 'original five-condition scope differs')
    for i, case in enumerate(cases):
        require((case.get('payload_bytes'), case.get('connections'), case.get('inflight'),
                 case.get('transfer_mode'), case.get('method'), case.get('transport'),
                 case.get('client_shared_timer_dispatch_limit'), case.get('server_shared_timer_dispatch_limit')) ==
                (64, 4, 64, 'send', 'serialize_cpu' if i < 2 else 'serialize_evb',
                 'tcp' if i in (0, 2) else 'urma', 16, 1 if i == 4 else 16), 'original control scope changed')
    require(closeout.normalized_contract(plan, cases[3]) == closeout.normalized_contract(plan, cases[4]),
            'control candidate differs beyond server owner budget')
    byte_plan = w.load(local_path(root, byte['plan_relative']))
    require(byte_plan.get('cases') == cases and byte_plan.get('repeats') == 1 and
            byte_plan.get('binary_requirements') == plan['binary_requirements'], 'byte/control scope differs')
    expected_byte = w.byte_verification_plan(plan)
    for case in cases:
        require(w.workload_contract(byte_plan, case) == w.workload_contract(expected_byte, case),
                'byte verification contract differs from original control')
    return byte, control, plan


def untouched_control(root, entry):
    require(entry.get('status') in ('blocked', 'not_executed') and entry.get('analysis_status') == 'not_executed',
            'control was started or failed; never retry existing control')
    require(not any(k in entry for k in ('runner_returncode', 'analyzer_returncode', 'error', 'runner_cleanup')),
            'control has runner/analyzer execution evidence')
    paths = [local_path(root, entry['result_relative']), root / 'analysis' / (entry['id'] + '.json'),
             root / (entry['id'] + '-runner.log'), root / (entry['id'] + '-analyzer.log')]
    require(not any(p.exists() or p.is_symlink() for p in paths), 'control result/log/analysis exists; never rerun it')


def raw_hashes(root, entry):
    folder = local_path(root, entry['result_relative'])
    require(folder.is_dir(), 'byte result directory missing')
    result, total = {}, 0
    for path in sorted(folder.rglob('*')):
        require(not path.is_symlink(), 'raw evidence symlink is not supported')
        if not path.is_file(): continue
        total += path.stat().st_size
        require(len(result) < 4096 and total <= 512 * 1024 * 1024, 'byte evidence exceeds recovery bounds')
        result[str(path.relative_to(root))] = sha(path)
    for relative in (entry['plan_relative'], 'plan.json'):
        path = local_path(root, relative)
        result[relative] = sha(path)
    return result


def old_failure(root, byte):
    require(byte.get('status') == 'interrupted_or_failed' and byte.get('runner_returncode') == 0
            and byte.get('analyzer_returncode') == 0 and byte.get('analysis_status') == 'completed',
            'original byte runner/analyzer did not finish successfully')
    require(str(byte.get('error', '')).startswith('ValueError: saved run not validated:'),
            'failure is not the known saved-analysis rejection')
    path = root / 'analysis' / (byte['id'] + '.json')
    old = w.load(path)
    rows = old.get('runs', [])
    require(len(rows) == 5 and len({r.get('run_id') for r in rows}) == 5, 'old analysis population differs')
    failures, statuses = 0, []
    for row in rows:
        run_id = row['run_id']
        original = w.load(local_path(root, byte['result_relative']) / run_id / 'run.json')
        require(original.get('status') == 'completed' and original.get('error') in (None, ''), 'raw byte execution failed: ' + run_id)
        require(original.get('transport_validation', {}).get('status') == 'valid' and
                original.get('urma_feature_validation', {}).get('status') in ('valid', 'not_requested'),
                'runner observed a true transport/feature error: ' + run_id)
        cleaned = copy.deepcopy(row)
        feature = row.get('urma_feature_validation', {})
        if row.get('parameters', {}).get('transport') == 'urma':
            require(row.get('status') == 'invalid' and feature.get('status') == 'invalid' and
                    feature.get('errors') and all(isinstance(e, str) and ERROR.fullmatch(e) for e in feature['errors']) and
                    not feature.get('missing_evidence') and
                    feature.get('requirements', {}).get('shared_timer_dispatch_limit_by_role') == TEMPLATES,
                    'old URMA failure is not exclusively the unexpanded nested template: ' + run_id)
            cleaned['status'] = 'completed'
            cleaned['urma_feature_validation'] = {**feature, 'status': 'valid', 'errors': []}
            failures += 1
        require(w.valid_analysis(cleaned) and not row.get('proc_parse_errors'), 'old analysis contains another failure: ' + run_id)
        statuses.append({'run_id': run_id, 'raw_status': original['status'], 'old_analysis': row['status'],
                         'old_feature_errors': len(feature.get('errors', []))})
    require(failures == 3, 'expected the three URMA-only nested-template analysis failures')
    return path, statuses


def verify_repaired(root, index, *, require_pending=False):
    root = Path(root).resolve()
    byte, control, plan = entries(root, index)
    archive = root / ARCHIVE
    manifest = w.load(archive / 'manifest.json')
    require(manifest.get('status') == 'committed' and index.get('analysis_recovery') ==
            {'kind': 'nested_dispatch_requirements', 'manifest_relative': ARCHIVE + '/manifest.json'}, 'verified repair manifest missing')
    repaired_index = w.load(archive / 'repaired-workflow-index.json')
    for key in ('functional_gate', 'retest_reference', 'reference_control', 'source_plan', 'source_plan_sha256'):
        require(index.get(key) == repaired_index.get(key), 'repaired reference/gate changed: ' + key)
    require(byte == repaired_index['plans'][0], 'repaired byte entry changed')
    saved_control = repaired_index['plans'][1]
    for key in ('id', 'suite', 'selected', 'plan_relative', 'result_relative', 'process_pair_runs'):
        require(control.get(key) == saved_control.get(key), 'repaired control entry changed: ' + key)
    if require_pending:
        require(control == saved_control, 'pending control entry changed after repair')
    for name, expected in manifest['archive_sha256'].items():
        require(sha(local_path(archive, name)) == expected, 'recovery archive changed: ' + name)
    require(raw_hashes(root, byte) == manifest['raw_sha256'], 'original byte evidence changed after recovery')
    require(sha(root / 'analysis' / (byte['id'] + '.json')) == manifest['reanalyzed_sha256'], 'repaired byte analysis changed')
    require(byte.get('status') == byte.get('analysis_status') == 'completed', 'repaired byte entry is not completed')
    w.verify_saved_entry(root, byte, index['functional_gate']['binary_requirements'])
    if require_pending:
        require(index.get('capture_status') == 'analysis_repaired_control_pending', 'workflow is not waiting for original controls')
        untouched_control(root, control)
    return byte, control, plan, manifest


def repair(root, *, wall_budget=7200):
    root = Path(root).resolve()
    require(not w.active_runners(w.HERE), 'owned runner active; wait before recovery')
    index = w.load(root / 'workflow-index.json')
    byte, control, plan = entries(root, index)
    archive = root / ARCHIVE
    if index.get('capture_status') == 'completed':
        w.validated_reference(root)
        if archive.exists(): verify_repaired(root, index)
        return plan, index, False
    if archive.exists():
        verify_repaired(root, index, require_pending=True)
        w.emit('dispatch_recovery', status='already_repaired', original_byte_runs=5, repeated_byte_runs=0, pending_control_runs=15)
        return plan, index, True
    require(index.get('capture_status') == 'interrupted_or_failed', 'not the known interrupted dispatch workflow')
    require(not index.get('runner_cleanup'), 'runner cleanup state requires independent diagnosis')
    untouched_control(root, control)
    old_path, statuses = old_failure(root, byte)
    original_hashes = raw_hashes(root, byte)
    archive.mkdir(exist_ok=False)
    shutil.copyfile(root / 'workflow-index.json', archive / 'original-workflow-index.json')
    shutil.copyfile(old_path, archive / 'original-analysis.json')
    manifest = {'schema_version': 1, 'kind': 'nested_dispatch_requirements', 'status': 'reanalysis_pending',
                'raw_sha256': original_hashes, 'original_statuses': statuses,
                'archive_sha256': {name: sha(archive / name) for name in ('original-workflow-index.json', 'original-analysis.json')},
                'analyzer_source_sha256': sha(w.HERE / 'analyze.py'),
                'scope': 'Original run/JSONL/plan/host and runner analysis remain unchanged; only derived analysis/index can change.'}
    persist(archive / 'manifest.json', manifest)
    w.emit('dispatch_recovery_original', raw_runs_completed=5, old_nested_analysis_failures=3,
           runs=statuses, omitted_runs=0, next_capture='none_until_reanalysis_validates')
    new_path = archive / 'reanalyzed-functional.json'
    code = w.bounded_command([sys.executable, '-B', str(w.HERE / 'analyze.py'),
        str(local_path(root, byte['result_relative'])), '--output', str(new_path)],
        wall_budget, archive / 'reanalyzer.log')
    require(code == 0, 'corrected analyzer command failed; original derived files retained')
    w.verify_saved_entry(root, byte, index['functional_gate']['binary_requirements'], analysis_override=new_path)
    require(raw_hashes(root, byte) == original_hashes, 'raw evidence changed during reanalysis')
    new_rows = w.load(new_path)['runs']
    old_by_id = {r['run_id']: r for r in w.load(old_path)['runs']}
    for row in new_rows:
        strip = lambda r: {k: v for k, v in r.items() if k not in ('status', 'urma_feature_validation')}
        require(strip(row) == strip(old_by_id[row['run_id']]),
                'reanalysis changed evidence outside status/feature expansion: ' + row['run_id'])
    require(all(not r.get('proc_parse_errors') for r in new_rows), 'corrected raw analysis has proc parse errors')
    untouched_control(root, control)
    updated = copy.deepcopy(index)
    updated['capture_status'] = 'analysis_repaired_control_pending'
    updated.pop('reporting_status', None)
    updated['analysis_recovery'] = {'kind': 'nested_dispatch_requirements', 'manifest_relative': ARCHIVE + '/manifest.json'}
    updated['plans'][0].update(status='completed', analysis_status='completed')
    updated['plans'][0].pop('error', None)
    updated['plans'][1]['status'] = 'not_executed'
    persist(archive / 'repaired-workflow-index.json', updated)
    manifest.update(status='validated_reanalysis', reanalyzed_sha256=sha(new_path))
    manifest['archive_sha256'].update({name: sha(archive / name) for name in ('reanalyzed-functional.json', 'repaired-workflow-index.json')})
    persist(archive / 'manifest.json', manifest)
    # Both replacements are derived evidence. An interrupted commit is not
    # silently retried: archive/manifest contains both exact versions to inspect.
    replace_copy(new_path, old_path)
    require(sha(old_path) == manifest['reanalyzed_sha256'], 'derived serialization differs from validated copy')
    replace_copy(archive / 'repaired-workflow-index.json', root / 'workflow-index.json')
    manifest['status'] = 'committed'
    persist(archive / 'manifest.json', manifest)
    verify_repaired(root, updated, require_pending=True)
    w.emit('dispatch_recovery', status='repaired', raw_runs_completed=5, corrected_analysis_valid=5,
           repeated_byte_runs=0, pending_control_runs=15, archive=str(archive), evidence_errors=0, omitted_runs=0)
    return plan, updated, True


def diagnose_saved(root, *, run_id=None, detail_limit=3):
    """Print status/error content, not merely file existence; no mutations/RPC."""
    try:
        index = w.load(root / 'workflow-index.json')
        byte = index['plans'][0]
        folder = local_path(root, byte['result_relative'])
        original_analysis = root / ARCHIVE / 'original-analysis.json'
        if not original_analysis.exists(): original_analysis = root / 'analysis' / (byte['id'] + '.json')
        sources = {'old': original_analysis, 'recomputed': root / ARCHIVE / 'reanalyzed-functional.json'}
        values = {}
        for label, path in sources.items():
            try: values[label] = {r['run_id']: r for r in w.load(path).get('runs', [])}
            except (OSError, ValueError, KeyError, TypeError): values[label] = {}
        def limited(items):
            if not isinstance(items, list): items = [items] if items else []
            return {'items': [str(x)[:300] for x in items[:detail_limit]],
                    'omitted': max(0, len(items) - detail_limit),
                    'truncated_strings': sum(len(str(x)) > 300 for x in items[:detail_limit])}
        rows, omitted = [], []
        for path in sorted(folder.glob('*/run.json')):
            if run_id is not None and path.parent.name != run_id: continue
            raw = w.load(path)
            row = {'run_id': path.parent.name, 'raw_status': raw.get('status'),
                   'raw_error': str(raw.get('error') or '')[:300], 'analysis': {}}
            for label, mapping in values.items():
                record = mapping.get(path.parent.name)
                if record is None:
                    row['analysis'][label] = {'status': 'unavailable', 'source': str(sources[label])}; continue
                item = {'status': record.get('status'), 'execution_status': record.get('execution_status')}
                for kind in ('transport_validation', 'urma_feature_validation'):
                    val = record.get(kind, {})
                    item[kind] = {'status': val.get('status'), 'errors': limited(val.get('errors')),
                                  'missing_evidence': limited(val.get('missing_evidence'))}
                item['parse_errors'] = {role: limited(record.get('roles', {}).get(role, {}).get('parse_errors'))
                                        for role in ('client', 'server')}
                row['analysis'][label] = item
            trial = json.dumps(rows + [row], ensure_ascii=False).encode()
            if len(trial) > 30000: omitted.append(path.parent.name)
            else: rows.append(row)
        require(rows or omitted, 'no matching saved raw runs: ' + (run_id or str(folder)))
        w.emit('dispatch_recovery_records', records=rows, printed_runs=len(rows), omitted_run_ids=omitted,
               detail_limit=detail_limit, source_scope='saved raw execution plus old/corrected derived analysis; not performance')
        # A targeted command provides up to32 diagnostic strings per field.
        def incomplete(value):
            if isinstance(value, dict):
                return bool(value.get('omitted') or value.get('truncated_strings')) or any(incomplete(v) for v in value.values())
            return isinstance(value, list) and any(incomplete(v) for v in value)
        if omitted or incomplete(rows):
            targets = omitted or [row['run_id'] for row in rows]
            emit_guidance('错误明细按字段限量；可只读展开指定run', 'unknown',
                [{'section': 'recovery_error_details', 'summary_complete': not omitted,
                  'detail_omissions': {'runs': len(omitted)}, 'evidence_errors': 0}],
                [command_action('inspect_' + ident, [sys.executable, '-B', w.HERE / 'dispatch_recovery.py',
                    root, '--inspect-records', '--run-id', ident, '--detail-limit', '32'],
                    'read_only_diagnose', '只打印该run的原始状态及旧/新分析错误。') for ident in targets[:5]])
        return True
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        w.emit('dispatch_recovery_records', status='unavailable', error=str(error)[:300],
               source=str(root / 'workflow-index.json'), omitted_runs='unknown')
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workflow', type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--repair-only', action='store_true')
    mode.add_argument('--execute-pending', action='store_true')
    mode.add_argument('--inspect-records', action='store_true')
    parser.add_argument('--run-id')
    parser.add_argument('--detail-limit', type=int, default=3)
    parser.add_argument('--wall-budget-seconds', type=float, default=7200)
    parser.add_argument('--max-bytes', type=int, default=65536)
    parser.add_argument('--max-pages', type=int, default=4)
    args = parser.parse_args(argv)
    root = args.workflow.resolve()
    try:
        require(root.is_dir(), 'existing dispatch workflow required')
        require(1 <= args.detail_limit <= 32, 'detail-limit must be1..32')
        if args.inspect_records:
            return 0 if diagnose_saved(root, run_id=args.run_id, detail_limit=args.detail_limit) else 2
        require(args.run_id is None, 'run-id requires inspect-records')
        require(30 <= args.wall_budget_seconds <= 14400 and 4096 <= args.max_bytes <= 1048576 and
                1 <= args.max_pages <= 4, 'invalid wall/page bounds')
        with (root / '.dispatch-recovery.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            plan, index, pending = repair(root, wall_budget=args.wall_budget_seconds)
            if not pending:
                return w.print_results(root, args.max_bytes, args.max_pages)
            if args.execute_pending:
                return w.execute(root, plan, index, args.wall_budget_seconds, args.max_bytes,
                    max_pages=args.max_pages, _reuse_validated_entries=(index['plans'][0]['id'],))
            emit_guidance('五组原始字节校验已复算有效；尚未采集原15组control', 'analysis_repaired_control_pending',
                [{'section': 'five_byte_reanalysis', 'summary_complete': True, 'evidence_errors': 0}],
                [command_action('execute_original_pending_controls', [sys.executable, '-B', w.HERE / 'dispatch_recovery.py',
                    root, '--execute-pending', '--max-pages', args.max_pages], 'execute_capture',
                    '仅执行原计划未启动的15组control；不重跑31功能或5字节。')])
            return 0
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, TimeoutError) as error:
        w.emit('dispatch_recovery_stopped', status='incomplete', error=str(error)[:500],
               next_capture='none', original_evidence_preserved=True)
        diagnose_saved(root)
        emit_guidance('恢复未通过，保留原件；不要删除结果或重跑成功负载', 'unknown',
            [{'section': 'dispatch_recovery', 'summary_complete': False, 'evidence_errors': 1}],
            [diagnostic_action(root, '检查原始workflow及派生分析。'),
             diagnostic_action(root / ARCHIVE, '检查恢复清单和独立重分析副本。')])
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
