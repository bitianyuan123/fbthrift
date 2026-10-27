#!/usr/bin/env python3
"""Read the missing P-control tail and selected saved system evidence.

Default is read-only. No subprocess, network, reanalysis, workload or output-file
creation. Each section has bounded pages and an explicit continuation cursor.
Use convergence_workflow.py separately to prepare/execute a selected record pair.
"""
from __future__ import annotations
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True

from baseline_terminal import print_report as print_metrics
from system_terminal import print_report as print_system
from report_guidance import build_guidance, command_action, diagnostic_action, human_guidance

HERE = Path(__file__).resolve().parent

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
    results, summaries, actions = [], [], []
    for section in sections:
        directory, kind = SECTIONS[section]
        source = Path(app_directory).resolve() if app_directory is not None and section.startswith('app') else root / directory
        cursor = offset if offset is not None else control_start_condition if kind == 'metrics' else 0
        initial_cursor = cursor
        emit('supplement_section', section=section, directory=str(source), offset=cursor,
             max_bytes_per_page=max_bytes, max_pages=max_pages)
        complete, pages, last, errors, omissions = False, 0, {}, 0, Counter()
        for _ in range(max_pages):
            endings = []
            def output(line):
                print(line)
                row = json.loads(line)
                if row.get('event') in ('baseline_end', 'end'):
                    endings.append(row)
            try:
                if kind == 'metrics':
                    print_metrics(source, max_bytes, output=output, start_condition=cursor)
                else:
                    print_system(source, section=kind, offset=cursor, limit=100,
                                 max_bytes=max_bytes, thread_limit=thread_limit, output=output)
                if not endings:
                    raise ValueError('printer returned without a page trailer')
                last = endings[-1]
            except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
                last = {'error_count': 1, 'stop_reason': 'printer_failed'}
                emit('supplement_section_error', section=section,
                     error=type(error).__name__ + ': ' + str(error)[:500])
            pages += 1
            next_cursor = last.get('next_condition' if kind == 'metrics' else 'next_offset')
            errors += (last.get('population_error_count', last.get('error_count', 0))
                       if kind == 'metrics' else last.get('error_count', 0))
            omissions.update(last.get('omissions', {}))
            # An atomic condition may not fit even on an empty page. Keep that
            # cursor instead of advancing or claiming its unprinted data exists.
            if next_cursor is None:
                complete = not errors and (last.get('complete') if kind == 'metrics' else not last.get('stop_reason'))
                break
            if errors or next_cursor <= cursor:
                break
            if pages < max_pages:
                cursor = next_cursor
        summary = {'section': section, 'summary_complete': complete, 'evidence_errors': errors,
                   'detail_omissions': dict(omissions), 'cursor': next_cursor,
                   'last_page_start': cursor, 'directory': str(source)}
        summaries.append(summary)
        def continuation(start, budget, threads, reason):
            argv = [sys.executable, '-B', HERE / 'convergence_supplement.py', root,
                    '--section', section, '--offset', start, '--max-bytes', budget,
                    '--max-pages', max_pages, '--thread-limit', threads]
            if app_directory is not None and section.startswith('app'):
                argv += ['--app-directory', source]
            return command_action('continue_' + section, argv, 'read_only_print', reason)
        if errors or not complete and next_cursor is None:
            actions.append(diagnostic_action(source, section + ' 原件缺失或读取失败；核对文件和身份，不重跑成功负载。'))
        elif omissions.get('threads', 0) and thread_limit < 128:
            actions.append(continuation(initial_cursor, min(1048576, max(65536, max_bytes)), 128,
                section + ' 摘要省略了线程；从本次首个条件按每端最多128线程重新打印明细，仍有预算和游标。'))
        elif not complete:
            budget = min(1048576, max(65536, max_bytes * 2)) if next_cursor <= cursor else max_bytes
            if next_cursor <= cursor and budget == max_bytes:
                actions.append(diagnostic_action(source, section + ' 单个完整条件超过1MiB；不能原样循环或跳过未打印条件。'))
            else:
                actions.append(continuation(next_cursor, budget, thread_limit,
                    section + ' 尚未打印完；只续印这个section，使用其独立游标。'))
        result = {'section': section, 'status': 'complete' if complete else 'incomplete', 'pages': pages,
                  'next_offset': last.get('next_condition' if kind == 'metrics' else 'next_offset'),
                  'summary_complete': complete, 'detail_omissions': dict(omissions),
                  'evidence_error_count': errors,
                  'scope': 'saved selected evidence only; not capture or performance acceptance'}
        results.append(result)
        emit('supplement_section_end', **result)
    complete = all(r['status'] == 'complete' for r in results)
    guidance = build_guidance('selected saved supplement sections', 'not_revalidated_by_read_only_printing',
        summaries, actions, ['complete仅表示所选摘要页完整，Top线程和原始span等明细可能仍有省略。',
        '这里只读取既有数据；原件确实缺失时先核对目录和制品，不推测应补跑哪一种负载。',
        '返回2时逐条执行建议的只读命令；不要把多个命令放进遇错即退的set-e链而遗漏后续节。'])
    emit('supplement_end', status='complete' if complete else 'incomplete', sections=results,
         guidance=guidance, source=str(root), scope='Read-only; source workflow reporting_status is not rewritten. '
            'Server proc CPU uses sampled lifetime edges; no client-window CPU/RPC attribution. '
            'Independent processor/executor samples are not a causal root_id join.')
    human_guidance(guidance)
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
        guidance = build_guidance('supplement command failed', 'unknown',
            [{'section': 'command', 'summary_complete': False, 'evidence_errors': 1}],
            [diagnostic_action(args.app_directory or args.directory, '核对已有目录；原件缺失不能靠续页修复。')])
        emit('supplement_error', error=type(error).__name__ + ': ' + str(error)[:300], guidance=guidance)
        human_guidance(guidance)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
