#!/usr/bin/env python3
"""Select six saved shared-pool churn cases; generate only unless --execute."""
from __future__ import annotations
import argparse
import copy
import hashlib
import json
from pathlib import Path
import sys
import uuid

import run
from focused_workflow import validate_source_layer
from next_step import active_runners, identities, persist
from profile_recovery import load
from saved_supplement import print_pool_run
from retirement_acceptance import assess_run
from tuning_plans import command

HERE = Path(__file__).resolve().parent


def validate_workload(plan, cases):
    """Check the executed flags behind the selected K4 shared-pool labels."""
    validate_source_layer(plan, cases, 'diagnostic-control')
    common = {'transport': 'transport', 'port': 'port', 'iobuf_mode': 'iobuf_mode'}
    common.update({'urma_' + name: name for name in (
        'transfer_mode', 'poll_mode', 'idle_fallback', 'batch_size', 'signal_every',
        'memory_mode', 'hugepage_bytes', 'slot_bytes', 'tx_slots', 'rx_slots',
        'max_parts', 'max_writes', 'pool_tx_slots', 'pool_rx_windows', 'pool_max_bytes',
        'pool_import_cache', 'prepared_connections')})
    common.update(urma_cq_moderation_count='moderation_count',
                  urma_cq_moderation_period_us='moderation_period_us')
    for case in cases:
        timing = {name: plan[name] for name in ('warmup_ms', 'duration_ms', 'drain_ms')}
        variables = {**plan.get('variables', {}), **case, **timing,
                     'run_id': 'validate', 'repeat_index': 0, 'artifact_dir': '/validation'}
        for role in ('server', 'client'):
            argv = run.expand(plan[role]['argv'], variables)
            flags, i = {}, 1
            while i < len(argv):
                arg = argv[i]
                if arg.startswith('--'):
                    name, separator, value = arg[2:].partition('=')
                    if not separator:
                        value = 'true'
                        if i + 1 < len(argv) and not argv[i + 1].startswith('--'):
                            i += 1
                            value = argv[i]
                    if name in flags or name == 'nourma_process_pool':
                        raise ValueError(role + ': duplicate or negated workload flag ' + name)
                    flags[name] = value
                i += 1
            expected = {flag: case[key] for flag, key in common.items() if key in case}
            expected['urma_process_pool'] = True
            if role == 'client':
                expected.update({name: case[name] for name in (
                    'method', 'inflight', 'connections', 'connection_rounds', 'connection_round_pause_ms')})
                expected.update(warmup_ms=plan['warmup_ms'], duration_ms=plan['duration_ms'], timeout_ms=plan['drain_ms'],
                    request_bytes=case.get('request_bytes', case['payload_bytes']),
                    response_bytes=case.get('response_bytes', case['payload_bytes']),
                    load_model=case.get('load_model', 'closed_loop'), rate_rps=case.get('rate_rps', 0))
            else:
                expected['duration_ms'] = 0
            for name, value in expected.items():
                actual = flags.get(name)
                if type(value) is bool:
                    valid = actual in ('true', '1') if value else actual in ('false', '0')
                elif type(value) is int:
                    try:
                        valid = int(actual) == value
                    except (TypeError, ValueError):
                        valid = False
                else:
                    valid = actual == str(value)
                if not valid:
                    raise ValueError(f'{role}: actual --{name}={actual!r} differs from saved workload {value!r}')
            # Expand placement/environment too; a missing variable must fail
            # before any new workflow files are written or processes started.
            run.start_spec(plan[role], variables, role)


def prepare(workflow, output, retirement_wait_ms=5000):
    if type(retirement_wait_ms) is not int or not 1 <= retirement_wait_ms <= 60000:
        raise ValueError('retirement-wait-ms must be between1 and60000')
    workflow, output = workflow.resolve(), output.resolve()
    if output.is_relative_to(workflow) or output.exists():
        raise ValueError('output must be a new directory outside the original workflow')
    index = load(workflow / 'workflow-index.json')
    if index.get('schema_version') != 1 or not isinstance(index.get('plans'), list):
        raise ValueError('unsupported workflow index')
    plans, entries = {}, []
    namespace = 'retirement-' + uuid.uuid4().hex
    for ident in ('v3-churn', 'v3-churn-pause'):
        matches = [e for e in index['plans'] if e.get('id') == ident
                   and e.get('suite') == 'pool' and e.get('selected') is True]
        if len(matches) != 1:
            raise ValueError('expected one selected saved ' + ident)
        relative = matches[0].get('result_relative')
        if not isinstance(relative, str) or Path(relative).is_absolute():
            raise ValueError('invalid source result path')
        source = (workflow / relative / 'plan.json').resolve()
        if not source.is_relative_to(workflow):
            raise ValueError('source plan escapes workflow')
        plan = copy.deepcopy(load(source))
        run.validate_plan(plan)
        cases = [c for _, c in run.matrix({**plan, 'repeats': 1, 'randomize': False})
                 if c.get('transport') == 'urma' and c.get('pool_mode') == 'process'
                 and c.get('process_pool') == 'true' and c.get('connections') == 4
                 and c.get('prepared_connections') == 0]
        if len(cases) != 3 or {c.get('transfer_mode') for c in cases} != {'send', 'write_imm', 'read'}:
            raise ValueError('missing or ambiguous K4 shared-pool cases: ' + ident)
        if plan.get('profile', {}).get('mode', 'none') != 'none':
            raise ValueError('retirement experiment must not inherit a profiler')
        validate_workload(plan, cases)
        if any(arg.startswith('--urma_retirement_wait_ms') for arg in plan['client']['argv']):
            raise ValueError('source already overrides retirement wait; use original saved pool plan')
        for case in cases:
            case['retirement_wait_ms'] = retirement_wait_ms
        plan['client']['argv'].append('--urma_retirement_wait_ms={retirement_wait_ms}')
        plan['timeout_seconds'] = plan.get('timeout_seconds', 300) + retirement_wait_ms / 1000
        plan.update(cases=cases, matrix={}, repeats=1,
                    purpose='Retirement diagnosis: saved K4 shared-pool churn contract; no throughput claim')
        for host in plan['hosts'].values():
            host['artifact_root'] = str(Path(host['artifact_root']) / namespace / ident)
        run.validate_plan(plan)
        plans[ident] = plan
        entries.append({'id': ident, 'suite': 'pool', 'selected': True, 'status': 'not_executed',
                        'plan_relative': 'plans/' + ident + '.json',
                        'result_relative': 'results/' + ident,
                        'process_pair_runs': len(run.matrix(plan)),
                        'source_plan': str(source),
                        'source_sha256': hashlib.sha256(source.read_bytes()).hexdigest()})
    output.mkdir(parents=True)
    (output / 'plans').mkdir()
    for entry in entries:
        persist(output / entry['plan_relative'], plans[entry['id']])
    result = {'schema_version': 1, 'plans': entries, 'process_pair_runs': 6,
              'scope': 'Saved connection/load/close/pause contract, new binaries, six independent processes per endpoint; no long-soak acceptance',
              'retirement_wait_ms': retirement_wait_ms,
              'retirement_wait_total_budget_seconds': 6 * retirement_wait_ms / 1000,
              'resource_acceptance_required': True,
              'workload_seconds_lower_bound': sum(
                  c['connection_rounds'] * (p['warmup_ms'] + p['duration_ms']) / 1000
                  for p in plans.values() for c in p['cases'])}
    persist(output / 'workflow-index.json', result)
    return result


def print_saved(output, index, capture_rc=0, summary_only=False):
    """Print every saved case, retaining missing-plan and per-case failures."""
    output = output.resolve()
    identity_rc = pool_rc = 2
    saved_runs, invalid_runs, missing_plans = 0, 0, 0
    resource_statuses = []
    try:
        if active_runners(HERE):
            raise ValueError('owned run.py still active; saved-evidence printing skipped')
        roots, runs, seen = [], [], set()
        for entry in index['plans']:
            try:
                relative = entry['result_relative']
                if not isinstance(relative, str) or Path(relative).is_absolute():
                    raise ValueError('invalid result path')
                directory = (output / relative).resolve()
                if directory == output or not directory.is_relative_to(output) or directory in seen:
                    raise ValueError('duplicate or escaped result path')
                seen.add(directory)
                candidates = sorted(directory.glob('*/run.json'))
                if any(not path.resolve().is_relative_to(output) for path in candidates):
                    raise ValueError('run path escapes workflow')
                roots.append((entry['id'], directory))
                if len(candidates) != entry['process_pair_runs']:
                    missing_plans += 1
                    print(json.dumps({'event': 'retirement_plan_incomplete', 'plan': entry['id'],
                                      'planned_runs': entry['process_pair_runs'],
                                      'saved_runs': len(candidates), 'status': entry['status']}), flush=True)
                runs.extend(path.parent for path in candidates)
            except (OSError, ValueError, KeyError, TypeError) as error:
                missing_plans += 1
                print(json.dumps({'event': 'retirement_plan_print_error',
                                  'plan': entry.get('id'), 'error': str(error)}), flush=True)
        # Pool suites are intentionally absent from next_step.print_workflow's
        # diagnostic layers. Pass their actual roots to the identity reader.
        identity_rc = identities(None, roots=roots) if roots else 2
        for directory in runs:
            saved_runs += 1
            try:
                for relative in ('run.json', 'proc.jsonl', 'server/server.jsonl', 'client/client.jsonl'):
                    if not (directory / relative).resolve().is_relative_to(output):
                        raise ValueError('pool evidence path escapes workflow')
                acceptance = assess_run(directory)
                print(json.dumps(acceptance), flush=True)
                resource_statuses.append(acceptance['status'])
                if not summary_only:
                    invalid_runs += not print_pool_run(directory)
            except (OSError, ValueError, TypeError, KeyError) as error:
                invalid_runs += 1
                resource_statuses.append('not_observed')
                print(json.dumps({'event': 'pool_run_error', 'source': str(directory),
                                  'reason': str(error)[:512]}), flush=True)
        pool_rc = 2 if missing_plans or invalid_runs else 0
        print(json.dumps({'event': 'pool_end', 'runs': saved_runs,
                          'invalid_runs': invalid_runs, 'incomplete_plans': missing_plans}), flush=True)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
        print(json.dumps({'event': 'retirement_print_error', 'error': str(error)}), flush=True)
    finally:
        print(json.dumps({'event': 'retirement_end', 'workflow': str(output),
                          'capture_returncode': capture_rc, 'identity_returncode': identity_rc,
                          'pool_print_returncode': pool_rc, 'saved_runs': saved_runs,
                          'planned_runs': index['process_pair_runs'],
                          'resource_acceptance': ('passed' if len(resource_statuses) == index['process_pair_runs']
                              and all(s == 'passed' for s in resource_statuses) else 'not_passed'),
                          'resource_status_counts': {s: resource_statuses.count(s) for s in sorted(set(resource_statuses))},
                          'resource_returncode': 0 if len(resource_statuses) == index['process_pair_runs']
                              and all(s == 'passed' for s in resource_statuses) else 2}), flush=True)
    resource_ok = len(resource_statuses) == index['process_pair_runs'] and all(s == 'passed' for s in resource_statuses)
    return 2 if capture_rc or identity_rc or pool_rc or not resource_ok else 0


def execute(output, index, command_runner=command, summary_only=False):
    if active_runners(HERE):
        raise ValueError('owned run.py is active; wait for the current experiment')
    rc, interrupted = 0, None
    for entry in index['plans']:
        entry['status'] = 'running'
        persist(output / 'workflow-index.json', index)
        try:
            entry['runner_returncode'] = command_runner([sys.executable, str(HERE / 'run.py'),
                str(output / entry['plan_relative']), '--output', str(output / entry['result_relative'])])
            entry['status'] = 'passed' if entry['runner_returncode'] == 0 else 'failed'
        except BaseException as error:
            entry['status'] = 'interrupted_or_failed'
            entry['error'] = type(error).__name__
            persist(output / 'workflow-index.json', index)
            rc, interrupted = 2, error
            break
        persist(output / 'workflow-index.json', index)
        if entry['runner_returncode']:
            rc = 2
            break
    # command() reaps its owned child on interruption when possible. The reader
    # checks again and reports skipped printing if a runner remains active.
    result = print_saved(output, index, rc, summary_only)
    if interrupted is not None:
        raise interrupted
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workflow', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--retirement-wait-ms', type=int, default=5000)
    parser.add_argument('--summary-only', action='store_true', help='print identity and terminal resource proof, retain full raw files')
    parser.add_argument('--print-existing', action='store_true', help='read this saved retirement workflow only; no build/run')
    parser.add_argument('--execute', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.print_existing:
            if args.execute or args.output:
                raise ValueError('print-existing cannot execute or create output')
            index = load(args.workflow / 'workflow-index.json')
            if index.get('schema_version') != 1 or index.get('process_pair_runs') != 6:
                raise ValueError('expected saved six-case retirement workflow')
            return print_saved(args.workflow, index, summary_only=args.summary_only)
        if args.output is None:
            raise ValueError('--output required when generating a plan')
        index = prepare(args.workflow, args.output, args.retirement_wait_ms)
        print(json.dumps({'event': 'retirement_plan', 'workflow': str(args.output.resolve()), **index}), flush=True)
        return execute(args.output.resolve(), index, summary_only=args.summary_only) if args.execute else 0
    except (OSError, ValueError, KeyError) as error:
        print(json.dumps({'event': 'retirement_error', 'error': str(error)}), flush=True)
        return 2
    except KeyboardInterrupt:
        print(json.dumps({'event': 'retirement_error', 'error': 'interrupted'}), flush=True)
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
