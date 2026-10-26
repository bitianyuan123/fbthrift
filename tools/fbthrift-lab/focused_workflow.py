#!/usr/bin/env python3
"""Select saved, comparable cases for bounded diagnostics; never rebuild or deploy.

Default generates new plans only. --execute runs the selected plans serially.
--print-existing expands saved record/BPF rows without starting workloads.
"""
from __future__ import annotations
import argparse
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import uuid

import run
from analyze import measurement_signature
from next_step import active_runners, persist
from profile_recovery import load, canonical
from tuning_plans import command
from v2_plans import set_flag
import poll_timer_plan

HERE = Path(__file__).resolve().parent
LAYERS = ('diagnostic-control', 'app', 'perf-stat', 'perf-record', 'bpf-syscalls', 'bpf-offcpu')
GROUPS = {
    'hotpath': (('serialize_cpu', 64, 1, 1), ('serialize_cpu', 64, 64, 4),
                ('serialize_cpu', 65536, 4, 1)),
    'large': (('serialize_cpu', 2097152, 1, 1),),
    'iobuf': (('echo_cpu', 65536, 4, 1), ('echo_evb', 65536, 4, 1)),
    'small': (('serialize_cpu', 64, 1, 1),),
    'multi': (('serialize_cpu', 64, 64, 4),),
    'medium': (('serialize_cpu', 65536, 4, 1),),
}
TRANSPORTS = (('tcp', 'send'), ('urma', 'send'), ('urma', 'write_imm'), ('urma', 'read'))
VARIANTS = {'tcp': ('tcp', 'send'), 'send': ('urma', 'send'),
            'write_imm': ('urma', 'write_imm'), 'read': ('urma', 'read')}
POLL_MODES = ('adaptive', 'busy')
PRINT_SECTIONS = ('all', 'baseline', 'identity', 'cpu', 'transport', 'threads', 'app', 'os',
                  'record', 'record-new', 'bpf-syscalls', 'bpf-offcpu')
SAMPLING_FLAGS = {
    'server': {'enable_observer', 'noenable_observer', 'sample_every', 'profile_every',
               'scheduler_sample_every', 'profile_contexts', 'profile_records', 'observer_records'},
    'client': {'sample_every', 'max_samples'},
}


def emit(event, **values):
    print(json.dumps({'event': event, **values}, ensure_ascii=False), flush=True)


def desired(groups, variants=None):
    if variants is not None and (not variants or any(v not in VARIANTS for v in variants)):
        raise ValueError('variants must select tcp/send/write_imm/read')
    transports = TRANSPORTS if variants is None else tuple(VARIANTS[v] for v in variants)
    return {(transport, mode, *point) for group in groups for point in GROUPS[group]
            for transport, mode in transports}


def coordinate(case):
    return tuple(case.get(k) for k in ('transport', 'transfer_mode', 'method',
                                       'payload_bytes', 'inflight', 'connections'))


def select(plan, groups, variants=None):
    run.validate_plan(plan)
    wanted = desired(groups, variants)
    selected = {}
    for _, case in run.matrix({**plan, 'repeats': 1, 'randomize': False}):
        key = coordinate(case)
        if (key not in wanted or case.get('poll_mode') != 'adaptive'
                or case.get('idle_fallback') != 'timer'
                or case.get('iobuf_mode') != 'serialize_copy'
                or case.get('batch_size') != 16 or case.get('signal_every') != 16):
            continue
        if key in selected:
            raise ValueError('ambiguous source cases: ' + str(key))
        selected[key] = copy.deepcopy(case)
    if set(selected) != wanted:
        raise ValueError('missing saved conditions: ' + str(sorted(wanted - set(selected))))
    return [selected[key] for key in sorted(selected)]


def saved_layers(workflow, layers, *, optional_layers=()):
    workflow = workflow.resolve()
    index = load(workflow / 'workflow-index.json')
    if index.get('schema_version') != 1 or not isinstance(index.get('plans'), list):
        raise ValueError('unsupported source workflow')
    result = {}
    for entry in index['plans']:
        suite = entry.get('suite')
        if entry.get('selected') is not True or suite not in (*layers, *optional_layers):
            continue
        if suite in result:
            raise ValueError('multiple selected source plans for ' + suite)
        relative = entry.get('result_relative')
        if not isinstance(relative, str) or Path(relative).is_absolute():
            raise ValueError('invalid saved result path')
        directory = (workflow / relative).resolve()
        if directory == workflow or not directory.is_relative_to(workflow):
            raise ValueError('saved result path escapes workflow')
        path = directory / 'plan.json'
        plan = load(path)
        result[suite] = (directory, plan, hashlib.sha256(path.read_bytes()).hexdigest())
    if not set(layers).issubset(result):
        raise ValueError('selected source plan missing: ' + str(sorted(set(layers) - set(result))))
    return result


def without_sampling_flags(argv, role):
    """Remove only application-observation controls, retaining business flags."""
    result, index = [], 0
    while index < len(argv):
        arg = argv[index]
        name, separator, _ = arg[2:].partition('=') if arg.startswith('--') else ('', '', '')
        if name not in SAMPLING_FLAGS[role]:
            result.append(arg)
        elif not separator and index + 1 < len(argv) and not argv[index + 1].startswith('--'):
            index += 1
        index += 1
    return result


def workload_contract(plan, case):
    # Match run.execute's expansion and defaults. Equivalent labels alone do
    # not establish the same load: argv/env/host placement can override them.
    timing = {key: plan.get(key, default) for key, default in (
        ('warmup_ms', 2000), ('duration_ms', 10000), ('drain_ms', 5000))}
    variables = {**plan.get('variables', {}), **case, **timing,
                 'run_id': 'validate', 'artifact_dir': '/validation', 'repeat_index': 0}
    contract = {'timing': timing, 'timeout_seconds': plan.get('timeout_seconds',
                    sum(timing.values()) / 1000 + 30),
                'ready_timeout_seconds': plan.get('ready_timeout_seconds', 30),
                'expected_transport': plan.get('expected_transport'),
                'urma_requirements': plan.get('urma_requirements')}
    for role in ('server', 'client'):
        endpoint = plan[role]
        spec = run.start_spec(endpoint, variables, role)
        spec['argv'] = without_sampling_flags(spec['argv'], role)
        host_id = endpoint.get('host', 'local')
        # Layer-local artifact namespaces intentionally differ. All other
        # host routing, libraries, worker placement and setup fields must match.
        host = {key: value for key, value in plan['hosts'][host_id].items()
                if key != 'artifact_root'}
        contract[role] = {'start': spec, 'host_id': host_id, 'host': host,
                          'endpoint': {key: value for key, value in endpoint.items()
                            if key not in ('argv', 'env', 'cwd', 'cpu_set', 'numa_node', 'host')}}
    return contract


def validate_source_layer(plan, cases, layer):
    expected = 'baseline' if layer == 'diagnostic-control' else layer
    for case in cases:
        signature = measurement_signature({'effective_plan': plan, 'parameters': case})
        if signature['layer'] != expected:
            raise ValueError(f'{layer}: actual measurement layer is {signature["layer"]}')
        if layer != 'app':
            application = signature['application']
            enabled = [application['server'][name] for name in (
                'enable_observer', 'sample_every', 'profile_every', 'scheduler_sample_every')]
            enabled.append(application['client']['sample_every'])
            if any(value is None or value != 0 for value in enabled):
                raise ValueError(f'{layer}: application sampling must be explicitly disabled')


def explicit_flag(argv, name):
    """Read one expanded flag; refuse unknown/default or ambiguous provenance."""
    values = []
    for i, arg in enumerate(argv):
        if arg.startswith('--' + name + '='):
            values.append(arg.partition('=')[2])
        elif arg == '--' + name:
            values.append(argv[i + 1] if i + 1 < len(argv) else None)
    if len(values) != 1 or values[0] is None:
        raise ValueError('idle-poll-max-ns requires exactly one explicit ' + name)
    return values[0]


def idle_timer_contract(plan, case):
    """The candidate changes max only; saved per-endpoint timer policy is known."""
    contract = workload_contract(plan, case)
    endpoints = []
    for role in ('server', 'client'):
        argv = contract[role]['start']['argv']
        minimum = int(explicit_flag(argv, 'urma_idle_poll_min_ns'))
        maximum = int(explicit_flag(argv, 'urma_idle_poll_max_ns'))
        if not 0 < minimum <= maximum:
            raise ValueError('invalid saved idle timer interval')
        if case['transport'] == 'urma' and (
                explicit_flag(argv, 'urma_poll_mode') != 'adaptive' or
                explicit_flag(argv, 'urma_idle_fallback') != 'timer'):
            raise ValueError('idle-poll-max-ns requires actual adaptive/timer endpoints')
        endpoints.append((minimum, maximum))
    if endpoints[0] != endpoints[1]:
        raise ValueError('idle-poll-max-ns requires matching server/client timer intervals')
    minimum, maximum = endpoints[0]
    for name, value in (('idle_poll_min_ns', minimum), ('idle_poll_max_ns', maximum)):
        if name in case and case[name] != value:
            raise ValueError('saved idle timer case label differs from actual endpoint: ' + name)
    return minimum, maximum


def prepare(workflow, output, groups, layers, repeats, polls_per_turn=None, variants=None,
            poll_modes=None, print_sections=None, idle_poll_max_ns=None,
            shared_poll_timer=False, fixed_idle_poll_ns=None):
    if shared_poll_timer:
        if type(fixed_idle_poll_ns) is not int or fixed_idle_poll_ns <= 0:
            raise ValueError('shared-poll-timer requires --fixed-idle-poll-ns positive integer')
        if any(v is not None for v in (idle_poll_max_ns, polls_per_turn, poll_modes)):
            raise ValueError('shared-poll-timer and other polling overrides are mutually exclusive')
    elif fixed_idle_poll_ns is not None:
        raise ValueError('fixed-idle-poll-ns requires --shared-poll-timer')
    if idle_poll_max_ns is not None:
        if type(idle_poll_max_ns) is not int or idle_poll_max_ns <= 0:
            raise ValueError('idle-poll-max-ns requires one positive integer candidate')
        if poll_modes is not None or polls_per_turn is not None:
            raise ValueError('idle-poll-max-ns and other polling overrides are mutually exclusive')
    if poll_modes is not None:
        if (not poll_modes or any(mode not in POLL_MODES for mode in poll_modes)
                or len(set(poll_modes)) != len(poll_modes)):
            raise ValueError('poll-modes requires distinct adaptive/busy modes')
        if polls_per_turn is not None:
            raise ValueError('poll-modes and polls-per-turn are mutually exclusive')
    if print_sections is not None and (not print_sections
            or any(section not in PRINT_SECTIONS for section in print_sections)
            or ('all' in print_sections and len(print_sections) != 1)):
        raise ValueError('print-section requires supported sections; all must be selected alone')
    if output.resolve().is_relative_to(workflow.resolve()):
        raise ValueError('output must be outside the original workflow')
    if output.exists():
        raise ValueError('output must be a new directory; existing experiments are not resumed')
    sources = saved_layers(workflow, layers, optional_layers=('diagnostic-control',))
    reference_layer = 'diagnostic-control' if 'diagnostic-control' in sources else layers[0]
    reference_directory, reference, reference_digest = sources[reference_layer]
    reference_cases = select(reference, groups, variants)
    validate_source_layer(reference, reference_cases, reference_layer)
    if (poll_modes is not None or idle_poll_max_ns is not None or shared_poll_timer) and not any(
            c['transport'] == 'urma' for c in reference_cases):
        raise ValueError('polling override requires at least one selected URMA variant')
    overrides = ([{'case_field': 'poll_mode', 'endpoint_flag': 'urma_poll_mode',
                   'source_value': 'adaptive', 'values': list(poll_modes),
                   'transports': ['urma'], 'roles': ['server', 'client']}]
                 if poll_modes is not None else [])
    if idle_poll_max_ns is not None:
        intervals = {idle_timer_contract(reference, case) for case in reference_cases
                     if case['transport'] == 'urma'}
        if len(intervals) != 1:
            raise ValueError('idle-poll-max-ns requires one saved URMA timer interval')
        minimum, maximum = next(iter(intervals))
        if not minimum <= idle_poll_max_ns < maximum:
            raise ValueError('idle-poll-max-ns must be >= saved minimum and < saved maximum')
        overrides = [{'case_field': 'idle_poll_max_ns', 'endpoint_flag': 'urma_idle_poll_max_ns',
                      'source_value': maximum, 'values': [maximum, idle_poll_max_ns],
                      'unchanged_idle_poll_min_ns': minimum,
                      'transports': ['urma'], 'roles': ['server', 'client']}]
    if shared_poll_timer:
        # Source timer flags and labels must agree before replacement. Shared
        # flag omission denotes the old documented independent-timer default.
        intervals = {idle_timer_contract(reference, c) for c in reference_cases if c['transport'] == 'urma'}
        if len(intervals) != 1:
            raise ValueError('shared-poll-timer requires one saved timer interval')
        for case in reference_cases:
            for role in ('server', 'client'):
                values = poll_timer_plan.flag_values(workload_contract(reference, case)[role]['start']['argv'])
                if values not in ([], ['0']):
                    raise ValueError('shared-poll-timer source must use independent timer 0 or legacy absent flag')
            if case.get('shared_poll_timer', 0) != 0:
                raise ValueError('shared-poll-timer source label must be 0 or legacy absent')
        overrides = [
            {'case_field': 'idle_poll_min_ns', 'endpoint_flag': 'urma_idle_poll_min_ns',
             'source_value': next(iter(intervals))[0], 'values': [fixed_idle_poll_ns],
             'transports': ['urma'], 'roles': ['server', 'client'], 'kind': 'common_fixed_policy'},
            {'case_field': 'idle_poll_max_ns', 'endpoint_flag': 'urma_idle_poll_max_ns',
             'source_value': next(iter(intervals))[1], 'values': [fixed_idle_poll_ns],
             'transports': ['urma'], 'roles': ['server', 'client'], 'kind': 'common_fixed_policy'},
            {'case_field': 'shared_poll_timer', 'endpoint_flag': 'urma_shared_poll_timer',
             'source_value': 0, 'source_absent_flag_means': 'legacy independent timer default 0',
             'values': [0, 1], 'transports': ['urma'], 'roles': ['server', 'client'], 'kind': 'comparison_variable'}]
    case_reference = canonical(reference_cases)
    contract_reference = canonical([workload_contract(reference, case) for case in reference_cases])
    plans, entries = {}, []
    namespace = 'focused-' + uuid.uuid4().hex
    for layer in layers:
        directory, source, digest = sources[layer]
        cases = select(source, groups, variants)
        # Preserve resource sizing and every case field, not just six coordinates.
        normalized = canonical(cases)
        if normalized != case_reference:
            raise ValueError('source layers differ in case/resource parameters')
        validate_source_layer(source, cases, layer)
        if canonical([workload_contract(source, case) for case in cases]) != contract_reference:
            raise ValueError(f'source layers differ in actual workload/host/timing parameters: '
                             f'{layer} vs {reference_layer}')
        # Validate original cases and expanded workload/hosts before replacing
        # either endpoint flag. Otherwise an override could mask source drift.
        plan = copy.deepcopy(source)
        if poll_modes is not None:
            cases = [{**case, 'poll_mode': mode} for case in cases
                     for mode in (poll_modes if case['transport'] == 'urma'
                                  else (case['poll_mode'],))]
            for role in ('server', 'client'):
                set_flag(plan, role, 'urma_poll_mode', '{poll_mode}')
            plan['focused_overrides'] = copy.deepcopy(overrides)
        if polls_per_turn:
            cases = [{**case, 'polls_per_turn': polls} for case in cases
                     for polls in (polls_per_turn if case['transport']=='urma' else (8,))]
            for role in ('server', 'client'):
                set_flag(plan, role, 'urma_polls_per_turn', '{polls_per_turn}')
        if idle_poll_max_ns is not None:
            expanded = []
            for case in cases:
                minimum, maximum = idle_timer_contract(source, case)
                values = (maximum, idle_poll_max_ns) if case['transport'] == 'urma' else (maximum,)
                expanded.extend({**case, 'idle_poll_min_ns': minimum,
                                 'idle_poll_max_ns': value} for value in values)
            cases = expanded
            for role in ('server', 'client'):
                set_flag(plan, role, 'urma_idle_poll_max_ns', '{idle_poll_max_ns}')
            plan['focused_overrides'] = copy.deepcopy(overrides)
        if shared_poll_timer:
            expanded = []
            for case in cases:
                minimum, maximum = idle_timer_contract(source, case)
                for enabled in ((0, 1) if case['transport'] == 'urma' else (0,)):
                    expanded.append({**case, 'shared_poll_timer': enabled,
                        'idle_poll_min_ns': fixed_idle_poll_ns if case['transport'] == 'urma' else minimum,
                        'idle_poll_max_ns': fixed_idle_poll_ns if case['transport'] == 'urma' else maximum})
            cases = expanded
            poll_timer_plan.set_flags(plan)
            plan.pop('shared_poll_timer_override', None)  # source's scalar 0 is no longer this A/B plan
            for role in ('server', 'client'):
                set_flag(plan, role, 'urma_idle_poll_min_ns', '{idle_poll_min_ns}')
                set_flag(plan, role, 'urma_idle_poll_max_ns', '{idle_poll_max_ns}')
            plan['focused_overrides'] = copy.deepcopy(overrides)
        plan.update(cases=cases, matrix={}, repeats=repeats if layer == 'diagnostic-control' else 1,
                    randomize=True, random_seed=20261023,
                    purpose='Focused experiment: ' + ','.join(groups) + '; inherited workload and profiling contracts')
        for host in plan['hosts'].values():
            host['artifact_root'] = str(Path(host['artifact_root']) / namespace / layer)
        run.validate_plan(plan)
        for _, case in run.matrix(plan):
            variables = {**plan.get('variables', {}), **case, 'run_id': 'validate',
                         'artifact_dir': '/validation', 'repeat_index': 0,
                         **{k: plan[k] for k in ('warmup_ms', 'duration_ms', 'drain_ms')}}
            for role in ('server', 'client'):
                run.start_spec(plan[role], variables, role)
        ident = 'focus-' + layer
        plans[ident] = plan
        entries.append({'id': ident, 'suite': layer, 'selected': True, 'status': 'not_executed',
                        'plan_relative': 'plans/' + ident + '.json',
                        'result_relative': 'results/' + ident, 'conditions': len(cases),
                        'repeat_count': plan['repeats'], 'process_pair_runs': len(run.matrix(plan)),
                        'source_plan': str(directory / 'plan.json'), 'source_sha256': digest})
    output.mkdir(parents=True, exist_ok=False)
    (output / 'plans').mkdir()
    for entry in entries:
        persist(output / entry['plan_relative'], plans[entry['id']])
    index = {'schema_version': 1, 'plans': entries, 'groups': groups,
             'variants': list(variants) if variants is not None else list(VARIANTS),
             'focused_overrides': overrides,
             'source_contract_validated_before_override': True,
             'print_sections': list(dict.fromkeys(print_sections or ['all'])),
             'workload_reference': {'suite': reference_layer,
                 'source_plan': str(reference_directory / 'plan.json'), 'source_sha256': reference_digest},
             'scope': 'Independent experiment; source workload preserved, current binaries run. Not a recovery or speedup verdict.',
             'process_pair_runs': sum(x['process_pair_runs'] for x in entries),
             'workload_seconds_lower_bound': sum(len(run.matrix(p)) *
                 (p['warmup_ms'] + p['duration_ms']) / 1000 for p in plans.values())}
    persist(output / 'workflow-index.json', index)
    return index


def execute(output, index, command_runner=command):
    if active_runners(HERE):
        raise ValueError('owned run.py is active; wait before starting focused experiments')
    result = 0
    (output / 'analysis').mkdir(exist_ok=True)
    for entry in index['plans']:
        entry['status'] = 'running'
        persist(output / 'workflow-index.json', index)
        try:
            entry['runner_returncode'] = command_runner([sys.executable, str(HERE / 'run.py'),
                str(output / entry['plan_relative']), '--output', str(output / entry['result_relative'])])
            entry['status'] = 'passed' if entry['runner_returncode'] == 0 else 'failed'
            entry['analyzer_returncode'] = command_runner([sys.executable, str(HERE / 'analyze.py'),
                str(output / entry['result_relative']), '--output', str(output / 'analysis' / (entry['id'] + '.json'))])
            entry['analysis_status'] = 'written' if entry['analyzer_returncode'] == 0 else 'failed'
        except BaseException as error:
            entry.update(status='interrupted_or_failed', error=type(error).__name__)
            persist(output / 'workflow-index.json', index)
            raise
        persist(output / 'workflow-index.json', index)
        if entry['runner_returncode'] or entry['analyzer_returncode']:
            result = 2
            break
    # Still print actual partial evidence. Unstarted layers stay unstarted.
    sections = index.get('print_sections', ['all'])
    print_results = {}
    for section in sections:
        if section == 'baseline':
            argv = [sys.executable, str(HERE / 'baseline_terminal.py'), str(output)]
        else:
            argv = [sys.executable, str(HERE / 'next_step.py'), 'print-workflow',
                    '--workflow', str(output), '--capture-tools', str(HERE)]
            if section != 'all':
                argv.extend(('--section', section))
        print_results[section] = command_runner(argv)
    print_rc = (next(iter(print_results.values())) if len(print_results) == 1
                else 2 if any(print_results.values()) else 0)
    emit('focused_end', workflow=str(output), capture_status='failed' if result else 'completed',
         print_returncode=print_rc, print_sections=print_results)
    return 2 if result or print_rc else 0


def print_existing(workflow, groups, layers, top, thread_limit, capture_tools=HERE, variants=None,
                   max_bytes=1048576):
    import profile_terminal
    if active_runners(capture_tools):
        raise ValueError('owned run.py is active; wait before expanding saved profiles')
    if any(layer not in ('perf-record', 'bpf-syscalls', 'bpf-offcpu') for layer in layers):
        raise ValueError('--print-existing requires record/BPF layers only')
    sources = saved_layers(workflow, layers)
    failed = False
    for layer, (directory, plan, _) in sources.items():
        selected = {canonical(c) for c in select(plan, groups, variants)}
        found = set()
        offset = 0
        for path in profile_terminal.run_paths(directory):
            record = load(path)
            if record.get('effective_plan', {}).get('profile', {}).get('mode') != layer:
                continue
            key = canonical(record.get('parameters', {}))
            if key in selected:
                found.add(key)
                emit('focused_saved_run', layer=layer, offset=offset, run_id=record.get('run_id'))
                rc = profile_terminal.print_report(directory, layer, offset, 1,
                    max_bytes=max_bytes, top=top, thread_limit=thread_limit, symbol_chars=4096)
                failed |= rc != 0
            offset += 1
        missing = len(selected - found)
        emit('focused_saved_end', layer=layer, conditions=len(selected), found=len(found), missing=missing)
        failed |= missing != 0
    return 2 if failed else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workflow', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--group', action='append', choices=tuple(GROUPS))
    parser.add_argument('--variant', action='append', choices=tuple(VARIANTS),
                        help='select actual TCP or URMA mode; repeat to retain matched controls; default all four')
    parser.add_argument('--layers', default='diagnostic-control,app,perf-record')
    parser.add_argument('--repeats', type=int, default=3, help='uninstrumented repeats; profile layers each run once')
    polling = parser.add_mutually_exclusive_group()
    polling.add_argument('--polls-per-turn', help='explicit URMA sweep, e.g. 8,32,64; TCP runs once per point; all other policies preserved')
    polling.add_argument('--poll-modes', help='controlled URMA mode comparison: adaptive,busy or one mode; inherited poll budget and idle fallback stay fixed; TCP is not duplicated')
    polling.add_argument('--idle-poll-max-ns', type=int,
                         help='one lower adaptive/timer cap candidate, e.g. 10000; compare with saved cap, preserving min/spin/turn budgets; TCP is not duplicated')
    polling.add_argument('--shared-poll-timer', action='store_true',
                         help='compare independent/shared URMA timer 0/1 at one fixed idle interval; requires --fixed-idle-poll-ns')
    parser.add_argument('--fixed-idle-poll-ns', type=int,
                        help='common min=max interval for --shared-poll-timer; not a global default change')
    parser.add_argument('--print-section', action='append', choices=PRINT_SECTIONS,
                        help='post-execution section; baseline prints compact control evidence (100KiB); others use print-workflow; repeat to select, default all')
    action = parser.add_mutually_exclusive_group()
    action.add_argument('--execute', action='store_true')
    action.add_argument('--print-existing', action='store_true')
    parser.add_argument('--top', type=int, default=20)
    parser.add_argument('--thread-limit', type=int, default=8)
    parser.add_argument('--max-bytes', type=int, default=1048576,
                        help='per saved profile print budget, 4096..1048576; budget failure stays nonzero')
    parser.add_argument('--capture-tools', type=Path, default=HERE,
                        help='original runner tools to guard during read-only expansion')
    args = parser.parse_args(argv)
    groups = list(dict.fromkeys(args.group or ['hotpath']))
    variants = list(dict.fromkeys(args.variant)) if args.variant is not None else None
    layers = args.layers.split(',')
    if (not layers or any(x not in LAYERS for x in layers) or len(set(layers)) != len(layers)
            or not 1 <= args.repeats <= 20 or not 1 <= args.top <= 50 or not 1 <= args.thread_limit <= 128
            or not 4096 <= args.max_bytes <= 1048576):
        parser.error('valid distinct layers, repeats1..20, top1..50, thread-limit1..128 and max-bytes4096..1048576 required')
    layers = [layer for layer in LAYERS if layer in layers]
    try:
        polls = [int(x) for x in args.polls_per_turn.split(',')] if args.polls_per_turn else None
        poll_modes = args.poll_modes.split(',') if args.poll_modes is not None else None
        print_sections = list(dict.fromkeys(args.print_section)) if args.print_section else None
        if polls and (len(set(polls)) != len(polls) or not all(1 <= x <= 1024 for x in polls)):
            raise ValueError('polls-per-turn requires distinct integers in 1..1024')
        if args.print_existing:
            if (args.output or polls or poll_modes is not None or print_sections is not None
                    or args.idle_poll_max_ns is not None or args.shared_poll_timer
                    or args.fixed_idle_poll_ns is not None):
                raise ValueError('--print-existing does not write plans/change polling policy/use post-execution print sections')
            return print_existing(args.workflow, groups, layers, args.top, args.thread_limit,
                                  args.capture_tools, variants, args.max_bytes)
        if args.output is None:
            raise ValueError('--output required for generation/execution')
        if args.execute and active_runners(HERE):
            raise ValueError('owned run.py is active; wait before starting focused experiments')
        index = prepare(args.workflow, args.output, groups, layers, args.repeats, polls, variants,
                        poll_modes=poll_modes, print_sections=print_sections,
                        idle_poll_max_ns=args.idle_poll_max_ns,
                        shared_poll_timer=args.shared_poll_timer, fixed_idle_poll_ns=args.fixed_idle_poll_ns)
        emit('focused_plan', output=str(args.output), groups=groups, layers=layers,
             variants=index['variants'], focused_overrides=index['focused_overrides'],
             print_sections=index['print_sections'],
             conditions=index['plans'][0]['conditions'], runs=index['process_pair_runs'],
             workload_seconds_lower_bound=index['workload_seconds_lower_bound'], execute=args.execute)
        return execute(args.output, index) if args.execute else 0
    except (OSError, ValueError, TypeError, KeyError) as error:
        emit('focused_error', reason=str(error))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
