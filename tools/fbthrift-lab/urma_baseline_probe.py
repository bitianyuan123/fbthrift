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
OPTIONS = ('dev', 'eid_idx', 'trans_mode', 'ctp', 'bond_mode', 'bond_level',
           'size', 'iters', 'duration', 'jettys', 'jfs_depth', 'jfr_depth',
           'jfc_depth', 'jfs_post_list', 'jfr_post_list', 'cq_mod', 'use_jfce',
           'wait_jfc_timeout', 'inline_size', 'sge_num', 'no_peak', 'enable_imm',
           'order_type', 'hugepage_size', 'page_size', 'bw_unit', 'port', 'server')
COMMANDS = ('send_lat', 'send_bw', 'write_lat', 'write_bw', 'read_lat', 'read_bw')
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
    if len(argv) != 2 or argv[1] not in ('--help', '--version'):
        raise ValueError('only top-level --help and --version are permitted')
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
    recognized = (result.get('status') == 'complete' and result.get('returncode', 0) >= 0 and
                  'Usage:' in text and 'send_lat' in text)
    options = {}
    selected = []
    for option in OPTIONS:
        pattern = re.compile(r'--' + re.escape(option) + r'(?![A-Za-z0-9_-])')
        matches = [line.strip() for line in text.splitlines() if pattern.search(line)]
        options[option] = 'advertised' if matches else ('not_advertised' if recognized else 'unknown')
        if matches:
            selected.append(matches[0][:240])
    commands = {name: ('advertised' if re.search(r'\b' + name + r'\b', text)
                       else ('not_advertised' if recognized else 'unknown')) for name in COMMANDS}
    # A captured prefix can advertise a flag, but cannot certify absent flags.
    return {'recognized_complete_help': recognized, 'options': options, 'commands': commands,
            'selected_option_lines': selected, 'scope': 'help advertisement, not device support'}


def version_features(result):
    """Recognize reference-source output, not an SDK/source-version match."""
    raw = result.get('text', '').strip()
    returncode = result.get('returncode')
    version = None
    if result.get('status') != 'complete':
        status = 'incomplete'
    elif isinstance(returncode, int) and returncode < 0:
        status = 'signal'
    elif re.search(r'\b(error|failed|failure|fatal|cannot|traceback)\b|'
                   r'loader:|segmentation fault|shared librar', raw, re.IGNORECASE):
        status = 'error'
    elif raw == 'The version remains undefined.':
        status = 'undefined'
    else:
        match = re.fullmatch(r'perftest_version:\s*Version:\s*(A5-\S+)', raw)
        status = 'recognized' if match else 'unrecognized'
        if match:
            version = match.group(1)
    return {'content_status': status, 'reported_version': version,
            'reference_source_match': 'unknown',
            'scope': 'Reported version text only; undefined has no version identity. '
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
              'device_inventory': device_inventory(requested=requested_device, eid_index=eid_index),
              'scope': 'Read-only binary identity, top-level --help/--version, and sysfs. '
                       'No workload, registration, context creation, driver change, installation, SSH, '
                       'or runtime provider identity claim.'}
    if identity.get('status') != 'available' or not identity.get('executable'):
        result['status'] = 'binary_unavailable'
        return result
    command = identity['path']
    version = bounded_command([command, '--version'], timeout)
    help_result = bounded_command([command, '--help'], timeout)
    features = help_features(help_result)
    version_content = version_features(version)
    version_text = version.pop('text', '')
    help_text = help_result.pop('text', '')
    result['version'] = {**version, **version_content, 'text': version_text[:1024],
                         'omitted_characters': max(0, len(version_text) - 1024)}
    result['help'] = {**help_result, **features}
    if not features['recognized_complete_help']:
        result['help']['diagnostic_excerpt'] = help_text[:1024]
    after = binary_identity(Path(command))
    result['binary_unchanged_after_commands'] = (
        after.get('status') == 'available' and after.get('sha256') == identity.get('sha256'))
    result['status'] = ('inventory_complete' if features['recognized_complete_help'] and
                        version_content['content_status'] in ('recognized', 'undefined') and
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
