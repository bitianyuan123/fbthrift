#!/usr/bin/env python3
"""Exercise offline preparation and source-bundle round trips without a compiler."""
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

from layout import DEPENDENCIES, discover_layout, source_files, source_identity


HERE = Path(__file__).resolve().parent
REVISION = "a" * 40


class PortabilityTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="fbthrift-portability-")
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def fixture(self, name, nested=False):
        root = self.root / name
        source = root / "fbthrift" if nested else root
        (source / "thrift").mkdir(parents=True)
        (source / "thrift/CMakeLists.txt").write_text("# source fixture\n")
        (source / "CMakeLists.txt").write_text("# root fixture\n")
        tools = root / "tools/fbthrift-build"
        tools.mkdir(parents=True)
        for name in ("layout.py", "build.py", "bundle.py", "toolchain.py", "urmalib.py"):
            shutil.copy2(HERE / name, tools / name)
        for org, name in DEPENDENCIES:
            pin = source / f"build/deps/github_hashes/{org}/{name}-rev.txt"
            pin.parent.mkdir(parents=True, exist_ok=True)
            pin.write_text(f"Subproject commit {REVISION}\n")
        (root / "bundle-manifest.json").write_text(json.dumps({
            "repositories": {"fbthrift": {"revision": REVISION}}}))
        cache = root / "cache"
        cache.mkdir()
        for _, name in DEPENDENCIES:
            with tarfile.open(cache / f"{name}-{REVISION}.tar.gz", "w:gz") as archive:
                item = tarfile.TarInfo(f"{name}-{REVISION}/CMakeLists.txt")
                data = b"# pinned fixture\n"
                item.size = len(data)
                archive.addfile(item, io.BytesIO(data))
        return root, source, cache

    def invoke(self, root, tool, *args):
        return subprocess.run([sys.executable, str(root / "tools/fbthrift-build" / tool),
                               *map(str, args)], capture_output=True, text=True)

    def prepare(self, root, cache):
        return self.invoke(root, "build.py", "--prepare-only", "--offline",
                           "--dependency-cache", cache,
                           "--compiler", "compiler-not-required-for-preparation")

    def test_flat_and_nested_preparation_use_their_own_pins(self):
        for nested in (False, True):
            root, source, cache = self.fixture(str(nested), nested)
            result = self.prepare(root, cache)
            self.assertEqual(result.returncode, 0, result.stderr)
            manifest = json.loads((root / ".build-fbthrift-lab/build-manifest.json").read_text())
            self.assertEqual(manifest["source_directory"], str(source))
            self.assertEqual(manifest["fbthrift_revision"], REVISION)
            self.assertIsNone(manifest["compiler"])
            self.assertEqual(len(manifest["dependencies"]), 4)

    def test_offline_missing_archive_fails_without_network(self):
        root, _, cache = self.fixture("missing")
        for path in cache.iterdir():
            path.unlink()
        result = self.prepare(root, cache)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Missing pinned archive", result.stderr)

    def test_source_identity_detects_new_code_but_ignores_outputs_and_docs(self):
        root, source, _ = self.fixture("identity")
        layout = discover_layout(root)
        before = source_identity(layout)
        for name in ("docs/report.md", ".build-other/file.cpp", "install/payload",
                     ".fbthrift-lab-results/build.log", ".fbthrift-lab-peer-check/result.json",
                     ".fbthrift-lab-deployment.json", ".vscode/settings.json",
                     "tmp_log/session", "docs/fbthrift-analysis/evidence/run.json"):
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("ignored output\n")
        self.assertEqual(before, source_identity(layout))
        (source / "thrift/new.cpp").write_text("int value;\n")
        self.assertNotEqual(before["sha256"], source_identity(layout)["sha256"])

    def test_bundle_without_umdk_or_git_prepares_after_extract(self):
        root, source, cache = self.fixture("bundle")
        headers = self.root / "sdk"
        headers.mkdir()
        (headers / "urma_api.h").write_text("/* explicit SDK fixture */\n")
        for name in (".build-other/executable", "install/bin/executable", ".fbthrift-lab-owned",
                     ".vscode/settings.json", "tmp_log/session",
                     "docs/fbthrift-analysis/evidence/run.json"):
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("must not be bundled\n")
        bundle = self.root / "portable.tar.gz"
        result = self.invoke(root, "bundle.py", "--output", bundle,
                             "--dependency-cache", cache, "--urma-include", headers)
        self.assertEqual(result.returncode, 0, result.stderr)
        extracted = self.root / "extracted"
        with tarfile.open(bundle) as archive:
            names = archive.getnames()
            self.assertNotIn(".fbthrift-lab-owned", names)
            self.assertFalse(any(name.startswith("install/") or name.startswith(".build-other/")
                                 or name.startswith(".vscode/")
                                 or name.startswith("tmp_log/")
                                 or name.startswith("docs/fbthrift-analysis/")
                                 for name in names))
            self.assertIn("third-party/urma/include/urma_api.h", names)
            archive.extractall(extracted, filter="data")
        self.assertFalse((extracted / ".git").exists())
        result = self.invoke(extracted, "build.py", "--prepare-only", "--offline", "--urma",
                             "--compiler", "compiler-not-required-for-preparation")
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = json.loads((extracted / ".build-fbthrift-lab/build-manifest.json").read_text())
        self.assertEqual(manifest["fbthrift_revision"], REVISION)
        self.assertIn("urma_api.h", manifest["urma"]["sdk_headers"])

    def test_nested_bundle_uses_current_docs_and_renderer(self):
        root, source, _ = self.fixture("nested-docs", nested=True)
        current = ("docs/urma/README.md", "docs/urma/performance-data.csv",
                   "tools/urma-docs/render.py")
        obsolete = ("docs/fbthrift-analysis/report.md", "tmp_log/session")
        for name in current + obsolete:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("synthetic bundle input\n")
        files = source_files(discover_layout(root))
        for name in current:
            self.assertEqual(files[name], root / name)
        for name in obsolete:
            self.assertNotIn(name, files)

    def test_bundle_requires_prepared_dependency_archives(self):
        root, _, _ = self.fixture("no-deps")
        result = self.invoke(root, "bundle.py", "--output", self.root / "missing.tar.gz")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("run build.py --prepare-only first", result.stderr)

    def test_explicit_missing_sdk_is_rejected_before_preparation(self):
        root, _, cache = self.fixture("bad-sdk")
        result = self.invoke(root, "build.py", "--prepare-only", "--offline", "--urma",
                             "--urma-include", self.root / "missing-sdk",
                             "--dependency-cache", cache)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("URMA SDK headers not found", result.stderr)
        self.assertFalse((root / ".build-fbthrift-lab").exists())


if __name__ == "__main__":
    unittest.main()
