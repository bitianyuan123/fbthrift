#!/usr/bin/env python3
"""Check deployment refusal and build evidence without SSH or URMA hardware."""
import ast
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import types
import unittest
from unittest import mock


ENTRY = Path(__file__).with_name("run-server1.sh")
PYTHON_SOURCE = ENTRY.read_text().split("<<'PY'\n", 1)[1].rsplit("\nPY\n", 1)[0]
TREE = ast.parse(PYTHON_SOURCE, filename=str(ENTRY))
DEFINITIONS = ast.Module(body=[node for node in TREE.body if not isinstance(node, ast.Try)],
                         type_ignores=[])
NAMESPACE = {"__name__": "entry_test_functions"}
saved_argv = sys.argv
try:
    sys.argv = ["entry_test.py", str(ENTRY)]
    exec(compile(DEFINITIONS, str(ENTRY), "exec"), NAMESPACE)
finally:
    sys.argv = saved_argv
deploy = next(node for node in TREE.body
              if isinstance(node, ast.FunctionDef) and node.name == "deploy_peer")
EXTRACT_SOURCE = next(ast.literal_eval(node.value) for node in ast.walk(deploy)
                      if isinstance(node, ast.Assign)
                      and any(isinstance(target, ast.Name) and target.id == "extract"
                              for target in node.targets))


class EntryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="fbthrift-entry-test-")
        self.root = Path(self.temporary.name)
        NAMESPACE["ROOT"] = self.root

    def tearDown(self):
        self.temporary.cleanup()

    def test_execution_environment_accepts_uninjected_asserting_python(self):
        with mock.patch.dict(os.environ, {"LD_PRELOAD": "", "LD_AUDIT": ""}), \
                mock.patch.object(sys, "flags", types.SimpleNamespace(optimize=0)):
            NAMESPACE["validate_execution_environment"]()

    def test_execution_environment_rejects_injected_loader(self):
        for name in ("LD_PRELOAD", "LD_AUDIT"):
            with self.subTest(name=name), \
                    mock.patch.dict(os.environ, {"LD_PRELOAD": "", "LD_AUDIT": "", name: "/test/lib.so"}):
                with self.assertRaisesRegex(RuntimeError, "unset " + name):
                    NAMESPACE["validate_execution_environment"]()

    def test_execution_environment_rejects_disabled_assertions_before_hardware(self):
        with mock.patch.dict(os.environ, {"LD_PRELOAD": "", "LD_AUDIT": ""}), \
                mock.patch.object(sys, "flags", types.SimpleNamespace(optimize=1)), \
                mock.patch.dict(NAMESPACE, run=mock.Mock()) as patched:
            with self.assertRaisesRegex(RuntimeError, "Python assertions are disabled"):
                NAMESPACE["preflight"](None, self.root, need_build=False)
            patched["run"].assert_not_called()

    def archive(self):
        content = io.BytesIO()
        with tarfile.open(fileobj=content, mode="w") as archive:
            item = tarfile.TarInfo("install/bin/payload")
            item.size = 4
            archive.addfile(item, io.BytesIO(b"test"))
        return content.getvalue()

    def extract(self, destination, env=None):
        return subprocess.run([sys.executable, "-c", EXTRACT_SOURCE, str(destination)],
                              input=self.archive(), capture_output=True, env=env)

    def test_empty_peer_is_marked_and_owned_peer_can_be_updated(self):
        destination = self.root / "peer"
        first = self.extract(destination)
        self.assertEqual(first.returncode, 0, first.stderr.decode())
        self.assertEqual(json.loads((destination / ".fbthrift-lab-owned").read_text())["purpose"],
                         "fbthrift-transport-lab")
        self.assertEqual((destination / "install/bin/payload").read_bytes(), b"test")
        second = self.extract(destination)
        self.assertEqual(second.returncode, 0, second.stderr.decode())

    def test_empty_and_owned_binary_peer_do_not_need_git(self):
        destination = self.root / "binary-only-peer"
        environment = dict(os.environ, PATH="/nonexistent-tool-directory")
        for _ in range(2):
            result = self.extract(destination, env=environment)
            self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual((destination / "install/bin/payload").read_bytes(), b"test")

    def test_peer_rejects_symlink_install_even_within_private_root(self):
        destination = self.root / "peer"
        destination.mkdir()
        (destination / ".fbthrift-lab-owned").write_text('{"purpose":"fbthrift-transport-lab"}')
        original = destination / "source/bin"
        original.mkdir(parents=True)
        (original / "payload").write_bytes(b"keep")
        (destination / "install").symlink_to(destination / "source", target_is_directory=True)
        result = self.extract(destination)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((original / "payload").read_bytes(), b"keep")

    def test_unowned_nonempty_peer_is_unchanged(self):
        destination = self.root / "peer"
        destination.mkdir()
        sentinel = destination / "existing-project"
        sentinel.write_text("keep")
        result = self.extract(destination)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Nonempty peer directory", result.stderr.decode())
        self.assertEqual(list(destination.iterdir()), [sentinel])
        self.assertEqual(sentinel.read_text(), "keep")

    def test_realpath_and_marker_symlink_are_rejected(self):
        original = self.root / "redis-project"
        original.mkdir()
        link = self.root / "peer"
        link.symlink_to(original, target_is_directory=True)
        result = self.extract(link)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Redis/Valkey", result.stderr.decode())
        self.assertEqual(list(original.iterdir()), [])
        link.unlink()
        link.mkdir()
        external_marker = self.root / "marker"
        external_marker.write_text('{"purpose":"fbthrift-transport-lab"}')
        (link / ".fbthrift-lab-owned").symlink_to(external_marker)
        result = self.extract(link)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("symlink", result.stderr.decode())
        self.assertFalse((link / "install").exists())

    def test_system_directory_is_rejected_before_extract(self):
        result = self.extract("/usr")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("system destination", result.stderr.decode())

    def test_source_root_requires_verified_bundle_or_marker(self):
        with self.assertRaisesRegex(RuntimeError, "Unowned project"):
            NAMESPACE["ensure_owned_root"](False)
        NAMESPACE["ensure_owned_root"](True)
        NAMESPACE["ensure_owned_root"](False)

    def completed_fixture(self):
        work = self.root / ".build-fbthrift-lab"
        binary = work / "build/bin/test-target"
        binary.parent.mkdir(parents=True)
        binary.write_bytes(b"compiled artifact")
        manifest = work / "build-manifest.json"
        (self.root / "thrift").mkdir()
        (self.root / "thrift/CMakeLists.txt").write_text("# fixture\n")
        (self.root / "build/deps/github_hashes").mkdir(parents=True)
        source = NAMESPACE["current_source_identity"]()
        manifest.write_text(json.dumps({"compiler": "fixture", "source_identity": source}))
        headers = {"urma_api.h": "fixture-header-sha256"}
        completed = {
            "build_manifest_sha256": NAMESPACE["digest"](manifest),
            "sdk_headers": headers, "source_identity": source,
            "artifacts": {"test-target": {"path": str(binary),
                                         "sha256": NAMESPACE["digest"](binary)}},
        }
        stamp = work / "completed-build.json"
        stamp.write_text(json.dumps(completed))
        report = {"urma": {"header_sha256": headers.copy()}}
        return binary, manifest, stamp, report

    def test_completed_build_accepts_exact_evidence(self):
        binary, _, _, report = self.completed_fixture()
        result = NAMESPACE["verified_build_artifacts"](["test-target"], report, self.root)
        self.assertEqual(result, {"test-target": binary})

    def test_completed_build_rejects_modified_binary(self):
        binary, _, _, report = self.completed_fixture()
        binary.write_bytes(b"other artifact")
        with self.assertRaisesRegex(RuntimeError, "Built artifact differs"):
            NAMESPACE["verified_build_artifacts"](["test-target"], report, self.root)

    def test_completed_build_rejects_changed_sdk_and_manifest(self):
        _, manifest, _, report = self.completed_fixture()
        report["urma"]["header_sha256"]["urma_api.h"] = "new sdk"
        with self.assertRaisesRegex(RuntimeError, "SDK headers differ"):
            NAMESPACE["verified_build_artifacts"](["test-target"], report, self.root)
        manifest.write_text('{"compiler":"different"}')
        with self.assertRaisesRegex(RuntimeError, "Build manifest differs"):
            NAMESPACE["verified_build_artifacts"](["test-target"], report, self.root)

    def test_completed_build_rejects_missing_record_and_target(self):
        with self.assertRaisesRegex(RuntimeError, "No completed-build"):
            NAMESPACE["verified_build_artifacts"](["test-target"], {}, self.root)
        _, _, _, report = self.completed_fixture()
        with self.assertRaisesRegex(RuntimeError, "No completed build evidence"):
            NAMESPACE["verified_build_artifacts"](["missing"], report, self.root)

    def test_device_inventory_checks_exact_device_eid_and_ctp(self):
        args = types.SimpleNamespace(urma_device="bonding_dev_0", urma_eid_index=0,
                                     expected_eid="")
        payload = """name : bonding_dev_0
eid0 : 4245:4944::100:0
priority : 0 1
tp_type : RTP CTP
max_jfs_depth : 128
max_jfr_depth : 128
max_jfc_depth : 256
max_msg_size : 4096
max_jfs_sge : 2
max_jfr_sge : 1
"""
        result = NAMESPACE["device_capabilities"](payload, args)
        self.assertEqual(result["ctp_priorities"], [1])
        for replacement in (
                payload.replace("bonding_dev_0", "bonding_dev_00"),
                payload.replace("4245:4944::100:0", "::"),
                payload.replace("RTP CTP", "RTP RTP"),
                payload.replace("max_jfc_depth : 256", "max_jfc_depth : 128")):
            with self.assertRaises(RuntimeError):
                NAMESPACE["device_capabilities"](replacement, args)

    def test_generated_strict_plan_is_bounded_and_comparison_keeps_c16(self):
        output = self.root / "plans"
        result = subprocess.run(
            ["bash", str(ENTRY), "--plan-only", "--scale=full", "--output", str(output)],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        strict = json.loads((output / "two-host-strict-noop-plan.json").read_text())
        comparison = json.loads((output / "two-host-plan.json").read_text())
        local = json.loads((output / "local-urma-plan.json").read_text())
        self.assertEqual(strict["matrix"], {"inflight": [1, 2, 4], "connections": [1]})
        self.assertEqual(comparison["matrix"], {"inflight": [1, 4, 16], "connections": [1, 4]})
        self.assertIn("legacy strict noop", strict["purpose"])
        for role in ("server", "client"):
            self.assertIn("--urma_strict_zero_copy=true", strict[role]["argv"])
            self.assertIn("--urma_strict_zero_copy=false", comparison[role]["argv"])
        for plan, expected in ((strict, 12), (comparison, 120), (local, 10)):
            count = (len(plan["cases"]) * len(plan["matrix"]["inflight"]) *
                     len(plan["matrix"]["connections"]) * plan["repeats"])
            self.assertEqual(count, expected)


    def git_fixture(self, root):
        (root / "thrift/lib/cpp2/server").mkdir(parents=True)
        (root / "thrift/CMakeLists.txt").write_text("# fixture\n")
        (root / "thrift/lib/cpp2/server/ThriftServer.h").write_text("// fixture\n")
        (root / "build/deps/github_hashes").mkdir(parents=True)
        # Exercise the project's actual ignore policy, not a test-only allowlist.
        (root / ".gitignore").write_bytes((ENTRY.parents[2] / ".gitignore").read_bytes())
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run(["git", "-C", str(root), "add", "."], check=True)
        subprocess.run(["git", "-C", str(root), "-c", "user.name=entry-test",
                        "-c", "user.email=entry-test@example.invalid", "commit", "-qm", "fixture"], check=True)

    def test_clean_dedicated_clone_needs_no_manual_marker(self):
        self.git_fixture(self.root)
        NAMESPACE["ensure_owned_root"](False)
        self.assertTrue((self.root / ".fbthrift-lab-owned").is_file())

    def test_dirty_clone_is_not_claimed(self):
        self.git_fixture(self.root)
        (self.root / "thrift/CMakeLists.txt").write_text("changed")
        with self.assertRaisesRegex(RuntimeError, "clean dedicated"):
            NAMESPACE["ensure_owned_root"](False)
        self.assertFalse((self.root / ".fbthrift-lab-owned").exists())

    def test_local_editor_settings_do_not_block_first_claim(self):
        self.git_fixture(self.root)
        settings = self.root / ".vscode/settings.json"
        settings.parent.mkdir()
        content = '{"editor.tabSize": 4}\n'
        settings.write_text(content)
        NAMESPACE["ensure_owned_root"](False)
        self.assertTrue((self.root / ".fbthrift-lab-owned").is_file())
        self.assertEqual(settings.read_text(), content)

    def test_editor_settings_do_not_hide_source_changes_or_other_untracked_files(self):
        for name, tracked in (("thrift/CMakeLists.txt", True),
                              ("thrift/new.cpp", False),
                              (".vscode-backup/settings.json", False)):
            with self.subTest(name=name):
                root = self.root / str(tracked) / name.replace("/", "_")
                self.git_fixture(root)
                settings = root / ".vscode/settings.json"
                settings.parent.mkdir()
                settings.write_text("{}")
                changed = root / name
                changed.parent.mkdir(parents=True, exist_ok=True)
                changed.write_text("changed\n")
                with mock.patch.dict(NAMESPACE, ROOT=root):
                    with self.assertRaisesRegex(RuntimeError, "clean dedicated"):
                        NAMESPACE["ensure_owned_root"](False)
                self.assertFalse((root / ".fbthrift-lab-owned").exists())

    def test_tracked_editor_settings_changes_still_block_first_claim(self):
        self.git_fixture(self.root)
        settings = self.root / ".vscode/settings.json"
        settings.parent.mkdir()
        settings.write_text("{}")
        subprocess.run(["git", "-C", str(self.root), "add", "-f", ".vscode/settings.json"], check=True)
        subprocess.run(["git", "-C", str(self.root), "-c", "user.name=entry-test",
                        "-c", "user.email=entry-test@example.invalid", "commit", "-qm", "tracked editor config"], check=True)
        settings.write_text('{"editor.tabSize": 8}')
        self.assertFalse(NAMESPACE["clean_checkout"](self.root))

    def test_peer_editor_settings_survive_private_binary_deployment(self):
        destination = self.root / "peer-clone"
        self.git_fixture(destination)
        settings = destination / ".vscode/settings.json"
        settings.parent.mkdir()
        content = '{"editor.tabSize": 2}\n'
        settings.write_text(content)
        result = self.extract(destination)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual((destination / "install/bin/payload").read_bytes(), b"test")
        self.assertEqual(settings.read_text(), content)

    def test_clean_peer_clone_accepts_private_binary_deployment(self):
        destination = self.root / "peer-clone"
        self.git_fixture(destination)
        result = self.extract(destination)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual((destination / "install/bin/payload").read_bytes(), b"test")
        self.assertEqual((destination / "thrift/CMakeLists.txt").read_text(), "# fixture\n")

    def test_peer_deployment_does_not_overwrite_different_tracked_file(self):
        destination = self.root / "peer-clone"
        self.git_fixture(destination)
        target = destination / "install/bin/payload"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"keep")
        subprocess.run(["git", "-C", str(destination), "add", "-f", "install/bin/payload"], check=True)
        subprocess.run(["git", "-C", str(destination), "-c", "user.name=entry-test",
                        "-c", "user.email=entry-test@example.invalid", "commit", "-qm", "tracked fixture"], check=True)
        result = self.extract(destination)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("tracked source differs", result.stderr.decode())
        self.assertEqual(target.read_bytes(), b"keep")

    def test_source_layout_supports_checkout_and_old_bundle(self):
        (self.root / "thrift").mkdir()
        (self.root / "thrift/CMakeLists.txt").write_text("fixture")
        (self.root / "build/deps/github_hashes").mkdir(parents=True)
        self.assertEqual(NAMESPACE["source_root"](self.root), self.root)
        bundle = self.root / "bundle"
        checkout = bundle / "fbthrift"
        (checkout / "thrift").mkdir(parents=True)
        (checkout / "thrift/CMakeLists.txt").write_text("fixture")
        (checkout / "build/deps/github_hashes").mkdir(parents=True)
        self.assertEqual(NAMESPACE["source_root"](bundle), checkout)

    def test_completed_build_rejects_changed_or_added_source(self):
        _, _, _, report = self.completed_fixture()
        (self.root / "thrift/new.cpp").write_text("new input")
        with self.assertRaisesRegex(RuntimeError, "Current source differs"):
            NAMESPACE["verified_build_artifacts"](["test-target"], report, self.root)

    def test_quick_workflow_contains_all_plans_but_runs_selected_suites(self):
        output = self.root / "quick-plans"
        result = subprocess.run(
            ["bash", str(ENTRY), "--plan-only", "--suites=perf-stat", "--duration-ms=4321",
             "--warmup-ms=123", "--repeats=3", "--output", str(output)],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        workflow = json.loads((output / "workflow-index.json").read_text())
        entries = {entry["id"]: entry for entry in workflow["plans"]}
        self.assertEqual([entry["id"] for entry in workflow["plans"][:2]], ["v2-functional", "v3-functional"])
        for name in ("v2-functional", "v3-functional", "v2-perf-stat"):
            self.assertTrue(entries[name]["selected"])
            self.assertEqual(entries[name]["status"], "not_executed")
        self.assertFalse(entries["v2-comparison"]["selected"])
        self.assertEqual(entries["v2-comparison"]["status"], "skipped")
        self.assertEqual(entries["v2-comparison"]["duration_ms"], 4321)
        self.assertEqual(entries["v2-comparison"]["warmup_ms"], 123)
        self.assertEqual(entries["v2-comparison"]["repeats"], 3)
        self.assertEqual(entries["v2-comparison"]["process_pair_runs"], 48)
        churn = json.loads(Path(entries["v3-churn"]["plan"]).read_text())
        self.assertEqual({case["connections"] for case in churn["cases"]}, {1, 4})
        self.assertEqual({case["connection_rounds"] for case in churn["cases"]}, {5})
        self.assertTrue(all(stage["status"] == "not_executed" for stage in workflow["stage_status"].values()))
        self.assertFalse((output / "preflight.json").exists())
        self.assertFalse((output / "results").exists())
        self.assertEqual(workflow["source_root"], str(ENTRY.resolve().parents[2]))

    def test_failed_functional_blocks_later_workload(self):
        output = self.root / "execution"
        output.mkdir()
        entries = [{"id": name, "selected": True, "status": "not_executed", "suite": suite,
                    "run_command": ["must-not-run"], "result_dir": str(output / name), "process_pair_runs": 1}
                   for name, suite in (("v2-functional", "functional"), ("v2-comparison", "baseline"))]
        workflow = {"plans": entries, "stage_status": {}}
        with mock.patch.dict(NAMESPACE, {"run": mock.Mock(side_effect=RuntimeError("injected failure"))}):
            self.assertFalse(NAMESPACE["execute_workflow"](output, workflow, {}))
        self.assertEqual(entries[0]["status"], "failed")
        self.assertEqual(entries[1]["status"], "blocked")

    def test_profiler_zero_exit_without_two_endpoint_artifacts_is_incomplete(self):
        results = self.root / "profiles/run-1"
        results.mkdir(parents=True)
        (results / "run.json").write_text(json.dumps({"run_id": "run-1", "profiles": {
            role: {"status": "valid_tool_exit", "returncode": 0} for role in ("server", "client")}}))
        entry = {"suite": "perf-stat", "result_dir": str(results.parent)}
        self.assertEqual(NAMESPACE["capture_quality"](entry)["status"], "incomplete")
        for role in ("server", "client"):
            (results / role).mkdir()
            (results / role / (role + ".perf-stat.txt")).write_text("123;task-clock\n")
        self.assertEqual(NAMESPACE["capture_quality"](entry)["status"], "recorded")
        execution = json.loads((results / "run.json").read_text())
        execution["profiles"]["client"]["status"] = "permission_denied"
        (results / "run.json").write_text(json.dumps(execution))
        self.assertEqual(NAMESPACE["capture_quality"](entry)["status"], "incomplete")

    def test_perf_stat_unsupported_events_are_not_recorded_as_success(self):
        results = self.root / "profiles/run-1"
        results.mkdir(parents=True)
        (results / "run.json").write_text(json.dumps({"run_id": "run-1", "profiles": {
            role: {"status": "valid_tool_exit", "returncode": 0} for role in ("server", "client")}}))
        for role in ("server", "client"):
            (results / role).mkdir()
            (results / role / (role + ".perf-stat.txt")).write_text("<not counted>;;cycles\n<not supported>;;cache-misses\n")
        result = NAMESPACE["capture_quality"]({"suite": "perf-stat", "result_dir": str(results.parent)})
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["runs"][0]["roles"]["client"]["event_evidence"],
                         {"numeric_events": 0, "not_supported": 1, "not_counted": 1})

    def test_results_can_be_relocated_within_recorded_workflow_root(self):
        workflow = {"artifact_root": "/server1/original", "plans": [
            {"id": "v2-comparison", "result_dir": "/server1/original/results/v2-comparison",
             "result_relative": "results/v2-comparison"}]}
        NAMESPACE["relocate_results"](workflow, self.root)
        self.assertEqual(workflow["plans"][0]["result_dir"], str(self.root / "results/v2-comparison"))
        self.assertEqual(workflow["recorded_artifact_root"], "/server1/original")

    def test_relocated_index_rejects_escaped_or_inconsistent_results(self):
        for path, relative in (("/outside/results/x", "results/x"),
                               ("/server1/original/results/x", "../elsewhere"),
                               ("/server1/original/results/x", "results/y")):
            workflow = {"artifact_root": "/server1/original", "plans": [
                {"id": "x", "result_dir": path, "result_relative": relative}]}
            with self.assertRaises(RuntimeError):
                NAMESPACE["relocate_results"](workflow, self.root)

    def test_analysis_only_does_not_require_hardware_or_ssh(self):
        prior = self.root / "prior"
        prior.mkdir()
        (prior / "workflow-index.json").write_text(json.dumps({"schema_version": 1, "plans": [], "stage_status": {}}))
        output = self.root / "offline-analysis"
        result = subprocess.run(["bash", str(ENTRY), "--stages=analyze", "--results", str(prior),
                                 "--output", str(output)], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((output / "preflight.json").exists())
        self.assertFalse((output / "peer-preflight.json").exists())
        index = json.loads((output / "workflow-index.json").read_text())
        self.assertEqual(index["stage_status"]["deploy"]["status"], "skipped")


if __name__ == "__main__":
    unittest.main()
