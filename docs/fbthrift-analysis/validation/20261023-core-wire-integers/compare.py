#!/usr/bin/env python3
"""Compare wire integer conversion at all 16 byte alignments without URMA hardware.

From any directory:
  python3 compare.py --baseline 552323e72a --output /tmp/wire-integers-result.json

Requires an existing local Git commit and a C++20 compiler. Builds each revision
in a temporary directory with identical flags, then removes the binaries. This
measures externally called get/put helpers without LTO, not a complete RPC,
ARM/UB performance, inlined callers, cache misses or transport lifetime costs.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", default="552323e72a")
    parser.add_argument("--compiler", default="c++")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    affinity = sorted(os.sched_getaffinity(0))
    os.sched_setaffinity(0, {affinity[0]})
    location = Path(__file__).resolve().parent
    repo = location.parents[3]
    source = repo / "thrift/transport/urmalab"
    revision = subprocess.check_output(
        ["git", "rev-parse", "--verify", args.baseline + "^{commit}"],
        cwd=repo, text=True).strip()
    flags = ["-std=c++20", "-O2", "-g1", "-fno-omit-frame-pointer", "-pthread"]
    result = {
        "scope": "wire integer helpers without LTO; not ARM/UB RPC performance",
        "baseline": revision,
        "compiler": subprocess.check_output(
            [args.compiler, "--version"], text=True).splitlines()[0],
        "flags": flags,
        "host": platform.machine(),
        "cpu_affinity": [affinity[0]],
        "benchmark_sha256": hashlib.sha256((location / "benchmark.cpp").read_bytes()).hexdigest(),
        "current_head": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip(),
        "execution_order": ["before", "after", "after", "before", "before", "after"],
        "runs": {},
    }
    implementation = ["Core.cpp", "ArenaMemory.cpp", "ProcessMemoryPool.cpp"]
    sources = [*source.glob("*.h"), *(source / name for name in implementation)]
    with tempfile.TemporaryDirectory(prefix="fbthrift-core-wire-") as temporary:
        for label in ("before", "after"):
            directory = Path(temporary) / label
            directory.mkdir()
            for path in sources:
                content = subprocess.check_output(
                    ["git", "show", f"{revision}:{path.relative_to(repo)}"], cwd=repo
                ) if label == "before" and path.parent == source else path.read_bytes()
                (directory / path.name).write_bytes(content)
            (directory / "benchmark.cpp").write_bytes((location / "benchmark.cpp").read_bytes())
            binary = directory / "benchmark"
            compile_argv = [args.compiler, *flags, "-I" + str(directory),
                            *(str(directory / name) for name in
                              [*implementation, "benchmark.cpp"]),
                            "-o", str(binary)]
            subprocess.run(compile_argv, check=True)
            result["runs"][label] = []
            result[label + "_compile_argv"] = compile_argv
            result[label + "_source_sha256"] = hashlib.sha256(
                (directory / "Core.cpp").read_bytes()).hexdigest()
            result[label + "_header_sha256"] = hashlib.sha256(
                (directory / "Core.h").read_bytes()).hexdigest()
        # Build both variants before timing, then alternate execution order.
        for sequence, label in enumerate(result["execution_order"]):
            binary = Path(temporary) / label / "benchmark"
            output = subprocess.check_output([str(binary)], text=True)
            for line in output.splitlines():
                row = json.loads(line)
                row["execution_sequence"] = sequence
                result["runs"][label].append(row)
            print(label, sequence, output, flush=True)
    for operation in {r["operation"] for r in result["runs"]["before"]}:
        checksums = {r["checksum"] for rows in result["runs"].values()
                     for r in rows if r["operation"] == operation}
        if len(checksums) != 1:
            raise RuntimeError(f"conversion checksum mismatch for {operation}")
    result["checksums_match"] = True
    args.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
