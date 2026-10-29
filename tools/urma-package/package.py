#!/usr/bin/env python3
"""Compatibility entry point; export only the independent UrmaLib repository."""
import argparse
from pathlib import Path
import subprocess
import sys


def main(argv=None):
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--source', type=Path,
                        default=Path(__file__).resolve().parents[3] / 'urmalib')
    known, _ = parser.parse_known_args(argv)
    entry = known.source.resolve() / 'tools/package.py'
    if not entry.is_file():
        print('Independent UrmaLib source missing; clone urmalib beside fbthrift '
              'or specify --source /path/to/urmalib', file=sys.stderr)
        return 2
    return subprocess.call([sys.executable, str(entry),
                            *(sys.argv[1:] if argv is None else argv)])


if __name__ == '__main__':
    raise SystemExit(main())
