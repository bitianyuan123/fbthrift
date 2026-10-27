import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('ab_delivery_check', HERE / 'check.py')
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


class DeliveryCheckTests(unittest.TestCase):
    def setUp(self):
        self.manifest = json.loads(check.content(check.REPO, check.FINAL))

    def test_real_final_record_valid_and_all_sources_unchanged(self):
        snapshot = json.loads(check.content(check.REPO, check.SNAPSHOT))
        files = [check.SNAPSHOT, check.LOG, check.BACKUP_LOG, check.IMPLEMENTATION, check.FINAL,
                 snapshot['source_evidence']['path'],
                 *[row['path'] for row in snapshot['source_evidence']['supporting_sources']]]
        hashes = lambda: {name: hashlib.sha256(check.content(check.REPO, name)).hexdigest() for name in files}
        before = hashes()
        result = check.check()
        self.assertEqual(result['status'], 'valid')
        self.assertEqual(result['release_status'], 'complete')
        self.assertFalse(result['strict_performance_accepted'])
        self.assertEqual(result['control_runs_recomputed'], 15)
        self.assertEqual(result['remaining_candidates'], 0)
        self.assertEqual(result['remaining_required_captures'], 0)
        self.assertEqual(before, hashes())

    def test_does_not_accept_strict_pass_pending_more_work_or_claimed_rollback(self):
        changes = [('strict_performance_accepted', True), ('remaining_candidates', 1),
                   ('remaining_required_captures', 17), ('pending_performance_decision', True),
                   ('release_status', 'pending')]
        for field, value in changes:
            bad = copy.deepcopy(self.manifest); bad[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                check.check(manifest=bad)
        bad = copy.deepcopy(self.manifest)
        bad['last_observed_installed_candidate']['rollback_verified'] = True
        with self.assertRaises(ValueError): check.check(manifest=bad)

    def test_selected_candidate_cannot_replace_AA_or_fake_backup(self):
        for field in ('selection', 'backup'):
            bad = copy.deepcopy(self.manifest)
            if field == 'selection':
                bad['selected_binary_sha256_requirements'] = bad['last_observed_installed_candidate']['binary_sha256_requirements']
            else:
                bad['selected_AA_backups']['client']['backup_path'] = '/another/backup'
            with self.subTest(field=field), self.assertRaises(ValueError): check.check(manifest=bad)

    def test_decision_and_line_cannot_be_changed(self):
        for field in ('decision_line', 'verdict'):
            bad = copy.deepcopy(self.manifest)
            if field == 'decision_line': bad['final_candidate_log']['decision_line'] -= 1
            else: bad['complete_printed_decision']['verdict'] = 'promote_for_EVB_scope'
            with self.subTest(field=field), self.assertRaises(ValueError): check.check(manifest=bad)

    def test_independent_recompute_rejects_false_P99_claim_and_changed_metrics(self):
        for kind in ('check', 'metric', 'threshold', 'incomplete', 'duplicate'):
            bad = copy.deepcopy(self.manifest['complete_printed_decision'])
            if kind == 'check': bad['checks']['median_p99'] = True
            elif kind == 'metric': bad['control_runs'][-1]['p99_upper_us'] = 1
            elif kind == 'threshold': bad['thresholds']['median_p99_change_percent_max'] = 30
            elif kind == 'incomplete': bad['status'] = 'incomplete'
            else: bad['control_runs'][-1] = copy.deepcopy(bad['control_runs'][-2])
            with self.subTest(kind=kind), self.assertRaises(ValueError): check.recalculate(bad)

    def test_missing_or_wrong_role_mechanism_cannot_pass(self):
        for kind in ('server_budget', 'client_budget', 'no_hit', 'no_app'):
            bad = copy.deepcopy(self.manifest['complete_printed_decision'])
            row = bad['control_runs'][-1]
            if kind == 'server_budget': row['mechanism']['server']['effective_limit'] = 16
            elif kind == 'client_budget': row['mechanism']['client']['effective_limit'] = 1
            elif kind == 'no_hit': row['mechanism']['server']['first_owner_dispatches'] -= 1
            else: bad['app'].pop(check.CANDIDATE)
            with self.subTest(kind=kind), self.assertRaises(ValueError): check.recalculate(bad)

    def test_closeout_control_values_must_match_separate_printed_metric_records(self):
        bad = copy.deepcopy(self.manifest['complete_printed_decision'])
        bad['control_runs'][0]['mean_us'] += 1
        with self.assertRaisesRegex(ValueError, 'paginated metrics'):
            check.verify_printed_controls(check.events(check.REPO, check.LOG), bad)

    def test_changed_snapshot_log_backup_or_implementation_hash_is_rejected(self):
        snapshot = json.loads(check.content(check.REPO, check.SNAPSHOT))
        files = {check.SNAPSHOT, check.LOG, check.BACKUP_LOG, check.IMPLEMENTATION, check.FINAL,
                 snapshot['source_evidence']['path'],
                 *[row['path'] for row in snapshot['source_evidence']['supporting_sources']]}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name in files:
                target = root / name; target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(check.REPO / name, target)
            self.assertEqual(check.check(root)['status'], 'valid')
            for name in (check.SNAPSHOT, check.LOG, check.BACKUP_LOG, check.IMPLEMENTATION,
                         snapshot['source_evidence']['path']):
                path = root / name; original = path.read_bytes()
                path.write_bytes(original + b'\n')
                with self.subTest(file=name), self.assertRaises(ValueError): check.check(root)
                path.write_bytes(original)

    def test_missing_local_evidence_exits2_without_creating_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            result = subprocess.run([sys.executable, '-B', str(HERE / 'check.py'), '--repo', temporary],
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(json.loads(result.stdout)['status'], 'invalid')
            self.assertEqual(list(Path(temporary).iterdir()), [])

    def test_explicit_check_cli_alias_is_read_only_and_successful(self):
        result = subprocess.run([sys.executable, '-B', str(HERE / 'check.py'), '--check'],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'valid')


if __name__ == '__main__':
    unittest.main()
