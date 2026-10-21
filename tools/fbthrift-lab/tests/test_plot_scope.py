"""Do not silently label new transport matrices as historical TCP results."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plot_results import validate_plot_scope


class PlotScopeTests(unittest.TestCase):
    def fixture(self):
        return {"aggregate": [{"parameters": {}}], "runs": [{
            "status": "completed", "transport_validation": {"status": "valid"},
            "parameters": {"connections": 1, "method": "echo_cpu", "payload_bytes": 64},
            "roles": {"client": {"summaries": [{"arrival": {"load_model": "closed_loop"},
                                                "raw_summary": {"transport": "tcp"}}]}},
        }]}

    def test_recorded_tcp_single_connection_matrix_is_accepted(self):
        validate_plot_scope(self.fixture())

    def test_urma_and_mixed_transports_are_rejected(self):
        for mixed in (False, True):
            with self.subTest(mixed=mixed):
                data = self.fixture()
                if mixed:
                    data["runs"].append(copy.deepcopy(data["runs"][0]))
                data["runs"][-1]["roles"]["client"]["summaries"][0]["raw_summary"]["transport"] = "urma"
                with self.assertRaisesRegex(ValueError, "TCP/URMA comparison"):
                    validate_plot_scope(data)

    def test_empty_failed_and_unsupported_matrices_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "No measured"):
            validate_plot_scope({"runs": [], "aggregate": []})
        data = self.fixture()
        data["runs"][0]["status"] = "failed"
        with self.assertRaisesRegex(ValueError, "failed runs first"):
            validate_plot_scope(data)
        data = self.fixture()
        data["runs"][0]["parameters"]["connections"] = 4
        with self.assertRaisesRegex(ValueError, "single-connection"):
            validate_plot_scope(data)

    def test_missing_transport_and_open_loop_are_rejected(self):
        for mode, transport in (("closed_loop", None), ("open_loop", "tcp")):
            with self.subTest(mode=mode, transport=transport):
                data = self.fixture()
                summary = data["runs"][0]["roles"]["client"]["summaries"][0]
                summary["arrival"]["load_model"] = mode
                summary["raw_summary"]["transport"] = transport
                with self.assertRaisesRegex(ValueError, "TCP closed-loop evidence"):
                    validate_plot_scope(data)

    def test_extra_dimensions_cannot_silently_merge_curves(self):
        data = self.fixture()
        data["runs"][0]["parameters"]["iobuf_mode"] = "serialize_copy"
        with self.assertRaisesRegex(ValueError, "additional matrix dimensions"):
            validate_plot_scope(data)


if __name__ == "__main__":
    unittest.main()
