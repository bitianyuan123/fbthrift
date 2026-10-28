#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause
"""Read-only migration audit against frozen Git objects, not the mutable checkout.

The independent package does not require a Redis checkout to build or test.
When the original repository is available, this optional audit proves all moved
C algorithms and the RX worker are unchanged except a private header rename.
Public facade and header changes have separate compile/lifetime tests.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess


def audit(repo: Path) -> dict:
    sdk = Path(__file__).resolve().parents[2]
    runtime = sdk / "compat" / "redis_runtime"
    origin = json.loads((runtime / "ORIGIN.json").read_text())
    checked = []
    for entry in origin["files"]:
        source = entry["source"]
        name = Path(source).name
        if not (name.endswith((".c", ".inc")) or name in (
            "ub_memory.h", "ub_poll_policy.h", "ub_tx_ledger.h", "ub_write_ring.h")):
            continue
        old = subprocess.run(
            ["git", "-C", str(repo), "show", origin["redis_commit"] + ":" + source],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ).stdout
        if hashlib.sha256(old).hexdigest() != entry["sha256"]:
            raise ValueError("origin hash mismatch: " + source)
        expected = old
        if name == "ub_registered_pool.c":
            expected = expected.replace(b'#include "ub_registered_pool.h"',
                                        b'#include "ub_registered_pool_internal.h"')
        actual = (runtime / name).read_bytes()
        if actual != expected:
            raise ValueError("unaccounted algorithm change: " + name)
        checked.append({"file": name, "bytes": len(actual)})
    return {"format": "urmalib-extraction-audit-v1", "status": "ok",
            "source_commit": origin["redis_commit"], "files": checked,
            "scope": "C algorithm and RX worker byte equivalence except pool private include; not hardware proof"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--redis-source", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(audit(args.redis_source), separators=(",", ":")))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}))
        raise SystemExit(1)
