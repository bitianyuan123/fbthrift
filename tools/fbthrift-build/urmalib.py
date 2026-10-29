#!/usr/bin/env python3
"""Identity of the external C++ SDK inputs used by an application build."""
import hashlib
from pathlib import Path


def identity(prefix=None, source=None):
    if prefix and source:
        raise RuntimeError('choose --urmalib-prefix or --urmalib-source, not both')
    if not prefix and not source:
        raise RuntimeError('--urma requires --urmalib-prefix INSTALL or explicit --urmalib-source REPOSITORY')
    root = Path(prefix or source).resolve()
    files = {}
    if source:
        for name in ('FollyTransport.cpp', 'NativePreparedCore.cpp', 'CMakeLists.txt'):
            if not (root/name).is_file():
                raise RuntimeError(f'not an independent UrmaLib source: {root/name}')
        paths = list(root.glob('*.cpp')) + list(root.glob('*.h')) + [root/'CMakeLists.txt']
        paths += [p for folder in ('cmake', 'tests', 'examples') for p in (root/folder).rglob('*')
                  if p.is_file() and '__pycache__' not in p.parts]
    else:
        for name in ('Core.h', 'NativeProvider.h', 'FollyTransport.h', 'PreparedReservoir.h', 'NativePreparedCore.h'):
            if not (root/'include/urmalab'/name).is_file():
                raise RuntimeError(f'installed SDK lacks required public header: {name}')
        paths = list((root/'include/urmalab').rglob('*'))
        paths += [p for folder in ('lib', 'lib64') for p in (root/folder).rglob('*')
                  if p.is_file() and ('urmalab_' in p.name or 'UrmaLab' in str(p.relative_to(root)))]
        paths += list((root/'share/urmalab/examples').rglob('*'))
        if not any(p.name == 'UrmaLabConfig.cmake' for p in paths):
            raise RuntimeError('installed SDK lacks UrmaLabConfig.cmake')
        for component in ('core', 'native', 'folly'):
            if not any(p.name.startswith('liburmalab_'+component+'_v3.') for p in paths):
                raise RuntimeError('installed SDK lacks '+component+' library')
    for p in paths:
        if p.is_file():
            files[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
    aggregate = hashlib.sha256(''.join(k+' '+v+'\n' for k,v in sorted(files.items())).encode()).hexdigest()
    return {'mode': 'source' if source else 'installed', 'path': str(root),
            'sha256': aggregate, 'files': dict(sorted(files.items()))}
