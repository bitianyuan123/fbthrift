"""Validate explicit capture-time executable hashes without reading remote files."""
from pathlib import PurePosixPath
import re

ROLES = ('server', 'client')


def validate_requirements(value):
    if not isinstance(value, dict) or set(value) != set(ROLES):
        raise ValueError('binary_requirements requires both server and client')
    for role, binaries in value.items():
        if not isinstance(binaries, dict) or not binaries:
            raise ValueError(role + ': no required binary hashes')
        for path, sha in binaries.items():
            if (not isinstance(path, str) or not PurePosixPath(path).is_absolute()
                    or not isinstance(sha, str) or not re.fullmatch('[0-9a-f]{64}', sha)):
                raise ValueError(role + ': invalid required binary path/SHA256')
    return value


def observed_binaries(metadata):
    binaries = metadata.get('binaries') if isinstance(metadata, dict) else None
    if not isinstance(binaries, dict) or not binaries:
        raise ValueError('no capture-time binary hashes')
    result = {}
    for path, record in binaries.items():
        if (not isinstance(record, dict) or record.get('status') != 'valid'
                or not isinstance(record.get('sha256'), str)
                or not re.fullmatch('[0-9a-f]{64}', record['sha256'])):
            raise ValueError('missing or invalid capture-time binary hash')
        result[path] = record['sha256']
    return result


def verify(requirements, role, metadata, executable=None):
    validate_requirements(requirements)
    observed = observed_binaries(metadata)
    if executable is not None and (not isinstance(executable, str)
            or not PurePosixPath(executable).is_absolute() or executable not in requirements[role]):
        raise ValueError(role + ': executed argv[0] is not a required absolute binary path')
    if any(observed.get(path) != sha for path, sha in requirements[role].items()):
        raise ValueError(role + ': executable differs from validated functional gate')
    return {'status': 'valid', 'required': requirements[role],
            'scope': 'capture-time executable SHA256; not a shared-library or source-build provenance claim'}
