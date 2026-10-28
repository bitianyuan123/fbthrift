#!/usr/bin/env python3
"""Export/build the standalone C transport and C++ core/native SDK.

No network, target SSH, dependency download, deployment or device access.
Every output directory must be new. --build enables local compilation/tests.
"""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[2]
MODULE = ROOT / 'thrift/transport/urmalab'
VERSION = '0.3.0'
ABI_GENERATION = 3
C_VERSION = '0.1.0'
C_ABI_GENERATION = 1
FILES = [
    'CMakeLists.txt', 'LICENSE', 'SDK.md', 'cmake/UrmaLabConfig.cmake.in',
    'ArenaMemory.cpp', 'ArenaMemory.h', 'Core.cpp', 'Core.h',
    'ProcessMemoryPool.cpp', 'ProcessMemoryPool.h', 'PollingPolicy.h',
    'FreeSlotBitmap.h', 'MemoryLayout.h', 'NativeProvider.cpp', 'NativeProvider.h',
    'examples/consumer/CMakeLists.txt', 'examples/consumer/main.cpp',
    'examples/stream_consumer/CMakeLists.txt', 'examples/stream_consumer/main.cpp',
    *('tests/' + name for name in (
        'ArenaMemoryTest.cpp', 'FreeSlotBitmapTest.cpp', 'CoreTest.cpp',
        'ProcessPoolTest.cpp', 'PollingPolicyTest.cpp', 'FakeProvider.cpp',
        'FakeProvider.h', 'NativeLoadTest.cpp', 'NativeShim.cpp', 'NativeShim.h')),
]


def source_files(module):
    """Curated runtime trees, never application sources or build artifacts."""
    names = set(FILES)
    for directory in ('c', 'compat/redis_runtime'):
        tree = module / directory
        if not tree.is_dir():
            raise ValueError(f'missing common-library source directory: {directory}')
        for path in tree.rglob('*'):
            if any(part.startswith('.') or part == '__pycache__'
                   for part in path.relative_to(tree).parts):
                continue
            if path.is_symlink():
                raise ValueError(f'source export does not follow symlinks: {path}')
            if path.is_file() and (path.suffix in ('.c', '.h', '.cpp', '.hpp', '.inc', '.in', '.txt', '.md', '.cmake', '.json', '.py')
                                   or path.name in ('LICENSE', 'NOTICE')):
                names.add(str(path.relative_to(module)))
    return sorted(names)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n')


def command(argv, log):
    with log.open('w') as stream:
        result = subprocess.run([str(a) for a in argv], stdout=stream, stderr=subprocess.STDOUT)
    if result.returncode:
        raise RuntimeError(f'command failed ({result.returncode}); see {log}')


def archive(directory, destination):
    with tarfile.open(destination, 'w:gz') as tar:
        tar.add(directory, arcname=directory.name)
    return {'file': str(destination), 'sha256': digest(destination),
            'bytes': destination.stat().st_size}


def snapshot(output, module=MODULE, repository=ROOT):
    output, module, repository = output.resolve(), module.resolve(), repository.resolve()
    if output.exists() or output.is_relative_to(repository):
        raise ValueError('output must be a new directory outside the source repository')
    data = {name: (module / name).read_bytes() for name in source_files(module)}
    hashes = {name: hashlib.sha256(content).hexdigest() for name, content in data.items()}
    # No shell interpolation; these are read-only identity queries.
    commit = subprocess.run(['git', '-C', str(repository), 'rev-parse', 'HEAD'],
                            capture_output=True, text=True, check=True).stdout.strip()
    dirty = subprocess.run(['git', '-C', str(repository), 'status', '--porcelain'],
                           capture_output=True, text=True, check=True).stdout != ''
    output.mkdir(parents=True)
    source = output / 'urmalab-source'
    for name, content in data.items():
        destination = source / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
    manifest = {'schema_version': 1, 'package': 'UrmaLab', 'version': VERSION,
                'cxx_abi_generation': ABI_GENERATION,
                'library_basenames': [f'urmalab_{c}_v{ABI_GENERATION}' for c in ('core', 'native')],
                'source_commit': commit, 'source_worktree_dirty': dirty,
                'source_sha256': hashes, 'source_scope': 'C stream/client/memory runtime and C++ core/native; no vendor SDK, Redis or Folly adapter',
                'c_transport': {'package': 'UrmaLib', 'version': C_VERSION,
                                'abi_generation': C_ABI_GENERATION},
                'platform': platform.platform(), 'machine': platform.machine(),
                'cxx_abi': 'same toolchain/standard-library ABI required; C transport has a separate ABI/version',
                'hardware_validated': False, 'status': 'source_exported'}
    save(source / 'SOURCE.json', manifest)
    return source, manifest


def build(output, source, manifest, *, urma_include=None, shared=False, jobs=4, cxx=None,
          transport_provider='auto', urma_bond_include=None):
    native = urma_include is not None
    provider = ('native' if native else 'mock') if transport_provider == 'auto' else transport_provider
    if provider == 'native' and not native:
        raise ValueError('native C transport needs --urma-include')
    directory, prefix = output / 'build', output / 'install'
    args = ['cmake', '-S', source, '-B', directory, '-DCMAKE_BUILD_TYPE=RelWithDebInfo',
            '-DURMALAB_INSTALL=ON', '-DURMALAB_FOLLY=OFF', '-DURMALAB_TESTS=ON',
            f'-DURMALAB_NATIVE={"ON" if native else "OFF"}',
            f'-DURMALIB_TRANSPORT={"OFF" if provider == "off" else "ON"}',
            f'-DURMALIB_PROVIDER={provider if provider != "off" else "mock"}',
            f'-DBUILD_SHARED_LIBS={"ON" if shared else "OFF"}', f'-DCMAKE_INSTALL_PREFIX={prefix}']
    if native: args.append(f'-DURMA_INCLUDE_DIR={urma_include.resolve()}')
    if urma_bond_include: args.append(f'-DURMA_BOND_INCLUDE_DIR={urma_bond_include.resolve()}')
    if cxx: args.append(f'-DCMAKE_CXX_COMPILER={cxx}')
    command(args, output / 'configure.log')
    cache = (directory / 'CMakeCache.txt').read_text()
    compiler = next(line.split('=', 1)[1] for line in cache.splitlines()
                    if line.startswith(('CMAKE_CXX_COMPILER:FILEPATH=', 'CMAKE_CXX_COMPILER:STRING=')))
    compiler_version = subprocess.run([compiler, '--version'], capture_output=True,
                                      text=True, check=True).stdout
    command(['cmake', '--version'], output / 'cmake-version.log')
    command(['cmake', '--build', directory, '--parallel', jobs], output / 'build.log')
    command(['ctest', '--test-dir', directory, '--output-on-failure'], output / 'ctest.log')
    command(['cmake', '--install', directory], output / 'install.log')
    # Prove relocation: the configured prefix no longer exists. The consumer
    # finds only the installed SDK, not an add_subdirectory into this checkout.
    relocated = output / 'urmalab-sdk'
    prefix.rename(relocated)
    consumer = output / 'consumer-build'
    consumer_args = ['cmake', '-S', relocated / 'share/urmalab/examples/consumer', '-B', consumer,
                    f'-DCMAKE_PREFIX_PATH={relocated}', f'-DTEST_NATIVE={"ON" if native else "OFF"}']
    if cxx: consumer_args.append(f'-DCMAKE_CXX_COMPILER={cxx}')
    command(consumer_args, output / 'consumer-configure.log')
    command(['cmake', '--build', consumer, '--parallel', jobs], output / 'consumer-build.log')
    command(['ctest', '--test-dir', consumer, '--output-on-failure'], output / 'consumer-ctest.log')
    stream_consumer = output / 'stream-consumer-build'
    stream_args = ['cmake', '-S', relocated / 'share/urmalab/examples/stream_consumer',
                   '-B', stream_consumer, f'-DCMAKE_PREFIX_PATH={relocated}']
    if cxx: stream_args.append(f'-DCMAKE_CXX_COMPILER={cxx}')
    command(stream_args, output / 'stream-consumer-configure.log')
    command(['cmake', '--build', stream_consumer, '--parallel', jobs], output / 'stream-consumer-build.log')
    command(['ctest', '--test-dir', stream_consumer, '--output-on-failure'], output / 'stream-consumer-ctest.log')
    if provider != 'off':
        c_consumer = output / 'c-consumer-build'
        command(['cmake', '-S', relocated / 'share/urmalib/examples/consumer',
                 '-B', c_consumer, f'-DCMAKE_PREFIX_PATH={relocated}',
                 f'-DEXPECT_URMALIB_PROVIDER={provider}'], output / 'c-consumer-configure.log')
        command(['cmake', '--build', c_consumer, '--parallel', jobs], output / 'c-consumer-build.log')
        command(['ctest', '--test-dir', c_consumer, '--output-on-failure'], output / 'c-consumer-ctest.log')
    # The same public include spelling must work before installation too.
    embedding = output / 'build-tree-project'
    embedding.mkdir()
    (embedding / 'CMakeLists.txt').write_text(
        'cmake_minimum_required(VERSION 3.24)\n'
        'project(UrmaLabEmbedding LANGUAGES CXX)\n'
        'set(URMALAB_TESTS OFF CACHE BOOL "" FORCE)\n'
        'set(URMALAB_INSTALL OFF CACHE BOOL "" FORCE)\n'
        'add_subdirectory("${URMALAB_SOURCE}" sdk)\n'
        'add_subdirectory("${URMALAB_SOURCE}/examples/stream_consumer" consumer)\n'
        'enable_testing()\n'
        'add_test(NAME embedded_stream_contract COMMAND urma_stream_consumer)\n')
    embedded_build = output / 'build-tree-build'
    embed_args = ['cmake', '-S', embedding, '-B', embedded_build,
                  f'-DURMALAB_SOURCE={source}', '-DCMAKE_BUILD_TYPE=RelWithDebInfo']
    if cxx: embed_args.append(f'-DCMAKE_CXX_COMPILER={cxx}')
    command(embed_args, output / 'build-tree-configure.log')
    command(['cmake', '--build', embedded_build, '--parallel', jobs], output / 'build-tree-build.log')
    command(['ctest', '--test-dir', embedded_build, '--output-on-failure'], output / 'build-tree-ctest.log')
    # Reject the old layouts through both CMake and dynamic-library names.
    legacy_checks = {}
    for legacy_version in ('0.1.0', '0.2.0'):
        legacy = output / f'legacy-{legacy_version}-consumer-project'
        legacy.mkdir()
        (legacy / 'CMakeLists.txt').write_text(
            'cmake_minimum_required(VERSION 3.24)\n'
            'project(UrmaLabLegacyConsumer LANGUAGES CXX)\n'
            f'find_package(UrmaLab {legacy_version} EXACT CONFIG REQUIRED COMPONENTS core\n'
            '  PATHS "${URMALAB_PREFIX}" NO_DEFAULT_PATH)\n')
        legacy_result = subprocess.run(
            ['cmake', '-S', str(legacy), '-B', str(output / f'legacy-{legacy_version}-consumer-build'),
             f'-DURMALAB_PREFIX={relocated}'], capture_output=True, text=True)
        legacy_log = legacy_result.stdout + legacy_result.stderr
        (output / f'legacy-{legacy_version}-consumer-rejected.log').write_text(legacy_log)
        if legacy_result.returncode == 0 or VERSION not in legacy_log:
            raise RuntimeError(f'legacy {legacy_version} EXACT request was not rejected by installed {VERSION} package')
        legacy_checks[legacy_version] = True
    old_names = {f'liburmalab_{component}{generation}{suffix}'
                 for component in ('core', 'native') for generation in ('', '_v2')
                 for suffix in ('.so', '.so.2', '.so.0.2.0', '.a')}
    if any(path.name in old_names for path in relocated.rglob('*')):
        raise RuntimeError('installed SDK unexpectedly aliases an old C++ ABI basename')
    abi_checks = {'generation': ABI_GENERATION, 'legacy_exact_versions_rejected': legacy_checks,
                  'old_basenames_absent': True, 'shared_elf': {}}
    if shared:
        readelf = shutil.which('readelf')
        if not readelf:
            raise RuntimeError('shared SDK ABI validation requires readelf')
        for component in ['core'] + (['native'] if native else []):
            soname = f'liburmalab_{component}_v{ABI_GENERATION}.so.{ABI_GENERATION}'
            matches = list(relocated.rglob(soname))
            if len(matches) != 1:
                raise RuntimeError(f'missing or duplicate current-ABI library: {soname}')
            result = subprocess.run([readelf, '-d', str(matches[0])],
                                    capture_output=True, text=True, check=True)
            (output / f'{component}-elf-dynamic.log').write_text(result.stdout)
            if not any('(SONAME)' in line and f'[{soname}]' in line
                       for line in result.stdout.splitlines()):
                raise RuntimeError(f'incorrect SONAME for {soname}')
            if component == 'native' and not any(
                    '(NEEDED)' in line and f'[liburmalab_core_v{ABI_GENERATION}.so.{ABI_GENERATION}]' in line
                    for line in result.stdout.splitlines()):
                raise RuntimeError('native library does not depend on current-ABI core')
            abi_checks['shared_elf'][component] = {'soname': soname}
        for name, executable in [('consumer', consumer / 'urma_sdk_consumer'),
                                 ('stream-consumer', stream_consumer / 'urma_stream_consumer')]:
            result = subprocess.run([readelf, '-d', str(executable)],
                                    capture_output=True, text=True, check=True)
            (output / f'{name}-elf-dynamic.log').write_text(result.stdout)
            if not any('(NEEDED)' in line and f'[liburmalab_core_v{ABI_GENERATION}.so.{ABI_GENERATION}]' in line
                       for line in result.stdout.splitlines()):
                raise RuntimeError(f'{name} does not depend on current-ABI core')
            abi_checks['shared_elf'][name] = {'core_needed': f'liburmalab_core_v{ABI_GENERATION}.so.{ABI_GENERATION}'}
    if shared and provider != 'off':
        soname = f'liburmalib_transport_{provider}_v{C_ABI_GENERATION}.so.{C_ABI_GENERATION}'
        matches = list(relocated.rglob(soname))
        if len(matches) != 1:
            raise RuntimeError(f'missing or duplicate C library: {soname}')
        for name, artifact, field in [('c-transport', matches[0], '(SONAME)'),
                                       ('c-consumer', c_consumer / 'urmalib_consumer', '(NEEDED)')]:
            result = subprocess.run([readelf, '-d', str(artifact)],
                                    capture_output=True, text=True, check=True)
            (output / f'{name}-elf-dynamic.log').write_text(result.stdout)
            if not any(field in line and f'[{soname}]' in line for line in result.stdout.splitlines()):
                raise RuntimeError(f'{name}: missing {field} {soname}')
            abi_checks['shared_elf'][name] = {field: soname}
    # Exported build paths and proprietary SDK headers must not leak into the
    # package dependency closure. Relative shared-library symlinks are valid.
    for path in relocated.rglob('*.cmake'):
        text = path.read_text()
        if str(source) in text or str(prefix) in text or (urma_include and str(urma_include.resolve()) in text):
            raise RuntimeError(f'nonrelocatable installed CMake file: {path}')
    installed = {str(p.relative_to(relocated)): digest(p)
                 for p in sorted(relocated.rglob('*')) if p.is_file()}
    manifest.update(status='local_build_tests_and_relocated_consumer_passed', native=native,
                    c_transport_provider=provider,
                    library_type='shared' if shared else 'static',
                    abi_checks=abi_checks,
                    configure_argv=[str(x) for x in args], installed_sha256=installed,
                    cxx_compiler=compiler, cxx_compiler_version=compiler_version,
                    sdk_header_sha256={str(p.relative_to(urma_include)): digest(p)
                                       for p in sorted(urma_include.rglob('*.h'))} if native else {},
                    test_scope='C runtime tests and deterministic C++ core tests, optional native ABI shim, build-tree and installed external consumers; application integration is separately recorded; no device/ARM performance claim')
    save(relocated / 'BUILD.json', manifest)
    return relocated


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--build', action='store_true')
    parser.add_argument('--urma-include', type=Path, help='enable native; use headers matching deployed runtime')
    parser.add_argument('--urma-bond-include', type=Path, help='directory containing matching urma_ubagg.h for C native transport')
    parser.add_argument('--shared', action='store_true')
    parser.add_argument('--jobs', type=int, default=4)
    parser.add_argument('--cxx', help='local C++20 compiler; default is CMake selection')
    parser.add_argument('--transport-provider', choices=('auto', 'mock', 'native', 'off'), default='auto',
                        help='C transport backend; auto selects native with --urma-include, otherwise mock')
    args = parser.parse_args(argv)
    if not 1 <= args.jobs <= 256: parser.error('--jobs must be 1..256')
    if args.urma_include and not (args.urma_include / 'urma_api.h').is_file():
        parser.error('--urma-include must contain urma_api.h')
    output = args.output.resolve()
    manifest = None
    try:
        source, manifest = snapshot(output)
        archives = [archive(source, output / 'urmalab-source.tar.gz')]
        if args.build:
            installed = build(output, source, manifest, urma_include=args.urma_include,
                              shared=args.shared, jobs=args.jobs, cxx=args.cxx,
                              transport_provider=args.transport_provider, urma_bond_include=args.urma_bond_include)
            archives.append(archive(installed, output / 'urmalab-sdk.tar.gz'))
        manifest['archives'] = archives
        save(output / 'manifest.json', manifest)
        print(json.dumps({'status': manifest['status'], 'manifest': str(output / 'manifest.json'),
                          'archives': archives, 'hardware_validated': False}, ensure_ascii=False))
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        if manifest is not None:
            manifest.update(status='failed', error=str(error))
            save(output / 'manifest.json', manifest)
        print(str(error), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
