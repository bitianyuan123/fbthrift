#!/usr/bin/env python3
"""Allocation plans and observed-memory acceptance; no hugepage/device claim."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import analyze
import collect
import connection_pool_lab as pool_lab
import v2_plans
from test_v2_plans import fixture, argv_for


PAGE = 2 * 1024 * 1024  # Explicit synthetic test input, not a platform default.


def allocation(mode="hugetlb", requested="hugetlb", page=PAGE, requested_page=PAGE):
    return {"record_type": "transport_summary", "transport": "urma", "available": True,
            "memory_mode": mode, "requested_memory_mode": requested,
            "requested_hugepage_bytes": requested_page,
            "arena_logical_bytes": 10000,
            "arena_mapped_bytes": page if mode == "hugetlb" else 10000,
            "hugepage_bytes": page if mode == "hugetlb" else 0,
            "memory_fallback_reason": "hugetlb mmap failed" if requested == "prefer_hugetlb" and mode == "system" else None,
            "memory_fallback_errno": 12 if requested == "prefer_hugetlb" and mode == "system" else 0,
            "uncertain_posts": 0, "protocol_errors": 0, "write_errors": 0}


def validate(client, server=None, mode="hugetlb", page=PAGE):
    return analyze.validate_urma_features([client], [server or copy.deepcopy(client),
        {"record_type": "transport_coverage", "complete": True}], "urma",
        {"memory_mode": mode, "hugepage_bytes": str(page)})


class MemoryEvidenceTests(unittest.TestCase):
    def test_huge_requires_observed_both_sides_and_complete_fields(self):
        self.assertEqual(validate(allocation())["status"], "valid")
        for field in (*analyze.ARENA_FIELDS, "requested_memory_mode", "requested_hugepage_bytes",
                      "memory_fallback_reason", "memory_fallback_errno"):
            with self.subTest(field=field):
                bad = allocation()
                del bad[field]
                self.assertEqual(validate(allocation(), bad)["status"], "unverified")
        fallback = allocation("system", "prefer_hugetlb")
        self.assertEqual(validate(allocation(), fallback)["status"], "invalid")

    def test_invalid_sizes_and_explicit_page_mismatch_are_not_accepted(self):
        for values in ({"arena_logical_bytes": 0}, {"arena_mapped_bytes": PAGE + 1},
                       {"arena_mapped_bytes": PAGE * 2}, {"hugepage_bytes": 3},
                       {"arena_mapped_bytes": True}, {"arena_logical_bytes": "10000"},
                       {"requested_hugepage_bytes": False}):
            with self.subTest(values=values):
                bad = {**allocation(), **values}
                self.assertEqual(validate(bad)["status"], "invalid")
        larger = allocation(page=PAGE * 2)
        self.assertEqual(validate(larger)["status"], "invalid")
        automatic = allocation(page=PAGE * 2, requested_page=0)
        self.assertEqual(validate(automatic, page=0)["status"], "valid")

    def test_prefer_fallback_is_valid_only_with_reason_and_actual_system_evidence(self):
        fallback = allocation("system", "prefer_hugetlb")
        result = validate(fallback, mode="prefer_hugetlb")
        self.assertEqual(result["status"], "valid")
        self.assertEqual(result["observed"]["client"]["memory_fallback_connections"], 1)
        self.assertEqual(result["observed"]["client"]["arena_memory_profiles"][0]["memory_mode"], "system")
        self.assertEqual(result["hugetlb_evidence"]["status"], "system_or_mixed")
        fallback["memory_fallback_errno"] = 0  # An explicit budget rejection is not an OS errno.
        self.assertEqual(validate(fallback, mode="prefer_hugetlb")["status"], "valid")
        fallback["memory_fallback_reason"] = None
        self.assertEqual(validate(fallback, mode="prefer_hugetlb")["status"], "unverified")
        huge = allocation(requested="prefer_hugetlb")
        self.assertEqual(validate(huge, mode="prefer_hugetlb")["status"], "valid")
        self.assertEqual(validate(huge, mode="prefer_hugetlb")["hugetlb_evidence"]["status"],
                         "all_connections_hugetlb")

    def test_system_and_tcp_do_not_require_hugepages(self):
        system = allocation("system", "system", requested_page=0)
        self.assertEqual(validate(system, mode="system", page=0)["status"], "valid")
        system["hugepage_bytes"] = PAGE
        self.assertEqual(validate(system, mode="system", page=0)["status"], "invalid")
        self.assertEqual(analyze.validate_urma_features([], [], "tcp",
            {"memory_mode": "hugetlb", "hugepage_bytes": PAGE})["status"], "not_requested")

    def test_mixed_fallback_connection_counts_are_not_merged_or_summed_as_memory(self):
        huge, normal = allocation(requested="prefer_hugetlb"), allocation("system", "prefer_hugetlb")
        mostly_huge = analyze.arena_profiles([huge, huge, normal], count_connections=True)
        mostly_system = analyze.arena_profiles([huge, normal, normal], count_connections=True)
        self.assertNotEqual(mostly_huge, mostly_system)
        self.assertEqual(analyze.arena_profiles([huge, huge]), analyze.arena_profiles([huge]))

    def test_observed_mode_and_resolved_page_split_comparison_groups(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for index, (mode, size) in enumerate((("system", PAGE), ("hugetlb", PAGE),
                                                 ("hugetlb", PAGE * 2))):
                directory = root / str(index)
                record = allocation(mode, "prefer_hugetlb", size, requested_page=0)
                for role in ("client", "server"):
                    (directory / role).mkdir(parents=True)
                    items = [record]
                    if role == "client":
                        items.append({"record_type": "summary", "phase": "measure", "transport": "urma"})
                    else:
                        items += [{"record_type": "server_summary", "transport": "urma",
                                   "observed_transports": {"urma": 1}},
                                  {"record_type": "transport_coverage", "complete": True}]
                    (directory / role / (role + ".jsonl")).write_text(
                        "".join(json.dumps(item) + "\n" for item in items))
                (directory / "proc.jsonl").write_text("")
                (directory / "run.json").write_text(json.dumps({
                    "run_id": str(index), "status": "completed",
                    "parameters": {"transport": "urma", "memory_mode": "prefer_hugetlb", "hugepage_bytes": 0},
                    "effective_plan": {"expected_transport": "urma", "urma_requirements": {
                        "memory_mode": "prefer_hugetlb", "hugepage_bytes": 0}}}))
            result = analyze.analyze_matrix(root)
            self.assertEqual(len(result["aggregate"]), 3)
            self.assertTrue(all(run["status"] == "completed" for run in result["runs"]))
            self.assertTrue(all("observed_arena_memory" in group["parameters"] for group in result["aggregate"]))


class MemoryPlanTests(unittest.TestCase):
    def test_base_settings_are_inherited_and_tcp_keeps_system_control(self):
        base = fixture()
        for role in ("client", "server"):
            base[role]["argv"] += ["--urma_memory_mode=prefer_hugetlb", "--urma_hugepage_bytes=0"]
        plans = v2_plans.generate(base, "memory")
        for case in plans["functional"]["cases"]:
            expected = "prefer_hugetlb" if case["transport"] == "urma" else "system"
            self.assertEqual(case["memory_mode"], expected)
            for role in ("client", "server"):
                self.assertIn("--urma_memory_mode=" + expected, argv_for(plans["functional"], role, case))
            if case["transport"] == "urma":
                self.assertIsNone(case["estimated_mapped_arena_bytes_per_connection"])
        explicit = v2_plans.generate(base, "strict", memory_mode="hugetlb", hugepage_bytes=PAGE)
        case = next(c for c in explicit["functional"]["cases"] if c["transport"] == "urma")
        self.assertEqual(case["hugepage_bytes"], PAGE)
        self.assertEqual(case["estimated_mapped_arena_bytes_per_connection"] % PAGE, 0)

    def test_invalid_or_ambiguous_memory_modes_rejected(self):
        for mode, page in (("bogus", 0), ("system", PAGE), ("hugetlb", 12345), ("hugetlb", True)):
            with self.subTest(mode=mode, page=page), self.assertRaises(ValueError):
                v2_plans.generate(fixture(), "bad", memory_mode=mode, hugepage_bytes=page)
        base = fixture()
        base["client"]["argv"].append("--urma_memory_mode=hugetlb")
        with self.assertRaisesRegex(ValueError, "differ"):
            v2_plans.generate(base, "bad")

    def test_pool_rounds_once_but_private_rounds_every_connection(self):
        config = {"processes": 4, "pool_tx_slots": 5, "receive_windows": 4,
                  "tx_quota_per_connection": 4, "slot_bytes": 128, "transfer_mode": "write_imm",
                  "memory_mode": "hugetlb", "hugepage_bytes": PAGE}
        result = pool_lab.capacity_model(config)
        pool = result["pool_per_process"]
        self.assertLess(pool["logical_arena_bytes"], PAGE)
        self.assertEqual(pool["reserved_arena_bytes"], PAGE)
        self.assertEqual(result["private_per_connection_arena_reference_bytes_per_process"], 3 * PAGE)
        self.assertEqual(pool["rx_registration_alignment_padding_bytes"], 3136)
        self.assertEqual(result["private_rx_registration_padding_bytes_per_connection"], 3328)
        for budget, accepted in ((PAGE - 1, False), (PAGE, True)):
            self.assertEqual(pool_lab.capacity_model({**config, "max_bytes_per_process": budget})[
                "admission_checks"]["arena_within_budget"], accepted)
        fallback = pool_lab.capacity_model({**config, "memory_mode": "prefer_hugetlb",
                                           "max_bytes_per_process": PAGE - 1})
        self.assertTrue(fallback["admission_checks"]["arena_within_budget"])
        self.assertEqual(fallback["pool_per_process"]["reservation_status"], "system_fallback_required_by_budget")

    def test_unknown_default_is_never_assumed_two_megabytes(self):
        with self.assertRaisesRegex(ValueError, "resolved hugepage_bytes"):
            pool_lab.capacity_model({"memory_mode": "hugetlb"})
        model = pool_lab.capacity_model({"memory_mode": "prefer_hugetlb"})
        self.assertIsNone(model["pool_per_process"]["reserved_arena_bytes"])
        self.assertIsNone(model["modeled_total_arena_bytes"])
        self.assertIsNone(model["private_mapped_candidate_bytes_per_connection"])
        self.assertTrue(model["admission_checks"]["arena_within_budget"])
        plans = pool_lab.generate_plans(fixture(), "prefer", connection_counts=(1,),
                                       modes=("read",), memory_mode="prefer_hugetlb")
        case = next(c for c in plans["functional"]["cases"] if c["transport"] == "urma")
        self.assertEqual(case["memory_mode"], "prefer_hugetlb")
        self.assertIsNone(case["capacity_models"]["server"]["pool_per_process"]["reserved_arena_bytes"])

    def test_collector_preserves_pool_inventory_and_missing_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            page = root / "hugepages-1048576kB"
            page.mkdir()
            (page / "free_hugepages").write_text("7\n")
            result = collect.page_configuration(root, root / "nodes")
            self.assertEqual(result["hugetlb_pools"][str(page)]["free_hugepages"]["text"], "7\n")
            self.assertEqual(result["hugetlb_pools"][str(page)]["nr_hugepages"]["status"], "not_found")
            self.assertGreater(result["base_page_bytes"], 0)


if __name__ == "__main__":
    unittest.main()
