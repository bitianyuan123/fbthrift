#!/usr/bin/env python3
"""Bounded terminal recovery instructions; never execute a suggested command.

JSON stays on stdout. Chinese explanations and shell-quoted copyable commands
go to stderr so existing JSONL consumers do not mistake prose for evidence.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shlex
import sys

HERE = Path(__file__).resolve().parent
KINDS = ('read_only_print', 'read_only_diagnose', 'analyze_saved',
         'prepare_capture', 'execute_capture')


def command_action(action_id, argv, kind, reason, prerequisites=()):
    argv = [str(x) for x in argv]
    if (kind not in KINDS or not argv or len(argv) > 64
            or any('\x00' in x or '\n' in x or '\r' in x for x in argv)):
        raise ValueError('invalid recovery command or action kind')
    command = shlex.join(argv)
    if len(command.encode()) > 8192:
        raise ValueError('recovery command exceeds8KiB; do not truncate a command')
    return {'id': str(action_id)[:120], 'kind': kind, 'argv': argv,
            'command': command, 'reason_zh': str(reason)[:500],
            'prerequisites_zh': [str(x)[:500] for x in prerequisites][:8],
            'executed': False}


def diagnostic_action(directory, reason):
    return command_action('inspect_saved_workflow',
        [sys.executable, '-B', HERE / 'report_guidance.py', '--inspect',
         Path(directory).resolve()], 'read_only_diagnose', reason)


def build_guidance(scope, capture_status, sections, actions=(), notes=()):
    if len(sections) > 16 or len(actions) > 16:
        raise ValueError('guidance supports at most16 sections/actions')
    summary_complete = bool(sections) and all(s.get('summary_complete') for s in sections)
    detail_limited = any(any(v for v in s.get('detail_omissions', {}).values()) for s in sections)
    errors = sum(s.get('evidence_errors', 0) for s in sections)
    value = {'schema_version': 1, 'scope': str(scope)[:500],
            'capture_status': capture_status, 'summary_complete': summary_complete,
            'detail_status': 'known_omissions' if detail_limited else 'selected_summary_only',
            'evidence_error_count': errors, 'sections': sections, 'actions': list(actions),
            'notes_zh': [str(note)[:600] for note in notes][:12],
            'guidance_json_limit_bytes': 32768, 'omitted_actions': 0,
            'acceptance': 'not_established_by_printing',
            'command_scope': 'Commands are suggestions only. Read-only printing does not run RPC; '
                             'capture status, summary coverage and detailed evidence are separate.'}
    # Commands are atomic. Never truncate a path/argument to meet an output
    # budget; if unusually long paths exhaust guidance space, say exactly how
    # many actions could not be displayed. Evidence-page budgets are separate.
    while len(json.dumps(value, ensure_ascii=False).encode()) > 32768 and value['actions']:
        value['actions'].pop()
        value['omitted_actions'] += 1
    if len(json.dumps(value, ensure_ascii=False).encode()) > 32768:
        raise ValueError('guidance metadata exceeds32KiB; use bounded section metadata')
    return value


def human_guidance(value, stream=None):
    stream = sys.stderr if stream is None else stream
    print('# 采集状态：' + str(value['capture_status']) + '；' +
          ('所选摘要已打印完。' if value['summary_complete'] else '所选摘要尚未打印完整。') +
          '这不表示全部细节齐全或性能基线验收通过。', file=stream)
    for section in value['sections']:
        omissions = {k: v for k, v in section.get('detail_omissions', {}).items() if v}
        if omissions:
            print('# ' + section['section'] + ' 仍有省略：' +
                  json.dumps(omissions, ensure_ascii=False), file=stream)
    if value['evidence_error_count']:
        print('# 证据读取或质量问题计数：' + str(value['evidence_error_count']) +
              '；它与输出分页不同，续印不会自动补齐缺失原件或无效样本。', file=stream)
    if value['omitted_actions']:
        print('# 说明预算不足，尚有 ' + str(value['omitted_actions']) +
              ' 条后续命令未列出；当前建议清单也不完整，不能按已全部处理。', file=stream)
    for note in value['notes_zh']:
        print('# ' + str(note).replace('\n', ' ')[:600], file=stream)
    for action in value['actions']:
        print('# 下一步 [' + action['kind'] + ']：' + action['reason_zh'].replace('\n', ' '), file=stream)
        for prerequisite in action['prerequisites_zh']:
            print('# 前提：' + prerequisite.replace('\n', ' '), file=stream)
        # Each action is independent. No set-e chain can skip a second read-only
        # page because the first printer returned2 for another remaining page.
        print(action['command'], file=stream)
    stream.flush()


def emit_guidance(scope, capture_status, sections, actions=(), notes=(), stream=None):
    value = build_guidance(scope, capture_status, sections, actions, notes)
    print(json.dumps({'event': 'terminal_guidance', **value}, ensure_ascii=False), flush=True)
    human_guidance(value, stream)
    return value


def inspect_workflow(directory):
    """Small local inventory, including absent files; no retry or capture."""
    directory = Path(directory).resolve()
    index_path = directory / 'workflow-index.json'
    result = {'event': 'saved_workflow_inventory', 'directory': str(directory),
              'index': str(index_path), 'status': 'unavailable', 'plans': [],
              'scope': 'Read-only file inventory; existence is not evidence validation. '
                       'Do not rerun successful workloads or overwrite existing output.'}
    try:
        if index_path.stat().st_size > 1024 * 1024:
            raise ValueError('workflow index exceeds1MiB inventory budget')
        index = json.loads(index_path.read_text())
        result.update(status='read', capture_status=index.get('capture_status', index.get('status')),
                      reporting_status=index.get('reporting_status'))
        entries = index.get('plans', [])
        for entry in entries[:16]:
            files = {}
            for label, relative in [('plan', entry.get('plan_relative')),
                    ('saved_plan', str(Path(entry['result_relative']) / 'plan.json') if entry.get('result_relative') else None),
                    ('analysis', 'analysis/' + str(entry.get('id', '')) + '.json')]:
                if relative is None:
                    files[label] = {'status': 'path_not_recorded'}
                    continue
                path = (directory / relative).resolve()
                if not path.is_relative_to(directory):
                    files[label] = {'status': 'invalid_path'}
                else:
                    files[label] = {'relative_path': relative, 'exists': path.is_file()}
            result['plans'].append({'id': entry.get('id'), 'status': entry.get('status'),
                'analysis_status': entry.get('analysis_status'), 'files': files})
        result['omitted_plans'] = max(0, len(entries) - 16)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        result['status'] = 'unavailable'
        result['error'] = type(error).__name__ + ': ' + str(error)[:500]
    # File names are untrusted; bound the inventory without cutting JSON/commands.
    while len(json.dumps(result, ensure_ascii=False).encode()) > 16384 and result['plans']:
        result['plans'].pop()
        result['omitted_plans'] = result.get('omitted_plans', 0) + 1
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0 if result['status'] == 'read' else 2


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inspect', type=Path, required=True)
    raise SystemExit(inspect_workflow(parser.parse_args().inspect))
