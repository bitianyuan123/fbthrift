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
        self.sdk_identity = {"mode": "installed", "path": "/fixture/sdk", "sha256": "fixture"}
        self.sdk_patch = mock.patch("urmalib.identity", return_value=self.sdk_identity)
        self.sdk_patch.start()
        NAMESPACE["ROOT"] = self.root

    def tearDown(self):
        self.sdk_patch.stop()
        self.temporary.cleanup()

    def test_tcp_pool_and_timing_tests_run_in_one_click_software_gate(self):
        check_node = next(node for node in TREE.body
                          if isinstance(node, ast.FunctionDef) and node.name == "check_binaries")
        names = next(ast.literal_eval(node.value) for node in ast.walk(check_node)
                     if isinstance(node, ast.Assign)
                     and any(isinstance(target, ast.Name) and target.id == "names"
                             for target in node.targets))
        required = (
            "fbthrift_urma_binding_test", "urma_folly_consumer",
            "fbthrift_tcp_tx_buffer_pool_test",
            "fbthrift_transport_lab_client_stage_test",
            "fbthrift_transport_lab_reply_timestamp_test",
        )
        targets = [ast.literal_eval(node.value) for node in ast.walk(TREE)
                   if isinstance(node, ast.Assign) and isinstance(node.value, ast.List)
                   and any(isinstance(target, ast.Name) and target.id == "targets"
                           for target in node.targets)]
        for name in required:
            self.assertIn(name, names)
            self.assertTrue(any(name in target for target in targets))
        directory = self.root / "bin"
        directory.mkdir()
        for binary in names:
            (directory / binary).write_bytes(b"test-placeholder")
        runner = mock.Mock(return_value="linked")
        with mock.patch.dict(NAMESPACE, run=runner):
            actual = NAMESPACE["check_binaries"](directory, self.root)
        for name in required:
            self.assertIn(name, actual)
            runner.assert_any_call([directory / name], log=self.root / f"{name}.log")

    def test_shared_sdk_is_copied_under_private_origin_lib(self):
        sdk = self.root / "external-sdk"
        sdk.mkdir()
        library = sdk / "liburmalab_core_v3.so.3.0.0"
        library.write_bytes(b"sdk-shared-image")
        output = self.root / "result"
        output.mkdir()
        linked = "liburmalab_core_v3.so.3 => " + str(library) + " (0x1)\nlibc.so.6 => /system/libc.so.6 (0x2)\n"
        with mock.patch.dict(NAMESPACE, run=mock.Mock(return_value=linked)):
            files = NAMESPACE["stage_sdk_runtime_libraries"]({"app": self.root/"app"}, output)
        self.assertEqual(list(files), ["liburmalab_core_v3.so.3"])
        self.assertEqual((self.root/"install/lib/liburmalab_core_v3.so.3").read_bytes(), library.read_bytes())
        self.assertEqual(json.loads((output/"sdk-runtime-libraries.json").read_text()), files)

    def test_shared_sdk_missing_dependency_is_explicit(self):
        output = self.root / "result"
        output.mkdir()
        with mock.patch.dict(NAMESPACE, run=mock.Mock(return_value="liburmalab_core_v3.so.3 => not found")):
            with self.assertRaisesRegex(RuntimeError, "Missing linked UrmaLib"):
                NAMESPACE["stage_sdk_runtime_libraries"]({"app": self.root/"app"}, output)

    def test_hugepage_inventory_separates_base_page_default_and_numa_pool(self):
        proc = self.root / 'proc'
        sysfs = self.root / 'sys'
        proc.mkdir()
        (proc / 'meminfo').write_text('Hugepagesize:    2048 kB\n')
        for path in ('kernel/mm/hugepages/hugepages-2048kB',
                     'devices/system/node/node1/hugepages/hugepages-2048kB'):
            directory = sysfs / path
            directory.mkdir(parents=True)
            (directory / 'free_hugepages').write_text('2\n')
        args = types.SimpleNamespace(urma_memory_mode='hugetlb', urma_hugepage_bytes=0, server_numa=1)
        with mock.patch.object(os, 'sysconf', return_value=65536):
            result = NAMESPACE['memory_inventory'](args, proc_root=proc, sys_root=sysfs)
        self.assertEqual(result['base_page_bytes'], 65536)
        self.assertEqual(result['selected_hugepage_bytes'], 2097152)
        self.assertEqual(result['sizes'][0]['numa']['free_hugepages'], 2)
        self.assertIsNone(result['strict_error'])
        (sysfs / 'devices/system/node/node1/hugepages/hugepages-2048kB/free_hugepages').write_text('0\n')
        empty = NAMESPACE['memory_inventory'](args, proc_root=proc, sys_root=sysfs)
        self.assertIsNone(empty['strict_error'])
        self.assertTrue(empty['no_free_pages_observed'])
        args.urma_memory_mode = 'prefer_hugetlb'
        self.assertIsNone(NAMESPACE['memory_inventory'](args, proc_root=proc, sys_root=sysfs)['strict_error'])

    def test_unknown_hugepage_default_does_not_silently_assume_two_megabytes(self):
        proc = self.root / 'proc'
        proc.mkdir()
        (proc / 'meminfo').write_text('MemTotal: 1000000 kB\n')
        args = types.SimpleNamespace(urma_memory_mode='prefer_hugetlb', urma_hugepage_bytes=0, server_numa=0)
        result = NAMESPACE['memory_inventory'](args, proc_root=proc, sys_root=self.root / 'sys')
        self.assertEqual(result['selected_hugepage_bytes'], 0)
        self.assertEqual(result['sizes'], [])
        self.assertIsNone(result['strict_error'])
        args.urma_memory_mode = 'hugetlb'
        self.assertIn('unavailable', NAMESPACE['memory_inventory'](args, proc_root=proc, sys_root=self.root / 'sys')['strict_error'])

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
            "sdk_headers": headers, "source_identity": source, "urmalib": self.sdk_identity,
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


    def test_shared_timer_functional_gate_is_31_runs_and_every_generated_argv_is_explicit(self):
        output = self.root / 'shared-timer-plans'
        result = subprocess.run(['bash', str(ENTRY), '--plan-only', '--suites=functional',
            '--urma-shared-poll-timer=1', '--output', str(output)],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        sys.path.insert(0, str(ENTRY.parents[1] / 'fbthrift-lab'))
        import run as runner
        from poll_timer_plan import flag_values
        index = json.loads((output / 'workflow-index.json').read_text())
        selected = [p for p in index['plans'] if p['selected']]
        self.assertEqual(sum(p['process_pair_runs'] for p in selected), 31)
        self.assertEqual({p['id'] for p in selected},
                         {'v2-functional', 'v3-functional', 'v2-functional-send-large'})
        self.assertEqual(index['urma_shared_poll_timer'], 1)
        self.assertEqual(json.loads((output / 'invocation.json').read_text())['urma_shared_poll_timer'], 1)
        for entry in index['plans']:
            plan = json.loads((output / entry['plan_relative']).read_text())
            runner.validate_plan(plan)
            self.assertEqual(entry['plan_sha256'], NAMESPACE['digest'](output / entry['plan_relative']))
            for _, case in runner.matrix(plan):
                self.assertEqual(case['shared_poll_timer'], 1)
                variables = {**plan.get('variables', {}), **case, 'run_id': 'fixture',
                    'artifact_dir': '/fixture', 'repeat_index': 0,
                    **{k: plan[k] for k in ('warmup_ms', 'duration_ms', 'drain_ms')}}
                for role in ('server', 'client'):
                    self.assertEqual(flag_values(runner.start_spec(plan[role], variables, role)['argv']), ['1'])
        status = json.loads((output / 'status.json').read_text())
        self.assertFalse(status['hardware_accessed'])
        self.assertFalse(status['ssh_executed'])

    def test_prefer_hugepage_mode_propagates_to_all_urma_plans(self):
        output = self.root / "huge-plans"
        result = subprocess.run(
            ["bash", str(ENTRY), "--plan-only", "--urma-memory-mode=prefer_hugetlb",
             "--urma-hugepage-bytes=2097152", "--output", str(output)],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for name in ("two-host-plan.json", "local-urma-plan.json", "two-host-strict-noop-plan.json"):
            plan = json.loads((output / name).read_text())
            self.assertEqual(plan["urma_requirements"],
                             {"memory_mode": "{memory_mode}", "hugepage_bytes": "{hugepage_bytes}",
                              "shared_poll_timer": "{shared_poll_timer}"})
            for role in ("server", "client"):
                self.assertIn("--urma_memory_mode={memory_mode}", plan[role]["argv"])
            for case in plan["cases"]:
                expected = ("prefer_hugetlb", 2097152) if case["transport"] == "urma" else ("system", 0)
                self.assertEqual((case["memory_mode"], case["hugepage_bytes"]), expected)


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
        events = "task-clock,{cycles,instructions},context-switches,page-faults"
        result = subprocess.run(
            ["bash", str(ENTRY), "--plan-only", "--suites=perf-stat", "--duration-ms=4321",
             "--warmup-ms=123", "--repeats=3", "--diagnostic-points=65536:4",
             "--perf-events", events, "--output", str(output)],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        workflow = json.loads((output / "workflow-index.json").read_text())
        entries = {entry["id"]: entry for entry in workflow["plans"]}
        self.assertEqual([entry["id"] for entry in workflow["plans"][:2]], ["v2-functional", "v3-functional"])
        for name in ("v2-functional", "v3-functional", "v2-diagnostic-control", "v2-perf-stat"):
            self.assertTrue(entries[name]["selected"])
            self.assertEqual(entries[name]["status"], "not_executed")
        self.assertFalse(entries["v2-comparison"]["selected"])
        self.assertEqual(entries["v2-comparison"]["status"], "skipped")
        self.assertEqual(entries["v2-comparison"]["duration_ms"], 4321)
        self.assertEqual(entries["v2-comparison"]["warmup_ms"], 123)
        self.assertEqual(entries["v2-comparison"]["repeats"], 3)
        self.assertEqual(entries["v2-comparison"]["process_pair_runs"], 48)
        self.assertEqual(workflow["diagnostic_points"], [[65536, 4]])
        order = [item["id"] for item in workflow["plans"]]
        self.assertLess(order.index("v2-diagnostic-control"), order.index("v2-perf-stat"))
        for name in ("v2-diagnostic-control", "v2-perf-stat"):
            self.assertEqual(entries[name]["process_pair_runs"], 12)
            self.assertEqual((entries[name]["warmup_ms"], entries[name]["duration_ms"]), (2000, 15000))
            plan = json.loads(Path(entries[name]["plan"]).read_text())
            self.assertEqual({(case["payload_bytes"], case["inflight"]) for case in plan["cases"]}, {(65536, 4)})
        stat = json.loads(Path(entries["v2-perf-stat"]["plan"]).read_text())
        self.assertEqual(stat["profile"]["events"], events)
        self.assertEqual(NAMESPACE["capture_quality"](entries["v2-diagnostic-control"]),
                         {"status": "not_requested"})
        churn = json.loads(Path(entries["v3-churn"]["plan"]).read_text())
        self.assertEqual({case["connections"] for case in churn["cases"]}, {1, 4})
        self.assertEqual({case["connection_rounds"] for case in churn["cases"]}, {5})
        self.assertTrue(all(stage["status"] == "not_executed" for stage in workflow["stage_status"].values()))
        self.assertFalse((output / "preflight.json").exists())
        self.assertFalse((output / "results").exists())
        self.assertEqual(workflow["source_root"], str(ENTRY.resolve().parents[2]))

    def test_baseline_points_generate_bounded_diagnostics_without_selecting_them(self):
        output = self.root / "baseline-points"
        result = subprocess.run(
            ["bash", str(ENTRY), "--plan-only", "--suites=baseline", "--diagnostic-points=baseline",
             "--output", str(output)], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        workflow = json.loads((output / "workflow-index.json").read_text())
        entries = {entry["id"]: entry for entry in workflow["plans"]}
        self.assertEqual(workflow["diagnostic_points"], [[64, 1], [64, 4], [65536, 1], [65536, 4]])
        self.assertEqual(entries["v2-comparison"]["process_pair_runs"], 16)
        for name in ("diagnostic-control", *NAMESPACE["DIAGNOSTIC_SUITES"]):
            self.assertFalse(entries["v2-" + name]["selected"])
            self.assertEqual(entries["v2-" + name]["process_pair_runs"], 16)

    def test_invalid_diagnostics_are_rejected_before_output_creation(self):
        for flag, value in (("--diagnostic-points", "64:16"),
                            ("--diagnostic-points", "64:1,64:1"),
                            ("--perf-events", ""), ("--perf-events", " \t")):
            output = self.root / "invalid-diagnostics"
            with self.subTest(flag=flag, value=value):
                result = subprocess.run(
                    ["bash", str(ENTRY), "--plan-only", flag, value, "--output", str(output)],
                    capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertFalse(output.exists())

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

    def test_overview_plan_matches_all_layers_and_exposes_budget(self):
        output = self.root / "overview-plan"
        result = subprocess.run(
            ["bash", str(ENTRY), "--plan-only", "--diagnostic-points=overview",
             "--suites=pool,app,perf-stat,perf-record,bpf-syscalls,bpf-offcpu",
             "--repeats=1", "--continue-diagnostics", "--output", str(output)],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        workflow = json.loads((output / "workflow-index.json").read_text())
        selected = [entry for entry in workflow["plans"] if entry["selected"]]
        diagnostic = [entry for entry in selected
                      if entry["suite"] in ("diagnostic-control", *NAMESPACE["DIAGNOSTIC_SUITES"])]
        self.assertEqual(len(diagnostic), 6)
        cases = [json.loads(Path(entry["plan"]).read_text())["cases"] for entry in diagnostic]
        self.assertTrue(all(case_list == cases[0] for case_list in cases))
        self.assertEqual(len(cases[0]), 78)
        self.assertTrue(all(entry["capacity_filter"] == "per_case_queue_depths" for entry in diagnostic))
        self.assertEqual(workflow["campaign_budget"]["diagnostic_process_pair_runs"], 468)
        self.assertEqual(workflow["diagnostic_campaign"]["process_pair_runs"], 468)
        self.assertEqual(workflow["campaign_budget"]["requested_process_pair_runs"], 553)
        self.assertEqual(workflow["campaign_budget"]["diagnostic_warmup_and_measure_seconds"], 7956)
        self.assertTrue(workflow["continue_diagnostics"])

    def test_capacity_filter_keeps_requested_plan_and_records_each_omission(self):
        plan_path = self.root / "requested.json"
        cases = [{"transport": "tcp", "tx_slots": 64, "rx_slots": 128},
                 {"transport": "urma", "tx_slots": 64, "rx_slots": 128},
                 {"transport": "urma", "tx_slots": 16, "rx_slots": 1024}]
        plan = {"cases": cases, "repeats": 3, "matrix": {}}
        plan_path.write_text(json.dumps(plan))
        original = plan_path.read_bytes()
        entry = {"id": "v2-app", "plan": str(plan_path), "process_pair_runs": 9,
                 "run_command": ["python", "run.py", str(plan_path), "--output", "result"]}
        limits = [{"max_jfs_depth": 64, "max_jfr_depth": 128, "max_jfc_depth": 192}] * 2
        self.assertTrue(NAMESPACE["filter_capacity_cases"](self.root, entry, limits))
        self.assertEqual(plan_path.read_bytes(), original)
        self.assertEqual(entry["planned_process_pair_runs"], 9)
        self.assertEqual(entry["process_pair_runs"], 6)
        self.assertEqual(entry["skipped_process_pair_runs"], 3)
        self.assertEqual(entry["skipped_cases"][0]["required"]["max_jfc_depth"], 1040)
        filtered = Path(entry["run_command"][2])
        self.assertEqual(json.loads(filtered.read_text())["cases"], cases[:2])
        self.assertEqual(NAMESPACE["digest"](filtered), entry["executable_plan_sha256"])

    def test_capacity_omissions_continue_other_cases_but_leave_incomplete_campaign(self):
        output = self.root / "capacity-execution"
        output.mkdir()
        limits = {"max_jfs_depth": 64, "max_jfr_depth": 128, "max_jfc_depth": 192}
        report = {"urma": {"capabilities": {"limits": limits}}}
        (output / "peer-preflight.json").write_text(json.dumps(report))
        entries = []
        for name in ("diagnostic-control", "app"):
            plan_path = output / (name + ".json")
            plan_path.write_text(json.dumps({"cases": [
                {"transport": "tcp", "tx_slots": 64, "rx_slots": 128},
                {"transport": "urma", "tx_slots": 16, "rx_slots": 1024}], "repeats": 1, "matrix": {}}))
            results = output / name / "run-1"
            results.mkdir(parents=True)
            (results / "run.json").write_text('{"status":"completed"}')
            entries.append({"id": name, "suite": name, "selected": True,
                            "capacity_filter": "per_case_queue_depths", "plan": str(plan_path),
                            "result_dir": str(results.parent), "process_pair_runs": 2,
                            "run_command": ["python", "run.py", str(plan_path), "--output", str(results.parent)]})
        workflow = {"plans": entries, "stage_status": {}}
        with mock.patch.dict(NAMESPACE, {"run": mock.Mock(), "capture_quality": mock.Mock(return_value={"status": "recorded"})}):
            self.assertFalse(NAMESPACE["execute_workflow"](output, workflow, report))
        self.assertTrue(all(entry["status"] == "passed" and entry["process_pair_runs"] == 1 for entry in entries))
        self.assertTrue(all(entry["skipped_process_pair_runs"] == 1 for entry in entries))
        self.assertEqual(workflow["stage_status"]["run"]["status"], "failed")

    def test_incomplete_capture_continues_only_when_requested_and_never_passes(self):
        for keep_going in (False, True):
            with self.subTest(keep_going=keep_going):
                output = self.root / str(keep_going)
                output.mkdir()
                entries = []
                for name in ("perf-stat", "perf-record"):
                    results = output / name / "case-1"
                    results.mkdir(parents=True)
                    (results / "run.json").write_text('{"status":"completed"}')
                    entries.append({"id": name, "suite": name, "selected": True,
                                    "result_dir": str(results.parent), "process_pair_runs": 1,
                                    "run_command": ["fixture"]})
                workflow = {"plans": entries, "stage_status": {}, "continue_diagnostics": keep_going}
                with mock.patch.dict(NAMESPACE, {"run": mock.Mock(), "capture_quality": mock.Mock(
                        side_effect=[{"status": "incomplete"}, {"status": "recorded"}])}):
                    self.assertFalse(NAMESPACE["execute_workflow"](output, workflow, {}))
                self.assertEqual(entries[0]["status"], "diagnostic_incomplete")
                self.assertEqual(entries[1]["status"], "passed" if keep_going else "blocked")
                self.assertEqual(workflow["stage_status"]["run"]["status"], "failed")

    def test_continue_diagnostics_does_not_continue_workload_or_cleanup_failure(self):
        output = self.root / "execution-error"
        output.mkdir()
        entries = [{"id": name, "suite": name, "selected": True,
                    "run_command": ["fixture"], "result_dir": str(output / name),
                    "process_pair_runs": 1} for name in ("perf-stat", "perf-record")]
        workflow = {"plans": entries, "stage_status": {}, "continue_diagnostics": True}
        with mock.patch.dict(NAMESPACE, {"run": mock.Mock(side_effect=RuntimeError("cleanup failed"))}):
            self.assertFalse(NAMESPACE["execute_workflow"](output, workflow, {}))
        self.assertEqual(entries[0]["status"], "failed")
        self.assertEqual(entries[1]["status"], "blocked")

    def test_decode_failure_continues_bpf_only_with_validated_durable_workload(self):
        for keep_going, secondary_failure in ((False, None), (True, None), (True, "cleanup"),
                                              (True, "artifact_retrieval"), (True, "transport_validation")):
            with self.subTest(keep_going=keep_going, secondary_failure=secondary_failure):
                output = self.root / (str(keep_going) + str(secondary_failure))
                output.mkdir()
                entries = []
                for suite in ("perf-record", "bpf-offcpu"):
                    result_root = output / suite
                    count = 4 if suite == "perf-record" and keep_going else 1
                    for index in range(count):
                        result = result_root / str(index)
                        result.mkdir(parents=True)
                        record = {"status": "completed", "run_id": str(index)}
                        if suite == "perf-record":
                            record.update(status="failed", workload_status="completed",
                                effective_plan={"expected_transport": "tcp"},
                                failures=[{"stage": "profile_decode", "error": "budget exhausted"}],
                                artifact_retrieval={role: {"status": "recorded"} for role in ("server", "client")},
                                transport_validation={"status": "valid"}, urma_feature_validation={"status": "not_requested"},
                                server_exit={"returncode": 0}, client_exit={"returncode": 0})
                            if secondary_failure:
                                record["failures"].append({"stage": secondary_failure, "error": "actual workload/cleanup error"})
                        (result / "run.json").write_text(json.dumps(record))
                    entries.append({"id": suite, "suite": suite, "selected": True,
                                    "result_dir": str(result_root), "process_pair_runs": 4 if suite == "perf-record" else 1,
                                    "run_command": ["fixture", suite]})
                workflow = {"plans": entries, "stage_status": {}, "continue_diagnostics": keep_going}
                runner = mock.Mock(side_effect=[RuntimeError("runner exits nonzero"), None])
                capture = mock.Mock(side_effect=[{"status": "incomplete"}, {"status": "recorded"}])
                with mock.patch.dict(NAMESPACE, {"run": runner, "capture_quality": capture}):
                    self.assertFalse(NAMESPACE["execute_workflow"](output, workflow, {}))
                self.assertEqual(entries[0]["status"], "failed" if secondary_failure else "diagnostic_incomplete")
                self.assertEqual(entries[1]["status"], "passed" if keep_going and not secondary_failure else "blocked")
                self.assertEqual(workflow["stage_status"]["run"]["status"], "failed")
                self.assertEqual("--continue-diagnostics" in runner.call_args_list[0].args[0], keep_going)
                if not keep_going:
                    self.assertEqual(entries[0]["unexecuted_process_pair_runs"], 3)

    def test_perf_record_requires_all_requested_decode_and_thread_evidence(self):
        results = self.root / "decode/run-1"
        results.mkdir(parents=True)
        execution = {"run_id": "run-1", "profiles": {}}
        for role in ("server", "client"):
            directory = results / role
            directory.mkdir()
            (directory / (role + ".perf-record.data")).write_bytes(b"raw")
            decode = {"status": "valid", "thread_coverage": {
                "status": "valid", "inventory_complete": True, "sampled_tids": [1, 2],
                "reported_tids": [1, 2], "omitted_due_to_limit": 0}}
            for name in ("header", "buildids", "self", "children", "script"):
                decode[name] = {"status": "valid"}
                (directory / f"{role}.perf-record.{name}.txt").write_text("sample evidence\n")
            execution["profiles"][role] = {"status": "valid_tool_exit", "decode": decode}
        entry = {"suite": "perf-record", "result_dir": str(results.parent)}
        def capture():
            (results / "run.json").write_text(json.dumps(execution))
            return NAMESPACE["capture_quality"](entry)["status"]
        self.assertEqual(capture(), "recorded")
        execution["profiles"]["client"]["decode"]["children"]["status"] = "timeout"
        self.assertEqual(capture(), "incomplete")
        execution["profiles"]["client"]["decode"]["children"]["status"] = "valid"
        execution["profiles"]["server"]["decode"]["thread_coverage"]["reported_tids"] = [1]
        self.assertEqual(capture(), "incomplete")
        execution["profiles"]["server"]["decode"]["thread_coverage"]["reported_tids"] = [1, 2]
        (results / "server/server.perf-record.self.txt").unlink()
        self.assertEqual(capture(), "incomplete")

    def test_profiler_zero_exit_without_two_endpoint_artifacts_is_incomplete(self):
        results = self.root / "profiles/run-1"
        results.mkdir(parents=True)
        (results / "run.json").write_text(json.dumps({"run_id": "run-1", "profiles": {
            role: {"status": "valid_tool_exit", "returncode": 0} for role in ("server", "client")}}))
        entry = {"suite": "perf-stat", "result_dir": str(results.parent)}
        self.assertEqual(NAMESPACE["capture_quality"](entry)["status"], "incomplete")
        for role in ("server", "client"):
            (results / role).mkdir()
            (results / role / (role + ".perf-stat.txt")).write_text("123;msec;task-clock;123000000;100.00;;\n")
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
        evidence = result["runs"][0]["roles"]["client"]["event_evidence"]
        self.assertEqual(evidence["status"], "incomplete")

    def test_perf_stat_numbers_without_runtime_coverage_are_incomplete(self):
        results = self.root / "profiles/run-1"
        results.mkdir(parents=True)
        (results / "run.json").write_text(json.dumps({"run_id": "run-1", "profiles": {
            role: {"status": "valid_tool_exit", "returncode": 0} for role in ("server", "client")}}))
        for role in ("server", "client"):
            (results / role).mkdir()
            (results / role / (role + ".perf-stat.txt")).write_text("123;;cycles;;\n")
        self.assertEqual(NAMESPACE["capture_quality"](
            {"suite": "perf-stat", "result_dir": str(results.parent)})["status"], "incomplete")

    def test_bpf_internal_maps_do_not_prove_wait_samples(self):
        results = self.root / "profiles/run-1"
        results.mkdir(parents=True)
        (results / "run.json").write_text(json.dumps({"run_id": "run-1", "profiles": {
            role: {"status": "valid_tool_exit", "returncode": 0} for role in ("server", "client")}}))
        for role in ("server", "client"):
            (results / role).mkdir()
            (results / role / (role + ".bpf-offcpu.txt")).write_text("@owned[10]: 1\n@out[10]: 12345\n")
        entry = {"suite": "bpf-offcpu", "result_dir": str(results.parent)}
        self.assertEqual(NAMESPACE["capture_quality"](entry)["status"], "incomplete")
        for role in ("server", "client"):
            (results / role / (role + ".bpf-offcpu.txt")).write_text(
                "@offcpu_us[10, 0]:\n[1, 2)     3 |@@@|\n")
        self.assertEqual(NAMESPACE["capture_quality"](entry)["status"], "recorded")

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


class RemoteReportTests(unittest.TestCase):
    """Exercise real child-process streams, without contacting a test host."""

    BANNER = ("Warning: Permanently added 'test-host' (ED25519) to known hosts.\n"
              "Authorized users only. All activities may be monitored and reported.\n")

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="fbthrift-ssh-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.sdk_identity = {"mode": "installed", "path": "/fixture/sdk", "sha256": "fixture"}
        self.sdk_patch = mock.patch("urmalib.identity", return_value=self.sdk_identity)
        self.sdk_patch.start()
        self.args = types.SimpleNamespace(
            peer="test-host", peer_root="/private/fbthrift", peer_python=sys.executable,
            peer_cpus="0-3", peer_numa=0, peer_urma_device="bonding_dev_0",
            peer_urma_eid_index=0, peer_urma_bonding="standalone-iodie",
            peer_expected_eid="4245:4944::200:0", peer_urma_library="/private/liburma.so",
            peer_urma_include="/private/include")
        # A local child emulates SSH's separate streams and executes only the
        # benign command supplied by these tests. No network access is made.
        executable = self.root / "ssh"
        executable.write_text(
            "#!" + sys.executable + "\n"
            "import subprocess,sys\n"
            "if '-T' not in sys.argv[1:-2]: raise SystemExit(92)\n"
            "sys.stderr.write(" + repr(self.BANNER) + ")\n"
            "sys.stderr.flush()\n"
            "raise SystemExit(subprocess.run(sys.argv[-1],shell=True).returncode)\n")
        executable.chmod(0o755)
        patcher = mock.patch.dict(os.environ, {"PATH": str(self.root) + os.pathsep + os.environ.get("PATH", "")})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_remote_keeps_login_banner_out_of_json_and_records_stderr(self):
        diagnostic = self.root / "ssh-stderr.log"
        combined = self.root / "command.log"
        content = NAMESPACE["remote"](
            self.args, [sys.executable, "-c", "print('{\"ok\": true}')"],
            log=combined, stderr_log=diagnostic)
        self.assertEqual(json.loads(content), {"ok": True})
        self.assertEqual(diagnostic.read_text(), self.BANNER)
        self.assertIn(self.BANNER, combined.read_text())
        self.assertIn(content, combined.read_text())

    def test_remote_empty_stdout_is_not_replaced_by_login_banner(self):
        diagnostic = self.root / "ssh-stderr.log"
        content = NAMESPACE["remote"](
            self.args, [sys.executable, "-c", "pass"], stderr_log=diagnostic)
        self.assertEqual(content, "")
        self.assertEqual(diagnostic.read_text(), self.BANNER)

    def test_remote_failure_retains_exit_and_error_even_with_valid_json_stdout(self):
        diagnostic = self.root / "ssh-stderr.log"
        with self.assertRaises(RuntimeError) as caught:
            NAMESPACE["remote"](
                self.args, [sys.executable, "-c",
                            "import sys; print('{}'); print('peer unavailable',file=sys.stderr); sys.exit(7)"],
                stderr_log=diagnostic)
        self.assertIn("7", str(caught.exception))
        self.assertIn("peer unavailable", str(caught.exception))
        self.assertIn(self.BANNER, diagnostic.read_text())

    def test_remote_preserves_binary_upload_bytes_with_stderr_banner(self):
        payload = self.root / "input.tar"
        data = bytes(range(256)) * 8
        payload.write_bytes(data)
        diagnostic = self.root / "ssh-stderr.log"
        content = NAMESPACE["remote"](
            self.args, [sys.executable, "-c",
                        "import sys,json,hashlib; data=sys.stdin.buffer.read(); "
                        "print(json.dumps({'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()}))"],
            input_path=payload, stderr_log=diagnostic)
        self.assertEqual(json.loads(content), {"bytes": len(data), "sha256": NAMESPACE["digest"](payload)})
        self.assertEqual(diagnostic.read_text(), self.BANNER)

    def peer_fixture(self):
        output = self.root / "run"
        output.mkdir()
        binary = {"test-target": {"sha256": "a" * 64}}
        (output / "binaries.json").write_text(json.dumps(binary))
        reports = {
            "preflight.json": json.dumps({"schema_version": 1}),
            "binaries.json": json.dumps(binary),
            "status.json": json.dumps({"status": "peer_preflight_and_unit_tests_passed"}),
        }
        return output, reports

    def peer_remote(self, reports, primary_error=None):
        def retrieve(args, command, **kwargs):
            if command[0] == "env":
                if primary_error is not None:
                    raise primary_error
                return ""
            Path(kwargs["stderr_log"]).write_text(self.BANNER)
            return reports[Path(command[-1]).name]
        return retrieve

    def check_peer(self, output, reports, primary_error=None):
        with mock.patch.dict(NAMESPACE, remote=self.peer_remote(reports, primary_error)):
            NAMESPACE["check_peer"](self.args, output, {"urma": {"header_digest": "sdk-digest"}})

    def test_check_peer_accepts_three_json_reports_and_matching_binaries(self):
        output, reports = self.peer_fixture()
        self.check_peer(output, reports)
        retrieval = json.loads((output / "peer-report-retrieval.json").read_text())
        self.assertEqual(retrieval, {name: "retrieved" for name in reports})
        for name, content in reports.items():
            self.assertEqual(json.loads((output / ("peer-" + name)).read_text()), json.loads(content))
            self.assertEqual((output / ("peer-" + name + ".ssh-stderr.log")).read_text(), self.BANNER)

    def run_distinct_peer_checks(self, outputs):
        """Emulate the peer's exclusive output creation and exact-path reads."""
        self.args.peer_root = str(self.root / "private-peer")
        binary = {"test-target": {"sha256": "a" * 64}}
        created = []
        fetched = []

        def peer(args, command, **kwargs):
            if command[0] == "env":
                destination = Path(command[command.index("--output") + 1])
                destination.mkdir(parents=True, exist_ok=False)
                created.append(destination)
                reports = {
                    "preflight.json": {"schema_version": 1, "generation": destination.name},
                    "binaries.json": binary,
                    "status.json": {"status": "peer_preflight_and_unit_tests_passed"},
                }
                for name, value in reports.items():
                    (destination / name).write_text(json.dumps(value))
                return ""
            source = Path(command[-1])
            fetched.append(source)
            self.assertEqual(source.parent, created[-1])
            Path(kwargs["stderr_log"]).write_text(self.BANNER)
            return source.read_text()

        with mock.patch.dict(NAMESPACE, remote=peer):
            for output in outputs:
                output.mkdir(parents=True, exist_ok=True)
                (output / "binaries.json").write_text(json.dumps(binary))
                NAMESPACE["check_peer"](self.args, output, {"urma": {"header_digest": "sdk-digest"}})
                identity = json.loads((output / "peer-check.json").read_text())
                self.assertEqual(identity["local_output"], str(output.resolve()))
                self.assertEqual(identity["peer_host"], self.args.peer)
                self.assertEqual(identity["peer_output"], str(created[-1]))
                self.assertEqual(created[-1].name, "check-" + identity["check_id"])
                downloaded = json.loads((output / "peer-preflight.json").read_text())
                self.assertEqual(downloaded["generation"], created[-1].name)
        self.assertEqual(len(set(created)), len(outputs))
        self.assertEqual(len(fetched), 3 * len(outputs))
        # Prior peer reports remain available for later diagnosis.
        for destination in created:
            saved = json.loads((destination / "preflight.json").read_text())
            self.assertEqual(saved["generation"], destination.name)

    def test_peer_checks_use_distinct_directories_for_same_basename(self):
        self.run_distinct_peer_checks([self.root / "first" / "run", self.root / "second" / "run"])

    def test_repeated_peer_check_of_same_local_output_uses_new_generation(self):
        output = self.root / "run"
        self.run_distinct_peer_checks([output, output])

    def test_check_peer_missing_report_does_not_accept_banner_as_evidence(self):
        output, reports = self.peer_fixture()
        reports["binaries.json"] = " \n\t"
        with self.assertRaises(RuntimeError) as caught:
            self.check_peer(output, reports)
        self.assertIn("binaries.json", str(caught.exception))
        self.assertIn("peer-report-retrieval.json", str(caught.exception))
        retrieval = json.loads((output / "peer-report-retrieval.json").read_text())
        self.assertEqual(retrieval["binaries.json"], "not_created")
        self.assertFalse((output / "peer-binaries.json").exists())

    def test_check_peer_rejects_corrupt_stdout_and_preserves_raw_report(self):
        output, reports = self.peer_fixture()
        reports["binaries.json"] = self.BANNER + reports["binaries.json"]
        with self.assertRaises(RuntimeError) as caught:
            self.check_peer(output, reports)
        self.assertIn("binaries.json", str(caught.exception))
        self.assertIn("peer-report-retrieval.json", str(caught.exception))
        retrieval = json.loads((output / "peer-report-retrieval.json").read_text())
        self.assertTrue(retrieval["binaries.json"].startswith("invalid_json:"))
        self.assertEqual((output / "peer-binaries.json.invalid.txt").read_text(), reports["binaries.json"])
        self.assertFalse((output / "peer-binaries.json").exists())

    def test_check_peer_requires_json_object_not_array_or_scalar(self):
        output, reports = self.peer_fixture()
        for value in ("[]", "null", '"passed"'):
            with self.subTest(value=value):
                reports["preflight.json"] = value
                with self.assertRaises(RuntimeError):
                    self.check_peer(output, reports)
                retrieval = json.loads((output / "peer-report-retrieval.json").read_text())
                self.assertTrue(retrieval["preflight.json"].startswith("invalid_json:"))
                self.assertEqual((output / "peer-preflight.json.invalid.txt").read_text(), value)

    def test_check_peer_requires_successful_peer_status(self):
        output, reports = self.peer_fixture()
        reports["status.json"] = json.dumps({"status": "failed", "error": "missing runtime"})
        with self.assertRaisesRegex(RuntimeError, "[Ss]tatus"):
            self.check_peer(output, reports)

    def test_check_peer_still_rejects_different_binary(self):
        output, reports = self.peer_fixture()
        reports["binaries.json"] = json.dumps({"test-target": {"sha256": "b" * 64}})
        with self.assertRaisesRegex(RuntimeError, "Peer binary differs.*test-target"):
            self.check_peer(output, reports)

    def test_check_peer_preserves_primary_failure_and_retrieves_available_reports(self):
        output, reports = self.peer_fixture()
        original = RuntimeError("peer command exited 23: missing liburma")
        reports["binaries.json"] = ""
        reports["status.json"] = json.dumps({"status": "failed"})
        with self.assertRaises(RuntimeError) as caught:
            self.check_peer(output, reports, original)
        self.assertIs(caught.exception, original)
        retrieval = json.loads((output / "peer-report-retrieval.json").read_text())
        self.assertEqual(retrieval["preflight.json"], "retrieved")
        self.assertEqual(retrieval["binaries.json"], "not_created")
        self.assertEqual(retrieval["status.json"], "retrieved")

    def test_check_peer_report_fetch_failure_still_collects_other_reports(self):
        output, reports = self.peer_fixture()
        retrieve = self.peer_remote(reports)

        def failed_fetch(args, command, **kwargs):
            if command[0] != "env" and Path(command[-1]).name == "binaries.json":
                raise RuntimeError("SSH command exited 255: connection lost")
            return retrieve(args, command, **kwargs)

        with mock.patch.dict(NAMESPACE, remote=failed_fetch):
            with self.assertRaises(RuntimeError) as caught:
                NAMESPACE["check_peer"](self.args, output, {"urma": {"header_digest": "sdk-digest"}})
        self.assertIn("binaries.json", str(caught.exception))
        self.assertIn("connection lost", str(caught.exception))
        retrieval = json.loads((output / "peer-report-retrieval.json").read_text())
        self.assertTrue(retrieval["binaries.json"].startswith("retrieval_failed:"))
        self.assertEqual(retrieval["preflight.json"], "retrieved")
        self.assertEqual(retrieval["status.json"], "retrieved")


if __name__ == "__main__":
    unittest.main()
