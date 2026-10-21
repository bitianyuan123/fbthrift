#!/usr/bin/env python3
"""BPF aggregate evidence must contain samples, not just internal map state."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from host_agent import bpf_capture_evidence


class BpfCaptureTests(unittest.TestCase):
    def test_bookkeeping_maps_and_errors_are_not_aggregate_samples(self):
        text = """Attaching 4 probes...
target_pid=123
@owned[123]: 1
@enter[123]: 123456789
@number[123]: 42
@out[123]: 123456789
@state[123]: 1
@wake[123]: 123456800
@errors[123, 42]: 1
"""
        for mode in ("bpf-syscalls", "bpf-offcpu"):
            with self.subTest(mode=mode):
                result = bpf_capture_evidence(text, mode)
                self.assertEqual(result["status"], "empty_aggregate")
                self.assertFalse(result["sample_evidence"])
                self.assertFalse(any(result["counts"].values()))
                self.assertIn("do not prove zero waits", result["scope"])

    def test_syscalls_require_positive_count_or_histogram_bucket(self):
        calls = bpf_capture_evidence("@calls[123, 42]: 0\n@calls[124, 46]: 0002\n", "bpf-syscalls")
        self.assertTrue(calls["sample_evidence"])
        self.assertEqual(calls["counts"]["calls_nonzero_entries"], 1)
        wall = bpf_capture_evidence("""@wall_us[123, 42]:
[0]                    1 |@@@@@@@@                                            |
[1]                    0 |                                                    |
[2, 4)                 2 |@@@@@@@@@@@@@@@@                                    |
[1K, 2K)               3 |@@@@@@@@@@@@@@@@@@@@@@@@                            |
""", "bpf-syscalls")
        self.assertEqual(wall["status"], "recorded")
        self.assertEqual(wall["counts"]["wall_us_nonzero_buckets"], 3)
        self.assertEqual(wall["counts"]["calls_nonzero_entries"], 0)

    def test_offcpu_and_runqueue_are_separate_aggregate_evidence(self):
        text = """runqueue_attribution=enabled preempt_mask=256
@offcpu_us[123, 1]:
[4, 8)                 2 |@@@@@@@@                                            |
@runqueue_us[123]:
[0]                    1 |@@@@                                                |
[8, 16)                0 |                                                    |
"""
        result = bpf_capture_evidence(text, "bpf-offcpu")
        self.assertTrue(result["sample_evidence"])
        self.assertEqual(result["counts"]["offcpu_us_nonzero_buckets"], 1)
        self.assertEqual(result["counts"]["runqueue_us_nonzero_buckets"], 1)
        self.assertIn("no event loss", result["scope"])
        self.assertIn("exact application-window", result["scope"])

    def test_zero_missing_and_wrong_mode_do_not_prove_zero_wait(self):
        cases = ["", "runqueue_attribution=disabled unverified_sched_switch_format\n",
                 "@calls[123, 42]: 0\n", "@wall_us[123, 42]:\n[0] 0 | |\n",
                 "@offcpu_us[123, 0]:\n[0] 0 | |\n", "@runqueue_us[123]:\n"]
        for mode in ("bpf-syscalls", "bpf-offcpu"):
            for text in cases:
                with self.subTest(mode=mode, text=text):
                    result = bpf_capture_evidence(text, mode)
                    self.assertEqual(result["status"], "empty_aggregate")
                    self.assertFalse(result["sample_evidence"])
        self.assertFalse(bpf_capture_evidence("@calls[123, 42]: 2\n", "bpf-offcpu")["sample_evidence"])
        self.assertFalse(bpf_capture_evidence("@runqueue_us[123]:\n[0] 2 |@@|\n", "bpf-syscalls")["sample_evidence"])

    def test_malformed_values_and_internal_map_histograms_are_rejected(self):
        text = """@calls[123]: 4
@calls[123, 42]: -2
@calls[not_a_tid, 42]: 3
@wall_us[123, 42]: 17
@wall_us[123, 42]:
[bad_bucket] 9 |@@@@|
@wall_us[123, 42]:
[0] -1 |@@@@|
@wall_us[123, 42]:
@owned[123]: 1
[0] 9 |@@@@|
"""
        result = bpf_capture_evidence(text, "bpf-syscalls")
        self.assertFalse(result["sample_evidence"])
        self.assertGreater(result["unrecognized_aggregate_rows"], 0)

    def test_oversized_rows_and_many_aggregates_have_bounded_output(self):
        text = "@calls[123, 42]: " + "9" * 5000 + "\n"
        result = bpf_capture_evidence(text, "bpf-syscalls")
        self.assertEqual(result["oversized_lines"], 1)
        self.assertFalse(result["sample_evidence"])
        text += "@wall_us[123, 42]:\n[1K, 2K) 1 |@|\n" * 10000
        result = bpf_capture_evidence(text, "bpf-syscalls")
        self.assertEqual(result["counts"]["wall_us_nonzero_buckets"], 10000)
        self.assertEqual(result["oversized_lines"], 1)
        self.assertLess(len(json.dumps(result)), 1000)

    def test_unknown_mode_is_rejected(self):
        with self.assertRaises(ValueError):
            bpf_capture_evidence("@calls[123, 42]: 1\n", "perf-stat")


if __name__ == "__main__":
    unittest.main()
