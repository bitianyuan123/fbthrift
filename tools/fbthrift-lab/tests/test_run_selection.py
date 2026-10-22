#!/usr/bin/env python3
"""A selection filters original matrix identities; it is never an implicit resume."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run


def plan():
    return {"schema_version": 1, "server": {"argv": ["server"]},
            "client": {"argv": ["client"]}, "cases": [{"size": n} for n in (64, 1024, 65536)],
            "repeats": 2, "randomize": True, "random_seed": 42,
            "profile": {"mode": "perf-record", "frequency": 99, "call_graph": "dwarf,8192",
                        "duration_seconds": 10, "decode_timeout_seconds": 300,
                        "detail": "summary", "inline": False}}


class RunSelectionTests(unittest.TestCase):
    def test_selection_validates_shape_types_uniqueness_and_bounds(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "selection.json"
            for value in ({}, [], True, 1, [True], [False], [1.0], ["1"], [-1], [0, 0], [3]):
                with self.subTest(value=value):
                    path.write_text(json.dumps(value))
                    with self.assertRaises(ValueError):
                        run.load_selection(path, 3)
            path.write_text("{broken")
            with self.assertRaises(ValueError):
                run.load_selection(path, 3)

    def test_selection_preserves_original_order_and_exact_input_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "indices.json"
            content = b'[4, 1]\n'
            path.write_bytes(content)
            selected = run.load_selection(path, 6)
            self.assertEqual(selected["requested_indices"], [4, 1])
            self.assertEqual(selected["indices"], [1, 4])
            self.assertEqual(selected["selection_sha256"], hashlib.sha256(content).hexdigest())
            self.assertEqual(selected["selection_file"], str(path.resolve()))
            self.assertEqual((selected["total_planned"], selected["selected_count"]), (6, 2))

    def test_runner_uses_original_indices_repeats_parameters_and_unchanged_plan(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, indices, output = root / "plan.json", root / "indices.json", root / "output"
            value = plan()
            content = json.dumps(value, separators=(",", ":")).encode()
            source.write_bytes(content)
            indices.write_text("[4,1]")
            points = run.matrix(value)
            arguments = ["run.py", str(source), "--output", str(output), "--indices-file", str(indices)]
            with mock.patch("sys.argv", arguments), \
                    mock.patch("run.execute", return_value={"status": "completed"}) as execute, \
                    mock.patch("run.analyze_matrix", return_value={}), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(run.main(), 0)
            self.assertEqual([call.args[4] for call in execute.call_args_list], [1, 4])
            for call, index in zip(execute.call_args_list, (1, 4)):
                self.assertEqual(call.args[0], value)
                self.assertEqual((call.args[2], call.args[3]), points[index])
            self.assertEqual(json.loads((output / "plan.json").read_text()), value)
            self.assertEqual(source.read_bytes(), content)
            saved = json.loads((output / "selection.json").read_text())
            self.assertEqual(saved["indices"], [1, 4])
            self.assertEqual(saved["plan_sha256"], hashlib.sha256(content).hexdigest())

    def test_validate_only_reports_selection_count_without_creating_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, indices, output = root / "plan.json", root / "indices.json", root / "output"
            source.write_text(json.dumps(plan()))
            indices.write_text("[1,4]")
            arguments = ["run.py", str(source), "--output", str(output),
                         "--indices-file", str(indices), "--validate-only"]
            stdout = io.StringIO()
            with mock.patch("sys.argv", arguments), mock.patch("run.execute") as execute, \
                    contextlib.redirect_stdout(stdout):
                self.assertEqual(run.main(), 0)
            self.assertEqual(json.loads(stdout.getvalue()), {"status": "valid", "cases": 6, "selected_count": 2})
            self.assertFalse(output.exists())
            execute.assert_not_called()

    def test_invalid_selection_and_existing_output_cannot_start_work(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, indices, output = root / "plan.json", root / "indices.json", root / "output"
            source.write_text(json.dumps(plan()))
            indices.write_text("[]")
            arguments = ["run.py", str(source), "--output", str(output), "--indices-file", str(indices)]
            with mock.patch("sys.argv", arguments), mock.patch("run.execute") as execute, \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                run.main()
            self.assertEqual(error.exception.code, 2)
            self.assertFalse(output.exists())
            execute.assert_not_called()
            indices.write_text("[0]")
            output.mkdir()
            marker = output / "existing-evidence"
            marker.write_text("preserve")
            with mock.patch("sys.argv", arguments), mock.patch("run.execute") as execute, \
                    self.assertRaises(FileExistsError):
                run.main()
            execute.assert_not_called()
            self.assertEqual(marker.read_text(), "preserve")

    def test_unselected_default_still_runs_all_and_emits_no_selection(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, output = root / "plan.json", root / "output"
            source.write_text(json.dumps(plan()))
            with mock.patch("sys.argv", ["run.py", str(source), "--output", str(output)]), \
                    mock.patch("run.execute", return_value={"status": "completed"}) as execute, \
                    mock.patch("run.analyze_matrix", return_value={}):
                self.assertEqual(run.main(), 0)
            self.assertEqual([call.args[4] for call in execute.call_args_list], list(range(6)))
            self.assertFalse((output / "selection.json").exists())

    def test_selection_does_not_bypass_diagnostic_failure_gate(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, indices = root / "plan.json", root / "indices.json"
            source.write_text(json.dumps(plan()))
            indices.write_text("[1,4]")
            for allowed in (False, True):
                failure = {"status": "failed", "workload_status": "completed",
                           "failures": [{"stage": "profile_decode" if allowed else "cleanup"}],
                           "artifact_retrieval": {role: {"status": "recorded"} for role in ("server", "client")},
                           "server_exit": {"returncode": 0}, "client_exit": {"returncode": 0}}
                arguments = ["run.py", str(source), "--output", str(root / str(allowed)),
                             "--indices-file", str(indices), "--continue-diagnostics"]
                with mock.patch("sys.argv", arguments), mock.patch("run.analyze_matrix", return_value={}), \
                        mock.patch("run.execute", side_effect=[failure, {"status": "completed"}]) as execute:
                    self.assertEqual(run.main(), 1)
                self.assertEqual([call.args[4] for call in execute.call_args_list], [1, 4] if allowed else [1])


if __name__ == "__main__":
    unittest.main()
