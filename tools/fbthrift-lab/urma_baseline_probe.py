#!/usr/bin/env python3
"""Read-only perftest identity/help and sysfs inventory; never starts a load."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import selectors
import shutil
import signal
import socket
import stat
import subprocess
import time

REFERENCE_UMDK = 'adcf6e5c624a633aeff9df423c3458c822a55e28'
READ_ONLY_FORMS = (('--help',), ('--version',),
                   ('send_lat', '--help'), ('send_lat', '--version'))
OPTIONS = ('dev', 'eid_idx', 'trans_mode', 'ctp', 'bond_mode', 'bond_level',
           'size', 'iters', 'duration', 'jettys', 'jfs_depth', 'jfr_depth',
           'jfc_depth', 'jfs_post_list', 'jfr_post_list', 'cq_mod', 'use_jfce',
           'wait_jfc_timeout', 'inline_size', 'sge_num', 'no_peak', 'enable_imm',
           'order_type', 'hugepage_size', 'page_size', 'bw_unit', 'port', 'server')
COMMANDS = ('send_lat', 'send_bw', 'write_lat', 'write_bw', 'read_lat', 'read_bw')
# Only options used by the six-condition SDK baseline. Bond overrides and
# unit selection are deliberately absent; missing optional flags do not block it.
BASELINE_OPTIONS = ('dev', 'eid_idx', 'trans_mode', 'ctp', 'size', 'iters',
                    'duration', 'jettys', 'jfs_depth', 'jfr_depth', 'jfc_depth',
                    'jfs_post_list', 'jfr_post_list', 'cq_mod', 'inline_size',
                    'no_peak', 'order_type', 'port', 'server')
ATTRIBUTES = ('ubdev', 'driver_name', 'transport_type', 'max_jfs_sge',
              'max_jfs_rsge', 'max_jfr_sge', 'max_msg_size', 'max_read_size',
              'max_write_size', 'max_jfs_depth', 'max_jfr_depth', 'max_jfc_depth',
              'max_jfs_inline_size', 'page_size_cap', 'device/numa_node')


def read_text(path, limit=256):
    try:
        with path.open('rb') as stream:
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            return {'status': 'oversized', 'limit_bytes': limit}
        return {'status': 'available', 'value': raw.decode('utf-8').strip()}
    except FileNotFoundError:
        return {'status': 'missing'}
    except (OSError, UnicodeError) as error:
        return {'status': 'unavailable', 'reason': type(error).__name__}


def binary_identity(path, limit=512 * 1024 * 1024):
    try:
        resolved = path.resolve(strict=True)
        before = resolved.stat()
        if not stat.S_ISREG(before.st_mode):
            return {'status': 'not_regular', 'path': str(resolved)}
        if before.st_size > limit:
            return {'status': 'oversized', 'path': str(resolved), 'limit_bytes': limit}
        digest = hashlib.sha256()
        read_bytes = 0
        with resolved.open('rb') as stream:
            while block := stream.read(1024 * 1024):
                read_bytes += len(block)
                if read_bytes > limit:
                    return {'status': 'oversized', 'path': str(resolved), 'limit_bytes': limit}
                digest.update(block)
        after = resolved.stat()
        signature = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)
        if signature(before) != signature(after):
            return {'status': 'changed_during_read', 'path': str(resolved)}
        return {'status': 'available', 'path': str(resolved), 'bytes': before.st_size,
                'sha256': digest.hexdigest(), 'executable': os.access(resolved, os.X_OK)}
    except FileNotFoundError:
        return {'status': 'missing', 'path': str(path)}
    except OSError as error:
        return {'status': 'unavailable', 'path': str(path), 'reason': type(error).__name__}


def bounded_command(argv, timeout=5.0, limit=65536):
    """Only caller-owned help/version child group may be killed on a bound."""
    if tuple(argv[1:]) not in READ_ONLY_FORMS:
        raise ValueError('only fixed top-level or send_lat help/version forms are permitted')
    started = time.monotonic()
    try:
        child = subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 start_new_session=True)
    except OSError as error:
        return {'argv': argv, 'status': 'spawn_error', 'reason': type(error).__name__,
                'text': '', 'bytes_read': 0}
    selector = selectors.DefaultSelector()
    selector.register(child.stdout, selectors.EVENT_READ)
    data = bytearray()
    status = 'complete'
    try:
        while selector.get_map():
            remaining = timeout - (time.monotonic() - started)
            if remaining <= 0:
                status = 'timeout'
                break
            for key, _ in selector.select(min(remaining, 0.1)):
                block = os.read(key.fd, min(8192, limit + 1 - len(data)))
                if not block:
                    selector.unregister(key.fileobj)
                    continue
                data.extend(block)
                if len(data) > limit:
                    status = 'output_limit'
                    break
            if status != 'complete':
                break
        if status == 'complete':
            try:
                child.wait(timeout=max(0.001, timeout - (time.monotonic() - started)))
            except subprocess.TimeoutExpired:
                status = 'timeout'
        if status != 'complete':
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait(timeout=2)
    finally:
        selector.close()
        child.stdout.close()
    raw = bytes(data[:limit])
    return {'argv': argv, 'status': status, 'returncode': child.returncode,
            'elapsed_seconds': round(time.monotonic() - started, 6),
            'bytes_read': len(data), 'captured_bytes': len(raw),
            'capture_limit_bytes': limit, 'text_sha256': hashlib.sha256(raw).hexdigest(),
            'text': raw.decode('utf-8', errors='replace')}


def help_features(result):
    text = result.get('text', '')
    complete = result.get('status') == 'complete' and result.get('returncode', 0) >= 0
    has_usage = 'Usage:' in text and 'send_lat' in text
    has_options = re.search(r'^\s*Options:\s*$', text, re.MULTILINE) is not None
    # Match option definitions, not echoed argv/error text containing --flag.
    option_lines = [line.strip() for line in text.splitlines()
                    if re.match(r'^\s*(?:-[A-Za-z0-9],\s*)?--[A-Za-z][A-Za-z0-9_-]*', line)]
    recognized = bool(complete and has_usage and has_options and option_lines)
    command_list = bool(has_usage and 'Command syntax:' in text and not has_options)
    if result.get('status') != 'complete':
        content_status = 'incomplete'
    elif result.get('returncode', 0) < 0:
        content_status = 'signal'
    elif recognized:
        content_status = 'option_help'
    elif command_list:
        content_status = 'command_list'
    else:
        content_status = 'unrecognized'
    options = {}
    selected = []
    for option in OPTIONS:
        pattern = re.compile(r'--' + re.escape(option) + r'(?![A-Za-z0-9_-])')
        matches = [line for line in option_lines if has_options and pattern.search(line)]
        options[option] = 'advertised' if matches else ('not_advertised' if recognized else 'unknown')
        if matches:
            selected.append(matches[0][:240])
    commands = {name: ('advertised' if re.search(r'\b' + name + r'\b', text)
                       else ('not_advertised' if recognized else 'unknown')) for name in COMMANDS}
    # A captured prefix can advertise a flag, but cannot certify absent flags.
    return {'recognized_complete_help': recognized, 'content_status': content_status,
            'options': options, 'commands': commands, 'selected_option_lines': selected,
            'scope': 'Option definitions only; command lists leave options unknown. '
                     'Help advertisement is not device support.'}


def command_first_fallback_allowed(result, flag):
    """An explicit top-level command rejection permits one fixed read-only retry."""
    if flag not in ('--help', '--version'):
        return False
    return (help_features(result)['content_status'] == 'command_list' and
            re.search(r'Input command invalid with argv\[1\]:\s*' +
                      re.escape(flag) + r'\.?(?:\s|$)', result.get('text', '')) is not None)


def baseline_cli_features(help_result):
    """Evaluate saved help fields; this neither executes nor validates a device."""
    options = help_result.get('options', {})
    commands = help_result.get('commands', {})
    absent_options = [key for key in BASELINE_OPTIONS if options.get(key) == 'not_advertised']
    unknown_options = [key for key in BASELINE_OPTIONS
                       if options.get(key) not in ('advertised', 'not_advertised')]
    absent_commands = [key for key in COMMANDS if commands.get(key) == 'not_advertised']
    unknown_commands = [key for key in COMMANDS
                        if commands.get(key) not in ('advertised', 'not_advertised')]
    ready = (help_result.get('recognized_complete_help') is True and
             not (absent_options or unknown_options or absent_commands or unknown_commands))
    return {'status': 'advertised' if ready else 'incomplete',
            'required_options': list(BASELINE_OPTIONS),
            'not_advertised_options': absent_options, 'unknown_options': unknown_options,
            'not_advertised_commands': absent_commands, 'unknown_commands': unknown_commands,
            'scope': 'Six-condition baseline CLI only. Device/EID/resource acceptance and '
                     'communication are untested; version identity may remain unknown.'}


def version_features(result):
    """Recognize reference-source output, not an SDK/source-version match."""
    raw = result.get('text', '').strip()
    # A rejected --version can print the entire help, including words such as
    # "error" in --err_timeout documentation. Only the diagnostic prefix is an
    # error signal; option descriptions are not loader/runtime failures.
    diagnostic = re.split(r'(?m)^\s*Usage:', raw, maxsplit=1)[0]
    returncode = result.get('returncode')
    version = None
    if result.get('status') != 'complete':
        status = 'incomplete'
    elif isinstance(returncode, int) and returncode < 0:
        status = 'signal'
    elif (re.search(r'loader:|segmentation fault|error while loading shared librar|'
                    r'symbol lookup error|Traceback \(most recent call last\)', raw, re.IGNORECASE) or
          re.search(r'\b(error|failed|failure|fatal|cannot|traceback)\b|'
                    r'shared librar', diagnostic, re.IGNORECASE)):
        status = 'error'
    elif re.search(r'''(?m)^.*\b(?:unrecognized|unknown) option\s+['"]--version['"]\s*$''',
                   diagnostic, re.IGNORECASE):
        status = 'unsupported'
    elif raw == 'The version remains undefined.':
        status = 'undefined'
    elif help_features(result)['content_status'] == 'command_list':
        status = 'command_list'
    else:
        match = re.fullmatch(r'perftest_version:\s*Version:\s*(A5-\S+)', raw)
        status = 'recognized' if match else 'unrecognized'
        if match:
            version = match.group(1)
    return {'content_status': status, 'reported_version': version,
            'reference_source_match': 'unknown',
            'scope': 'Reported version text only; undefined/unsupported has no version identity. '
                     'Unsupported refers only to --version, not the SDK or device. '
                     'Neither recognized output nor binary hash proves reference-source equivalence.'}


def device_inventory(root=Path('/sys/class'), requested='', eid_index=0, limit=8):
    entries = []
    seen = set()
    total = 0
    classes = []
    for class_name in ('ubcore', 'uburma'):
        directory = root / class_name
        try:
            paths = sorted(directory.iterdir())
            classes.append({'path': str(directory), 'status': 'available'})
        except FileNotFoundError:
            classes.append({'path': str(directory), 'status': 'missing'})
            continue
        except OSError as error:
            classes.append({'path': str(directory), 'status': 'unavailable',
                            'reason': type(error).__name__})
            continue
        for path in paths:
            try:
                resolved = str(path.resolve())
            except OSError:
                resolved = str(path)
            if resolved in seen:
                continue
            seen.add(resolved)
            name = read_text(path / 'ubdev')
            if requested and requested not in (path.name, name.get('value')):
                continue
            total += 1
            if len(entries) >= limit:
                continue
            entries.append({'directory': str(path), 'name': path.name,
                            'attributes': {key: read_text(path / key) for key in ATTRIBUTES},
                            'eid_index': eid_index,
                            'eid': read_text(path / 'eids' / f'eid{eid_index}')})
    return {'classes': classes, 'requested_device': requested or None,
            'matching_entries': total, 'omitted_entries': max(0, total - limit),
            'devices': entries,
            'scope': 'sysfs values only; missing/virtual bonding device is unknown, not unsupported; '
                     'does not query/create a context or identify active physical path'}


def probe(binary='urma_perftest', requested_device='', eid_index=0, timeout=5.0):
    resolved = shutil.which(binary)
    identity = binary_identity(Path(resolved or binary))
    result = {'schema_version': 1, 'event': 'urma_baseline_capability_probe',
              'hostname': socket.gethostname(), 'kernel': platform.release(),
              'machine': platform.machine(), 'reference_umdk_source': REFERENCE_UMDK,
              'binary': identity,
              'device_communication': 'not_tested',
              'device_inventory': device_inventory(requested=requested_device, eid_index=eid_index),
              'scope': 'Read-only binary identity, --help/--version and fixed send_lat '
                       'help/version fallback after explicit top-level command rejection, and sysfs. '
                       'No workload, registration, context creation, driver change, installation, SSH, '
                       'or runtime provider identity claim.'}
    if identity.get('status') != 'available' or not identity.get('executable'):
        result['status'] = 'binary_unavailable'
        return result
    command = identity['path']
    version = bounded_command([command, '--version'], timeout)
    help_result = bounded_command([command, '--help'], timeout)
    attempts = []
    for kind, original in (('version', version), ('help', help_result)):
        flag = '--' + kind
        if not command_first_fallback_allowed(original, flag):
            continue
        original_features = (version_features(original) if kind == 'version'
                             else help_features(original))
        attempts.append({**{key: value for key, value in original.items() if key != 'text'},
                         **original_features, 'kind': kind,
                         'diagnostic_excerpt': original.get('text', '')[:1024]})
        fallback = bounded_command([command, 'send_lat', flag], timeout)
        if kind == 'version':
            version = fallback
        else:
            help_result = fallback
    result['command_first_fallback'] = {
        'used': bool(attempts), 'top_level_attempts': attempts,
        'scope': 'Only fixed send_lat --help/--version; at most one retry for each. '
                 'Reference parser exits before connection/context creation; '
                 'target version identity remains unproven.'}
    features = help_features(help_result)
    version_content = version_features(version)
    version_text = version.pop('text', '')
    help_text = help_result.pop('text', '')
    result['version'] = {**version, **version_content, 'text': version_text[:1024],
                         'omitted_characters': max(0, len(version_text) - 1024)}
    result['help'] = {**help_result, **features}
    result['baseline_cli'] = baseline_cli_features(features)
    result['readout_summary'] = {
        'option_help': 'available' if features['recognized_complete_help'] else 'unknown',
        'version_identity': ('reported' if version_content['content_status'] == 'recognized'
                             else 'unknown'),
        'reference_source_match': 'unknown',
        'note': 'Option help can be available while version identity is unknown. '
                'Inventory status describes probe output completeness, not device availability.'}
    if not features['recognized_complete_help']:
        result['help']['diagnostic_excerpt'] = help_text[:1024]
    after = binary_identity(Path(command))
    result['binary_unchanged_after_commands'] = (
        after.get('status') == 'available' and after.get('sha256') == identity.get('sha256'))
    result['status'] = ('inventory_complete' if features['recognized_complete_help'] and
                        version_content['content_status'] in ('recognized', 'undefined', 'unsupported') and
                        result['binary_unchanged_after_commands']
                        else 'inventory_incomplete')
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', default='urma_perftest', help='trusted installed perftest executable')
    parser.add_argument('--device', default='', help='optional sysfs name/ubdev filter; absence remains unknown')
    parser.add_argument('--eid-index', type=int, default=0)
    parser.add_argument('--timeout-seconds', type=float, default=5.0)
    args = parser.parse_args(argv)
    if not 0 <= args.eid_index <= 65535 or not 0.1 <= args.timeout_seconds <= 30:
        parser.error('eid-index must be 0..65535 and timeout-seconds 0.1..30')
    result = probe(args.binary, args.device, args.eid_index, args.timeout_seconds)
    print(json.dumps(result, ensure_ascii=False, separators=(',', ':')))
    return 0 if result['status'] == 'inventory_complete' else 2


if __name__ == '__main__':
    raise SystemExit(main())
