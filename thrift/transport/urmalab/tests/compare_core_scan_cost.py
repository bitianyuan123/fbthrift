#!/usr/bin/env python3
"""Compatibility runner for the independent library's CPU-only core probe."""
import os
from pathlib import Path
import subprocess
import sys
root = Path(os.environ.get('URMALIB_SOURCE_DIR', Path(__file__).resolve().parents[5] / 'urmalib'))
entry = root / 'tests/compare_core_scan_cost.py'
if not entry.is_file():
    raise SystemExit('Set URMALIB_SOURCE_DIR to the independent urmalib repository')
raise SystemExit(subprocess.call([sys.executable, str(entry), *sys.argv[1:]]))
