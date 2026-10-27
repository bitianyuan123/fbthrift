#!/usr/bin/env python3
"""Read-only check of the final AA known-defect release and printed evidence."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import statistics
import sys

sys.dont_write_bytecode = True
REPO = Path(__file__).resolve().parents[4]
FINAL = 'docs/fbthrift-analysis/baselines/fbthrift-urma-rpc-v1-final.json'
SNAPSHOT = 'docs/fbthrift-analysis/baselines/fbthrift-urma-rpc-v1-known-defects.json'
LOG = 'tmp_log/20261027/1325-007'
BACKUP_LOG = 'docs/fbthrift-analysis/validation/20261027-aa-recovery/terminal.txt'
IMPLEMENTATION = 'tools/fbthrift-lab/closeout_decision.py'
TARGET_ROOT = '/home/bty/fbthrift_diag/urma-aa-final-A45TJUZ4'
BASE = 'gather8-spin8us-turn1-evb'
CANDIDATE = BASE + '-dispatch1'
ARMS = ('tcp', 'gather8-spin8us-turn1', 'tcp-evb', BASE, CANDIDATE)
METRICS = ('qps', 'mean_us', 'cpu_us_per_rpc', 'p99_upper_us', 'max_ms')
THRESHOLDS = {'median_qps_gain_percent_min': 5, 'median_mean_rtt_change_percent_max': -5,
              'median_client_cpu_change_percent_max': 3, 'median_p99_change_percent_max': 5,
              'paired_qps_positive_count': 3, 'paired_mean_rtt_negative_count': 3,
              'paired_max_at_least_double_count_max': 1}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def content(repo, relative):
    path = (Path(repo) / relative).resolve()
    require(path.is_relative_to(Path(repo).resolve()), 'source outside repository')
    require(path.stat().st_size <= 4 * 1024 * 1024, 'source exceeds4MiB read budget')
    return path.read_bytes()


def reference(repo, relative):
    data = content(repo, relative)
    return {'path': relative, 'sha256': hashlib.sha256(data).hexdigest(),
            'bytes': len(data), 'lines': len(data.splitlines())}


def events(repo, path):
    result = []
    for number, line in enumerate(content(repo, path).decode().splitlines(), 1):
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict) and 'event' in value:
            result.append((number, value))
    return result


def unique(rows, event, **fields):
    found = [(line, row) for line, row in rows if row.get('event') == event and
             all(row.get(k) == v for k, v in fields.items())]
    require(len(found) == 1, 'missing/duplicate event: ' + event + ' ' + str(fields))
    return found[0]


def mechanism(value, expected):
    require(value.get('effective_limit') == expected and type(value.get('effective_limit')) is int,
            'effective dispatch budget differs')
    dispatch, first = value.get('dispatches'), value.get('first_owner_dispatches')
    require(type(dispatch) is int and type(first) is int and 0 < first <= dispatch,
            'incomplete shared timer mechanism')
    require(expected != 1 or dispatch == first, 'budget1 did not hit')


def recalculate(decision):
    require(decision.get('status') == 'complete' and decision.get('verdict') == 'freeze_AA_known_defects' and
            decision.get('strict_performance_acceptance') == 'not_met', 'final decision status differs')
    require(decision.get('thresholds') == THRESHOLDS, 'predeclared thresholds differ')
    rows = decision.get('control_runs', [])
    require(len(rows) == 15 and len({row['run_id'] for row in rows}) == 15, 'control population differs')
    data = {(row['arm'], row['repeat']): row for row in rows}
    require(set(data) == {(arm, repeat) for arm in ARMS for repeat in range(3)}, 'control arms/repeats differ')
    for row in rows:
        require(all(type(row[k]) in (int, float) and math.isfinite(row[k]) and row[k] > 0 for k in METRICS),
                'invalid control metrics')
        if not row['arm'].startswith('tcp'):
            mechanism(row['mechanism']['server'], 1 if row['arm'] == CANDIDATE else 16)
            mechanism(row['mechanism']['client'], 16)
    medians = {k: {'baseline': statistics.median(data[BASE, i][k] for i in range(3)),
                   'candidate': statistics.median(data[CANDIDATE, i][k] for i in range(3))} for k in METRICS}
    for values in medians.values():
        values['ratio'] = values['candidate'] / values['baseline']
    paired = [{'repeat': i, **{k: data[CANDIDATE, i][k] / data[BASE, i][k] for k in METRICS}}
              for i in range(3)]
    checks = {'median_qps': medians['qps']['ratio'] >= 1.05,
              'median_mean_rtt': medians['mean_us']['ratio'] <= .95,
              'median_client_cpu': medians['cpu_us_per_rpc']['ratio'] <= 1.03,
              'median_p99': medians['p99_upper_us']['ratio'] <= 1.05,
              'all_paired_qps_improve': all(p['qps'] > 1 for p in paired),
              'all_paired_mean_improve': all(p['mean_us'] < 1 for p in paired),
              'repeated_max_doubling_absent': sum(p['max_ms'] >= 2 for p in paired) < 2}
    require(decision.get('medians') == medians and decision.get('paired_ratios') == paired and
            decision.get('checks') == checks and decision.get('control_passed') is all(checks.values()),
            'printed decision does not match independently recomputed metrics')
    require([key for key, passed in checks.items() if not passed] == ['median_p99'],
            'expected final candidate rejection by the P99 guard')
    require(set(decision.get('app', {})) == {BASE, CANDIDATE}, 'paired app absent')
    for arm, row in decision['app'].items():
        require(type(row.get('samples')) is int and row['samples'] > 0 and
                set(row.get('six_stage_mean_us', {})) == {
                    'read_end_to_process_begin', 'process_begin_to_reply_ready', 'reply_ready_to_process_end',
                    'process_end_to_write_begin', 'write_begin_to_write_submitted', 'write_submitted_to_write_end'} and
                all(type(v) in (int, float) and math.isfinite(v) and v >= 0
                    for v in row['six_stage_mean_us'].values()), 'app stage summary incomplete')
        mechanism(row['mechanism']['server'], 1 if arm == CANDIDATE else 16)
        mechanism(row['mechanism']['client'], 16)
    return medians


def verify_printed_controls(rows, decision):
    """Cross-check closeout values against separate paginated metric records."""
    scope, conditions, found = None, {}, {}
    for line, row in rows:
        if row['event'] == 'scope':
            scope, conditions = row, {}
        if not scope or scope.get('selected_suite') != 'diagnostic-control':
            continue
        if row['event'] == 'condition':
            conditions[row['c']] = row
        if row['event'] != 'run' or 'windows' not in row:
            continue
        require(row['run_id'] not in found and len(row['windows']) == 1 and
                row['status'][:3] == ['completed', 'completed', 'valid'] and
                row['status'][3] in ('valid', 'not_requested') and not row['issues'] and not row['parse_errors'],
                'printed metric run is invalid/duplicated')
        window = row['windows'][0]
        rpc = dict(zip(scope['columns']['rpc'], window['rpc']))
        cpu = dict(zip(scope['columns']['cpu'], window['cpu']))
        require(rpc['window_status'] == rpc['latency_status'] == cpu['status'] == 'valid' and
                all(rpc[k] == 0 for k in ('error', 'timeout', 'cancelled')), 'printed window invalid')
        condition = conditions[row['c']]
        values = {'arm': condition['parameters']['convergence_arm'], 'repeat': row['repeat_index'],
                  'run_id': row['run_id'], 'qps': rpc['qps'], 'mean_us': rpc['mean_us'],
                  'p99_upper_us': rpc['p99_upper_us'], 'max_ms': rpc['max_ms'],
                  'cpu_us_per_rpc': cpu['total_us_per_rpc']}
        if condition['parameters']['transport'] == 'urma':
            values['mechanism'] = {}
            for role in ('server', 'client'):
                transport = row['transport'][role]
                counters = dict(zip(scope['columns']['transport'], transport['v']))
                expected = 1 if role == 'server' and values['arm'] == CANDIDATE else 16
                require(transport['records'] == 4 and not transport['missing_or_partial'] and
                        transport['shared_timer_dispatch']['status'] == 'complete' and
                        transport['shared_timer_dispatch']['observed_limits'] == {str(expected): 4},
                        'printed role-budget coverage incomplete')
                values['mechanism'][role] = {'effective_limit': expected,
                    'dispatches': counters['poll_timer_dispatches'],
                    'first_owner_dispatches': counters['poll_timer_dispatch_clock_reuses']}
        found[row['run_id']] = values
    require(len(found) == 15 and found == {row['run_id']: row for row in decision['control_runs']},
            'closeout control rows differ from paginated metrics')


def expected_manifest(repo):
    snapshot = json.loads(content(repo, SNAPSHOT))
    require(snapshot.get('status') == 'frozen_with_known_defects' and
            snapshot.get('strict_performance_accepted') is False, 'AA snapshot status differs')
    for source in [snapshot['source_evidence'], *snapshot['source_evidence']['supporting_sources']]:
        require(reference(repo, source['path'])['sha256'] == source['sha256'], 'AA source hash differs')
    selected = snapshot['artifact_identity']['binary_sha256_requirements']
    rows, backup_rows = events(repo, LOG), events(repo, BACKUP_LOG)
    decision_line, decision = unique(rows, 'closeout_decision')
    medians = recalculate(decision)
    verify_printed_controls(rows, decision)
    require(decision['fallback_reference']['binary_requirements'] == selected and
            decision['workflow'] == TARGET_ROOT + '/dispatch-limit' and
            decision['app_reference'] == TARGET_ROOT + '/app-dispatch', 'decision artifact/root mismatch')
    gate_line, gate = unique(backup_rows, 'aa_functional_identity')
    candidate = decision['binary_requirements']
    require(gate['runs'] == 31 and gate['binary_requirements'] == candidate and candidate != selected,
            'candidate functional identity differs or conflated with AA')
    backups = {}
    for role in ('server', 'client'):
        require(len(selected[role]) == len(candidate[role]) == 1, 'expected one executable per role')
        installed = next(iter(selected[role]))
        require(set(selected[role]) == set(candidate[role]), 'installed executable paths differ')
        backup = TARGET_ROOT + '/fallback/' + role + '/' + Path(installed).name
        line, event = unique(backup_rows, 'aa_fallback_binary', path=backup)
        require(event['status'] == 'verified' and event['sha256'] == selected[role][installed], 'AA backup mismatch')
        backups[role] = {'host': 'server1' if role == 'server' else 'agent1 (76.53.151.40)',
                         'installed_path': installed, 'backup_path': backup, 'sha256': event['sha256'],
                         'verification_line': line, 'verification_event': event}
    identities = []
    for line, row in rows:
        if row['event'] != 'identity': continue
        identity = row['value']; role = identity['role']
        expected = next(iter(candidate[role].values()))
        require(any(b.get('status') == 'valid' and b.get('sha256') == expected for b in identity['binaries']),
                'target capture identity differs from candidate')
        identities.append({'line': line, 'role': role, 'value': identity})
    require({row['role'] for row in identities} == {'server', 'client'}, 'endpoint identities absent')
    markers = []
    for event, fields in (
        ('dispatch_recovery', {'status': 'repaired'}),
        ('convergence_plan_reused', {'process_pair_runs': 5, 'capture_repeated': False}),
        ('convergence_plan_end', {'suite': 'diagnostic-control', 'process_pair_runs': 15, 'status': 'validated'}),
        ('convergence_plan_end', {'suite': 'app', 'process_pair_runs': 2, 'status': 'validated'}),
        ('convergence_end', {'workflow': decision['workflow'], 'capture_status': 'completed', 'reporting_status': 'complete'}),
        ('convergence_end', {'workflow': decision['app_reference'], 'capture_status': 'completed', 'reporting_status': 'complete'}),
        ('supplement_end', {'status': 'complete'})):
        line, row = unique(rows, event, **fields)
        if event == 'dispatch_recovery':
            require(row['corrected_analysis_valid'] == 5 and row['repeated_byte_runs'] == 0 and
                    row['evidence_errors'] == 0, 'saved byte recovery incomplete')
        markers.append({'line': line, 'event': event, **fields})
    return {
        'schema_version': 1, 'baseline_id': 'fbthrift-urma-rpc-v1-final-20261027', 'date': '2026-10-27',
        'release_status': 'complete', 'release_quality': 'known_defects',
        'strict_performance_accepted': False,
        'selection': 'retain_immutable_AA_known_defect_artifacts',
        'remaining_candidates': 0, 'remaining_required_captures': 0,
        'pending_performance_decision': False,
        'immutable_AA_snapshot': {**reference(repo, SNAPSHOT), 'baseline_id': snapshot['baseline_id'],
            'policy': 'Do not rewrite the AA snapshot; this separate final record closes its historical optional-candidate pending state.'},
        'selected_binary_sha256_requirements': selected,
        'selected_AA_backups': backups,
        'backup_verification_source': reference(repo, BACKUP_LOG),
        'final_candidate_log': {**reference(repo, LOG), 'decision_line': decision_line,
                                'completion_markers': markers},
        'complete_printed_decision': decision,
        'decision_implementation': reference(repo, IMPLEMENTATION),
        'candidate_resolution': {'status': 'rejected_by_predeclared_p99_guard',
            'failed_checks': ['median_p99'], 'allowed_p99_ratio_max': 1.05,
            'actual_p99_ratio': medians['p99_upper_us']['ratio'],
            'p99_bucket_upper_us': {'baseline': medians['p99_upper_us']['baseline'],
                                   'candidate': medians['p99_upper_us']['candidate']},
            'interpretation': 'QPS/mean/CPU/mechanism pass does not override the failed P99 guard. No new candidate, repeat or capture is required.'},
        'last_observed_installed_candidate': {'binary_sha256_requirements': candidate,
            'functional_gate_line_in_backup_source': gate_line,
            'captured_identities': identities,
            'rollback_performed_by_this_delivery': False,
            'rollback_verified': False,
            'selection_is_not_deployment': True,
            'scope': 'New candidate executables remained installed for the final capture. This local release record selects AA backups; it neither replaces target binaries nor claims rollback.'},
        'source_identity_boundary': 'Current source checkout and its Git HEAD are not the independently proven build source of the selected AA binaries. Preserve executable hashes and the AA captured-checkout limitations; no source/binary equivalence is asserted.',
        'known_defects_and_unmeasured_scope': {'source': SNAPSHOT,
            'fields': ['known_defects', 'outside_measured_scope', 'measured_scope', 'historical_diagnostics'],
            'policy': 'All AA defects and coverage limits remain. No claim of zero URMA bottlenecks, hardware saturation or strict TCP equivalence.'},
        'verification_boundary': 'Terminal evidence and repository file hashes are checked locally. Remote raw run.json/ELFs and present backup files cannot be re-read here; target validation and backup hashes are retained printed observations, not fresh remote checks.',
    }


def check(repo=REPO, manifest=None):
    manifest = json.loads(content(repo, FINAL)) if manifest is None else manifest
    expected = expected_manifest(repo)
    require(manifest == expected, 'final manifest differs from immutable evidence or fixed delivery status')
    return {'status': 'valid', 'release_status': manifest['release_status'],
            'strict_performance_accepted': False, 'remaining_candidates': 0, 'remaining_required_captures': 0,
            'failed_candidate_checks': manifest['candidate_resolution']['failed_checks'],
            'control_runs_recomputed': 15, 'paired_app_summaries_checked': 2,
            'selected_baseline': manifest['immutable_AA_snapshot']['baseline_id'],
            'rollback_performed': False, 'scope': 'Read-only local evidence validation; no target action.'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='explicit alias for the default read-only check')
    parser.add_argument('--repo', type=Path, default=REPO)
    args = parser.parse_args(argv)
    try:
        result = check(args.repo)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError) as error:
        result = {'status': 'invalid', 'error': (type(error).__name__ + ': ' + str(error))[:700],
                  'scope': 'No files or target processes modified.'}
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return 0 if result['status'] == 'valid' else 2


if __name__ == '__main__':
    raise SystemExit(main())
