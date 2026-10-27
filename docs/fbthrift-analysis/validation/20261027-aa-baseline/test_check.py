#!/usr/bin/env python3
"""Reject identity, measurement, scope and acceptance mutations of the AA snapshot."""
import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

spec=importlib.util.spec_from_file_location('aa_baseline',Path(__file__).with_name('check.py'))
b=importlib.util.module_from_spec(spec);spec.loader.exec_module(b)


class Snapshot(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.evidence=b.load_evidence();cls.saved=json.loads(b.BASELINE.read_text())
    def snapshot(self):return copy.deepcopy(self.saved)
    def reject(self,value):
        with self.assertRaises(ValueError):b.validate(value,self.evidence)
    def test_saved_snapshot_valid(self):
        result=b.validate(self.saved,self.evidence);self.assertEqual(result['status'],'valid');self.assertFalse(result['strict_performance_accepted'])
    def test_exact_reproduction(self):self.assertEqual(self.saved,b.expected(self.evidence))
    def test_source_bytes_checksum_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'source.json';path.write_bytes(b.EVIDENCE.read_bytes()+b'\n')
            with self.assertRaisesRegex(ValueError,'checksum'):b.load_evidence(path)
    def test_rejects_strict_acceptance_upgrade(self):
        d=self.snapshot();d['strict_performance_accepted']=True;self.reject(d)
    def test_rejects_binary_mismatch(self):
        d=self.snapshot();side=d['artifact_identity']['binary_sha256_requirements']['server'];key=next(iter(side));side[key]='0'*64;self.reject(d)
    def test_rejects_metric_change(self):
        d=self.snapshot();d['control_table']['tcp-evb']['metrics']['qps']['median']+=1;self.reject(d)
    def test_rejects_old_stage_as_new_measurement(self):
        d=self.snapshot();d['historical_diagnostics']['timings_measured_on_this_baseline']=True;self.reject(d)
    def test_rejects_false_all_load_coverage(self):
        d=self.snapshot();d['measured_scope']['scope_limit']='all RPC loads certified';self.reject(d)
    def test_rejects_removed_known_defect(self):
        d=self.snapshot();d['known_defects'].pop(0);self.reject(d)
    def test_rejects_additional_candidate_budget(self):
        d=self.snapshot();d['finite_optional_promotion']['candidate_budget']=2;self.reject(d)
    def test_rejects_overwrite_on_candidate_success(self):
        d=self.snapshot();d['finite_optional_promotion']['on_success']='overwrite this AA snapshot';self.reject(d)
    def test_saved_gate_is_not_counted_as_new_runs(self):
        d=self.saved['functional_and_capture_evidence'];self.assertEqual(d['new_total_pairs'],16)
        self.assertEqual(d['saved_standard_functional_pairs_identity_verified'],31);self.assertTrue(d['saved_gate_not_rerun'])


if __name__=='__main__':unittest.main()
