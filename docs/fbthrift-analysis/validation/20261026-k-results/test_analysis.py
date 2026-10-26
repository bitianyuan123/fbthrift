import unittest

import analyze


class KResultTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.evidence = analyze.analyze()

    def test_target_population_and_identity_are_complete(self):
        checks = self.evidence["checks"]
        self.assertEqual((checks["functional_completed"], checks["unique_controls"], checks["new_executions"]), (31, 6, 37))
        self.assertEqual(checks["functional_missing"], 0)
        self.assertEqual(checks["controls_completed"], 6)
        self.assertEqual(checks["controls_transport_valid"], 6)
        self.assertEqual(checks["controls_features_valid"], 6)
        self.assertEqual(checks["identity_records"], 12)
        self.assertEqual(checks["identity_binary_groups_by_role"], {"client": 1, "server": 1})
        self.assertEqual(checks["business_errors_timeouts_cancelled"], {"error": 0, "timeout": 0, "cancelled": 0})
        self.assertTrue(checks["completion_marker_present"])

    def test_continuations_are_observed_not_inferred_from_missing_fields(self):
        self.assertTrue(self.evidence["checks"]["all_continuation_counter_contributors_equal_four"])
        for run in self.evidence["runs"]:
            for side in ("client", "server"):
                value = run["transport"][side]["value"]["poll_timer_due_continuations"]
                if run["shared_poll_timer"]:
                    self.assertGreater(value, 0)
                else:
                    self.assertEqual(value, 0)

    def test_recomputed_resource_and_throughput_values_match_printed_values(self):
        for run in self.evidence["runs"]:
            self.assertAlmostEqual(run["derived"]["qps"], run["rpc"]["value"]["successful_rpc_per_second"])
            self.assertAlmostEqual(run["derived"]["client_cpu_us_per_rpc"] / 1e6, run["resource"]["value"]["cpu_seconds_per_successful_rpc"])
            self.assertEqual(run["cpu_bounds"]["server"]["value"]["status"], "not_computed")

    def test_nonoverlap_does_not_hide_worst_latency_outlier(self):
        summary = self.evidence["summary"]
        self.assertGreater(summary["qps"]["shared_1"]["min"], summary["qps"]["shared_0"]["max"])
        self.assertLess(summary["client_cpu_us_per_rpc"]["shared_1"]["max"], summary["client_cpu_us_per_rpc"]["shared_0"]["min"])
        self.assertGreater(summary["max_rtt_ms"]["shared_1"]["max"], summary["max_rtt_ms"]["shared_0"]["max"])
        self.assertAlmostEqual(summary["max_rtt_ms"]["shared_1"]["max"], 9.886763)

    def test_batching_regression_and_window_boundaries_are_preserved(self):
        summary = self.evidence["summary"]
        self.assertLess(summary["client_send_wrs_per_post_call"]["shared_1"]["max"], 9)
        self.assertGreater(summary["client_send_wrs_per_post_call"]["shared_0"]["min"], 15)
        for run in self.evidence["runs"]:
            self.assertNotEqual(run["derived"]["client"]["highest_cpu_thread"]["value"]["voluntary_ctxt_switches"], run["resource"]["value"]["voluntary_context_switches"])
        self.assertEqual(self.evidence["checks"]["omitted_threads_by_role"], {"client": 0, "server": 18})

    def test_cross_version_observation_is_explicitly_not_patch_isolation(self):
        cross = self.evidence["cross_version_J_to_K"]
        self.assertIn("Not isolated", cross["scope"])
        self.assertNotEqual(cross["metrics"]["qps"]["shared_0"]["observed_change_percent"], 0)


if __name__ == "__main__":
    unittest.main()
