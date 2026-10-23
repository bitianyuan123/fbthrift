#!/usr/bin/env python3
"""Print bounded, read-only evidence for the loaded driver's JFC arm mode."""
from __future__ import annotations
import hashlib
import json
import platform
import socket
from pathlib import Path


def read_field(path, limit=512, binary=False):
    try:
        with path.open('rb') as stream:
            raw = stream.read(limit + 1)
        if len(raw) > limit:
            return {'status': 'oversized', 'limit_bytes': limit}
        if binary:
            return {'status': 'available', 'sha256': hashlib.sha256(raw).hexdigest(),
                    'bytes': len(raw)}
        return {'status': 'available', 'value': raw.decode('ascii').strip()}
    except FileNotFoundError:
        return {'status': 'missing'}
    except (OSError, UnicodeError) as error:
        return {'status': 'unavailable', 'reason': type(error).__name__}


def probe():
    paths = sorted(Path('/sys/module').glob('*/parameters/jfc_arm_mode'))
    modules = []
    for path in paths[:16]:
        module = path.parent.parent
        modules.append({'module': module.name, 'parameter_path': str(path),
                        'jfc_arm_mode': read_field(path),
                        **{key: read_field(module / key) for key in ('version', 'srcversion', 'taint')},
                        'loaded_build_id_note': read_field(
                            module / 'notes/.note.gnu.build-id', 4096, binary=True)})
    return {'event': 'urma_notification_runtime', 'hostname': socket.gethostname(),
            'kernel': platform.release(), 'machine': platform.machine(),
            'boot_id': read_field(Path('/proc/sys/kernel/random/boot_id')),
            'parameter_files': len(paths), 'omitted_modules': max(0, len(paths) - 16),
            'modules': modules,
            'scope': 'Read-only loaded-module sysfs evidence. Missing parameter is unknown, '
                     'not disabled. Note SHA256 identifies the loaded note bytes, not an ELF '
                     'Build ID or proof of source equivalence. No hardware or IRQ change.'}


if __name__ == '__main__':
    print(json.dumps(probe(), ensure_ascii=False, separators=(',', ':')))
