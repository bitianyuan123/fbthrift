#!/usr/bin/env python3
"""Compile the project's Folly override with and without host liburing headers."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


PROJECT_HEADER = Path(__file__).resolve().parents[2] / "thrift/cmake/FollyNoLiburing.h"
UNEXPECTED_INCLUDE = "FBTHRIFT_TEST_UNEXPECTED_LIBURING_INCLUDE"


@unittest.skipUnless(sys.platform.startswith("linux"), "Folly enables liburing only on Linux")
class LiburingCompatibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        candidates = ("clang++", "clang++-20", "clang++-19", "clang++-18",
                      "clang++-17", "g++", "c++")
        cls.compiler = next((path for name in candidates
                             if (path := shutil.which(name))), None)
        if cls.compiler is None:
            raise unittest.SkipTest("No native C++ compiler available")

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="fbthrift-uring-compat-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        header = self.root / "folly/io/async/Liburing.h"
        header.parent.mkdir(parents=True)
        # The normal branch reproduces the pinned Folly header. The test-only
        # branch models absence even on a host that has system liburing headers.
        header.write_text("""#pragma once
#if defined(FBTHRIFT_TEST_HIDE_LIBURING)
#define FOLLY_HAS_LIBURING 0
#elif defined(__linux__) && __has_include(<liburing.h>)
#define FOLLY_HAS_LIBURING 1
#else
#define FOLLY_HAS_LIBURING 0
#endif
""")
        (self.root / "liburing.h").write_text(
            f"#error {UNEXPECTED_INCLUDE}\n"
            'extern "C" int io_uring_queue_init(unsigned, void*, unsigned);\n')
        self.source = self.root / "probe.cpp"
        self.source.write_text("""#include <folly/io/async/Liburing.h>
#include <folly/io/async/Liburing.h>
#if FOLLY_HAS_LIBURING != FBTHRIFT_TEST_EXPECTED_LIBURING
#error Unexpected FOLLY_HAS_LIBURING value
#endif
#if FOLLY_HAS_LIBURING
#include <liburing.h>
int main() { return io_uring_queue_init(1, nullptr, 0); }
#else
int main() { return 0; }
#endif
""")

    def compile(self, *, preinclude, available, expected):
        output = self.root / f"probe-{int(preinclude)}-{int(available)}"
        command = [self.compiler, "-std=c++20", "-I", str(self.root),
                   f"-DFBTHRIFT_TEST_EXPECTED_LIBURING={expected}"]
        if not available:
            command.append("-DFBTHRIFT_TEST_HIDE_LIBURING=1")
        if preinclude:
            self.assertTrue(PROJECT_HEADER.is_file(), f"Missing {PROJECT_HEADER}")
            command.extend(["-include", str(PROJECT_HEADER)])
        command.extend([str(self.source), "-o", str(output)])
        result = subprocess.run(command, capture_output=True, text=True, timeout=30)
        return result, output

    def assert_compiles_links_and_runs(self, **options):
        result, output = self.compile(**options)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(output.is_file())
        subprocess.run([str(output)], check=True, timeout=10)

    def test_available_header_activates_upstream_detection(self):
        result, _ = self.compile(preinclude=False, available=True, expected=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(UNEXPECTED_INCLUDE, result.stderr)
        self.assertNotIn("Unexpected FOLLY_HAS_LIBURING value", result.stderr)

    def test_project_preinclude_disables_available_liburing(self):
        self.assert_compiles_links_and_runs(preinclude=True, available=True, expected=0)

    def test_unavailable_liburing_stays_disabled(self):
        for preinclude in (False, True):
            with self.subTest(preinclude=preinclude):
                self.assert_compiles_links_and_runs(
                    preinclude=preinclude, available=False, expected=0)


if __name__ == "__main__":
    unittest.main()
