#!/usr/bin/env python3
"""Bundle checkout sources and prepared pinned dependency archives, without binaries."""
import argparse
import io
import json
import pathlib
import subprocess
import tarfile
import time

from layout import dependency_pins, discover_layout, file_digest, git_checkout, revision, source_files

LAYOUT = discover_layout()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=pathlib.Path, required=True)
    parser.add_argument("--work", type=pathlib.Path, default=LAYOUT.work,
                        help="build work directory containing prepared deps/*.tar.gz")
    parser.add_argument("--dependency-cache", type=pathlib.Path,
                        help="optional alternate directory with pinned dependency archives")
    parser.add_argument("--urma-include", type=pathlib.Path,
                        help="explicit SDK public header directory to include as a compile-time reference")
    args = parser.parse_args()
    output = args.output.resolve()
    if output.exists():
        parser.error("output already exists")
    if args.urma_include and not (args.urma_include / "urma_api.h").is_file():
        parser.error("--urma-include must contain urma_api.h")
    files = {name: path for name, path in source_files(LAYOUT).items()
             if path.resolve() != output and not name.startswith("third-party/urma/")}
    dependencies = {}
    for _, name, rev in dependency_pins(LAYOUT.source):
        filename = f"{name}-{rev}.tar.gz"
        candidates = [args.work.resolve() / "deps" / filename]
        if args.dependency_cache:
            candidates.append(args.dependency_cache.resolve() / filename)
        archive = next((path for path in candidates if path.is_file()), None)
        if archive is None:
            parser.error(f"missing {filename}; run build.py --prepare-only first "
                         "or pass --work / --dependency-cache with prepared archives")
        with tarfile.open(archive) as prepared:
            prefix = f"{name}-{rev}/"
            if not all(member.name.startswith(prefix) or member.name == prefix[:-1]
                       for member in prepared.getmembers()):
                parser.error(f"unexpected dependency archive layout: {archive}")
        member = f".build-fbthrift-lab/deps/{filename}"
        files[member] = archive
        dependencies[name] = {"revision": rev, "archive": member, "sha256": file_digest(archive)}
    headers = {}
    if args.urma_include:
        directory = args.urma_include.resolve()
        for path in directory.rglob("*"):
            if not path.is_file():
                continue
            if not path.resolve().is_relative_to(directory):
                parser.error(f"SDK header symlink escapes include directory: {path}")
            name = "third-party/urma/include/" + path.relative_to(directory).as_posix()
            files[name] = path
            headers[name] = file_digest(path)
    modified = None
    if git_checkout(LAYOUT.source):
        modified = bool(subprocess.check_output([
            "git", "-C", str(LAYOUT.source), "status", "--porcelain"]))
    manifest = {
        "schema_version": 2, "created_unix_ns": time.time_ns(), "layout": "checkout",
        "repositories": {"fbthrift": {"revision": revision(LAYOUT), "modified": modified}},
        "dependencies": dependencies,
        "sdk": {"included": bool(headers), "headers": headers,
                "scope": "Explicit public headers for compilation only; verify the deployed SDK/runtime ABI before native runs."},
        "files": {name: file_digest(path) for name, path in sorted(files.items())},
        "urmalib": {"included": False, "required_for_urma_build": "Separate independent SDK install (--urmalib-prefix) or explicit source (--urmalib-source). See tools/urma-package."},
        "runtime": "No binaries, URMA runtime/provider, or driver included or installed.",
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(output, "w:gz") as archive:
        for name, path in sorted(files.items()):
            archive.add(path, arcname=name, recursive=False)
        content = (json.dumps(manifest, indent=2) + "\n").encode()
        info = tarfile.TarInfo("bundle-manifest.json")
        info.size = len(content)
        archive.addfile(info, io.BytesIO(content))
    changed = [name for name, path in files.items()
               if not path.is_file() or file_digest(path) != manifest["files"][name]]
    if changed:
        output.unlink()  # This invocation created the previously absent file.
        raise RuntimeError(f"Source changed while bundling; retry after edits finish: {changed[:5]}")
    checksum = file_digest(output)
    output.with_suffix(output.suffix + ".sha256").write_text(f"{checksum}  {output.name}\n")
    print(json.dumps({"bundle": str(output), "sha256": checksum,
                      "files": len(files), "bytes": output.stat().st_size}))


if __name__ == "__main__":
    main()
