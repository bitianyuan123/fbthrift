#!/usr/bin/env python3
"""Compatibility runner for the independent library's CPU-only probe."""
import os
from pathlib import Path
import subprocess
import sys
if __name__ == '__main__':
    root = Path(os.environ.get('URMALIB_SOURCE_DIR', Path(__file__).resolve().parents[5] / 'urmalib'))
    entry = root / 'bench/test_scatter_gather_probe.py'
    if not entry.is_file():
        raise SystemExit('Set URMALIB_SOURCE_DIR to the independent urmalib repository')
    raise SystemExit(subprocess.call([sys.executable, str(entry), *sys.argv[1:]]))
