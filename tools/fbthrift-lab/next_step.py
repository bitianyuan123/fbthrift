#!/usr/bin/env python3
"""Print saved terminal evidence or collect only never-started BPF cases.

Printing never writes files or launches workloads. Collection is a one-shot queue
with a new state file, conservative selection, and no automatic retry or deploy.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
TOOLS = Path(__file__).resolve().parent
LAYERS = ('bpf-syscalls', 'bpf-offcpu')
SECTIONS = ('identity', 'cpu', 'app', 'transport', 'threads', 'os', 'record-new', 'record-old')


def emit(event, **fields):
    print(json.dumps({'event': event, **fields}, ensure_ascii=False, separators=(',', ':')), flush=True)


def load(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('duplicate JSON key')
            result[key] = value
        return result
    with Path(path).open() as stream:
        return json.load(stream, object_pairs_hook=unique,
                         parse_constant=lambda _: (_ for _ in ()).throw(ValueError('non-finite JSON')))


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def pages(command, label, max_bytes=32768):
    """Copy each page verbatim; never advance past a partial/error cursor."""
    offset = 0
    section_failed = False
    for page in range(10000):
        emit('next_step_page', section=label, page=page, offset=offset)
        try:
            result = subprocess.run([*command, '--offset', str(offset), '--max-bytes', str(max_bytes)],
                                    text=True, capture_output=True, timeout=300)
        except (OSError, subprocess.TimeoutExpired) as error:
            emit('next_step_section_end', section=label, status='error', reason=type(error).__name__)
            return 2
        sys.stdout.write(result.stdout)
        sys.stdout.flush()
        if result.stderr:
            sys.stderr.write(result.stderr[-4096:])
        try:
            records = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
            end = records[-1]
            if end.get('event') not in ('end', 'profile_end', 'os_end'):
                raise ValueError('missing final cursor')
            next_offset = end.get('next_offset')
            budget_only = (
                (end['event'] == 'end' and end.get('error_count') == 0
                 and end.get('stop_reason') in ('next_complete_condition_exceeds_remaining_budget', 'scope_exceeds_budget'))
                or (end['event'] == 'profile_end' and end.get('read_errors') == 0
                    and (end.get('stop_reason') == 'next_complete_run_exceeds_remaining_budget'
                         or type(end.get('budget_blocked_run_offset')) is int))
                or (end['event'] == 'os_end' and
                    ((end.get('budget_limited') is True and end.get('read_errors') == 0)
                     or (end.get('errors') and all(str(error).startswith('run_exceeds_remaining_stdout_budget')
                                                  for error in end['errors']) and not end.get('omitted_errors')))))
            if next_offset == offset and budget_only and max_bytes < 1048576:
                previous = max_bytes
                max_bytes = min(1048576, max_bytes * 2)
                emit('budget_adjust', section=label, offset=offset, old_bytes=previous, new_bytes=max_bytes,
                     reason='complete_record_did_not_fit; no_read_errors')
                continue
            if next_offset is not None and (type(next_offset) is not int or next_offset <= offset):
                raise ValueError('cursor did not advance')
            if result.returncode != 0:
                section_failed = True
                count_key = {'end': 'printed_conditions', 'profile_end': 'completed_run_records',
                             'os_end': 'printed_runs'}[end['event']]
                count = end.get(count_key)
                if next_offset is not None and (type(count) is not int or count <= 0
                                               or next_offset != offset + count):
                    raise ValueError('error cursor is not backed by complete printed records')
                emit('next_step_page_warning', section=label, offset=offset, returncode=result.returncode,
                     next_offset=next_offset, reason='read_errors_retained; continue_only_after_complete_records')
        except (ValueError, TypeError, AttributeError, IndexError) as error:
            emit('next_step_section_end', section=label, status='error', offset=offset, reason=str(error)[:240])
            return 2
        if next_offset is None:
            emit('next_step_section_end', section=label,
                 status='printed_with_errors' if section_failed else 'printed', pages=page + 1)
            return 2 if section_failed else 0
        offset = next_offset
    emit('next_step_section_end', section=label, status='error', reason='page_limit_exceeded')
    return 2


def report_command(script, directory, *flags):
    return [sys.executable, '-B', str(TOOLS / script), str(directory), *flags]


def profile_command(args, directory, mode):
    command = report_command('profile_terminal.py', directory, '--mode', mode, '--limit', '1',
                             '--top', str(args.top), '--thread-limit', str(args.thread_limit))
    if args.symbol_chars is not None:
        command.extend(('--symbol-chars', str(args.symbol_chars)))
    return command


def print_existing(args):
    if args.section not in ('all', 'record', *SECTIONS):
        raise ValueError('section is supported only by print-workflow')
    if active_runners(args.capture_tools):
        raise ValueError('an owned run.py is active; wait and inspect status before reading all raw evidence')
    selected = SECTIONS if args.section == 'all' else (args.section,)
    results = {}
    emit('next_step_scope', action='print-existing', original=str(args.original), review=str(args.review),
         record_supplement=str(args.record),
         scope='Saved evidence only. Original and supplemental record captures remain separate; '
               'printing neither revalidates old failed runs nor merges campaigns.')
    for section in selected:
        if section == 'identity':
            results[section] = identities(args)
        elif section in ('cpu', 'app', 'transport', 'threads'):
            command = report_command('system_terminal.py', args.review, '--artifact-root', str(args.original),
                                     '--section', section)
            results[section] = pages(command, section, args.max_bytes)
        elif section == 'os':
            command = report_command('os_terminal.py', args.original / 'results/v2-diagnostic-control', '--limit', '1', '--compact')
            results[section] = pages(command, section, args.max_bytes)
        else:
            captures = [('record-supplement', args.record),
                        ('record-original', args.original / 'results/v2-perf-record')]
            if section == 'record-new':
                captures = captures[:1]
            elif section == 'record-old':
                captures = captures[1:]
            for name, directory in captures:
                command = profile_command(args, directory, 'perf-record')
                results[name] = pages(command, name, args.max_bytes)
    emit('next_step_end', action='print-existing', sections=results,
         scope='Exit codes describe printing, not collection or benchmark PASS.')
    return 2 if any(results.values()) else 0


def identities(args, roots=None):
    """Bounded capture-time host/binary/source fingerprints, never compile identity."""
    if roots is None:
        roots = [(name, args.original / 'results' / ('v2-' + name))
                 for name in ('diagnostic-control', 'app', 'perf-stat')]
        roots.append(('record-supplement', args.record))
    groups, total, missing, errors, missing_layers = {}, 0, 0, 0, []
    for layer, root in roots:
        runs = sorted(root.glob('*/run.json')) if root.is_dir() else []
        if not runs:
            missing_layers.append(layer)
        for run in runs:
            for role in ('server', 'client'):
                total += 1
                path = run.parent / (role + '-host.json')
                if not path.is_file():
                    missing += 1
                    continue
                try:
                    if path.is_symlink() or path.stat().st_size > 16 * 1024 * 1024:
                        raise ValueError('unsupported metadata file')
                    with path.open('rb') as stream:
                        raw = stream.read(16 * 1024 * 1024 + 1)
                    if len(raw) > 16 * 1024 * 1024:
                        raise ValueError('metadata too large')
                    metadata = json.loads(raw)['metadata']
                    binary = [{'name': Path(name).name, 'status': item.get('status'), 'sha256': item.get('sha256')}
                              for name, item in sorted(metadata.get('binaries', {}).items())]
                    repos = []
                    for _, item in sorted(metadata.get('repositories', {}).items()):
                        head, status_value, diff = item.get('head', {}), item.get('status', {}), item.get('diff_sha256', {})
                        lines = status_value.get('stdout', '').splitlines() if status_value.get('status') == 'valid' else None
                        repos.append({'head': head.get('stdout', '').strip()[:64] if head.get('status') == 'valid' else None,
                                      'head_status': head.get('status'), 'status_status': status_value.get('status'),
                                      'dirty': bool(lines) if lines is not None else None,
                                      'dirty_entries': len(lines) if lines is not None else None,
                                      'diff_sha256': diff.get('sha256'), 'diff_status': diff.get('status'),
                                      'diff_includes_untracked': diff.get('includes_untracked_files')})
                    versions = {name: {'status': metadata.get('tool_versions', {}).get(name, {}).get('status'),
                                      'version': metadata.get('tool_versions', {}).get(name, {}).get('stdout', '').strip()[:160]}
                                for name in ('perf', 'bpftrace')}
                    identity = {'role': role, 'hostname': metadata.get('hostname'), 'kernel': metadata.get('kernel'),
                                'machine': metadata.get('machine'), 'binaries': binary, 'repositories': repos,
                                'tools': versions}
                    key = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
                    # Group using the full fingerprint; display only bounded fields.
                    identity['binary_entries_total'] = len(binary)
                    identity['binary_entries_omitted'] = max(0, len(binary) - 8)
                    identity['repository_entries_total'] = len(repos)
                    identity['repository_entries_omitted'] = max(0, len(repos) - 8)
                    identity['binaries'] = [{field: str(entry[field])[:100] if entry.get(field) is not None else None
                                             for field in ('name', 'status', 'sha256')} for entry in binary[:8]]
                    identity['repositories'] = repos[:8]
                    for field in ('hostname', 'kernel', 'machine'):
                        identity[field] = str(identity[field])[:160] if identity[field] is not None else None
                    group = groups.setdefault(key, {'identity_sha256': key, 'identity': identity,
                                                    'records': 0, 'layers': {},
                                                    'example_run': run.parent.name})
                    group['records'] += 1
                    group['layers'][layer] = group['layers'].get(layer, 0) + 1
                except (OSError, ValueError, TypeError, KeyError, AttributeError):
                    errors += 1
    emit('identity_scope', expected_host_records=total,
         scope='Capture-time host, binary SHA256 and source-worktree fingerprints only. '
               'Repository HEAD is not the compiled commit; linked-library paths are not library-content identity. '
               'No environment, diff text or dirty file paths are printed; at most 16 groups, 16MiB per input.')
    for key in sorted(groups)[:16]:
        emit('identity_group', **groups[key])
    emit('identity_end', total_groups=len(groups), printed_groups=min(16, len(groups)),
         omitted_groups=max(0, len(groups) - 16), expected_host_records=total,
         read_host_records=sum(group['records'] for group in groups.values()), missing_host_records=missing,
         read_errors=errors, missing_layers=missing_layers)
    return 2 if missing or errors or missing_layers else 0


def print_workflow(args):
    if active_runners(args.capture_tools):
        raise ValueError('an owned run.py is active; wait before reading workflow evidence')
    if args.workflow is None:
        raise ValueError('--workflow is required for print-workflow')
    root = args.workflow.resolve()
    index = load(root / 'workflow-index.json')
    if index.get('schema_version') != 1 or not isinstance(index.get('plans'), list):
        raise ValueError('unsupported workflow-index schema')
    suites = ('diagnostic-control', 'app', 'perf-stat', 'perf-record', *LAYERS)
    selected = {suite: [] for suite in suites}
    seen, paths = set(), set()
    for entry in index['plans']:
        if not isinstance(entry, dict) or type(entry.get('selected')) is not bool:
            raise ValueError('invalid workflow plan selection')
        if not entry['selected'] or entry.get('suite') not in selected:
            continue
        ident = entry.get('id')
        if not isinstance(ident, str) or ident in ('', '.', '..') or '/' in ident or ident in seen:
            raise ValueError('invalid or duplicate selected plan id')
        relative = entry.get('result_relative')
        if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
            raise ValueError('selected plan requires result_relative')
        location = (root / relative).resolve()
        if location == root or not location.is_relative_to(root) or location in paths:
            raise ValueError('invalid or duplicate selected result path')
        seen.add(ident); paths.add(location)
        selected[entry['suite']].append((ident, location))
    section = 'record' if args.section == 'record-new' else args.section
    choices = ('identity', 'cpu', 'app', 'transport', 'threads', 'os', 'record', *LAYERS)
    if section not in ('all', *choices):
        raise ValueError('print-workflow has one record layer; record-old is not applicable')
    requested = choices if section == 'all' else (section,)
    needed = set()
    for value in requested:
        needed.update(suites if value == 'identity' else suites[:3] if value in
                      ('cpu', 'app', 'transport', 'threads') else
                      ('diagnostic-control',) if value == 'os' else
                      ('perf-record',) if value == 'record' else (value,))
    results, available = {}, {suite: [] for suite in suites}
    emit('next_step_scope', action='print-workflow', workflow=str(root),
         scope='Selected workflow-index layers only; no legacy state, collection, revalidation or campaign merging. '
               'Identity reads saved metadata for every selected diagnostic layer, including both BPF layers.')
    for suite in suites:
        if suite not in needed:
            continue
        if not selected[suite]:
            emit('next_step_not_selected', section=suite, reason='not_selected_in_workflow_index')
        for ident, location in selected[suite]:
            if not location.is_dir() or not any(location.glob('*/run.json')):
                results[ident] = 2
                emit('next_step_missing', section=ident, reason='selected_layer_has_no_saved_run_evidence',
                     directory=str(location))
            else:
                available[suite].append((ident, location))
    for value in requested:
        if value == 'identity':
            roots = [item for suite in suites for item in available[suite]]
            if roots:
                results[value] = identities(args, roots=roots)
        elif value in ('cpu', 'app', 'transport', 'threads'):
            if any(selected[suite] for suite in suites[:3]):
                results[value] = pages(report_command('system_terminal.py', root,
                    '--section', value), value, args.max_bytes)
        else:
            suite = 'diagnostic-control' if value == 'os' else 'perf-record' if value == 'record' else value
            for ident, location in available[suite]:
                command = (report_command('os_terminal.py', location, '--limit', '1', '--compact')
                           if value == 'os' else profile_command(args, location, suite))
                results[value + ':' + ident] = pages(command, value + ':' + ident, args.max_bytes)
    emit('next_step_end', action='print-workflow', workflow=str(root), sections=results,
         scope='Exit codes describe saved-evidence printing; unselected layers are not failures.')
    return 2 if any(results.values()) else 0


def active_runners(capture_tools, proc=Path('/proc')):
    """Only same-UID runner scripts in the two explicitly owned tool roots."""
    owned = {(Path(capture_tools) / 'run.py').resolve(), (TOOLS / 'run.py').resolve()}
    found = []
    for item in proc.iterdir():
        if not item.name.isdecimal() or int(item.name) == os.getpid():
            continue
        try:
            if item.stat().st_uid != os.geteuid():
                continue
            arguments = (item / 'cmdline').read_bytes().split(b'\0')
            cwd = None
            for argument in arguments:
                text = os.fsdecode(argument)
                if Path(text).name != 'run.py':
                    continue
                script = Path(text)
                if not script.is_absolute():
                    cwd = cwd or (item / 'cwd').resolve(strict=True)
                    script = cwd / script
                if script.resolve() in owned:
                    found.append({'pid': int(item.name), 'script': str(script.resolve())})
                    break
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError as error:
            raise RuntimeError('cannot inspect same-UID process ' + item.name) from error
    return found


def persist(path, state):
    state['updated_realtime_ns'] = time.time_ns()
    temporary = Path(str(path) + '.tmp-' + str(os.getpid()))
    with temporary.open('x') as stream:
        json.dump(state, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    os.replace(temporary, path)


def source_plan(original, layer):
    saved = original / 'results' / ('v2-' + layer) / 'plan.json'
    planned = original / 'v2-plans' / (layer + '.json')
    source = saved if saved.is_file() else planned
    value = load(source)
    if not isinstance(value, dict) or value.get('profile', {}).get('mode') != layer:
        raise ValueError('plan/profile mismatch for ' + layer)
    if saved.is_file() and planned.is_file() and load(planned) != value:
        raise ValueError('saved/original plan mismatch for ' + layer)
    return source


def cleanup_owned_runner(process):
    """Interrupt only our Popen child, allowing run.py finally to save/clean up."""
    if process is None:
        return {'status': 'not_started'}
    result = {'pid': process.pid}
    try:
        code = process.poll()
        if code is not None:
            return {**result, 'status': 'already_exited', 'returncode': code}
        process.send_signal(signal.SIGINT)
        result['signal'] = 'SIGINT'
        code = process.wait(timeout=30)
        return {**result, 'status': 'interrupted_and_reaped', 'returncode': code}
    except subprocess.TimeoutExpired:
        return {**result, 'status': 'possibly_active', 'reason': 'runner_cleanup_timeout', 'wait_seconds': 30}
    except BaseException as error:
        # Even a second interruption must not claim a still-running child stopped.
        return {**result, 'status': 'possibly_active', 'reason': type(error).__name__}


def collect_bpf(args):
    if args.state.exists() or args.state.is_symlink():
        raise ValueError('state already exists; collection is one-shot, use print-bpf/status')
    if active_runners(args.capture_tools):
        raise ValueError('an owned run.py is active; no overlapping collection')
    plans = {layer: source_plan(args.original, layer) for layer in LAYERS}
    for script in (TOOLS / 'profile_recovery.py', args.capture_tools / 'run.py'):
        if not script.is_file():
            raise ValueError('missing tool: ' + str(script))
    state = {'schema_version': 1, 'status': 'preparing', 'owner_pid': os.getpid(),
             'original': str(args.original.resolve()), 'review': str(args.review.resolve()),
             'record': str(args.record.resolve()), 'capture_tools': str(args.capture_tools.resolve()),
             'scope': 'One-shot BPF queue; process returncodes do not override per-run evidence. '
                      'Existing cases are never retried; no deployment or tool synchronization.',
             'layers': [{'mode': layer, 'status': 'pending',
                         'original_results': str((args.original / 'results' / ('v2-' + layer)).resolve()),
                         'source_plan': str(plans[layer].resolve()), 'source_plan_sha256': digest(plans[layer])}
                        for layer in LAYERS]}
    args.state.parent.mkdir(parents=True, exist_ok=True)
    with args.state.open('x') as stream:
        json.dump(state, stream, indent=2)
        stream.write('\n')
    process = None
    try:
        args.output_parent.mkdir(parents=True, exist_ok=True)
        output = Path(tempfile.mkdtemp(prefix='terminal-bpf-', dir=args.output_parent)).resolve()
        state['output_directory'] = str(output.resolve())
        persist(args.state, state)
        for item in state['layers']:
            layer = item['mode']
            selection, results = output / (layer + '-selection'), output / (layer + '-results')
            item.update(status='selecting', selection_directory=str(selection), results_directory=str(results))
            state['status'] = 'running'
            persist(args.state, state)
            recovery = [sys.executable, '-B', str(TOOLS / 'profile_recovery.py'), item['original_results'],
                        '--plan', item['source_plan'], '--output', str(selection)]
            item['recovery_returncode'] = subprocess.run(recovery).returncode
            persist(args.state, state)
            if item['recovery_returncode']:
                raise RuntimeError(layer + ': selection failed')
            saved = load(selection / 'recovery.json')
            retry = load(selection / 'retry-plan.json')
            indices = load(selection / 'retry-indices.json')
            if digest(item['source_plan']) != item['source_plan_sha256']:
                raise ValueError(layer + ': original plan changed during selection')
            if retry.get('profile', {}).get('mode') != layer or retry != load(item['source_plan']):
                raise ValueError(layer + ': recovery changed the BPF sampling plan')
            if not isinstance(indices, list) or any(type(i) is not int or i < 0 for i in indices) or len(set(indices)) != len(indices):
                raise ValueError(layer + ': invalid retry indices')
            item.update(selection_counts=saved['counts'], selected_indices=indices,
                        retry_plan_sha256=digest(selection / 'retry-plan.json'),
                        retry_indices_sha256=digest(selection / 'retry-indices.json'))
            if saved['counts'].get('review_required', 0) or saved['counts'].get('redecode_existing', 0):
                raise RuntimeError(layer + ': existing evidence requires review; queue stopped')
            if not indices:
                item['status'] = 'no_missing_cases'
                persist(args.state, state)
                emit('next_step_collect', layer=layer, status=item['status'])
                continue
            if active_runners(args.capture_tools):
                raise RuntimeError('an owned run.py became active; queue stopped')
            command = [sys.executable, '-B', str(args.capture_tools / 'run.py'),
                       str(selection / 'retry-plan.json'), '--indices-file', str(selection / 'retry-indices.json'),
                       '--continue-diagnostics', '--output', str(results)]
            item['status'] = 'collecting'
            persist(args.state, state)
            process = subprocess.Popen(command)
            item['runner_pid'] = process.pid
            persist(args.state, state)
            item['runner_returncode'] = process.wait()
            item['status'] = 'runner_exited' if item['runner_returncode'] == 0 else 'failed'
            persist(args.state, state)
            if item['runner_returncode']:
                raise RuntimeError(layer + ': runner failed; later layer not started')
        state['status'] = 'queue_finished'
        persist(args.state, state)
        emit('next_step_collect_end', status=state['status'], state=str(args.state),
             scope='Read actual capture results with print-bpf; queue completion is not hardware PASS.')
        return 0
    except BaseException as error:
        cleanup = cleanup_owned_runner(process)
        state['runner_cleanup'] = cleanup
        state['status'] = 'possibly_active' if cleanup['status'] == 'possibly_active' else 'stopped'
        state['error'] = type(error).__name__ + ': ' + str(error)[:300]
        for item in state['layers']:
            if item['status'] in ('selecting', 'collecting'):
                item['status'] = 'interrupted_or_failed'
            elif item['status'] == 'pending':
                item['status'] = 'blocked'
        try:
            persist(args.state, state)
        except BaseException as save_error:
            state['state_save_error'] = type(save_error).__name__
        emit('next_step_collect_end', status=state['status'], state=str(args.state), error=state['error'],
             runner_cleanup=cleanup, state_save_error=state.get('state_save_error'))
        if isinstance(error, (KeyboardInterrupt, SystemExit)):
            raise
        return 2


def read_state(path):
    state = load(path)
    if state.get('schema_version') != 1 or not isinstance(state.get('layers'), list):
        raise ValueError('unsupported state schema')
    modes = [item.get('mode') for item in state['layers']]
    if sorted(modes) != sorted(LAYERS):
        raise ValueError('invalid state layers')
    return state


def print_bpf(args):
    if active_runners(args.capture_tools):
        raise ValueError('an owned run.py is active; wait and inspect status before printing captures')
    state = read_state(args.state)
    results = {}
    for item in state['layers']:
        for origin, key in [('original', 'original_results'), ('supplement', 'results_directory')]:
            label = item['mode'] + '-' + origin
            root = Path(item[key]) if item.get(key) else None
            if root is None or not root.is_dir() or not any(root.glob('*/run.json')):
                emit('next_step_missing', section=label, queue_status=item['status'], reason='no_saved_run_evidence')
                if origin == 'original' and (item['status'] == 'no_missing_cases'
                        or item.get('selection_counts', {}).get('captured', 0) > 0):
                    results[label] = 2
                if origin == 'supplement' and item['status'] != 'no_missing_cases':
                    results[label] = 2
                continue
            command = profile_command(args, root, item['mode'])
            results[label] = pages(command, label, args.max_bytes)
    emit('next_step_end', action='print-bpf', queue_status=state['status'], sections=results,
         scope='Failed and partial capture evidence remains failed/partial; original and supplement are separate.')
    return 2 if any(results.values()) else 0


def status(args):
    active = active_runners(args.capture_tools)
    if not args.state.exists():
        emit('next_step_status', state_status='not_created', active_owned_runners=active,
             scope='Process observation only; no capture or measurement acceptance.')
        return 0
    state = read_state(args.state)
    emit('next_step_status', state_status=state['status'], state=str(args.state), active_owned_runners=active,
         layers=[{key: item.get(key) for key in ('mode', 'status', 'recovery_returncode', 'runner_returncode',
                                               'results_directory')} for item in state['layers']],
         scope='Saved queue state and currently observed owned processes only; no hardware PASS.')
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('print-existing', 'print-workflow', 'collect-bpf', 'print-bpf', 'status'))
    parser.add_argument('--workflow', type=Path, help='new workflow directory containing workflow-index.json')
    parser.add_argument('--original', type=Path, default=Path('/home/bty/fbthrift_diag/panorama-uh0KtPd9/run'))
    parser.add_argument('--review', type=Path, default=Path('/home/bty/fbthrift_diag/review-fTNhvKCJ/report'))
    parser.add_argument('--record', type=Path, default=Path('/home/bty/fbthrift_diag/record-missing-r4Wd9RXz/results'))
    parser.add_argument('--state', type=Path, default=Path('/home/bty/dev_fbthrift/.fbthrift-lab-results/terminal-next-step.json'))
    parser.add_argument('--capture-tools', type=Path, default=Path('/home/bty/dev_fbthrift/tools/fbthrift-lab'))
    parser.add_argument('--output-parent', type=Path, default=Path('/home/bty/fbthrift_diag'))
    parser.add_argument('--section', choices=('all', 'record', *SECTIONS, *LAYERS), default='all', help='report section; BPF sections apply to print-workflow')
    parser.add_argument('--max-bytes', type=int, default=32768, help='each terminal page budget, 4096..1048576')
    parser.add_argument('--top', type=int, default=3, help='profile hot symbols per thread (1..50)')
    parser.add_argument('--thread-limit', type=int, default=4, help='profile detailed threads (1..128); system threads retain 16')
    parser.add_argument('--symbol-chars', type=int, help='optional profile symbol text bound; passed to profile_terminal')
    args = parser.parse_args()
    if not 4096 <= args.max_bytes <= 1048576:
        parser.error('max-bytes requires 4096..1048576')
    if not 1 <= args.top <= 50 or not 1 <= args.thread_limit <= 128:
        parser.error('top requires 1..50; thread-limit requires 1..128')
    if args.symbol_chars is not None and not 1 <= args.symbol_chars <= 4096:
        parser.error('symbol-chars requires 1..4096')
    try:
        return {'print-existing': print_existing, 'print-workflow': print_workflow, 'collect-bpf': collect_bpf,
                'print-bpf': print_bpf, 'status': status}[args.action](args)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as error:
        emit('next_step_error', action=args.action, error=type(error).__name__ + ': ' + str(error)[:300])
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
