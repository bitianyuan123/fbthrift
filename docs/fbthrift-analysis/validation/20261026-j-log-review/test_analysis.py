import copy
import json
import unittest

import analyze


class LogReviewTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.evidence = analyze.analyze()

    def test_trailing_prompt_is_not_an_experiment(self):
        duplicate = self.evidence["duplicate_review"]
        self.assertTrue(duplicate["old_file_is_exact_byte_prefix"])
        self.assertTrue(duplicate["json_records_identical"])
        self.assertTrue(duplicate["decoded_measurements_identical"])
        self.assertEqual(duplicate["new_experiments"], 0)
        self.assertEqual(duplicate["unique_control_runs"], 6)
        self.assertEqual(duplicate["json_record_count"], 393)

    def test_conflicting_reprint_is_rejected(self):
        scope = {"event": "scope", "columns": {"run": ["run_id", "status"]}}
        row = {"event": "run", "c": 0, "r": 0, "v": ["one", "completed"]}
        changed = copy.deepcopy(row)
        changed["v"][1] = "failed"
        with self.assertRaisesRegex(ValueError, "conflicting reprint"):
            analyze.decode("\n".join(json.dumps(r) for r in (scope, row, changed)))

    def test_client_thread_inventory_and_switch_concentration(self):
        self.assertEqual(self.evidence["limits"]["client_omitted_thread_records"], 0)
        self.assertEqual(self.evidence["limits"]["server_omitted_thread_records"], 18)
        summary = self.evidence["summary"]
        key = "client_highest_cpu_thread_voluntary_ctxt_switches"
        self.assertEqual(summary[key]["shared_0"]["median"], 602043)
        self.assertEqual(summary[key]["shared_1"]["median"], 1587081)
        key = "client_other_printed_threads_voluntary_switches"
        self.assertEqual(summary[key]["shared_0"]["median"], 9518)
        self.assertEqual(summary[key]["shared_1"]["median"], 9511)

    def test_all_runs_completed_and_zero_errors(self):
        for run in self.evidence["runs"]:
            self.assertEqual(run["run"]["value"]["status"], "completed")
            for key in ("error", "timeout", "cancelled"):
                self.assertEqual(run["rpc"]["value"][key], 0)
            self.assertAlmostEqual(run["derived"]["qps_recomputed"], run["rpc"]["value"]["successful_rpc_per_second"])
            self.assertAlmostEqual(run["derived"]["cpu_us_per_rpc"] / 1e6, run["resource"]["value"]["cpu_seconds_per_successful_rpc"])

    def test_thread_and_process_windows_remain_separate(self):
        for run in self.evidence["runs"]:
            thread_count = run["derived"]["client"]["highest_cpu_thread"]["value"]["voluntary_ctxt_switches"]
            business_count = run["resource"]["value"]["voluntary_context_switches"]
            self.assertNotEqual(thread_count, business_count)
        self.assertIn("not process resource", self.evidence["limits"]["thread_window"])


if __name__ == "__main__":
    unittest.main()
