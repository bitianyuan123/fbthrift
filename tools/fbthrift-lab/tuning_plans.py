#!/usr/bin/env python3
"""Derive explicit IO-thread or allocator experiments from a saved control plan.

Default: write a new plan directory only. --execute runs the plan, analyzes
saved evidence and pages through CPU/app/transport/thread/OS reports. No build,
deployment or global allocator change is performed.
"""
from __future__ import annotations
import argparse
import copy
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import sys
import uuid

import run
from analyze import measurement_signature
from v2_plans import set_flag

HERE = Path(__file__).resolve().parent
ALLOCATOR_KEYS = ('MALLOC_MMAP_THRESHOLD_', 'MALLOC_TRIM_THRESHOLD_', 'GLIBC_TUNABLES',
                  'LD_PRELOAD', 'LD_AUDIT')

# Runs with the target role's library path, but without applying the experiment
# thresholds. Inspect the inherited target environment before any RPC starts.
ALLOCATOR_PROBE = r'''
import json, os, pathlib, platform, subprocess, sys
request=json.load(sys.stdin)
env=dict(os.environ); env.update(request['env'])
def command(argv):
    p=subprocess.run(argv,env=env,capture_output=True,text=True,timeout=20)
    return {'returncode':p.returncode,'stdout':p.stdout[:32768],'stderr':p.stderr[:2048]}
preload=pathlib.Path('/etc/ld.so.preload')
text=preload.read_text() if preload.exists() else ''
print(json.dumps({'hostname':platform.node(),'glibc':command(['getconf','GNU_LIBC_VERSION']),
 'ldd':command(['ldd',request['binary']]),
 'overrides':{k:v for k,v in env.items() if k.startswith('MALLOC_') or (v and k in ('GLIBC_TUNABLES','LD_PRELOAD','LD_AUDIT'))},
 'system_preload_noncomment_lines':sum(bool(x.split('#',1)[0].strip()) for x in text.splitlines()),
 'scope':'runtime environment and dynamic dependencies; not proof of statically linked malloc implementation'}))
'''


def allocator_preflight(plan):
    records = {}
    for role in ('server', 'client'):
        spec = plan[role]
        host = plan['hosts'][spec['host']]
        variables = {**plan.get('variables', {}), **plan['cases'][0]}
        env = run.expand(spec.get('env', {}), variables)
        # Generated experiment fields are applied only after this check.
        env.pop('GLIBC_TUNABLES', None)
        argv = [host.get('python', 'python3'), '-c', ALLOCATOR_PROBE]
        if host.get('ssh'):
            destination = host['ssh']
            if destination.startswith('-') or any(c.isspace() for c in destination):
                raise ValueError('invalid SSH destination')
            argv = ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
                    destination, shlex.join(argv)]
        try:
            result = subprocess.run(argv, input=json.dumps({'env': env,
                'binary': run.expand(spec['argv'][0], variables)}),
                capture_output=True, text=True, timeout=55)
        except (OSError, subprocess.TimeoutExpired) as error:
            records[role] = {'status': 'probe_failed', 'error': type(error).__name__}
            continue
        if result.returncode:
            records[role] = {'status': 'probe_failed', 'returncode': result.returncode,
                             'stderr': result.stderr[-2048:]}
            continue
        try:
            data = json.loads(result.stdout)
            overrides = data['overrides']
            glibc = data['glibc']
            ldd = data['ldd']
            conflict = bool(overrides)
            alternative = any(x in (ldd['stdout'] + ldd['stderr']).lower()
                              for x in ('jemalloc', 'tcmalloc', 'mimalloc'))
            valid = (glibc['returncode'] == 0 and glibc['stdout'].startswith('glibc ')
                     and ldd['returncode'] == 0 and not conflict and not alternative
                     and data['system_preload_noncomment_lines'] == 0)
            data['status'] = 'eligible' if valid else 'refused'
            records[role] = data
        except (ValueError, TypeError, KeyError):
            records[role] = {'status': 'invalid_probe_response'}
    return records


def save(path, value):
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    temporary.replace(path)


def command(argv):
    from next_step import cleanup_owned_runner
    process = subprocess.Popen(argv)
    try:
        return process.wait()
    except BaseException:
        cleanup = cleanup_owned_runner(process)
        print(json.dumps({'event': 'tuning_child_cleanup', **cleanup}), flush=True)
        raise


def execute_workflow(output, plan, entry, *, capture_tools=HERE,
                     max_bytes=32768, command_runner=command, probe=allocator_preflight):
    from next_step import pages
    from next_step import active_runners
    # Keep analysis away from an existing capture as well as avoiding overlaps.
    active = active_runners(capture_tools)
    if active:
        raise ValueError('owned run.py is active; wait before starting tuning')
    index = {'schema_version': 1, 'plans': [entry],
             'scope': 'Independent experiment; no automatic performance improvement verdict'}
    index_path = output / 'workflow-index.json'
    if entry['id'] == 'tuning-allocator':
        evidence = probe(plan)
        save(output / 'allocator-preflight.json', evidence)
        if set(evidence) != {'server', 'client'} or any(
                item.get('status') != 'eligible' for item in evidence.values()):
            entry['status'] = 'preflight_failed'
            save(index_path, index)
            return 2
    entry['status'] = 'running'
    save(index_path, index)
    result_dir = output / entry['result_relative']
    try:
        entry['runner_returncode'] = command_runner([
            sys.executable, str(capture_tools / 'run.py'), str(output / 'plan.json'),
            '--output', str(result_dir)])
        entry['status'] = 'completed' if entry['runner_returncode'] == 0 else 'failed'
    except BaseException as error:
        entry.update(status='interrupted_or_failed', error=type(error).__name__)
        save(index_path, index)
        raise
    save(index_path, index)
    # The runner may have stopped early. Analyze/print saved runs without
    # inventing results for planned cases that were never started.
    if not (result_dir / 'plan.json').is_file():
        entry['analysis_status'] = 'no_execution_evidence'
        save(index_path, index)
        return 2
    (output / 'analysis').mkdir(exist_ok=True)
    try:
        entry['analyzer_returncode'] = command_runner([
            sys.executable, str(HERE / 'analyze.py'), str(result_dir),
            '--output', str(output / 'analysis' / (entry['id'] + '.json'))])
    except BaseException as error:
        entry.update(analysis_status='interrupted_or_failed', analysis_error=type(error).__name__)
        save(index_path, index)
        raise
    entry['analysis_status'] = 'completed' if entry['analyzer_returncode'] == 0 else 'failed'
    save(index_path, index)
    results = {}
    terminal_progress = {}

    def terminal_output(line):
        print(line)
        value = json.loads(line)
        if value.get('event') in ('baseline_end', 'profile_end'):
            terminal_progress[value['event']] = {
                key: value[key] for key in ('complete', 'status', 'remaining_conditions',
                    'remaining_runs', 'next_condition', 'next_offset', 'printed_runs',
                    'completed_run_records', 'error_count', 'read_errors') if key in value}

    if not entry['analyzer_returncode'] and (entry['id'] in ('tuning-callback-batch', 'tuning-tcp-tx-pool')
            or plan.get('targeted_profile') == 'tcp-tx-pool'):
        from baseline_terminal import print_report
        if plan.get('targeted_profile') == 'tcp-tx-pool':
            from profile_terminal import print_report as print_profile
            results['workload_metrics'] = print_report(
                output, max_bytes, suite=plan['profile']['mode'], output=terminal_output)
            # One finite page, with the standard next_offset cursor. Do not
            # automatically expand output or repeat the measured workload.
            results['profile'] = print_profile(
                result_dir, plan['profile']['mode'], limit=2,
                max_bytes=max_bytes, top=8, thread_limit=4,
                symbol_chars=160, compact=True, output=terminal_output)
        else:
            results['baseline'] = print_report(output, max_bytes)
    elif not entry['analyzer_returncode']:
        for section in ('cpu', 'app', 'transport', 'threads'):
            results[section] = pages([sys.executable,
                str(HERE / 'system_terminal.py'), str(output), '--section', section],
                'tuning-' + section, max_bytes)
        results['os'] = pages([sys.executable, str(HERE / 'os_terminal.py'),
            str(result_dir), '--limit', '1', '--compact'], 'tuning-os', max_bytes)
    entry['terminal_sections'] = results
    entry['terminal_progress'] = terminal_progress
    entry['reporting_status'] = 'complete' if (results and all(code == 0 for code in results.values())
        and all(not progress.get('remaining_runs') for progress in terminal_progress.values())) else 'incomplete'
    save(index_path, index)
    print(json.dumps({'event': 'tuning_end', 'status': entry['status'],
                      'analysis_status': entry['analysis_status'],
                      'reporting_status': entry['reporting_status'], 'sections': results,
                      'terminal_progress': terminal_progress,
                      'workflow': str(index_path),
                      'scope': 'Execution and reporting status only; compare valid repeated conditions'}))
    return 0 if entry['runner_returncode'] == 0 and entry['analyzer_returncode'] == 0 and all(
        value == 0 for value in results.values()) and entry['reporting_status'] == 'complete' else 2


def derive(base, kind, repeats=3, profile_mode='none'):
    run.validate_plan(base)
    if base.get('profile', {}).get('mode', 'none') != 'none':
        raise ValueError('use the saved uninstrumented diagnostic-control plan')
    if type(repeats) is not int or not 1 <= repeats <= 20:
        raise ValueError('repeats must be 1..20')
    if kind not in ('io-threads', 'allocator', 'callback-batch', 'tcp-tx-pool'):
        raise ValueError('unknown experiment')
    if profile_mode not in ('none', 'perf-record', 'bpf-syscalls'):
        raise ValueError('unknown targeted profile mode')
    if profile_mode != 'none' and (kind != 'tcp-tx-pool' or repeats != 1):
        raise ValueError('targeted profiling requires tcp-tx-pool and repeats=1 (two process pairs)')

    original = [c for c in base.get('cases', [])
                if c.get('method') == 'serialize_cpu'
                and c.get('poll_mode') == 'adaptive' and c.get('idle_fallback') == 'timer'
                and c.get('batch_size') == 16 and c.get('signal_every') == 16]
    if kind == 'io-threads':
        original = [c for c in original if c.get('connections') == 4
                    and (c.get('payload_bytes'), c.get('inflight')) in ((64, 16), (64, 64), (65536, 16))]
    elif kind == 'allocator':
        original = [c for c in original if c.get('connections') == 1
                    and (c.get('payload_bytes'), c.get('inflight')) in ((65536, 4), (2097152, 1))]
    elif kind == 'callback-batch':
        original = [c for c in original if c.get('transport') == 'urma'
                    and c.get('transfer_mode') == 'send' and c.get('connections') == 4
                    and (c.get('payload_bytes'), c.get('inflight')) == (64, 64)]
    else:
        original = [c for c in original if c.get('transport') == 'tcp' and c.get('connections') == 1
                    and (c.get('payload_bytes'), c.get('inflight')) == (65536, 4)]
    if not original:
        raise ValueError('no matching original cases; do not invent a replacement load')
    if kind in ('callback-batch', 'tcp-tx-pool') and len(original) != 1:
        raise ValueError('targeted experiment requires exactly one source condition')
    for index, case in enumerate(original):
        signature = measurement_signature({'effective_plan': base, 'parameters': case})
        if signature['layer'] != 'baseline':
            raise ValueError('selected source case ' + str(index) + ' has measurement layer ' +
                             signature['layer'] + '; explicit uninstrumented baseline required')
    plan = copy.deepcopy(base)
    plan.update(matrix={}, cases=[], repeats=repeats, randomize=True, random_seed=20261022,
                purpose='Explicit '+kind+' ablation; original endpoint/NUMA/CPU sets and workload preserved')
    for c in original:
        variants = (((1, 1), (2, 1), (1, 2), (2, 2)) if kind == 'io-threads' else
                    ('inherited-default', 'glibc-reuse-8m-16m') if kind == 'allocator' else (0, 1))
        for variant in variants:
            item = copy.deepcopy(c)
            if kind == 'io-threads':
                item.update(client_io_threads=variant[0], server_io_threads=variant[1])
            elif kind == 'allocator':
                item.update(allocator_policy=variant,
                            malloc_mmap_threshold='' if variant == 'inherited-default' else '8388608',
                            malloc_trim_threshold='' if variant == 'inherited-default' else '16777216',
                            allocator_tunables='' if variant == 'inherited-default' else
                            'glibc.malloc.mmap_threshold=8388608:glibc.malloc.trim_threshold=16777216')
            elif kind == 'callback-batch':
                item.update(callback_batch_writes=variant, shared_poll_timer=1,
                            idle_poll_min_ns=10000, idle_poll_max_ns=10000)
            else:
                item.update(tcp_tx_pool_slots=16 if variant else 0,
                            tcp_tx_pool_bytes=131072 if variant else 0)
            plan['cases'].append(item)
    if kind == 'io-threads':
        for role in ('client', 'server'):
            set_flag(plan, role, 'io_threads', '{'+role+'_io_threads}')
    elif kind == 'allocator':
        for role in ('client', 'server'):
            env = plan[role].setdefault('env', {})
            if any(k in env for k in ALLOCATOR_KEYS) or any(k.startswith('MALLOC_') for k in env):
                raise ValueError('base has allocator overrides; explicit inherited/default policy is ambiguous')
            # Empty numeric MALLOC_* aliases may parse as zero, not default.
            # An empty complete GLIBC_TUNABLES string sets no tunables.
            env.update(GLIBC_TUNABLES='{allocator_tunables}')
        plan['purpose'] += ('; glibc requested mmap threshold8MiB/trim16MiB, process-local and both endpoints; '
                            'empty values select libc default. Requires glibc malloc, no allocator injection. '
                            'Not a hard memory cap; measure RSS/PSS and page faults before adoption.')
    elif kind == 'callback-batch':
        plan.setdefault('urma_requirements', {}).update(
            shared_poll_timer='{shared_poll_timer}', callback_batch_writes='{callback_batch_writes}')
        for role in ('client', 'server'):
            set_flag(plan, role, 'urma_callback_batch_writes', '{callback_batch_writes}')
            set_flag(plan, role, 'urma_shared_poll_timer', '{shared_poll_timer}')
            set_flag(plan, role, 'urma_idle_poll_min_ns', '{idle_poll_min_ns}')
            set_flag(plan, role, 'urma_idle_poll_max_ns', '{idle_poll_max_ns}')
        plan['purpose'] += '; same binary, fixed10us/shared1 on both arms; only callback batching differs'
    else:
        set_flag(plan, 'client', 'tcp_tx_pool_slots', '{tcp_tx_pool_slots}')
        set_flag(plan, 'client', 'tcp_tx_pool_bytes', '{tcp_tx_pool_bytes}')
        plan['purpose'] += '; TCP64KiB/C4/K1 only; client TX preallocated pool0 versus16x128KiB; no RX/globalallocator change'
    if profile_mode != 'none':
        if plan['duration_ms'] < 11000:
            raise ValueError('targeted profile requires at least 11 seconds of workload')
        plan['targeted_profile'] = 'tcp-tx-pool'
        plan['profile'] = {'mode': profile_mode, 'roles': ['server', 'client'],
                           'duration_seconds': 10}
        if profile_mode == 'perf-record':
            plan['profile'].update(frequency=99, call_graph='dwarf,8192',
                                   decode=True, per_thread=True, detail='summary',
                                   inline=False, decode_timeout_seconds=60)
        plan['purpose'] += ('; two instrumented diagnostic runs, not control replacements; '
                            'profiler lifetime is not the exact RPC window; '
                            'sample weights are not added to prior control CPU/RPC')
    for host in plan['hosts'].values():
        host['artifact_root'] = str(Path(host['artifact_root']) / ('tuning-'+uuid.uuid4().hex))
    run.validate_plan(plan)
    for _, case in run.matrix(plan):
        variables = {**plan.get('variables', {}), **case, 'run_id':'validation',
                     'artifact_dir':'/validation', 'repeat_index':0,
                     **{k:plan[k] for k in ('warmup_ms','duration_ms','drain_ms')}}
        for role in ('server','client'):
            run.start_spec(plan[role], variables, role)
    return plan


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('control_plan', type=Path)
    parser.add_argument('--kind', required=True, choices=('io-threads','allocator','callback-batch','tcp-tx-pool'))
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--profile-mode', choices=('none', 'perf-record', 'bpf-syscalls'),
                        default='none', help='TCP pool only, requires --repeats 1; two diagnostic runs')
    parser.add_argument('--execute', action='store_true',
                        help='explicitly run, analyze and print all saved conditions; default generates only')
    parser.add_argument('--capture-tools', type=Path, default=HERE,
                        help='runner directory matching the installed remote agents')
    parser.add_argument('--max-bytes', type=int, default=32768,
                        help='per-section terminal page budget, 4096..1048576; targeted profiles use one bounded page')
    args = parser.parse_args(argv)
    try:
        if not 4096 <= args.max_bytes <= 1048576:
            raise ValueError('max-bytes must be 4096..1048576')
        raw = args.control_plan.read_bytes()
        plan = derive(json.loads(raw), args.kind, args.repeats, args.profile_mode)
        args.output = args.output.resolve()
        if args.execute and not (args.capture_tools / 'run.py').is_file():
            raise ValueError('capture-tools/run.py missing')
        args.output.mkdir(parents=True, exist_ok=False)
        (args.output/'plan.json').write_text(json.dumps(plan,ensure_ascii=False,indent=2)+'\n')
        summary = {'kind':args.kind,'profile_mode':args.profile_mode,'source':str(args.control_plan.resolve()),
                   'source_sha256':hashlib.sha256(raw).hexdigest(),
                   'plan':str((args.output/'plan.json').resolve()),
                   'conditions':len(plan['cases']),'runs':len(run.matrix(plan)),
                   'workload_seconds_lower_bound':len(run.matrix(plan))*(plan['warmup_ms']+plan['duration_ms'])/1000,
                   'execution_requested':args.execute,
                   'scope':'New experiment, not recovery or evidence of improvement'}
        plan_id = 'tuning-' + args.kind + ('' if args.profile_mode == 'none' else '-' + args.profile_mode)
        entry = {'id':plan_id, 'suite':'diagnostic-control' if args.profile_mode == 'none' else args.profile_mode, 'selected':True,
                 'status':'not_executed', 'plan_relative':'plan.json',
                 'result_relative':'results/'+plan_id,
                 'process_pair_runs':len(run.matrix(plan)),
                 'conditions':len(plan['cases']), 'repeat_count':args.repeats}
        save(args.output/'workflow-index.json', {'schema_version':1, 'plans':[entry],
             'scope':'Separate tuning workflow; status is not a performance improvement verdict'})
        (args.output/'experiment.json').write_text(json.dumps(summary,indent=2)+'\n')
        print(json.dumps(summary), flush=True)
        if args.execute:
            return execute_workflow(args.output, plan, entry,
                capture_tools=args.capture_tools.resolve(), max_bytes=args.max_bytes)
        return 0
    except (OSError,ValueError,TypeError,KeyError,subprocess.TimeoutExpired) as error:
        print(json.dumps({'status':'refused','error':str(error)}))
        return 2

if __name__ == '__main__':
    raise SystemExit(main())
