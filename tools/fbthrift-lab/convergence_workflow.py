#!/usr/bin/env python3
"""Run a bounded, same-binary small-RPC comparison after saved functional gates.

Default prepares files only. Control has two loads, five arms, three interleaved
repeats; capacity fixes K4 and one pool budget across C16/64/256 for two arms.
reply-dispatch reuses one verified capacity point to compare CPU-worker and EVB
methods on the same executables; four byte checks precede twelve controls.
reply-retest preserves those four saved C64 conditions on a newly gated artifact;
the old and new executable identities remain separate, without a speedup verdict.
app/record require an explicit control reference and two selected arms.
No build/deployment, SDK dependency, automatic profiler sweep or speedup verdict.
"""
from __future__ import annotations
import argparse
from collections import Counter
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
import uuid

import binary_identity
import run
from analyze import measurement_signature
from baseline_terminal import print_report as print_metrics, flag_values
from focused_workflow import select, workload_contract, SAMPLING_FLAGS
from next_step import active_runners, cleanup_owned_runner, persist
from overview_report import canonical, local_path
from profile_terminal import print_report as print_profile
from system_terminal import print_report as print_system
from report_guidance import build_guidance, command_action, diagnostic_action, human_guidance
from v2_plans import resource_config, set_flag

HERE = Path(__file__).resolve().parent
ARMS = ('tcp', 'timer', 'fixed', 'shared', 'busy')
PROFILE_ARMS = (*ARMS, 'gather1', 'gather8', 'gather8-rx-yield', 'gather12', 'gather8-spin8us', 'gather8-turn1', 'gather8-spin8us-turn1')
REPLY_DISPATCH_ARMS = ('tcp', 'gather8-spin8us-turn1')
PROFILE_ARMS += tuple(arm + '-evb' for arm in REPLY_DISPATCH_ARMS)
POINTS = {'small': (1, 1), 'multi': (64, 4)}
CAPACITY_POINTS = {f'capacity-c{n}': (n, 4) for n in (16, 64, 256)}
PROFILE_POINTS = {**POINTS, **CAPACITY_POINTS}
GATES = ('v2-functional', 'v3-functional', 'v2-functional-send-large')
GATE_COUNTS = dict(zip(GATES, (22, 7, 2)))
PROFILE_ARMS += ('gather8-spin8us-turn1-evb-dispatch1',)
CANDIDATE_PHASES = ('candidate', 'cpu-candidates', 'io-turn', 'selected-turn', 'capacity', 'reply-dispatch', 'reply-retest', 'dispatch-limit')
CONTROL_PHASES = ('control', 'gather', *CANDIDATE_PHASES)
PHASES = (*CONTROL_PHASES, 'app', 'perf-record')


def emit(event, **values):
    print(json.dumps({'event': event, **values}, ensure_ascii=False), flush=True)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load(path):
    path = Path(path)
    if path.stat().st_size > 64 * 1024 * 1024:
        raise ValueError('saved JSON exceeds64MiB limit')
    result = json.loads(path.read_text())
    if not isinstance(result, dict):
        raise ValueError('saved JSON must be an object')
    return result


def valid_analysis(record):
    if (record.get('status') != 'completed' or record.get('transport_validation', {}).get('status') != 'valid'
            or record.get('urma_feature_validation', {}).get('status') not in ('valid', 'not_requested')):
        return False
    for side in ('client', 'server'):
        if record.get('roles', {}).get(side, {}).get('parse_errors'):
            return False
    summaries = record.get('roles', {}).get('client', {}).get('summaries') or []
    return bool(summaries) and all(s.get('window', {}).get('status') == 'valid'
        and type(s['window'].get('success')) is int and s['window']['success'] > 0
        and all(s['window'].get(k) == 0 for k in ('error', 'timeout', 'cancelled')) for s in summaries)


def endpoint_executable(plan, case, role):
    variables = {**plan.get('variables', {}), **case, 'run_id': 'identity-check',
                 'repeat_index': 0, 'artifact_dir': '/identity-check',
                 **{k: plan.get(k) for k in ('warmup_ms', 'duration_ms', 'drain_ms')}}
    # start_spec adds taskset/numactl itself; the benchmark command is plan.argv[0].
    return run.expand(plan[role]['argv'][0], variables)


def verify_saved_entry(root, entry, requirements=None, *, analysis_override=None):
    """Verify every planned run, its original evidence and capture-time hashes."""
    folder = local_path(root, entry['result_relative'])
    plan = load(folder / 'plan.json')
    expected = Counter((repeat, canonical(case)) for repeat, case in run.matrix(plan))
    analysis_path = (Path(analysis_override) if analysis_override is not None else
                     local_path(root, 'analysis/' + entry['id'] + '.json'))
    analyzed = load(analysis_path).get('runs')
    if not isinstance(analyzed, list) or not analyzed:
        raise ValueError('analysis runs missing: ' + entry['id'])
    by_id = {r['run_id']: r for r in analyzed}
    paths = sorted(folder.glob('*/run.json'))
    if (len(by_id) != len(analyzed) or len(paths) != sum(expected.values())
            or entry.get('process_pair_runs') != len(paths)
            or {p.parent.name for p in paths} != set(by_id)):
        raise ValueError('planned/original/analyzed population mismatch: ' + entry['id'])
    found, hashes = Counter(), {str((folder / 'plan.json').relative_to(root)): digest(folder / 'plan.json'),
        str(analysis_path.relative_to(root)): digest(analysis_path)}
    observed = None
    for path in paths:
        original = load(path)
        analysis = by_id[path.parent.name]
        if (original.get('run_id') != path.parent.name or original.get('status') != 'completed'
                or original.get('parameters') != analysis.get('parameters') or not valid_analysis(analysis)):
            raise ValueError('saved run not validated: ' + path.parent.name)
        case = original['parameters']
        expected_contract = workload_contract(plan, case)
        actual_contract = workload_contract(original['effective_plan'], case)
        if (actual_contract != expected_contract or measurement_signature(original) !=
                measurement_signature({'effective_plan': plan, 'parameters': case})):
            raise ValueError('saved effective workload differs from execution plan: ' + path.parent.name)
        found[original.get('repeat_index'), canonical(original.get('parameters'))] += 1
        role_hashes = {}
        for role in ('server', 'client'):
            host_path = path.parent / (role + '-host.json')
            metadata = load(host_path).get('metadata')
            role_hashes[role] = binary_identity.observed_binaries(metadata)
            hashes[str(host_path.relative_to(root))] = digest(host_path)
            if requirements is not None:
                binary_identity.verify(requirements, role, metadata,
                                       endpoint_executable(original['effective_plan'], case, role))
            elif endpoint_executable(original['effective_plan'], case, role) not in role_hashes[role]:
                raise ValueError('saved executable argv[0] has no capture-time hash')
        if observed is None:
            observed = role_hashes
        if observed != role_hashes:
            raise ValueError('executable changed between saved runs')
        hashes[str(path.relative_to(root))] = digest(path)
    if found != expected:
        raise ValueError('planned condition/repeat population mismatch')
    return observed, hashes


def functional_gate(root):
    root = Path(root).resolve()
    index = load(root / 'workflow-index.json')
    entries = {e['id']: e for e in index.get('plans', []) if e.get('selected') and e.get('suite') == 'functional'}
    if set(entries) != set(GATES):
        raise ValueError('all three saved functional suites are required')
    hashes = {'workflow-index.json': digest(root / 'workflow-index.json')}
    requirements, count = None, 0
    for name in GATES:
        entry = entries[name]
        if entry.get('status') not in ('passed', 'completed'):
            raise ValueError('functional suite is not passed: ' + name)
        gate_plan = load(local_path(root, entry['result_relative']) / 'plan.json')
        validate_gate_plan(name, gate_plan)
        observed, files = verify_saved_entry(root, entry, requirements)
        if requirements is None:
            requirements = observed
        if requirements != observed:
            raise ValueError('functional suites use different executables')
        hashes.update(files)
        count += entry['process_pair_runs']
    binary_identity.validate_requirements(requirements)
    return {'status': 'validated_saved_evidence', 'root': str(root), 'runs': count,
            'binary_requirements': requirements, 'source_sha256': hashes,
            'scope': 'saved functional gate; live executable hashes checked again before each new pair starts'}


def validate_gate_plan(name, plan):
    points = run.matrix(plan)
    if len(points) != GATE_COUNTS[name] or plan.get('repeats') != 1:
        raise ValueError(name + ': standard functional population required')
    cases = [case for _, case in points]
    if name == 'v2-functional':
        expected = {(t, m, method, size) for method in ('serialize_cpu', 'echo_cpu')
            for size in (64, 65536, 2097152)
            for t, m in (('tcp', 'send'), ('urma', 'send'), ('urma', 'write_imm'), ('urma', 'read'))
            if not (size == 2097152 and t == 'urma' and m == 'send')}
        actual = {(c['transport'], c['transfer_mode'], c['method'], c['payload_bytes']) for c in cases}
    elif name == 'v2-functional-send-large':
        expected = {(t, 'send', 'serialize_cpu', 2097152) for t in ('tcp', 'urma')}
        actual = {(c['transport'], c['transfer_mode'], c['method'], c['payload_bytes']) for c in cases}
    else:
        expected = {('tcp', 'send', 'private')} | {('urma', m, p)
            for m in ('send', 'write_imm', 'read') for p in ('private', 'process')}
        actual = {(c['transport'], c['transfer_mode'], c.get('pool_mode')) for c in cases}
        if any(c.get('connection_rounds') != 3 for c in cases):
            raise ValueError('functional pool gate requires three connect/load/close rounds')
    if actual != expected:
        raise ValueError(name + ': standard functional coverage missing')
    if plan.get('urma_requirements', {}).get('strict_zero_copy') is not True:
        raise ValueError(name + ': strict zero-copy gate required')
    for case in cases:
        contract = workload_contract(plan, case)
        for role, flag in (('server', 'verify_request'), ('client', 'verify_payload')):
            if flag_values(contract[role]['start']['argv'], flag) not in (['true'], ['1']):
                raise ValueError(name + ': byte verification required on both endpoints')


def assert_gate_unchanged(gate):
    root = Path(gate['root'])
    if any(digest(local_path(root, relative)) != sha for relative, sha in gate['source_sha256'].items()):
        raise ValueError('functional gate evidence changed after preparation')


def control_plan(base):
    selected = select(base, ['small', 'multi'], ['tcp', 'send'])
    if any(measurement_signature({'effective_plan': base, 'parameters': c})['layer'] != 'baseline'
           for c in selected):
        raise ValueError('source must be explicitly uninstrumented control')
    if base.get('urma_requirements', {}).get('strict_zero_copy') is not True:
        raise ValueError('source requires explicit strict_zero_copy=true')
    plan = copy.deepcopy(base)
    plan.update(cases=[], matrix={}, repeats=3, randomize=False,
                purpose='Small-RPC convergence; per-repeat interleaved arms, no performance acceptance verdict')
    for point, (inflight, connections) in POINTS.items():
        sources = {c['transport']: c for c in selected if c['inflight'] == inflight and c['connections'] == connections}
        for arm in ARMS:
            case = copy.deepcopy(sources['tcp' if arm == 'tcp' else 'urma'])
            case.update(convergence_point=point, convergence_arm=arm,
                poll_mode='busy' if arm == 'busy' else 'adaptive', idle_fallback='timer',
                idle_poll_min_ns=10000, idle_poll_max_ns=1000000 if arm in ('tcp', 'timer') else 10000,
                shared_poll_timer=int(arm == 'shared'), callback_batch_writes=0,
                tcp_tx_pool_slots=0, tcp_tx_pool_bytes=0, send_gather_parts=1)
            plan['cases'].append(case)
    for role in ('server', 'client'):
        for key in ('poll_mode', 'idle_fallback', 'idle_poll_min_ns', 'idle_poll_max_ns',
                    'shared_poll_timer', 'callback_batch_writes', 'send_gather_parts'):
            set_flag(plan, role, 'urma_' + key, '{' + key + '}')
    plan.setdefault('urma_requirements', {}).update(poll_mode='{poll_mode}', idle_fallback='{idle_fallback}',
        shared_poll_timer='{shared_poll_timer}', callback_batch_writes='{callback_batch_writes}',
        send_gather_parts='{send_gather_parts}')
    set_flag(plan, 'server', 'observer_records', 0)
    set_flag(plan, 'client', 'tcp_tx_pool_slots', '{tcp_tx_pool_slots}')
    set_flag(plan, 'client', 'tcp_tx_pool_bytes', '{tcp_tx_pool_bytes}')
    if any(plan.get(k) != v for k, v in (('warmup_ms', 2000), ('duration_ms', 15000), ('drain_ms', 5000))):
        raise ValueError('control source requires warmup2000/duration15000/drain5000ms')
    if not 0 < plan.get('timeout_seconds', 0) <= 90:
        raise ValueError('control source timeout_seconds must be explicit and at most90s')
    return plan


def validated_reference(reference, *, source_hashes=None):
    index = load(reference / 'workflow-index.json')
    if index.get('convergence_phase') not in CONTROL_PHASES or index.get('capture_status') != 'completed':
        raise ValueError('reference must be completed convergence control/gather/candidate')
    entries = [e for e in index['plans'] if e['suite'] == 'diagnostic-control']
    if len(entries) != 1:
        raise ValueError('reference requires exactly one control plan')
    _, files = verify_saved_entry(reference, entries[0], index['functional_gate']['binary_requirements'])
    if source_hashes is not None:
        source_hashes.update(files)
        source_hashes['workflow-index.json'] = digest(reference / 'workflow-index.json')
    plan = load(local_path(reference, entries[0]['result_relative']) / 'plan.json')
    if index['convergence_phase'] in ('gather', *CANDIDATE_PHASES):
        functional = [e for e in index['plans'] if e.get('selected') and e['suite'] == 'functional']
        if len(functional) != 1 or functional[0].get('status') != 'completed':
            raise ValueError('reference candidate-specific functional evidence missing')
        _, files = verify_saved_entry(reference, functional[0], index['functional_gate']['binary_requirements'])
        if source_hashes is not None:
            source_hashes.update(files)
        gate_plan = load(local_path(reference, functional[0]['result_relative']) / 'plan.json')
        if (gate_plan.get('repeats') != 1 or
                Counter(canonical(case) for _, case in run.matrix(gate_plan)) != Counter(canonical(case) for case in plan['cases'])):
            raise ValueError('candidate-specific functional coverage differs from control')
        for case in gate_plan['cases']:
            contract = workload_contract(gate_plan, case)
            for role, flag in (('server', 'verify_request'), ('client', 'verify_payload')):
                if flag_values(contract[role]['start']['argv'], flag) not in (['true'], ['1']):
                    raise ValueError('candidate-specific byte verification missing')
    if index['convergence_phase'] in ('reply-retest', 'dispatch-limit'):
        assert_retest_reference_unchanged(index.get('retest_reference'))
        assert_gate_unchanged(index['functional_gate'])
    return plan, index


def byte_verification_plan(plan):
    functional = copy.deepcopy(plan)
    functional.update(repeats=1, warmup_ms=200, duration_ms=500, profile={'mode': 'none'})
    set_flag(functional, 'client', 'verify_payload', 'true')
    set_flag(functional, 'server', 'verify_request', 'true')
    return functional


def candidate_plan(base, *, cpu_candidates=False):
    """Retest the selected small-RPC candidate on a newly validated executable."""
    plan = control_plan(base)
    cases = []
    for case in plan['cases']:
        if case['convergence_arm'] == 'tcp':
            cases.append(dict(case, yield_after_rx=0))
        elif case['convergence_arm'] == 'shared':
            choices = (('gather8', 8, 0), ('gather12', 12, 0), ('gather8-spin8us', 8, 0)) if cpu_candidates else (
                ('gather8', 8, 0), ('gather8-rx-yield', 8, 1))
            cases.extend(dict(case, convergence_arm=arm, send_gather_parts=parts, yield_after_rx=enabled)
                         for arm, parts, enabled in choices)
    if cpu_candidates:
        for case in cases:
            case.update(active_spin_ns=8000 if case['convergence_arm'] == 'gather8-spin8us' else 50000, min_spin_ns=8000)
        for role in ('server', 'client'):
            for name, flag in (('active_spin_ns', 'urma_spin_ns'), ('min_spin_ns', 'urma_min_spin_ns')):
                set_flag(plan, role, flag, '{' + name + '}')
        plan['urma_requirements'].update(active_spin_ns='{active_spin_ns}', min_spin_ns='{min_spin_ns}')
    plan['cases'] = cases
    for role in ('server', 'client'):
        set_flag(plan, role, 'urma_yield_after_rx', '{yield_after_rx}')
    plan['urma_requirements']['yield_after_rx'] = '{yield_after_rx}'
    plan['purpose'] = (('TCP versus SEND gather8/12 plus gather8 fixed8us active window, shared10us and RX-yield off' if cpu_candidates else
                        'TCP versus SEND gather8/shared10us with RX-yield off/on') +
                       '; two loads and three interleaved repeats, not final performance acceptance')
    return plan, byte_verification_plan(plan)



def io_turn_plan(base):
    """Use measured per-load spin choices and vary only owner-turn poll count."""
    plan, _ = candidate_plan(base, cpu_candidates=True)
    cases = []
    for case in plan['cases']:
        selected = 'gather8' if case['convergence_point'] == 'small' else 'gather8-spin8us'
        if case['convergence_arm'] not in ('tcp', selected):
            continue
        baseline = dict(case, polls_per_turn=8, poll_turn_ns=25000)
        cases.append(baseline)
        if case['convergence_arm'] == selected:
            cases.append(dict(baseline, convergence_arm=selected + '-turn1', polls_per_turn=1))
    plan['cases'] = cases
    for role in ('server', 'client'):
        for field in ('polls_per_turn', 'poll_turn_ns'):
            set_flag(plan, role, 'urma_' + field, '{' + field + '}')
    plan['urma_requirements'].update(polls_per_turn='{polls_per_turn}', poll_turn_ns='{poll_turn_ns}')
    plan['purpose'] = ('TCP versus SG8 selected spin cap (small50us/multi8us), 8 versus1 Core progress calls per owner turn; '
                       '64-CQE per-call bound unchanged; byte validation before3 interleaved repeats, no final acceptance')
    return plan, byte_verification_plan(plan)


def selected_turn_plan(base):
    """Retest the measured lower-cost turn1 per load without repeating turn8."""
    plan, _ = io_turn_plan(base)
    plan['cases'] = [c for c in plan['cases']
                     if c['convergence_arm'] == 'tcp' or c['convergence_arm'].endswith('-turn1')]
    plan['purpose'] = ('TCP versus measured SG8 turn1: small50us/multi8us active window; '
                       'byte validation before3 interleaved repeats on new artifact; '
                       'multi throughput tradeoff retained, not final performance acceptance')
    return plan, byte_verification_plan(plan)


def capacity_from_selected(plan):
    """Vary only closed-loop concurrency, with one upfront maximum pool budget.

    Accept the selected policy contract on a saved reference or a newly gated
    artifact. All three points have the same C256 resource envelope; C64 is a
    new resource contract, not a repeat of the smaller-pool parent measurement.
    """
    plan = copy.deepcopy(plan)
    sources = [c for c in plan['cases'] if c.get('convergence_point') == 'multi']
    if (len(sources) != 2 or {c.get('convergence_arm') for c in sources} !=
            {'tcp', 'gather8-spin8us-turn1'} or any(
                (c.get('method'), c.get('payload_bytes'), c.get('connections'), c.get('inflight')) !=
                ('serialize_cpu', 64, 4, 64) for c in sources)):
        raise ValueError('capacity requires the verified64B/C64/K4 TCP and selected SEND pair')
    for case in sources:
        is_urma = case['convergence_arm'] == 'gather8-spin8us-turn1'
        expected = {'transport': 'urma' if is_urma else 'tcp', 'transfer_mode': 'send'}
        if is_urma:
            expected.update(send_gather_parts=8, active_spin_ns=8000, min_spin_ns=8000,
                            polls_per_turn=1, shared_poll_timer=1,
                            idle_poll_min_ns=10000, idle_poll_max_ns=10000,
                            yield_after_rx=0, callback_batch_writes=0)
        if any(case.get(k) != v for k, v in expected.items()):
            raise ValueError('capacity arm label differs from selected SEND transport/policy contract')
        contract = workload_contract(plan, case)
        if flag_values(contract['client']['start']['argv'], 'load_model') != ['closed_loop']:
            raise ValueError('capacity requires explicit closed_loop load')
        admission = flag_values(contract['server']['start']['argv'], 'max_requests')
        if admission and (len(admission) != 1 or not admission[0].isdigit() or int(admission[0]) < 256):
            raise ValueError('capacity requires server max_requests at least256')
    # Pin the benchmark default when omitted, rather than leaving admission an
    # implicit unknown in the newly captured contract. Preserve a larger limit.
    if not admission:
        set_flag(plan, 'server', 'max_requests', 4096)
    cases = []
    resources = {}
    for point, (inflight, connections) in CAPACITY_POINTS.items():
        for source in sources:
            budget = resource_config(64, 256, 'send', source['memory_mode'], source['hugepage_bytes'])
            case = dict(source, **budget)
            case.update(inflight=inflight, connections=connections, convergence_point=point)
            cases.append(case)
            resources[source['convergence_arm']] = budget
            contract = workload_contract(plan, case)
            for name in ('inflight', 'connections'):
                if flag_values(contract['client']['start']['argv'], name) != [str(case[name])]:
                    raise ValueError('capacity argv does not expand ' + name)
            for role in ('server', 'client'):
                for name in ('slot_bytes', 'tx_slots', 'rx_slots', 'max_parts', 'max_writes', 'transfer_mode'):
                    if flag_values(contract[role]['start']['argv'], 'urma_' + name) != [str(case[name])]:
                        raise ValueError('capacity argv does not expand ' + role + ' urma_' + name)
                if flag_values(contract[role]['start']['argv'], 'transport') != [case['transport']]:
                    raise ValueError('capacity argv does not expand ' + role + ' transport')
    plan.update(cases=cases, repeats=3, randomize=False,
        purpose='Fixed K4/placement/threads/polling; C16/64/256 capacity search, not a hardware-limit verdict',
        capacity_contract={
            'inflight_axis': [16, 64, 256], 'connections': 4,
            'pool_budget_inflight': 256, 'resource_budgets_by_arm': resources,
            'scope': 'One upfront C256 pool budget for every point; no runtime resizing. '
                     'C64 pool differs from parent. TCP does not allocate URMA arenas. '
                     'Actual page mode and allocation/copy/stall counters remain validation evidence. '
                     'Three points do not establish a plateau or final baseline by themselves.'})
    return plan, byte_verification_plan(plan)


def capacity_plan(reference):
    plan, index = validated_reference(reference)
    if index['convergence_phase'] != 'selected-turn':
        raise ValueError('capacity requires completed selected-turn reference')
    plan, functional = capacity_from_selected(plan)
    return plan, functional, index['functional_gate']


def dispatch_contract(plan, case):
    """Compare expanded contracts after removing only the requested RPC method.

    A literal or duplicated --method must fail before capture, and method-driven
    changes to placement, payload, executable, environment or resources must not
    masquerade as the dispatch comparison.
    """
    contract = workload_contract(plan, case)
    argv = contract['client']['start']['argv']
    if flag_values(argv, 'method') != [case['method']]:
        raise ValueError('reply-dispatch client argv must expand exactly one method')
    normalized, skip = [], False
    for arg in argv:
        if skip:
            skip = False
        elif arg == '--method':
            normalized.append('--method=<dispatch-method>')
            skip = True
        elif arg.startswith('--method='):
            normalized.append('--method=<dispatch-method>')
        else:
            normalized.append(arg)
    contract['client']['start']['argv'] = normalized
    return contract


def reply_dispatch_from_capacity(parent, point):
    if point not in ('capacity-c64', 'capacity-c256'):
        raise ValueError('reply-dispatch requires explicit point capacity-c64 or capacity-c256')
    plan = copy.deepcopy(parent)
    if (plan.get('repeats') != 3 or plan.get('randomize') or plan.get('matrix') or
            len(plan.get('cases', [])) != 6 or
            {(c.get('convergence_point'), c.get('convergence_arm')) for c in plan['cases']} !=
            {(p, arm) for p in CAPACITY_POINTS for arm in REPLY_DISPATCH_ARMS}):
        raise ValueError('reply-dispatch requires the complete six-condition capacity contract')
    sources = {c['convergence_arm']: c for c in plan['cases'] if c['convergence_point'] == point}
    cases = []
    for method in ('serialize_cpu', 'serialize_evb'):
        for arm in REPLY_DISPATCH_ARMS:
            source = sources[arm]
            if (source.get('method'), source.get('payload_bytes'), source.get('connections'),
                    source.get('inflight'), source.get('transport'), source.get('transfer_mode')) != (
                    'serialize_cpu', 64, 4, CAPACITY_POINTS[point][0],
                    'tcp' if arm == 'tcp' else 'urma', 'send'):
                raise ValueError('reply-dispatch requires the saved64B/K4 serialize_cpu TCP/URMA SEND pair')
            if measurement_signature({'effective_plan': plan, 'parameters': source})['layer'] != 'baseline':
                raise ValueError('reply-dispatch reference must be uninstrumented control')
            case = dict(source, method=method, convergence_arm=arm + ('-evb' if method == 'serialize_evb' else ''))
            if dispatch_contract(plan, case) != dispatch_contract(plan, source):
                raise ValueError('reply-dispatch changed workload beyond the RPC method')
            cases.append(case)
    plan.update(cases=cases, repeats=3, randomize=False,
        purpose='Same-binary CPU-worker versus EVB serialize dispatch, TCP/URMA interleaved per method; not pure queue-delay attribution',
        reply_dispatch_contract={
            'point': point, 'methods': ['serialize_cpu', 'serialize_evb'],
            'base_arms': list(REPLY_DISPATCH_ARMS),
            'scope': 'Same fillSerialized workload with different generated method dispatch. '
                     'Includes scheduling, batching and IO-thread contention changes; '
                     'the difference is not exclusively CPU-worker queue or reply handoff time.'})
    return plan, byte_verification_plan(plan)


def reply_dispatch_plan(reference, point):
    plan, index = validated_reference(reference)
    if index['convergence_phase'] != 'capacity':
        raise ValueError('reply-dispatch requires completed capacity reference')
    if any(e.get('status') != 'completed' or e.get('analysis_status') != 'completed'
           for e in index['plans'] if e.get('selected')):
        raise ValueError('reply-dispatch capacity reference entries must be completed and analyzed')
    plan, functional = reply_dispatch_from_capacity(plan, point)
    return plan, functional, index['functional_gate']


def assert_retest_reference_unchanged(reference):
    if (not isinstance(reference, dict) or reference.get('phase') not in ('reply-dispatch', 'reply-retest')
            or reference.get('point') != 'capacity-c64' or not reference.get('source_sha256')
            or reference.get('binary_requirements') != reference.get('functional_gate', {}).get('binary_requirements')):
        raise ValueError('reply-retest saved reference identity/evidence missing')
    assert_gate_unchanged(reference['functional_gate'])
    root = Path(reference['root'])
    if any(digest(local_path(root, path)) != sha for path, sha in reference['source_sha256'].items()):
        raise ValueError('reply-retest reference evidence changed after preparation')


def reply_retest_plan(reference, gate_root, point):
    if point != 'capacity-c64':
        raise ValueError('reply-retest requires explicit point capacity-c64')
    files = {}
    # Original runs must be checked using their original gate, never the new SHA.
    plan, index = validated_reference(reference, source_hashes=files)
    if index['convergence_phase'] not in ('reply-dispatch', 'reply-retest'):
        raise ValueError('reply-retest requires completed reply-dispatch or reply-retest reference')
    if (len(index['plans']) != 2 or
            [e.get('suite') for e in index['plans']] != ['functional', 'diagnostic-control'] or
            any(e.get('selected') is not True for e in index['plans'])):
        raise ValueError('reply-retest reference requires exactly the selected byte/control plans')
    if any(e.get('status') != 'completed' or e.get('analysis_status') != 'completed'
           for e in index['plans'] if e.get('selected')):
        raise ValueError('reply-retest reference entries must be completed and analyzed')
    old_gate = index['functional_gate']
    assert_gate_unchanged(old_gate)
    expected = [(arm + ('-evb' if method == 'serialize_evb' else ''), method, transport)
                for method in ('serialize_cpu', 'serialize_evb')
                for arm, transport in zip(REPLY_DISPATCH_ARMS, ('tcp', 'urma'))]
    cases = plan.get('cases', [])
    if (plan.get('repeats') != 3 or plan.get('randomize') or plan.get('matrix') or len(cases) != 4
            or plan.get('reply_dispatch_contract', {}).get('point') != point
            or [(c.get('convergence_arm'), c.get('method'), c.get('transport')) for c in cases] != expected
            or any((c.get('convergence_point'), c.get('payload_bytes'), c.get('connections'),
                    c.get('inflight'), c.get('transfer_mode')) != (point, 64, 4, 64, 'send') for c in cases)):
        raise ValueError('reply-retest requires the saved four-condition C64 CPU/EVB contract')
    for position, case in enumerate(cases):
        if measurement_signature({'effective_plan': plan, 'parameters': case})['layer'] != 'baseline':
            raise ValueError('reply-retest reference must be uninstrumented control')
        if dispatch_contract(plan, case) != dispatch_contract(plan, cases[position % 2]):
            raise ValueError('reply-retest CPU/EVB workload differs beyond RPC method')
    gate = functional_gate(gate_root)
    assert_gate_unchanged(gate)
    # Preserve executable argv and declared capture paths; a new gate at another
    # install location cannot authorize launching the old path implicitly.
    for case in cases:
        variables = {**plan.get('variables', {}), **case, 'run_id': 'identity-check',
                     'repeat_index': 0, 'artifact_dir': '/identity-check',
                     **{k: plan.get(k) for k in ('warmup_ms', 'duration_ms', 'drain_ms')}}
        for role in ('server', 'client'):
            endpoint = plan[role]
            declared = run.expand(endpoint.get('binaries', [endpoint['argv'][0]]), variables)
            if (endpoint_executable(plan, case, role) not in gate['binary_requirements'][role]
                    or not set(gate['binary_requirements'][role]).issubset(declared)):
                raise ValueError('reply-retest new gate does not cover unchanged executable/capture paths: ' + role)
    snapshot = {'root': str(reference), 'phase': index['convergence_phase'], 'point': point,
                'binary_requirements': copy.deepcopy(old_gate['binary_requirements']),
                'functional_gate': copy.deepcopy(old_gate), 'source_sha256': files,
                'scope': 'Original four byte checks and twelve controls verified with original executable SHA256.'}
    assert_retest_reference_unchanged(snapshot)
    plan = copy.deepcopy(plan)
    plan['purpose'] = 'Retest saved C64 CPU/EVB TCP/URMA conditions on newly gated executables; no cross-version single-cause speedup claim'
    plan['retest_contract'] = {'point': point, 'reference_control': str(reference),
        'reference_binary_requirements': copy.deepcopy(old_gate['binary_requirements']),
        'new_binary_requirements': copy.deepcopy(gate['binary_requirements']),
        'binary_identity_changed': old_gate['binary_requirements'] != gate['binary_requirements'],
        'scope': 'Workload/resources/placement retained; executable identity may change. '
                 'Cross-version differences are trends, not isolated causality or baseline acceptance.'}
    return plan, byte_verification_plan(plan), gate, snapshot



def dispatch_limit_from_retest(parent):
    """One last measured scheduling candidate; fixed CPU/EVB C64 scope.

    All five cases use the same newly gated executable. Only the candidate
    server changes16 ->1; client and all other resources remain unchanged.
    """
    plan = copy.deepcopy(parent)
    if (len(plan.get('cases', [])) != 4 or plan.get('repeats') != 3 or
            any((c.get('convergence_point'), c.get('payload_bytes'), c.get('inflight'),
                 c.get('connections')) != ('capacity-c64', 64, 64, 4) for c in plan['cases'])):
        raise ValueError('dispatch-limit requires four validated C64 CPU/EVB reference conditions')
    for case in plan['cases']:
        case.update(server_shared_timer_dispatch_limit=16, client_shared_timer_dispatch_limit=16)
    matches = [c for c in plan['cases'] if c.get('convergence_arm') == 'gather8-spin8us-turn1-evb']
    if len(matches) != 1 or matches[0].get('shared_poll_timer') != 1:
        raise ValueError('dispatch-limit requires the saved shared-timer EVB arm')
    plan['cases'].append(dict(matches[0], convergence_arm='gather8-spin8us-turn1-evb-dispatch1',
                              server_shared_timer_dispatch_limit=1))
    for role in ('server', 'client'):
        set_flag(plan, role, 'urma_shared_timer_dispatch_limit', '{' + role + '_shared_timer_dispatch_limit}')
    plan['urma_requirements']['shared_timer_dispatch_limit_by_role'] = {
        role: '{' + role + '_shared_timer_dispatch_limit}' for role in ('server', 'client')}
    # Assert expanded contracts differ only in the server's intended flag.
    before, after = (workload_contract(plan, c) for c in (plan['cases'][-2], plan['cases'][-1]))
    argv = after['server']['start']['argv']
    argv[:] = ['--urma_shared_timer_dispatch_limit=16' if a == '--urma_shared_timer_dispatch_limit=1' else a for a in argv]
    if before != after:
        raise ValueError('dispatch-limit altered workload beyond server owner budget')
    plan['purpose'] = ('Final bounded server shared-timer16/1 comparison; candidate applies only to EVB64B/C64/K4. '
                       'Five byte checks and15 interleaved controls; freeze measured known-defect fallback if no qualified gain.')
    plan['dispatch_limit_contract'] = dict(server_limits=[16, 1], client_limit=16,
        candidate_arm='gather8-spin8us-turn1-evb-dispatch1', candidate_method='serialize_evb',
        additional_candidates_allowed=0, scope='One causal candidate; no CQ, spin, gather, wire or client policy changes')
    return plan, byte_verification_plan(plan)


def dispatch_limit_plan(reference, gate_root, point):
    plan, _, gate, snapshot = reply_retest_plan(reference, gate_root, point)
    plan, functional = dispatch_limit_from_retest(plan)
    return plan, functional, gate, snapshot


def gather_plan(reference, arms):
    if arms is None or len(arms) != 1 or arms[0] not in ('timer', 'fixed', 'shared', 'busy'):
        raise ValueError('gather requires one explicit existing URMA policy arm')
    plan, index = validated_reference(reference)
    if index['convergence_phase'] != 'control':
        raise ValueError('gather starts from the five-arm control reference')
    source = [c for c in plan['cases'] if c['convergence_arm'] == arms[0]]
    if {c['convergence_point'] for c in source} != set(POINTS) or len(source) != 2:
        raise ValueError('gather requires both small nonregression and multi batching points')
    plan['cases'] = [dict(c, convergence_arm='gather' + str(parts), send_gather_parts=parts)
                     for c in source for parts in (1, 8)]
    plan.update(repeats=3, randomize=False)
    for role in ('server', 'client'):
        set_flag(plan, role, 'urma_send_gather_parts', '{send_gather_parts}')
    plan['urma_requirements']['send_gather_parts'] = '{send_gather_parts}'
    return plan, byte_verification_plan(plan), index['functional_gate']


def gather_parent_contract(plan, case):
    contract = workload_contract(plan, case)
    # gather_plan's set_flag moves this one option to the argv tail. Its position
    # is immaterial, but duplicates, value changes and every other argv change
    # still reject the cross-reference comparison.
    for role in ('server', 'client'):
        argv = contract[role]['start']['argv']
        options = [arg for arg in argv if arg.startswith('--urma_send_gather_parts=')]
        if len(options) != 1 or len(flag_values(argv, 'urma_send_gather_parts')) != 1:
            raise ValueError('cross-reference requires one explicit gather option')
        contract[role]['start']['argv'] = [arg for arg in argv if arg != options[0]] + options
    return contract


def profile_plan(reference, phase, point, arms, record_frequency=None):
    if record_frequency is not None and (phase != 'perf-record' or
            type(record_frequency) is not int or not 1 <= record_frequency <= 999):
        raise ValueError('record_frequency requires perf-record and an integer in1..999')
    if point not in PROFILE_POINTS or not arms or len(arms) != 2 or len(set(arms)) != 2 or set(arms) - set(PROFILE_ARMS):
        raise ValueError('diagnostics require exactly one point and two distinct explicit arms')
    plan, index = validated_reference(reference)
    selected = [c for c in plan['cases'] if c.get('convergence_point') == point and c.get('convergence_arm') in arms]
    reference_paths = {c['convergence_arm']: str(reference) for c in selected}
    if index['convergence_phase'] == 'gather' and 'tcp' in arms:
        # Gather only contains URMA. Borrow TCP from its saved, verified parent
        # control; never accept an arbitrary second plan or an edited top-level plan.
        source = Path(index['reference_control']).resolve()
        source_plan, source_index = validated_reference(source)
        if (source_index['convergence_phase'] != 'control' or
                source_index['functional_gate']['binary_requirements'] != index['functional_gate']['binary_requirements']):
            raise ValueError('gather parent must be a same-binary convergence control')
        assert_gate_unchanged(source_index['functional_gate'])
        tcp = [c for c in source_plan['cases'] if c.get('convergence_point') == point and c.get('convergence_arm') == 'tcp']
        if len(tcp) != 1:
            raise ValueError('verified gather parent does not contain the requested TCP point')
        case = tcp[0]
        if (gather_parent_contract(plan, case) != gather_parent_contract(source_plan, case) or
                measurement_signature({'effective_plan': plan, 'parameters': case}) !=
                measurement_signature({'effective_plan': source_plan, 'parameters': case})):
            raise ValueError('gather and parent TCP workload/measurement contracts differ')
        selected.append(copy.deepcopy(case))
        reference_paths['tcp'] = str(source)
    plan['cases'] = sorted(selected, key=lambda c: arms.index(c['convergence_arm']))
    if len(plan['cases']) != 2:
        raise ValueError('reference does not contain exactly the requested two conditions')
    plan['comparison_references'] = reference_paths
    original = copy.deepcopy(plan)
    plan.update(repeats=1, randomize=False)
    if phase == 'app':
        set_flag(plan, 'server', 'enable_observer', 'true')
        for flag in ('sample_every', 'profile_every', 'scheduler_sample_every'):
            set_flag(plan, 'server', flag, 1000)
        set_flag(plan, 'server', 'profile_contexts', 4096)
        set_flag(plan, 'server', 'profile_records', 200000)
        set_flag(plan, 'server', 'observer_records', 200000 if point in CAPACITY_POINTS else 4096)
        set_flag(plan, 'client', 'sample_every', 1000)
        set_flag(plan, 'client', 'max_samples', 200000)
    else:
        plan['profile'] = dict(mode='perf-record', roles=['server', 'client'], duration_seconds=10,
            frequency=99 if record_frequency is None else record_frequency,
            call_graph='dwarf,8192', decode=True, per_thread=True, detail='summary',
            inline=False, decode_timeout_seconds=60)
    for case in plan['cases']:
        if workload_contract(plan, case) != workload_contract(original, case):
            raise ValueError('profile changed workload contract')
        if measurement_signature({'effective_plan': plan, 'parameters': case})['layer'] != phase:
            raise ValueError('profile layer differs from requested phase')
    return plan, index['functional_gate']


def prepare(source, output, phase, gate_root=None, reference=None, point=None, arms=None, record_frequency=None):
    if record_frequency is not None and (phase != 'perf-record' or
            type(record_frequency) is not int or not 1 <= record_frequency <= 999):
        raise ValueError('record_frequency requires perf-record and an integer in1..999')
    functional, retest_reference = None, None
    if phase in ('reply-retest', 'dispatch-limit'):
        if reference is None or gate_root is None or source is not None or arms:
            raise ValueError('reply-retest requires reference-control, gate-workflow and explicit C64 point; no source/arms')
        reference = Path(reference).resolve()
        builder = dispatch_limit_plan if phase == 'dispatch-limit' else reply_retest_plan
        plan, functional, gate, retest_reference = builder(reference, gate_root, point)
    elif phase == 'reply-dispatch':
        if reference is None or source is not None or gate_root is not None or arms:
            raise ValueError('reply-dispatch requires only reference-control and explicit capacity point; no source/gate/arms')
        reference = Path(reference).resolve()
        plan, functional, gate = reply_dispatch_plan(reference, point)
        assert_gate_unchanged(gate)
    elif phase == 'capacity':
        if point is not None or arms:
            raise ValueError('capacity uses fixed three points and two arms')
        if reference is not None and source is None and gate_root is None:
            reference = Path(reference).resolve()
            plan, functional, gate = capacity_plan(reference)
        elif reference is None and source is not None and gate_root is not None:
            gate = functional_gate(gate_root)
            selected, _ = selected_turn_plan(load(source))
            plan, functional = capacity_from_selected(selected)
        else:
            raise ValueError('capacity requires either reference-control or source plus gate-workflow')
        assert_gate_unchanged(gate)
    elif phase in ('control', *CANDIDATE_PHASES):
        if gate_root is None or source is None or reference is not None or point is not None or arms:
            raise ValueError('control/candidate requires source plan and functional gate, no profile selection')
        gate = functional_gate(gate_root)
        if phase == 'selected-turn':
            plan, functional = selected_turn_plan(load(source))
        elif phase == 'io-turn':
            plan, functional = io_turn_plan(load(source))
        elif phase in CANDIDATE_PHASES:
            plan, functional = candidate_plan(load(source), cpu_candidates=phase == 'cpu-candidates')
        else:
            plan = control_plan(load(source))
    elif phase == 'gather':
        if reference is None or source is not None or gate_root is not None or point is not None:
            raise ValueError('gather requires reference-control and one policy arm, always both points')
        reference = Path(reference).resolve()
        plan, functional, gate = gather_plan(reference, arms)
        assert_gate_unchanged(gate)
    else:
        if reference is None or source is not None or gate_root is not None:
            raise ValueError('diagnostics require reference-control, not a replacement source/gate')
        reference = Path(reference).resolve()
        plan, gate = profile_plan(reference, phase, point, arms, record_frequency)
        assert_gate_unchanged(gate)
    plan['binary_requirements'] = gate['binary_requirements']
    for host in plan['hosts'].values():
        host['artifact_root'] = str(Path(host['artifact_root']) / ('convergence-' + uuid.uuid4().hex))
    run.validate_plan(plan)
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    persist(output / 'plan.json', plan)
    suite = 'diagnostic-control' if phase in CONTROL_PHASES else phase
    entry = dict(id='convergence-' + suite, suite=suite, selected=True, status='not_executed',
        plan_relative='plan.json', result_relative='results/convergence-' + suite,
        process_pair_runs=len(run.matrix(plan)), analysis_status='not_executed')
    entries = [entry]
    if functional is not None:
        functional_name = phase + '-functional'
        functional['binary_requirements'] = gate['binary_requirements']
        for host in functional['hosts'].values():
            host['artifact_root'] = str(Path(host['artifact_root']) / (phase + '-gate-' + uuid.uuid4().hex))
        run.validate_plan(functional)
        persist(output / (functional_name + '.json'), functional)
        entries.insert(0, dict(id='convergence-' + functional_name, suite='functional', selected=True,
            status='not_executed', plan_relative=functional_name + '.json',
            result_relative='results/convergence-' + functional_name, process_pair_runs=len(run.matrix(functional)),
            analysis_status='not_executed', scope=({'candidate': 'explicit TCP/gather8/gather8-rx-yield',
                    'cpu-candidates': 'explicit TCP/gather8/gather12/gather8-spin8us',
                    'io-turn': 'explicit TCP/selected SG8 spin with8/1 polls per owner turn',
                    'selected-turn': 'explicit TCP/selected SG8 spin with1 progress call per owner turn',
                    'capacity': 'explicit TCP/selected SG8 fixed C256 resource budget at C16/64/256 K4',
                    'reply-dispatch': 'explicit saved TCP/URMA serialize_cpu/serialize_evb at one capacity point',
                    'reply-retest': 'newly gated executable, unchanged saved C64 TCP/URMA CPU/EVB conditions',
                    'dispatch-limit': 'newly gated executable, C64 CPU/EVB control plus server-only EVB shared dispatch limit1'}.get(phase, 'explicit gather1/8')) +
                ' byte verification on every selected point'))
    index = dict(schema_version=1, convergence_phase=phase, capture_status='not_executed',
        performance_acceptance='pending_review_of_business_cost_tails_and_mechanism_evidence',
        functional_gate=gate, source_plan=str(Path(source).resolve()) if source else None,
        source_plan_sha256=digest(source) if source else None,
        reference_control=str(reference) if reference else None, plans=entries,
        workload_seconds_lower_bound=len(run.matrix(plan)) * (plan['warmup_ms'] + plan['duration_ms']) / 1000 +
            (len(run.matrix(functional)) * (functional['warmup_ms'] + functional['duration_ms']) / 1000 if functional else 0),
        ordering='repeat outer loop; selected arms interleaved inside each point in every repeat',
        scope='Same executable hashes, source placement/thread budgets; busy actual CPU consumption is measured, not assumed equal. SDK-independent. Not final all-load acceptance.')
    if retest_reference is not None:
        index['retest_reference'] = retest_reference
        index['scope'] = ('New functional gate SHA256 applies to every new pair; original reference remains verified '
                          'under its old SHA256. Unchanged workload/resources/placement; cross-version changes '
                          'are not single-cause speedup proof or final all-load acceptance.')
    if phase == 'dispatch-limit':
        index['scope'] = plan['purpose'] + ' Original AA artifact remains the immutable fallback.'
    persist(output / 'workflow-index.json', index)
    emit('convergence_prepared', phase=phase, output=str(output), runs=sum(e['process_pair_runs'] for e in entries),
         workload_seconds_lower_bound=index['workload_seconds_lower_bound'],
         binary_requirements=gate['binary_requirements'], performance_acceptance=index['performance_acceptance'],
         **({'reference_binary_requirements': retest_reference['binary_requirements'],
             'comparison_scope': index['scope']} if retest_reference is not None else {}))
    return plan, index


def bounded_command(argv, timeout, log):
    with Path(log).open('w') as stream:
        process = subprocess.Popen(argv, stdout=stream, stderr=subprocess.STDOUT)
        deadline, started = time.monotonic() + timeout, time.monotonic()
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('phase command exceeded remaining wall budget')
                try:
                    return process.wait(timeout=min(15, remaining))
                except subprocess.TimeoutExpired:
                    emit('convergence_progress', command=next((Path(a).name for a in argv[1:] if a.endswith('.py')), Path(argv[0]).name),
                         elapsed_seconds=round(time.monotonic() - started, 1), log=str(log))
        except BaseException as error:
            cleanup = cleanup_owned_runner(process)
            emit('convergence_cleanup', **cleanup)
            error.owned_runner_cleanup = cleanup
            raise


def print_results(output, max_bytes=65536, max_pages=2, start_condition=0, profile_offset=0,
                  sections=None, cpu_offset=0):
    """Bounded read-only pages. Missing pages retain cursors, never run workloads."""
    output = Path(output).resolve()
    index = load(output / 'workflow-index.json')
    phase = index['convergence_phase']
    suite = 'diagnostic-control' if phase in CONTROL_PHASES else phase
    available = ['metrics'] + (['profile'] if phase == 'perf-record' else []) + (
        ['cpu'] if phase in CANDIDATE_PHASES else [])
    selected = available if sections is None else sections
    if not selected or len(set(selected)) != len(selected) or set(selected) - set(available):
        raise ValueError('print-section is unavailable for this workflow phase')
    ends, summaries, actions = [], [], []
    active_section, page_detail_omissions = None, Counter()
    def capture(line):
        print(line)
        value = json.loads(line)
        # Top/thread limits are recorded on detail rows, not profile_end.
        # Count only rows emitted in this page; never re-sum prior trailers.
        if active_section == 'profile':
            if value.get('event') == 'profile_thread_selection':
                page_detail_omissions['profile_omitted_tids'] += value.get('omitted_tids', 0)
            elif value.get('event') == 'perf_thread' and value.get('report') in ('self', 'children'):
                page_detail_omissions['profile_omitted_' + value['report'] + '_symbol_rows'] += value.get('omitted_symbols', 0)
        if value.get('event') in ('baseline_end', 'profile_end', 'end'):
            ends.append(value)
    for section in selected:
        active_section = section
        cursor = {'metrics': start_condition, 'profile': profile_offset, 'cpu': cpu_offset}[section]
        budget = min(max_bytes, 32768) if section == 'cpu' and sections is None else max_bytes
        if section == 'cpu':
            emit('convergence_cpu_section', workflow=str(output), max_bytes_per_page=budget,
                 max_pages=max_pages, scope='saved client/server process evidence; no new collection')
        complete, end, errors, omissions, printed_pages = False, {}, 0, Counter(), 0
        for _ in range(max_pages):
            page_detail_omissions.clear()
            before = len(ends)
            try:
                if section == 'metrics':
                    print_metrics(output, budget, suite=suite, start_condition=cursor, output=capture)
                elif section == 'profile':
                    result_dir = local_path(output, index['plans'][0]['result_relative'])
                    print_profile(result_dir, 'perf-record', offset=cursor, limit=1,
                        max_bytes=budget, top=8, thread_limit=4, symbol_chars=160, compact=True, output=capture)
                else:
                    print_system(output, section='cpu', offset=cursor, limit=100,
                                 max_bytes=budget, output=capture)
                if len(ends) == before:
                    raise ValueError('printer returned without a page trailer')
                end = ends[-1]
            except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
                end = {'error_count': 1, 'stop_reason': 'printer_failed', 'next_offset': None}
                emit('convergence_section_error', section=section,
                     error=type(error).__name__ + ': ' + str(error)[:500])
            printed_pages += 1
            errors += (end.get('population_error_count', end.get('error_count', 0)) if section == 'metrics'
                       else max(end.get('error_count', 0), end.get('read_errors', 0)))
            omissions.update(end.get('omissions', {}))
            omissions.update(page_detail_omissions)
            next_cursor = end.get('next_condition' if section == 'metrics' else 'next_offset')
            if next_cursor is None:
                complete = not errors and (bool(end.get('complete')) if section == 'metrics' else
                    end.get('status') == 'page_complete' if section == 'profile' else not end.get('stop_reason'))
                break
            if errors or next_cursor <= cursor:
                break
            if printed_pages < max_pages:
                cursor = next_cursor
        summary = {'section': section, 'summary_complete': complete, 'pages': printed_pages,
                   'evidence_errors': errors, 'detail_omissions': dict(omissions),
                   'cursor': next_cursor, 'last_page_start': cursor,
                   'stop_reason': end.get('stop_reason')}
        summaries.append(summary)
        if not complete:
            if errors or next_cursor is None:
                actions.append(diagnostic_action(output, section + ' 原件缺失或打印失败；先核对文件，不重跑成功负载。'))
            else:
                retry_budget = min(1048576, max(65536, budget * 2)) if next_cursor <= cursor else budget
                if next_cursor <= cursor and retry_budget == budget:
                    actions.append(diagnostic_action(output, section + ' 单个完整条件超过1MiB输出上限；不能通过原样重跑或跳过游标解决。'))
                else:
                    flag = {'metrics': '--start-condition', 'profile': '--profile-offset', 'cpu': '--cpu-offset'}[section]
                    actions.append(command_action('continue_' + section,
                        [sys.executable, '-B', HERE / 'convergence_workflow.py', '--print-existing', output,
                         '--print-section', section, flag, next_cursor, '--max-bytes', retry_budget,
                         '--max-pages', max_pages], 'read_only_print',
                        section + ' 尚有未打印内容；只续印该部分，保留其他已完成输出。'))
    complete = all(s['summary_complete'] for s in summaries)
    # Compact profile tables deliberately retain Top rows. Completion concerns
    # selected pages, not full call trees, all raw spans or causal attribution.
    notes = ['摘要、原件采集、全部明细和性能验收是四个不同状态；此工具不自动发起补采。',
             '缺文件或证据错误先检查原件及制品身份；没有可靠合同就不生成重采命令。']
    if phase == 'perf-record':
        notes.append('profile默认仅Top8/每端4线程；完整self汇总不等于全部调用树已打印。')
        notes.append('profile省略计数仅覆盖本次打印页：TID按run/role相加；self和children符号行分别统计，仅包括已选线程，不能当唯一函数数或相加解释CPU。明细裁剪不要求重采或重复打印全文。')
    if phase == 'app' and complete:
        actions.append(command_action('print_saved_app_details',
            [sys.executable, '-B', HERE / 'convergence_supplement.py', output.parent,
             '--app-directory', output, '--section', 'app', '--section', 'app-threads',
             '--section', 'app-cpu', '--thread-limit', 4], 'read_only_print',
            '需要阶段、线程和CPU证据时，补印本次已采集原件；不再执行app。'))
    guidance = build_guidance('selected convergence report sections', index.get('capture_status', 'unknown'),
                             summaries, actions, notes)
    emit('convergence_print_end', status='complete' if complete else 'incomplete',
        phase=phase, metric_pages=sum(e['event'] == 'baseline_end' for e in ends),
        profile_pages=sum(e['event'] == 'profile_end' for e in ends),
        cpu_pages=sum(e['event'] == 'end' for e in ends),
        next_condition=next((e.get('next_condition') for e in reversed(ends) if e['event'] == 'baseline_end'), None),
        next_offset=next((e.get('next_offset') for e in reversed(ends) if e['event'] == 'profile_end'), None),
        next_cpu_offset=next((e.get('next_offset') for e in reversed(ends) if e['event'] == 'end'), None),
        guidance=guidance, selected_sections=selected,
        performance_acceptance=index['performance_acceptance'], scope='read-only printing; final page is not performance acceptance')
    human_guidance(guidance)
    return 0 if complete else 2


def execute(output, plan, index, wall_budget=7200, max_bytes=65536, command_runner=bounded_command, max_pages=2,
            *, _reuse_validated_entries=()):
    if active_runners(HERE):
        raise ValueError('owned runner active; wait before convergence')
    assert_gate_unchanged(index['functional_gate'])
    if index.get('convergence_phase') in ('reply-retest', 'dispatch-limit'):
        assert_retest_reference_unchanged(index.get('retest_reference'))
    if not isinstance(index.get('plans'), list) or not index['plans']:
        raise ValueError('convergence requires a nonempty plan list')
    if _reuse_validated_entries:
        if (index.get('convergence_phase') != 'dispatch-limit' or
                tuple(_reuse_validated_entries) != (index['plans'][0]['id'],)):
            raise ValueError('only repaired dispatch byte evidence can be reused')
        # The specialized recovery verifies the archived failure, new analysis,
        # immutable raw tree and absence of any prior control execution.
        import dispatch_recovery
        dispatch_recovery.verify_repaired(output, index, require_pending=True)
    deadline = time.monotonic() + wall_budget
    try:
        index['capture_status'] = 'running'
        for entry in index['plans']:
            if entry['id'] in _reuse_validated_entries:
                emit('convergence_plan_reused', plan=entry['id'], process_pair_runs=entry['process_pair_runs'],
                     status='validated_saved_raw_evidence', capture_repeated=False)
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('capture consumed phase wall budget')
            entry['status'] = 'running'
            persist(output / 'workflow-index.json', index)
            result_dir = output / entry['result_relative']
            entry['runner_returncode'] = command_runner([sys.executable, '-B', str(HERE / 'run.py'),
                str(output / entry['plan_relative']), '--output', str(result_dir)],
                remaining, output / (entry['id'] + '-runner.log'))
            entry['status'] = 'completed' if entry['runner_returncode'] == 0 else 'failed'
            persist(output / 'workflow-index.json', index)
            if not (result_dir / 'plan.json').is_file():
                raise ValueError('runner did not save execution evidence')
            (output / 'analysis').mkdir(exist_ok=True)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('capture consumed phase wall budget; analyze saved evidence separately')
            entry['analyzer_returncode'] = command_runner([sys.executable, '-B', str(HERE / 'analyze.py'),
                str(result_dir), '--output', str(output / 'analysis' / (entry['id'] + '.json'))],
                remaining, output / (entry['id'] + '-analyzer.log'))
            entry['analysis_status'] = 'completed' if entry['analyzer_returncode'] == 0 else 'failed'
            if entry['status'] != 'completed' or entry['analysis_status'] != 'completed':
                raise ValueError('runner or analysis failed; later phases not started')
            verify_saved_entry(output, entry, plan['binary_requirements'])
            persist(output / 'workflow-index.json', index)
            emit('convergence_plan_end', plan=entry['id'], suite=entry['suite'],
                 status='validated', process_pair_runs=entry['process_pair_runs'],
                 scope='saved completed runs, contracts, observed features and executable hashes; not performance acceptance')
        index['capture_status'] = 'completed'
    except BaseException as error:
        cleanup = getattr(error, 'owned_runner_cleanup', None)
        index['capture_status'] = 'possibly_active' if cleanup and cleanup.get('status') == 'possibly_active' else 'interrupted_or_failed'
        if cleanup:
            index['runner_cleanup'] = cleanup
        entry['status'] = 'interrupted_or_failed'
        entry['error'] = type(error).__name__ + ': ' + str(error)[:300]
        for later in index['plans']:
            if later['status'] == 'not_executed':
                later['status'] = 'blocked'
        persist(output / 'workflow-index.json', index)
        logs = []
        for suffix in ('runner', 'analyzer'):
            log = output / (entry['id'] + '-' + suffix + '.log')
            if log.is_file():
                with log.open('rb') as stream:
                    size = log.stat().st_size
                    stream.seek(max(0, size - 4096))
                    tail = stream.read(4096).decode(errors='replace')
                logs.append({'source': str(log), 'file_bytes': size,
                             'omitted_prefix_bytes': max(0, size - 4096), 'tail': tail})
        emit('convergence_failure', error=entry['error'], capture_status=index['capture_status'], logs=logs)
        if isinstance(error, (KeyboardInterrupt, SystemExit)):
            raise
    persist(output / 'workflow-index.json', index)
    report_code = print_results(output, max_bytes, max_pages)
    index['reporting_status'] = 'complete' if report_code == 0 else 'incomplete'
    persist(output / 'workflow-index.json', index)
    emit('convergence_end', capture_status=index['capture_status'], reporting_status=index['reporting_status'],
        performance_acceptance=index['performance_acceptance'], workflow=str(output))
    return 0 if index['capture_status'] == 'completed' and report_code == 0 else 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('control_plan', type=Path, nargs='?')
    parser.add_argument('--phase', choices=PHASES, default='control')
    parser.add_argument('--gate-workflow', type=Path)
    parser.add_argument('--reference-control', type=Path)
    parser.add_argument('--point', choices=tuple(PROFILE_POINTS))
    parser.add_argument('--arm', choices=PROFILE_ARMS, action='append')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--print-existing', type=Path)
    parser.add_argument('--start-condition', type=int, default=0)
    parser.add_argument('--profile-offset', type=int, default=0)
    parser.add_argument('--cpu-offset', type=int, default=0)
    parser.add_argument('--print-section', choices=('metrics', 'profile', 'cpu'), action='append',
                        help='print-existing only: continue selected sections without repeating other sections')
    parser.add_argument('--record-frequency', type=int,
                        help='perf-record only: explicit samples/second1..999; default99; separate from control/app')
    parser.add_argument('--max-bytes', type=int, default=65536)
    parser.add_argument('--max-pages', type=int, default=2)
    parser.add_argument('--wall-budget-seconds', type=float, default=7200,
                        help='runner+analysis wall budget; owned-child cleanup allows30s more, printing excluded')
    args = parser.parse_args(argv)
    try:
        if not (4096 <= args.max_bytes <= 1048576 and 1 <= args.max_pages <= 4
                and args.start_condition >= 0 and args.profile_offset >= 0 and args.cpu_offset >= 0
                and 30 <= args.wall_budget_seconds <= 14400):
            raise ValueError('invalid page limits/cursors or wall budget30..14400s')
        if args.print_existing:
            if args.execute or args.output or args.control_plan or args.gate_workflow or args.reference_control or args.record_frequency is not None:
                raise ValueError('print-existing is read-only and cannot prepare or execute')
            return print_results(args.print_existing, args.max_bytes, args.max_pages,
                                 args.start_condition, args.profile_offset, args.print_section, args.cpu_offset)
        if args.print_section or args.cpu_offset:
            raise ValueError('print-section/cpu-offset require read-only print-existing')
        if args.output is None:
            raise ValueError('output directory required')
        plan, index = prepare(args.control_plan, args.output, args.phase,
            args.gate_workflow, args.reference_control, args.point, args.arm, args.record_frequency)
        return execute(args.output.resolve(), plan, index, args.wall_budget_seconds,
                       args.max_bytes, max_pages=args.max_pages) if args.execute else 0
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as error:
        directory = args.print_existing or args.output
        recovery_actions = [diagnostic_action(directory,
            '先检查已有目录和结果；不能因为打印失败重新执行成功负载。')] if directory else []
        capture_status = 'unknown'
        if args.output:
            try:
                existing = load(args.output / 'workflow-index.json')
                capture_status = existing.get('capture_status', 'unknown')
                if capture_status == 'completed' and existing.get('convergence_phase') in PHASES:
                    recovery_actions = [command_action('print_existing_completed_workflow',
                        [sys.executable, '-B', HERE / 'convergence_workflow.py', '--print-existing',
                         args.output.resolve(), '--max-bytes', args.max_bytes, '--max-pages', args.max_pages],
                        'read_only_print', '该目录已有完成记录，只读打印已有结果；不要重新--execute或删除目录。')]
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                pass
        guidance = build_guidance('convergence command failed', capture_status,
            [{'section': 'command', 'summary_complete': False, 'evidence_errors': 1}],
            recovery_actions,
            ['命令失败不等于原采集失败；此处未生成未经验证的补采任务。'])
        emit('convergence_error', error=type(error).__name__ + ': ' + str(error)[:500],
             performance_acceptance='not_established', guidance=guidance)
        human_guidance(guidance)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
