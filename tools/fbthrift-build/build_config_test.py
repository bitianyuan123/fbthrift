#!/usr/bin/env python3
"""Check the CMake options actually emitted for application and microbenchmark builds."""
import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest import mock

import build


class BuildConfigurationTests(unittest.TestCase):
    def configure(self, *options):
        with tempfile.TemporaryDirectory(prefix="fbthrift-build-options-") as directory:
            root = Path(directory)
            selected = {"cc": "/toolchain/clang-17", "cxx": "/toolchain/clang++-17"}
            checked = dict(selected, cxx_version="clang version 17", linker_flags="")
            with mock.patch.object(build, "LAYOUT", types.SimpleNamespace(source=root, work=root)), \
                    mock.patch.object(build, "select_compilers", return_value=selected), \
                    mock.patch.object(build, "check_toolchain", return_value=checked), \
                    mock.patch.object(build, "linker_flags", return_value=""), \
                    mock.patch.object(build, "sources", return_value={}), \
                    mock.patch.object(build, "urma_include", return_value=root), \
                    mock.patch.object(build, "urmalib_identity", return_value={"mode": "installed", "path": "/sdk", "sha256": "fixture"}), \
                    mock.patch.object(build, "sdk_headers", return_value={}), \
                    mock.patch.object(build, "revision", return_value="a" * 40), \
                    mock.patch.object(build, "source_identity", return_value={}), \
                    mock.patch.object(build.shutil, "which", return_value="/toolchain/tool"), \
                    mock.patch.object(build.subprocess, "check_output", return_value="version"), \
                    mock.patch.object(build, "run") as run, \
                    mock.patch("sys.argv", ["build.py", "--work", str(root), "--configure-only", *options]):
                build.main()
            self.assertEqual(run.call_count, 1)  # configure-only must never start the build
            return run.call_args.args[0], json.loads((root / "build-manifest.json").read_text())

    def test_lab_default_does_not_require_google_benchmark(self):
        command, manifest = self.configure("--lab")
        self.assertIn("-DTHRIFT_TRANSPORT_LAB=ON", command)
        self.assertIn("-DTHRIFT_BENCHMARKS=OFF", command)
        self.assertIn("-DTHRIFT_URMA=OFF", command)
        self.assertFalse(manifest["benchmarks_enabled"])
        self.assertIn("fbthrift_transport_lab_server", manifest["targets"])
        self.assertIn("fbthrift_transport_lab_client", manifest["targets"])
        self.assertIn("fbthrift_tcp_tx_buffer_pool_test", manifest["targets"])
        self.assertIn("fbthrift_transport_lab_client_stage_test", manifest["targets"])
        self.assertIn("fbthrift_transport_lab_request_sampling_test", manifest["targets"])
        self.assertIn("fbthrift_transport_lab_reply_timestamp_test", manifest["targets"])
        self.assertNotIn("ProtocolBench", manifest["targets"])

    def test_native_lab_keeps_timing_tests_in_default_targets(self):
        command, manifest = self.configure("--lab", "--urma", "--urmalib-prefix", "/sdk")
        self.assertIn("-DURMALIB_PREFIX=/sdk", command)
        self.assertIn("-DURMALIB_SOURCE_DIR=", command)
        self.assertEqual(manifest["urma"]["urmalib"]["path"], "/sdk")
        self.assertIn("-DTHRIFT_URMA=ON", command)
        self.assertIn("-DTHRIFT_BENCHMARKS=OFF", command)
        self.assertIn("fbthrift_transport_lab_client_stage_test", manifest["targets"])
        self.assertIn("fbthrift_transport_lab_request_sampling_test", manifest["targets"])
        self.assertIn("fbthrift_transport_lab_reply_timestamp_test", manifest["targets"])

    def test_explicit_application_targets_disable_unrelated_microbenchmark(self):
        command, _ = self.configure("--lab", "--target", "fbthrift_transport_lab_server",
                                    "fbthrift_transport_lab_client")
        self.assertIn("-DTHRIFT_BENCHMARKS=OFF", command)

    def test_explicit_library_only_does_not_require_google_benchmark(self):
        command, manifest = self.configure("--target", "thriftcpp2")
        self.assertIn("-DTHRIFT_BENCHMARKS=OFF", command)
        self.assertEqual(manifest["targets"], ["thriftcpp2"])

    def test_explicit_protocol_target_enables_its_dependency(self):
        command, manifest = self.configure("--lab", "--target", "ProtocolBench")
        self.assertIn("-DTHRIFT_BENCHMARKS=ON", command)
        self.assertTrue(manifest["benchmarks_enabled"])
        self.assertEqual(manifest["targets"], ["ProtocolBench"])

    def test_optional_microbenchmarks_do_not_replace_application_targets(self):
        command, manifest = self.configure("--lab", "--benchmarks")
        self.assertIn("-DTHRIFT_BENCHMARKS=ON", command)
        self.assertIn("fbthrift_transport_lab_client", manifest["targets"])

    def test_historical_non_lab_default_keeps_protocol_bench(self):
        command, manifest = self.configure()
        self.assertIn("-DTHRIFT_BENCHMARKS=ON", command)
        self.assertEqual(manifest["targets"], ["thriftcpp2", "ProtocolBench"])


if __name__ == "__main__":
    unittest.main()
