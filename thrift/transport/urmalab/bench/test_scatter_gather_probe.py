#!/usr/bin/env python3
"""Compile and exercise offline planner/CPU probe, never requires URMA."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

BINARY = None


def run_probe(*args, timing=False):
    cmd = [str(BINARY), *args]
    if not timing:
        cmd.append("--no-timing")
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    if result.returncode:
        raise RuntimeError(result.stderr.strip())
    return [json.loads(line) for line in result.stdout.splitlines()]


class ProbeTest(unittest.TestCase):
    def test_internal_invalid_ranges_and_source_order(self):
        self.assertEqual(run_probe("--self-test")[0]["status"], "passed")

    def test_current_two_sge_model_has_one_payload_source_per_frame(self):
        r = run_probe("--fields=32", "--policy=gather")[0]
        self.assertEqual((r["frames"], r["sges"], r["wire_header_bytes"]), (32, 64, 768))
        self.assertEqual(r["planner"], "current_2sge_limit_model")
        self.assertEqual(r["copied_bytes"], 0)

    def test_planned_multisource_counts_header_against_sge_budget(self):
        r = run_probe("--fields=32", "--policy=gather", "--max-sge=16")[0]
        self.assertEqual((r["frames"], r["sges"], r["max_actual_sge"]), (3, 35, 16))
        self.assertEqual(r["planner"], "planned_multisource_model")

    def test_copy_packs_small_fields(self):
        r = run_probe("--fields=32", "--policy=copy")[0]
        self.assertEqual((r["frames"], r["sges"], r["copied_bytes"]), (1, 2, 2048))

    def test_hybrid_threshold_boundary(self):
        small = run_probe("--fields=4", "--threshold=513")[0]
        large = run_probe("--fields=4", "--threshold=512")[0]
        self.assertEqual((small["copied_bytes"], large["copied_bytes"]), (2048, 0))
        self.assertEqual(small["copied_small_fields"], 4)

    def test_hybrid_retains_field_order_with_interleaved_copy_and_borrow(self):
        r = run_probe("--fields=4", "--max-sge=16", "--ownership=alternating")[0]
        baseline = run_probe("--fields=1", "--policy=copy")[0]
        self.assertEqual((r["copied_bytes"], r["borrowed_bytes"]), (1024, 1024))
        self.assertEqual(r["copied_ineligible_fields"], 2)
        self.assertEqual(r["verified_stream_fnv1a64"], baseline["verified_stream_fnv1a64"])

    def test_gather_never_silently_copies_ineligible_sources(self):
        with self.assertRaisesRegex(RuntimeError, "not eligible"):
            run_probe("--policy=gather", "--ownership=alternating")

    def test_frame_and_lease_boundaries(self):
        r = run_probe("--policy=gather", "--total-bytes=20000", "--fields=1", "--max-sge=16")[0]
        self.assertEqual((r["source_leases"], r["frames"]), (3, 5))
        self.assertEqual(r["effective_frame_payload_limit"], 4072)

    def test_unaligned_slices_are_bounded_not_registration_claims(self):
        r = run_probe("--total-bytes=16384", "--fields=1", "--offset=63", "--max-sge=16")[0]
        baseline = run_probe("--total-bytes=16384", "--fields=1", "--policy=copy")[0]
        self.assertEqual(r["source_leases"], 3)
        self.assertEqual(r["verified_stream_fnv1a64"], baseline["verified_stream_fnv1a64"])
        self.assertIn("no_registration", r["scope"])

    def test_peer_receive_and_provider_message_caps(self):
        rx = run_probe("--fields=1", "--policy=gather", "--peer-rx-bytes=256")[0]
        provider = run_probe("--fields=1", "--policy=gather", "--provider-max-message=152")[0]
        self.assertEqual((rx["effective_frame_payload_limit"], rx["frames"]), (256, 8))
        self.assertEqual((provider["effective_frame_payload_limit"], provider["frames"]), (128, 16))

    def test_invalid_capacity_and_configuration(self):
        for arg in ("--max-sge=1", "--max-sge=65", "--offset=8192",
                    "--fields=0", "--total-bytes=0", "--payload-limit=4073",
                    "--peer-rx-bytes=0", "--provider-max-message=24", "--fields=-1"):
            with self.subTest(arg=arg), self.assertRaises(RuntimeError):
                run_probe(arg)

    def test_source_pool_budget_does_not_expand_without_bound(self):
        with self.assertRaisesRegex(RuntimeError, "source pool capacity"):
            run_probe("--total-bytes=2", "--fields=2", "--slot-bytes=67108864")

    def test_frame_budget_is_explicit(self):
        with self.assertRaisesRegex(RuntimeError, "frame count"):
            run_probe("--total-bytes=65537", "--fields=1", "--slot-bytes=131072",
                      "--payload-limit=1", "--policy=gather")

    def test_fixed_total_matrix_same_bytes_all_policies(self):
        rows = run_probe("--matrix", "--max-sge=8")
        self.assertEqual(len(rows), 18)
        self.assertEqual(len({r["verified_stream_fnv1a64"] for r in rows}), 1)
        for r in rows:
            self.assertEqual(r["copied_bytes"] + r["borrowed_bytes"], 2048)
            self.assertNotIn("measurement", r)

    def test_empty_fields_do_not_add_spurious_payload_sges(self):
        r = run_probe("--total-bytes=3", "--fields=32", "--policy=gather", "--max-sge=4")[0]
        self.assertEqual((r["source_leases"], r["frames"], r["sges"]), (3, 1, 4))

    def test_real_cpu_measurements_have_explicit_exclusions(self):
        r = run_probe("--policy=copy", "--iterations=2000", timing=True)[0]
        self.assertGreater(r["measurement"]["memcpy_phase"]["thread_cpu_ns_per_iteration"], 0)
        self.assertGreater(r["measurement"]["descriptor_phase"]["thread_cpu_ns_per_iteration"], 0)
        self.assertIn("DMA", r["measurement"]["excludes"])
        borrowed = run_probe("--policy=gather", "--iterations=2000", timing=True)[0]
        self.assertIsNone(borrowed["measurement"]["memcpy_phase"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=Path)
    args, rest = parser.parse_known_args()
    with tempfile.TemporaryDirectory(prefix="sg-probe-test-") as temp:
        BINARY = args.binary
        if BINARY is None:
            BINARY = Path(temp) / "sg-probe"
            subprocess.run(["c++", "-std=c++20", "-O3", "-DNDEBUG", "-Wall", "-Wextra", "-Werror",
                            str(Path(__file__).with_name("ScatterGatherProbe.cpp")), "-o", str(BINARY)],
                           check=True)
        unittest.main(argv=[__file__, *rest])
