#!/usr/bin/env python3
"""Paths shared by checkout builds and portable source bundles."""
from dataclasses import dataclass
import hashlib
import json
import os
import pathlib
import re
import subprocess


DEPENDENCIES = (
    ("facebook", "folly"),
    ("facebookincubator", "fizz"),
    ("facebook", "wangle"),
    ("facebook", "mvfst"),
)


def is_source_root(path):
    path = pathlib.Path(path)
    return ((path / "thrift/CMakeLists.txt").is_file()
            and (path / "build/deps/github_hashes").is_dir())


def source_root(root):
    root = pathlib.Path(root).resolve()
    for candidate in (root, root / "fbthrift"):
        if is_source_root(candidate):
            return candidate.resolve()
    raise RuntimeError(f"No fbthrift source at {root} or {root / 'fbthrift'}")


@dataclass(frozen=True)
class Layout:
    root: pathlib.Path
    source: pathlib.Path

    @property
    def work(self):
        return self.root / ".build-fbthrift-lab"


def discover_layout(root=None):
    root = pathlib.Path(root or pathlib.Path(__file__).resolve().parents[2]).resolve()
    return Layout(root, source_root(root))


def dependency_pins(source):
    pins = pathlib.Path(source) / "build/deps/github_hashes"
    result = []
    for org, name in DEPENDENCIES:
        pin = pins / org / f"{name}-rev.txt"
        match = re.search(r"Subproject commit ([0-9a-f]{40})", pin.read_text())
        if not match:
            raise RuntimeError(f"Invalid pinned revision in {pin}")
        result.append((org, name, match[1]))
    return result


def git_checkout(path):
    path = pathlib.Path(path).resolve()
    # Do not inherit an enclosing repository's identity after bundle extraction.
    if not (path / ".git").exists():
        return False
    result = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "--show-toplevel"],
        text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return result.returncode == 0 and pathlib.Path(result.stdout.strip()).resolve() == path


def revision(layout):
    if git_checkout(layout.source):
        return subprocess.check_output(
            ["git", "-C", str(layout.source), "rev-parse", "HEAD"], text=True).strip()
    for manifest in (layout.root / "bundle-manifest.json",
                     layout.source / "bundle-manifest.json"):
        if manifest.is_file():
            value = json.loads(manifest.read_text())["repositories"]["fbthrift"]["revision"]
            if re.fullmatch(r"[0-9a-f]{40,64}", value):
                return value
            raise RuntimeError(f"Invalid fbthrift revision in {manifest}")
    raise RuntimeError(f"{layout.source}: missing Git checkout or bundle-manifest.json identity")


def excluded(path):
    parts = pathlib.PurePath(path).parts
    return (not parts or any(part in (".git", "__pycache__", "CMakeFiles") for part in parts)
            or parts[0].startswith(".build")
            or parts[0].startswith(".fbthrift-lab")
            or parts[0].startswith("build-urmalab")
            or parts[0] in ("install", "results", "output", "outputs", "dist", ".vscode", "tmp_log")
            or parts[0] in ("bundle-manifest.json", ".fbthrift-lab-owned")
            or (len(parts) == 1 and (parts[0].endswith(".tar.gz")
                                    or parts[0].endswith(".tar.gz.sha256")))
            or parts[:2] == ("docs", "fbthrift-analysis")
            or pathlib.PurePath(path).suffix in (".pyc", ".o", ".a", ".so"))


def source_files(layout):
    """Return normalized checkout paths, without generated build/install trees."""
    result = {}
    if git_checkout(layout.source):
        listed = subprocess.check_output([
            "git", "-C", str(layout.source), "ls-files", "-z", "--cached",
            "--others", "--exclude-standard"])
        names = [os.fsdecode(name) for name in listed.split(b"\0") if name]
    else:
        names = []
        for directory, directories, files in os.walk(layout.source):
            relative = pathlib.Path(directory).relative_to(layout.source)
            directories[:] = [name for name in directories if not excluded(relative / name)]
            names.extend(str(relative / name) for name in files)
    for name in names:
        path = layout.source / name
        if excluded(name) or not path.is_file():
            continue
        if not path.resolve().is_relative_to(layout.source):
            raise RuntimeError(f"Source symlink escapes checkout: {path}")
        result[pathlib.PurePath(name).as_posix()] = path
    if layout.root != layout.source:
        for folder in ("tools/fbthrift-build", "tools/fbthrift-lab", "docs/urma", "tools/urma-docs"):
            for path in (layout.root / folder).rglob("*"):
                name = path.relative_to(layout.root)
                if path.is_file() and not excluded(name):
                    if not path.resolve().is_relative_to(layout.root):
                        raise RuntimeError(f"Project symlink escapes workspace: {path}")
                    result[name.as_posix()] = path
    return result


def file_digest(path):
    value = hashlib.sha256()
    with pathlib.Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def source_identity(layout):
    # Documentation edits do not invalidate a compiled executable. All other
    # project inputs, including templates, IDL, CMake, and lab scripts, do.
    files = {name: file_digest(path) for name, path in sorted(source_files(layout).items())
             if not name.startswith("docs/") and not name.endswith(".md")}
    encoded = json.dumps(files, sort_keys=True, separators=(",", ":")).encode()
    return {"sha256": hashlib.sha256(encoded).hexdigest(), "files": files}


def urma_include(layout, explicit=None):
    if explicit is not None:
        candidates = [pathlib.Path(explicit).resolve()]
    else:
        # Bundled headers are only a compile-time reference. Deployment verifies
        # the actual device SDK and liburma separately before running native RPC.
        candidates = [pathlib.Path(p) for p in (
            "/usr/include/urma", "/usr/local/include/urma",
            "/usr/include", "/usr/local/include")]
        candidates.append(layout.root / "third-party/urma/include")
    for candidate in candidates:
        if (candidate / "urma_api.h").is_file():
            return candidate.resolve()
    raise RuntimeError("URMA SDK headers not found; pass --urma-include with the deployed "
                       "SDK directory containing urma_api.h")
