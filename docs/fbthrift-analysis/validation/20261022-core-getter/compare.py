#!/usr/bin/env python3
"""Compare retainedWriteBytes at one fixed active/retained write, without URMA.

From any directory:
  python3 compare.py --baseline fa21f11431 --output /tmp/getter-result.json

Requires an existing local Git commit and a C++20 compiler. Builds each revision
in a temporary directory with identical flags, then removes the binaries. This
measures bookkeeping only, not RPC throughput or ARM/UB hardware performance.
"""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import subprocess
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", default="fa21f11431")
    parser.add_argument("--compiler", default="c++")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    location = Path(__file__).resolve().parent
    repo = location.parents[3]
    source = repo / "thrift/transport/urmalab"
    revision = subprocess.check_output(
        ["git", "rev-parse", "--verify", args.baseline + "^{commit}"],
        cwd=repo, text=True).strip()
    flags = ["-std=c++20", "-O2", "-g1", "-fno-omit-frame-pointer", "-pthread"]
    result = {
        "scope": "deterministic FakeProvider getter cost; not ARM/UB RPC performance",
        "baseline": revision,
        "compiler": subprocess.check_output(
            [args.compiler, "--version"], text=True).splitlines()[0],
        "flags": flags,
        "host": platform.machine(),
        "benchmark_sha256": hashlib.sha256((location / "benchmark.cpp").read_bytes()).hexdigest(),
        "runs": {},
    }
    implementation = ["Core.cpp", "ArenaMemory.cpp", "ProcessMemoryPool.cpp"]
    sources = [*source.glob("*.h"), *(source / name for name in implementation),
               source / "tests/FakeProvider.cpp", source / "tests/FakeProvider.h"]
    with tempfile.TemporaryDirectory(prefix="fbthrift-retained-getter-") as temporary:
        for label in ("before", "after"):
            directory = Path(temporary) / label
            directory.mkdir()
            for path in sources:
                content = subprocess.check_output(
                    ["git", "show", f"{revision}:{path.relative_to(repo)}"], cwd=repo
                ) if label == "before" else path.read_bytes()
                (directory / path.name).write_bytes(content)
            (directory / "benchmark.cpp").write_bytes((location / "benchmark.cpp").read_bytes())
            binary = directory / "benchmark"
            compile_argv = [args.compiler, *flags, "-I" + str(directory),
                            *(str(directory / name) for name in
                              [*implementation, "FakeProvider.cpp", "benchmark.cpp"]),
                            "-o", str(binary)]
            subprocess.run(compile_argv, check=True)
            output = subprocess.check_output([str(binary)], text=True)
            result["runs"][label] = [json.loads(line) for line in output.splitlines()]
            result[label + "_compile_argv"] = compile_argv
            result[label + "_source_sha256"] = hashlib.sha256(
                (directory / "Core.cpp").read_bytes()).hexdigest()
            result[label + "_header_sha256"] = hashlib.sha256(
                (directory / "Core.h").read_bytes()).hexdigest()
            print(label, output, flush=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
