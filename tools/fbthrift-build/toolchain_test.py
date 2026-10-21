#!/usr/bin/env python3
"""Check compiler selection and failure handling without downloading dependencies."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import toolchain


class ToolchainTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="fbthrift-toolchain-")
        self.root = Path(self.temporary.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.environment = mock.patch.dict(os.environ, {"PATH": str(self.bin)}, clear=True)
        self.environment.start()

    def tearDown(self):
        self.environment.stop()
        self.temporary.cleanup()

    def compiler(self, name):
        path = self.bin / name
        path.write_text("#!/bin/sh\nexit 0\n")
        path.chmod(0o755)
        return str(path)

    def pair(self, version):
        return self.compiler("clang++-" + version), self.compiler("clang-" + version)

    def cache(self, cxx, cc, flags=""):
        directory = self.root / "build"
        directory.mkdir(exist_ok=True)
        (directory / "CMakeCache.txt").write_text(
            f"CMAKE_CXX_COMPILER:FILEPATH={cxx}\nCMAKE_C_COMPILER:STRING={cc}\n"
            f"CMAKE_EXE_LINKER_FLAGS:STRING={flags}\n")

    def test_machine_with_only_clang17_automatically_selects_pair(self):
        cxx, cc = self.pair("17")
        selected = toolchain.select_compilers(self.root)
        self.assertEqual((selected["cxx"], selected["cc"]), (cxx, cc))
        self.assertEqual(selected["selection"], "automatic")

    def test_auto_skips_incomplete_pair_and_preserves_cxx_symlink_name(self):
        self.compiler("clang++-19")
        cc = self.compiler("clang-17")
        cxx = self.bin / "clang++-17"
        cxx.symlink_to(cc)
        selected = toolchain.select_compilers(self.root)
        self.assertEqual(selected["cxx"], str(cxx))

    def test_explicit_beats_environment_and_environment_beats_auto(self):
        cxx17, cc17 = self.pair("17")
        cxx19, cc19 = self.pair("19")
        os.environ.update(CXX=cxx17, CC=cc17)
        self.assertEqual(toolchain.select_compilers(self.root)["cxx"], cxx17)
        selected = toolchain.select_compilers(self.root, cxx19, cc19)
        self.assertEqual((selected["cxx"], selected["cc"]), (cxx19, cc19))

    def test_second_build_reuses_cache_even_if_clang19_was_installed(self):
        cxx, cc = self.pair("17")
        self.cache(cxx, cc)
        self.pair("19")
        selected = toolchain.select_compilers(self.root)
        self.assertEqual((selected["cxx"], selected["cc"]), (cxx, cc))
        self.assertEqual(selected["selection"], "cmake_cache")

    def test_switching_compiler_rejects_without_changing_cache(self):
        self.cache(*self.pair("17"))
        path = self.root / "build/CMakeCache.txt"
        before = path.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "new --work directory"):
            toolchain.select_compilers(self.root, *self.pair("19"))
        self.assertEqual(path.read_bytes(), before)

    def test_equivalent_alias_keeps_cmake_cached_spelling(self):
        cxx, cc = self.pair("17")
        self.cache(cxx, cc)
        alias = self.bin / "clang++"
        alias.symlink_to(cxx)
        selected = toolchain.select_compilers(self.root, str(alias))
        self.assertEqual(selected["cxx"], cxx)
        # Older build.py invocations stored bare names; preserve these as well.
        self.cache("clang++-17", "clang-17")
        selected = toolchain.select_compilers(self.root, cxx, cc)
        self.assertEqual(selected["cxx"], "clang++-17")

    def test_probe_uses_configured_flags_and_gnu_coroutines(self):
        cxx, cc = self.compiler("g++"), self.compiler("gcc")
        os.environ["CXXFLAGS"] = "-DIGNORED_ENV=1"
        self.cache(cxx, cc)
        with (self.root / "build/CMakeCache.txt").open("a") as stream:
            stream.write("CMAKE_CXX_FLAGS:STRING=-DCACHED_FLAG=1\n")
        def result(command, **kwargs):
            if "--version" in command:
                return subprocess.CompletedProcess(command, 0, "gcc Free Software Foundation", "")
            if "-std=c++20" in command:
                self.assertIn("-fcoroutines", command)
                self.assertIn("-DCACHED_FLAG=1", command)
                self.assertNotIn("-DIGNORED_ENV=1", command)
            return subprocess.CompletedProcess(command, 0, "", "")
        with mock.patch.object(toolchain.subprocess, "run", side_effect=result):
            self.assertTrue(toolchain.check_toolchain(self.root, {"cxx": cxx, "cc": cc}, "")["passed"])

    def test_missing_explicit_compiler_never_silently_falls_back(self):
        self.pair("17")
        with self.assertRaisesRegex(RuntimeError, r"C\+\+ compiler not found"):
            toolchain.select_compilers(self.root, "clang++-19")
        with self.assertRaisesRegex(RuntimeError, "C compiler not found"):
            toolchain.select_compilers(self.root, "clang++-17", "missing-cc")

    def test_missing_cached_compiler_never_silently_switches(self):
        self.cache("clang++-18", "clang-18")
        self.pair("17")
        with self.assertRaisesRegex(RuntimeError, r"C\+\+ compiler not found"):
            toolchain.select_compilers(self.root)

    def test_auto_linker_asks_selected_compiler_and_preserves_cache(self):
        cxx, cc = self.pair("17")
        lld = self.compiler("ld.lld-17")
        with mock.patch.object(toolchain.subprocess, "run", return_value=
                               subprocess.CompletedProcess([], 0, lld + "\n", "")) as run:
            self.assertEqual(toolchain.linker_flags(self.root, cxx, "auto"), "-fuse-ld=lld")
            self.assertEqual(run.call_args.args[0][0], cxx)
        self.cache(cxx, cc)
        with mock.patch.object(toolchain.subprocess, "run") as run:
            self.assertEqual(toolchain.linker_flags(self.root, cxx, "auto"), "")
            run.assert_not_called()

    def test_no_usable_lld_uses_default(self):
        cxx, _ = self.pair("17")
        with mock.patch.object(toolchain.subprocess, "run", return_value=
                               subprocess.CompletedProcess([], 0, "ld.lld\n", "")):
            self.assertEqual(toolchain.linker_flags(self.root, cxx, "auto"), "")
        self.assertEqual(toolchain.linker_flags(self.root, cxx, "default"), "")

    def test_link_failure_retains_diagnostic_and_does_not_pass(self):
        cxx, cc = self.pair("17")
        def result(command, **kwargs):
            if "--version" in command:
                return subprocess.CompletedProcess(command, 0, "clang 17\n", "")
            if "-std=c++20" in command:
                self.assertNotIn("-fsyntax-only", command)
                return subprocess.CompletedProcess(command, 1, "", "ld: undefined reference\n")
            return subprocess.CompletedProcess(command, 0, "", "")
        with mock.patch.object(toolchain.subprocess, "run", side_effect=result):
            with self.assertRaisesRegex(RuntimeError, "cxx20 compile/link check failed"):
                toolchain.check_toolchain(self.root, {"cxx": cxx, "cc": cc}, "")
        report = json.loads((self.root / "toolchain-check/result.json").read_text())
        self.assertFalse(report["passed"])
        self.assertIn("undefined reference", (self.root / "toolchain-check/cxx20.log").read_text())


class NativeProbeTests(unittest.TestCase):
    def test_real_compile_and_link_when_toolchain_is_available(self):
        with tempfile.TemporaryDirectory(prefix="fbthrift-native-probe-") as work:
            try:
                selected = toolchain.select_compilers(work)
            except RuntimeError as error:
                self.skipTest(str(error))
            report = toolchain.check_toolchain(work, selected, "")
            self.assertTrue(report["passed"])
            # This is a native build helper; verify the probe's result as well as linking it.
            subprocess.run([str(Path(work) / "toolchain-check/cxx20")], check=True, timeout=10)


if __name__ == "__main__":
    unittest.main()
