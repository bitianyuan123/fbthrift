#!/usr/bin/env python3
"""Build the pinned fbthrift RPC stack without installing over system libraries."""
import argparse
import hashlib
import json
import pathlib
import platform
import shutil
import subprocess
import tarfile
import time
import urllib.request
from layout import dependency_pins, discover_layout, revision, source_identity, urma_include

LAYOUT = discover_layout()
ROOT = LAYOUT.root

def digest(path):
    value = hashlib.sha256()
    with pathlib.Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def sdk_headers(directory):
    return {p.name: digest(p) for p in sorted(directory.glob("urma*.h"))
            if p.is_file()}


def run(argv, **kwargs):
    print("+", " ".join(map(str, argv)), flush=True)
    return subprocess.run(list(map(str, argv)), check=True, **kwargs)


def sources(directory, *, layout=LAYOUT, cache=None, offline=False):
    directory.mkdir(parents=True, exist_ok=True)
    evidence = {}
    for org, name, rev in dependency_pins(layout.source):
        dest = directory / name
        stamp = dest / ".transport-lab-revision"
        if dest.exists() and (not stamp.exists() or stamp.read_text().strip() != rev):
            raise RuntimeError(f"{dest}: existing source does not match {rev}")
        archive = directory / f"{name}-{rev}.tar.gz"
        cached = pathlib.Path(cache) / archive.name if cache else None
        if not archive.exists() and cached and cached.is_file():
            shutil.copy2(cached, archive)
        if not archive.exists():
            local = layout.source.parent / name
            available = local.is_dir() and subprocess.run(
                ["git", "-C", str(local), "cat-file", "-e", rev],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            ).returncode == 0
            if available:
                run(["git", "-C", local, "archive", "--format=tar.gz",
                     f"--prefix={name}-{rev}/", "-o", archive, rev])
            else:
                if offline:
                    raise RuntimeError(f"Missing pinned archive {archive.name}; "
                                       "prepare dependencies first or pass --dependency-cache")
                url = f"https://codeload.github.com/{org}/{name}/tar.gz/{rev}"
                print("+ download", url, flush=True)
                with urllib.request.urlopen(url, timeout=120) as response:
                    data = response.read()
                archive.write_bytes(data)
        if not dest.exists():
            with tarfile.open(archive) as tar:
                tar.extractall(directory, filter="data")
            (directory / f"{name}-{rev}").rename(dest)
            stamp.write_text(rev + "\n")
        evidence[name] = {
            "revision": rev, "source": str(dest),
            "archive_sha256": digest(archive),
        }
    return evidence


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", type=pathlib.Path, default=LAYOUT.work)
    parser.add_argument("--dependency-cache", type=pathlib.Path,
                        help="reuse pinned *.tar.gz archives from this directory")
    parser.add_argument("--offline", action="store_true", help="never download dependencies")
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--compiler", default="clang++-19")
    parser.add_argument("--c-compiler", default=None)
    parser.add_argument("--linker", choices=["auto", "lld", "default"], default="auto")
    parser.add_argument("--configure-only", action="store_true")
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--lab", action="store_true")
    parser.add_argument("--urma", action="store_true")
    parser.add_argument("--urma-include", type=pathlib.Path,
                        help="deployed SDK header directory; otherwise discover system/bundled headers")
    parser.add_argument("--target", nargs="+", default=["thriftcpp2", "ProtocolBench"])
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    for tool in (args.compiler, "cmake", "ninja"):
        if not args.prepare_only and not shutil.which(tool):
            parser.error(f"required tool not found: {tool}")
    if not hasattr(tarfile, "data_filter"):
        parser.error("Python tarfile.data_filter is required (Python 3.12+ or a security-backported release)")
    work = args.work.resolve()
    try:
        include = urma_include(LAYOUT, args.urma_include) if args.urma else None
        source_revision = revision(LAYOUT)
        deps = sources(work / "deps", cache=args.dependency_cache, offline=args.offline)
    except RuntimeError as error:
        parser.error(str(error))
    sdk = sdk_headers(include) if include else {}
    def version(tool):
        return subprocess.check_output([tool, "--version"], text=True) if shutil.which(tool) else None
    manifest = {
        "dependencies": deps,
        "fbthrift_revision": source_revision,
        "revision_note": "Git revision is the baseline; source_identity hashes current "
                         "non-documentation project inputs, including uncommitted files.",
        "source_directory": str(LAYOUT.source),
        "source_identity": source_identity(LAYOUT),
        "compiler": version(args.compiler),
        "cmake": version("cmake"),
        "requested_flags": "-O2 -g1 -DNDEBUG -fno-omit-frame-pointer",
        "effective_commands": str(work / "build/compile_commands.json"),
        "note": "Dependency targets can append flags; effective compile commands are authoritative.",
        "host": {
            "machine": platform.machine(),
            "kernel": platform.release(),
            "python": platform.python_version(),
            "libc": platform.libc_ver(),
        },
        "urma": {
            "enabled": args.urma,
            "include_directory": str(include) if include else None,
            "sdk_headers": sdk,
        },
    }
    (work / "build-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    if args.prepare_only:
        return
    command = [
        "cmake", "-S", LAYOUT.source, "-B", work / "build", "-G", "Ninja",
        f"-DCMAKE_CXX_COMPILER={args.compiler}",
        f"-DCMAKE_C_COMPILER={args.c_compiler or args.compiler.replace('clang++', 'clang').replace('g++', 'gcc')}",
        "-DCMAKE_BUILD_TYPE=RelWithDebInfo",
        "-DCMAKE_CXX_FLAGS_RELWITHDEBINFO=-O2 -g1 -DNDEBUG -fno-omit-frame-pointer",
        "-DCMAKE_C_FLAGS_RELWITHDEBINFO=-O2 -g1 -DNDEBUG -fno-omit-frame-pointer",
        "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON", "-DCMAKE_SKIP_INSTALL_RULES=ON",
        "-DTHRIFT_RPC=ON", "-DTHRIFT_TESTS=OFF", "-DTHRIFT_BENCHMARKS=ON",
        "-DTHRIFT_PY_DEPRECATED=OFF", "-DTHRIFT_PYTHON=OFF",
        "-DBUILD_TESTS=OFF", "-DBUILD_EXAMPLES=OFF",
        # Use the pinned source trees even when the host has other installations.
        "-DCMAKE_DISABLE_FIND_PACKAGE_folly=ON",
        "-DCMAKE_DISABLE_FIND_PACKAGE_fizz=ON",
        "-DCMAKE_DISABLE_FIND_PACKAGE_wangle=ON",
        "-DCMAKE_DISABLE_FIND_PACKAGE_mvfst=ON",
        # This experiment uses libevent. Older liburing headers may be detected
        # successfully yet lack the ZCRX APIs required by the pinned Folly.
        "-DCMAKE_DISABLE_FIND_PACKAGE_LibUring=ON",
        f"-DTHRIFT_TRANSPORT_LAB={'ON' if args.lab else 'OFF'}",
        f"-DTHRIFT_URMA={'ON' if args.urma else 'OFF'}",
    ]
    linker = "lld" if args.linker == "auto" and (
        shutil.which("ld.lld") or shutil.which("ld.lld-19")
    ) else args.linker
    command.append(f"-DCMAKE_EXE_LINKER_FLAGS={'-fuse-ld=lld' if linker == 'lld' else ''}")
    if args.urma:
        command.append(f"-DURMA_INCLUDE_DIR={include}")
    for name, item in deps.items():
        command.append(f"-DFETCHCONTENT_SOURCE_DIR_{name.upper()}={item['source']}")
    run(command)
    if not args.configure_only:
        run(["cmake", "--build", work / "build", "-j", args.jobs, "--target", *args.target])
        if source_identity(LAYOUT) != manifest["source_identity"]:
            raise RuntimeError("Project source changed during the build; completed-build.json not updated")
        if args.urma and sdk_headers(include) != sdk:
            raise RuntimeError("URMA SDK headers changed during the build")
        artifacts = {}
        for name in args.target:
            path = work / "build/bin" / name
            if path.is_file():
                artifacts[name] = {"path": str(path), "sha256": digest(path)}
        completed = {
            "schema_version": 1, "completed_unix_ns": time.time_ns(),
            "build_manifest_sha256": digest(work / "build-manifest.json"),
            "sdk_headers": sdk, "targets": args.target, "artifacts": artifacts,
            "source_identity": manifest["source_identity"],
        }
        (work / "completed-build.json").write_text(
            json.dumps(completed, indent=2) + "\n")


if __name__ == "__main__":
    main()
