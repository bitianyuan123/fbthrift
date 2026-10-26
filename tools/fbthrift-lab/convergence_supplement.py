#!/usr/bin/env python3
"""Read the missing P-control tail and selected saved system evidence.

Default is read-only. No subprocess, network, reanalysis, workload or output-file
creation. Each section has bounded pages and an explicit continuation cursor.
Use convergence_workflow.py separately to prepare/execute a selected record pair.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True

from baseline_terminal import print_report as print_metrics
from system_terminal import print_report as print_system

SECTIONS = {
    'control-tail': ('control', 'metrics'),
    'control-cpu': ('control', 'cpu'),
    'gather-cpu': ('gather-shared', 'cpu'),
    'app': ('app-multi-tcp-shared', 'app'),
    'app-threads': ('app-multi-tcp-shared', 'threads'),
    'app-cpu': ('app-multi-tcp-shared', 'cpu'),
}
DEFAULT_SECTIONS = tuple(k for k in SECTIONS if k != 'app-cpu')


def emit(event, **data):
    print(json.dumps({'event': event, **data}, ensure_ascii=False), flush=True)


def print_supplement(root, sections=None, offset=None, control_start_condition=9,
                     max_bytes=32768, max_pages=2, thread_limit=8, app_directory=None):
    root = Path(root).resolve()
    sections = list(DEFAULT_SECTIONS) if sections is None else sections
    if (not sections or len(set(sections)) != len(sections) or any(s not in SECTIONS for s in sections)
            or offset is not None and (len(sections) != 1 or offset < 0)
            or control_start_condition < 0 or not 4096 <= max_bytes <= 1048576
            or not 1 <= max_pages <= 4 or not 1 <= thread_limit <= 128):
        raise ValueError('invalid section, cursor or page limits; offset requires one section')
    results = []
    for section in sections:
        directory, kind = SECTIONS[section]
        source = Path(app_directory).resolve() if app_directory is not None and section.startswith('app') else root / directory
        cursor = offset if offset is not None else control_start_condition if kind == 'metrics' else 0
        emit('supplement_section', section=section, directory=str(source), offset=cursor,
             max_bytes_per_page=max_bytes, max_pages=max_pages)
        complete, pages, last = False, 0, {}
        for _ in range(max_pages):
            endings = []
            def output(line):
                print(line)
                row = json.loads(line)
                if row.get('event') in ('baseline_end', 'end'):
                    endings.append(row)
            if kind == 'metrics':
                print_metrics(source, max_bytes, output=output, start_condition=cursor)
            else:
                print_system(source, section=kind, offset=cursor, limit=100,
                             max_bytes=max_bytes, thread_limit=thread_limit, output=output)
            pages += 1
            last = endings[-1]
            next_cursor = last.get('next_condition' if kind == 'metrics' else 'next_offset')
            errors = last.get('population_error_count', 0) if kind == 'metrics' else last.get('error_count', 0)
            # An atomic condition may not fit even on an empty page. Keep that
            # cursor instead of advancing or claiming its unprinted data exists.
            if next_cursor is None:
                complete = not errors and (last.get('complete') if kind == 'metrics' else not last.get('stop_reason'))
                break
            if errors or next_cursor <= cursor:
                break
            cursor = next_cursor
        result = {'section': section, 'status': 'complete' if complete else 'incomplete', 'pages': pages,
                  'next_offset': last.get('next_condition' if kind == 'metrics' else 'next_offset'),
                  'scope': 'saved selected evidence only; not capture or performance acceptance'}
        results.append(result)
        emit('supplement_section_end', **result)
    complete = all(r['status'] == 'complete' for r in results)
    emit('supplement_end', status='complete' if complete else 'incomplete', sections=results,
         source=str(root), scope='Read-only; source workflow reporting_status is not rewritten. '
            'Server proc CPU uses sampled lifetime edges; no client-window CPU/RPC attribution. '
            'Independent processor/executor samples are not a causal root_id join.')
    return 0 if complete else 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--section', action='append', choices=tuple(SECTIONS))
    parser.add_argument('--app-directory', type=Path, help='explicit saved app workflow; affects only app/app-threads/app-cpu sections')
    parser.add_argument('--offset', type=int, help='continue one selected section at its emitted cursor')
    parser.add_argument('--control-start-condition', type=int, default=9,
                        help='P 1621 log already contains conditions0..8; adjust for another capture')
    parser.add_argument('--max-bytes', type=int, default=32768)
    parser.add_argument('--max-pages', type=int, default=2)
    parser.add_argument('--thread-limit', type=int, default=8)
    args = parser.parse_args(argv)
    try:
        return print_supplement(args.directory, args.section, args.offset, args.control_start_condition,
                                args.max_bytes, args.max_pages, args.thread_limit, args.app_directory)
    except (ValueError, OSError, TypeError, KeyError, AttributeError) as error:
        emit('supplement_error', error=type(error).__name__ + ': ' + str(error)[:300])
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
