#!/usr/bin/env python3
"""Compile identical fake workloads against a git revision and working Core.

Reports bookkeeping counts, never hardware throughput or a speedup. Source and
binaries live in a temporary directory and are deleted on completion. Example:
  python3 tests/compare_core_scan_cost.py --baseline 5e52df4fa1
"""
from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, help="existing git revision")
    parser.add_argument("--compiler", default="c++")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent.parent
    repo = Path(subprocess.check_output(
        ["git", "rev-parse", "--show-toplevel"], cwd=root, text=True).strip())
    revision = subprocess.check_output(
        ["git", "rev-parse", "--verify", args.baseline + "^{commit}"],
        cwd=repo, text=True).strip()
    implementation = ("Core.cpp", "ArenaMemory.cpp", "ProcessMemoryPool.cpp")
    harness = ("CoreTest.cpp", "FakeProvider.cpp", "FakeProvider.h")
    with tempfile.TemporaryDirectory(prefix="urmalab-core-scan-") as temporary:
        for label, baseline in (("baseline " + revision, True), ("working tree", False)):
            directory = Path(temporary) / ("before" if baseline else "after")
            directory.mkdir()
            for source in [*root.glob("*.h"), *(root / name for name in implementation)]:
                if baseline:
                    path = source.relative_to(repo).as_posix()
                    result = subprocess.run(
                        ["git", "show", revision + ":" + path], cwd=repo,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    if result.returncode:
                        # New working-tree helpers need not exist in baseline.
                        if source.suffix == ".h":
                            continue
                        raise RuntimeError(result.stderr.decode())
                    content = result.stdout
                else:
                    content = source.read_bytes()
                (directory / source.name).write_bytes(content)
            for name in harness:
                (directory / name).write_bytes((root / "tests" / name).read_bytes())
            binary = directory / "scan-cost"
            subprocess.run([
                args.compiler, "-std=c++20", "-O2", "-pthread", "-I" + str(directory),
                *(str(directory / name) for name in
                  ("CoreTest.cpp", "FakeProvider.cpp", *implementation)),
                "-o", str(binary)], check=True)
            print(label, flush=True)
            subprocess.run([str(binary), "--rx-scan-cost"], check=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
