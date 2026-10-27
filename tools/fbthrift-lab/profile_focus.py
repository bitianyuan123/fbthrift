#!/usr/bin/env python3
"""Bounded offline callers and build-ID-checked ELF intervals from saved perf.data.

No workload, capture, source write, addr2line, debuginfod or full tree output.
perf's cache is a disposable private directory; the existing cache is read only.
"""
from __future__ import annotations

import argparse
from bisect import bisect_right
import json
import os
from pathlib import Path
import re
import selectors
import signal
import shutil
import struct
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
from profile_terminal import inside, read_object, read_text, run_paths, REPORT_LIMIT, parse_perf
from report_guidance import build_guidance, command_action, diagnostic_action, human_guidance

DEFAULT_TERMS = ('urmalab::', 'SharedPollTimer', 'clock_gettime', 'timerfd')
MAX_STREAM = 256 * 1024 * 1024
MAX_LINE = 65536
MAX_KEYS = 100000
MAX_EVENTS = 16
ELF_READ_LIMIT = 64 * 1024 * 1024


def unknown(symbol):
    return symbol in ('[unknown]', '[unknown] (nil)') or bool(re.fullmatch(r'(?:0x)?[0-9a-fA-F]+', symbol))


class Elf:
    """Only ELF64 headers/notes/function tables, no DWARF or external symbolizer.

    A dsoff is a file offset. Require one executable PT_LOAD and a nonzero-size
    defined FUNC/IFUNC interval containing its mapped virtual address. Zero-size
    or nearest symbols do not identify instructions. Names can be aliases.
    """
    def __init__(self, path, load_symbols=True, consume=None, symbol_budget=None):
        self.path = Path(path)
        self.segments, self.symbols, self.buildids = [], [], set()
        self.read_bytes = 0
        with self.path.open('rb') as stream:
            self.size = os.fstat(stream.fileno()).st_size
            def read(offset, count):
                if offset < 0 or count < 0 or offset + count > self.size:
                    raise ValueError('ELF range outside file')
                if consume:
                    consume(count)
                self.read_bytes += count
                if self.read_bytes > ELF_READ_LIMIT:
                    raise ValueError('ELF symbol read budget exceeded')
                stream.seek(offset)
                result = stream.read(count)
                if len(result) != count:
                    raise ValueError('ELF short read')
                return result
            header = read(0, 64)
            if header[:4] != b'\x7fELF' or header[4] != 2 or header[5] not in (1, 2):
                raise ValueError('ELF64 required')
            order = '<' if header[5] == 1 else '>'
            (self.elf_type, self.machine, _, _, phoff, shoff, _, _, phsize, phnum,
             shsize, shnum, _) = struct.unpack(order + 'HHIQQQIHHHHHH', header[16:])
            if self.elf_type not in (2, 3) or phsize != 56 or phnum > 1024 or shsize != 64 or not 0 < shnum <= 8192:
                raise ValueError('unsupported ELF header')
            notes = set()
            for i in range(phnum):
                kind, flags, offset, vaddr, _, filesz, _, _ = struct.unpack(order + 'IIQQQQQQ', read(phoff + i * phsize, 56))
                if kind == 1 and flags & 1 and filesz:
                    self.segments.append((offset, filesz, vaddr))
                if kind == 4:
                    notes.add((offset, filesz))
            sections = [struct.unpack(order + 'IIQQQQIIQQ', read(shoff + i * shsize, 64)) for i in range(shnum)]
            for section in sections:
                if section[1] == 7:
                    notes.add((section[4], section[5]))
            for offset, size in notes:
                data, cursor = read(offset, size), 0
                while cursor + 12 <= len(data):
                    namesz, descsz, kind = struct.unpack_from(order + 'III', data, cursor)
                    cursor += 12
                    name = data[cursor:cursor + namesz]
                    cursor += (namesz + 3) & ~3
                    desc = data[cursor:cursor + descsz]
                    cursor += (descsz + 3) & ~3
                    if cursor > len(data):
                        raise ValueError('ELF malformed note')
                    if name == b'GNU\0' and kind == 3 and desc:
                        self.buildids.add(desc.hex())
            for section in sections if load_symbols else ():
                if section[1] not in (2, 11):
                    continue
                if section[9] != 24 or section[5] % 24 or section[6] >= len(sections):
                    raise ValueError('ELF malformed symbol table')
                strings = sections[section[6]]
                if strings[1] != 3:
                    raise ValueError('ELF missing string table')
                names = read(strings[4], strings[5])
                symbols = read(section[4], section[5])
                for start in range(0, len(symbols), 24):
                    if consume and start % (24 * 1024) == 0:
                        consume(0)
                    nameoff, info, _, ndx, value, size = struct.unpack_from(order + 'IBBHQQ', symbols, start)
                    if info & 15 not in (2, 10) or not ndx or not size or nameoff >= len(names):
                        continue
                    end = names.find(b'\0', nameoff)
                    if end == -1 or end - nameoff > MAX_LINE:
                        continue
                    name = names[nameoff:end].decode('utf-8', errors='replace')
                    if symbol_budget:
                        symbol_budget()
                    self.symbols.append((value, value + size, name))
        self.symbols = sorted(set(self.symbols))
        self.starts = [item[0] for item in self.symbols]
        self.max_size = max((end - start for start, end, _ in self.symbols), default=0)

    def lookup(self, offset):
        maps = [(vaddr + offset - start) for start, size, vaddr in self.segments if start <= offset < start + size]
        if len(maps) != 1:
            return {'status': 'offset_not_in_unique_executable_segment'}
        address = maps[0]
        first = bisect_right(self.starts, address - self.max_size)
        last = bisect_right(self.starts, address)
        names = sorted({name for start, end, name in self.symbols[first:last] if start <= address < end})
        if not names:
            return {'status': 'no_sized_function_interval', 'elf_vaddr': hex(address)}
        return {'status': 'matched_sized_function_interval', 'elf_vaddr': hex(address),
                'symbols': names[:8], 'omitted_aliases': max(0, len(names) - 8)}


def buildids(text):
    result = {}
    for line in text.splitlines():
        match = re.fullmatch(r'([0-9a-fA-F]{8,128})\s+(.+)', line.strip())
        if match:
            result.setdefault(match[2], set()).add(match[1].lower())
    return result


class Resolver:
    def __init__(self, identities, cache):
        self.identities, self.cache = identities, Path(cache)
        self.loaded, self.lookups, self.native = {}, {}, {}
        self.total_elf_read_bytes = 0
        self.native_limit_lookups = 0
        self.symbol_entries = 0
        self.deadline = None

    def symbol_budget(self):
        self.symbol_entries += 1
        if self.symbol_entries > 200000:
            raise ValueError('total ELF function entry budget exceeded')

    def consume(self, count):
        if self.deadline is not None and time.monotonic() > self.deadline:
            raise ValueError('ELF deadline exceeded')
        self.total_elf_read_bytes += count
        if self.total_elf_read_bytes > 128 * 1024 * 1024:
            raise ValueError('total ELF read budget exceeded')

    def native_identity(self, dso):
        if dso in self.native:
            return self.native[dso]
        if len(self.native) >= 64:
            self.native_limit_lookups += 1
            return {'status': 'DSO_identity_limit'}
        result = {'status': 'native_symbol_source_unverified'}
        ids = self.identities.get(dso, set())
        if len(ids) == 1:
            result['recorded_buildid'] = next(iter(ids))
            if dso.startswith('/') and len(self.native) < 64:
                try:
                    elf = Elf(dso, load_symbols=False, consume=self.consume)
                    result['current_elf_buildids'] = sorted(elf.buildids)
                    result['status'] = ('recorded_buildid_matches_current_DSO' if elf.buildids == ids
                                        else 'current_DSO_buildid_mismatch')
                except (OSError, ValueError, struct.error):
                    result['status'] = 'current_DSO_ELF_unavailable'
        else:
            result['status'] = 'recorded_buildid_missing_or_ambiguous'
        self.native[dso] = result
        return result

    def load(self, dso):
        if dso in self.loaded:
            return self.loaded[dso]
        ids = self.identities.get(dso, set())
        if len(ids) != 1:
            value = (None, {'status': 'recorded_buildid_missing_or_ambiguous'})
        elif len(self.loaded) >= 64 or self.total_elf_read_bytes >= 128 * 1024 * 1024:
            value = (None, {'status': 'dso_limit'})
        else:
            ident = next(iter(ids))
            cached = self.cache / '.build-id' / ident[:2] / ident[2:]
            paths = ([Path(dso)] if dso.startswith('/') else []) + [cached / 'elf', cached, cached / 'vdso']
            seen, failures = set(), []
            value = (None, {'status': 'matching_ELF_missing', 'recorded_buildid': ident})
            for path in paths:
                if not path.is_file() or path.resolve() in seen:
                    continue
                seen.add(path.resolve())
                try:
                    elf = Elf(path, consume=self.consume, symbol_budget=self.symbol_budget)
                    if elf.buildids != {ident}:
                        failures.append({'path': str(path)[:240], 'reason': 'buildid_mismatch'})
                        continue
                    value = (elf, {'status': 'verified_buildid', 'recorded_buildid': ident,
                                   'elf': str(path)[:320], 'machine': elf.machine})
                    break
                except (OSError, ValueError, struct.error) as error:
                    failures.append({'path': str(path)[:240], 'reason': str(error)[:160]})
            value[1]['rejected_candidates'] = failures[:4]
        self.loaded[dso] = value
        return value

    def resolve(self, dso, offset):
        key = (dso, offset)
        if key in self.lookups:
            return self.lookups[key]
        elf, identity = self.load(dso)
        value = dict(identity)
        if elf is not None and offset is not None:
            value.update(elf.lookup(offset))
        elif offset is None:
            value['status'] = 'dso_file_offset_missing'
        if len(self.lookups) < MAX_KEYS:
            self.lookups[key] = value
        return value


def frame(line):
    match = re.fullmatch(r'\s+([0-9a-fA-F]+)\s+(.+) \((.*)\)\s*', line)
    if not match:
        return None
    ip, symbol, dso = match.groups()
    offset = None
    mapped = re.fullmatch(r'(.*)\+0x([0-9a-fA-F]+)', dso)
    if mapped:
        dso, offset = mapped[1], int(mapped[2], 16)
    return {'ip': ip, 'symbol': symbol, 'dso': dso, 'offset': offset}


class Aggregator:
    def __init__(self, resolver, terms=DEFAULT_TERMS):
        self.resolver, self.terms = resolver, terms
        self.events, self.current, self.invalid_lines = {}, None, 0
        self.headers = 0
        self.limit_hit = False
        self.input_lines = 0
        self.invalid_line_reasons = {}
        self.invalid_line_examples = []

    def bad_line(self, line, reason):
        self.invalid_lines += 1
        self.invalid_line_reasons[reason] = self.invalid_line_reasons.get(reason, 0) + 1
        if self.current is not None:
            self.current['bad'] = True
            self.current['bad_reasons'].add(reason)
        if len(self.invalid_line_examples) < 4:
            self.invalid_line_examples.append({
                'line_number': self.input_lines, 'reason': reason,
                'sample_header_number': self.headers if self.current is not None else None,
                'retained_frames': len(self.current['frames']) if self.current is not None else None,
                'text': line[:240], 'omitted_chars': max(0, len(line) - 240)})

    def line(self, line):
        self.input_lines += 1
        header = re.fullmatch(r'\s*(\d+)/(\d+)\s+(\d+)\s+(.+):\s*', line)
        if header:
            self.flush()
            self.headers += 1
            self.current = {'pid': int(header[1]), 'tid': int(header[2]), 'period': int(header[3]),
                            'event': header[4], 'frames': [], 'bad': False, 'bad_reasons': set()}
        elif not line.strip():
            self.flush()
        elif line.startswith('#'):
            pass
        elif self.current is not None:
            parsed = frame(line)
            if parsed and len(self.current['frames']) < 127:
                self.current['frames'].append(parsed)
            else:
                self.bad_line(line, 'depth_limit_exceeded' if parsed else 'malformed_frame')
        else:
            self.bad_line(line, 'outside_sample')

    def flush(self):
        sample, self.current = self.current, None
        if sample is None:
            return
        name = sample['event']
        if name not in self.events:
            if len(self.events) >= MAX_EVENTS:
                self.limit_hit = True
                return
            self.events[name] = {'samples': 0, 'period_sum': 0, 'invalid_samples': 0, 'zero_period_samples': 0,
                                 'invalid_sample_period': 0, 'empty_stack_samples': 0, 'empty_stack_period': 0,
                                 'malformed_frame_samples': 0, 'malformed_frame_period': 0,
                                 'depth_limit_exceeded_samples': 0, 'depth_limit_exceeded_period': 0,
                                 'stack_at_depth_limit': 0, 'unknown_leaf_samples': 0, 'unknown_leaf_period': 0,
                                 'resolved_leaf_samples': 0, 'resolved_leaf_period': 0,
                                 'tids': set(), 'unknown': {}, 'edges': {}, 'matched_samples': 0, 'matched_period': 0, 'native_unverified_leaf_samples': 0}
        event = self.events[name]
        event['samples'] += 1
        event['period_sum'] += sample['period']
        event['tids'].add(sample['tid'])
        frames, period = sample['frames'], sample['period']
        if not period:
            event['zero_period_samples'] += 1
        if sample['bad'] or not frames:
            event['invalid_samples'] += 1
            event['invalid_sample_period'] += period
            if not frames:
                event['empty_stack_samples'] += 1
                event['empty_stack_period'] += period
            for reason in ('malformed_frame', 'depth_limit_exceeded'):
                if reason in sample['bad_reasons']:
                    event[reason + '_samples'] += 1
                    event[reason + '_period'] += period
            return
        if len(frames) == 127:
            event['stack_at_depth_limit'] += 1
        for item in frames:
            item['native_identity'] = self.resolver.native_identity(item['dso'])['status']
            item['was_unknown'] = unknown(item['symbol'])
            if item['was_unknown']:
                item['resolution'] = self.resolver.resolve(item['dso'], item['offset'])
                names = item['resolution'].get('symbols', [])
                if names:
                    item['symbol'] = '|'.join(names)
                    item['native_identity'] = 'buildid_checked_ELF_interval'
                elif item['offset'] is not None:
                    item['symbol'] += '+file:' + hex(item['offset'])
        leaf = frames[0]
        if leaf['native_identity'] not in ('recorded_buildid_matches_current_DSO', 'buildid_checked_ELF_interval'):
            event['native_unverified_leaf_samples'] += 1
        if leaf['was_unknown']:
            event['unknown_leaf_samples'] += 1
            event['unknown_leaf_period'] += period
            if leaf.get('resolution', {}).get('symbols'):
                event['resolved_leaf_samples'] += 1
                event['resolved_leaf_period'] += period
            key = (leaf['dso'], leaf['offset'], leaf['ip'] if leaf['offset'] is None else '')
            if key not in event['unknown'] and len(event['unknown']) >= MAX_KEYS:
                self.limit_hit = True
            else:
                target = event['unknown'].setdefault(key, {'dso': leaf['dso'], 'file_offset':
                      hex(leaf['offset']) if leaf['offset'] is not None else None,
                      'raw_ip_if_no_file_offset': leaf['ip'] if leaf['offset'] is None else None,
                      'resolution': leaf.get('resolution'), 'samples': 0, 'period': 0})
                target['samples'] += 1
                target['period'] += period
        seen, matched = set(), False
        for index, callee in enumerate(frames):
            groups = [term for term in self.terms if term in callee['symbol']]
            selected = bool(groups)
            if not selected and not (index == 0 and callee['was_unknown']):
                continue
            matched |= selected
            caller = frames[index + 1] if index + 1 < len(frames) else {'symbol': '[caller not recorded]', 'dso': ''}
            key = (callee['dso'], callee['symbol'], caller['dso'], caller['symbol'],
                   callee['native_identity'], caller.get('native_identity', 'caller_missing'))
            if key in seen:
                continue
            seen.add(key)
            if key not in event['edges'] and len(event['edges']) >= MAX_KEYS:
                self.limit_hit = True
                continue
            edge = event['edges'].setdefault(key, {'callee_dso': key[0], 'callee': key[1], 'caller_dso': key[2],
                 'caller': key[3], 'callee_identity': key[4], 'caller_identity': key[5],
                 'selection_groups': groups or ['unknown_leaf'], 'samples': 0, 'period': 0, 'leaf_samples': 0, 'leaf_period': 0,
                 'selection': 'literal_match' if selected else 'unknown_leaf'})
            edge['samples'] += 1
            edge['period'] += period
            if index == 0:
                edge['leaf_samples'] += 1
                edge['leaf_period'] += period
        if matched:
            event['matched_samples'] += 1
            event['matched_period'] += period

    def result(self, complete, top_addresses, top_callers):
        result = []
        for name, item in sorted(self.events.items()):
            valid = complete and not item['invalid_samples'] and not item['zero_period_samples'] and not self.limit_hit
            def rows(values, limit):
                ordered = sorted(values, key=lambda row: (-row['period'], json.dumps(row, sort_keys=True)))
                for row in ordered[:limit]:
                    row['percent_of_complete_event_period'] = 100 * row['period'] / item['period_sum'] if valid and item['period_sum'] else None
                    for field in ('callee', 'caller', 'dso', 'callee_dso', 'caller_dso'):
                        if field in row and len(row[field]) > 200:
                            row[field + '_omitted_chars'] = len(row[field]) - 200
                            row[field] = row[field][:200]
                return ordered[:limit], len(ordered) - min(len(ordered), limit), sum(row['period'] for row in ordered[limit:])
            addresses, omitted_addresses, omitted_address_period = rows(list(item['unknown'].values()), top_addresses)
            # A large inclusive URMA stack must not hide every clock/timer edge.
            ranked = sorted(item['edges'].values(), key=lambda row: (-row['period'], json.dumps(row, sort_keys=True)))
            pools = [[row for row in ranked if group in row['selection_groups']] for group in (*self.terms, 'unknown_leaf')]
            selected_ids, selected = set(), []
            while len(selected) < top_callers:
                progress = False
                for pool in pools:
                    while pool and id(pool[0]) in selected_ids:
                        pool.pop(0)
                    if pool and len(selected) < top_callers:
                        row = pool.pop(0)
                        selected.append(row)
                        selected_ids.add(id(row))
                        progress = True
                if not progress:
                    break
            edges, _, _ = rows(selected, len(selected))
            omitted_edges = len(ranked) - len(edges)
            omitted_edge_period = sum(row['period'] for row in ranked if id(row) not in selected_ids)
            result.append({key: value for key, value in item.items() if key not in ('unknown', 'edges', 'tids')} |
                  {'event': name, 'tids': sorted(item['tids']), 'complete_event_period_denominator': valid,
                   'unknown_addresses': addresses, 'omitted_unknown_addresses': omitted_addresses,
                   'omitted_unknown_address_period': omitted_address_period,
                   'direct_callers': edges, 'omitted_direct_callers': omitted_edges,
                   'omitted_edge_period': omitted_edge_period})
        return result


def probe_command(argv, environment, deadline):
    """Bounded metadata-only probe sharing the decode deadline."""
    if time.monotonic() >= deadline:
        return {'status': 'probe_timeout', 'returncode': None, 'bytes': 0,
                'head': '', 'tail': '', 'omitted_bytes': 0}, b''
    process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               env=environment, start_new_session=True)
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)
    data, reason = b'', None
    try:
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                reason = 'probe_timeout'
                break
            for key, _ in selector.select(min(.1, remaining)):
                block = os.read(key.fileobj.fileno(), 4096)
                if not block:
                    selector.unregister(key.fileobj)
                    continue
                data += block
                if len(data) > 65536:
                    reason = 'probe_output_limit'
                    break
            if reason:
                break
        if reason and process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        returncode = process.wait(timeout=2)
    finally:
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=2)
        selector.close()
        process.stdout.close()
    state = {'status': reason or 'complete', 'returncode': returncode,
             'bytes': len(data), 'head': data[:1024].decode('utf-8', errors='replace'),
             'tail': data[-1024:].decode('utf-8', errors='replace'),
             'omitted_bytes': max(0, len(data) - 2048)}
    return state, data


def probe_script(perf, diagnostic, environment, deadline, raw):
    """Use help for optional flags, and a real parser probe for hidden dsoff.

    Linux6.6 help concatenates "dsoff" and "addr" without a comma although
    all_output_options accepts both independently. Missing help text is not a
    rejection: --header-only validates -F without decoding sample callchains.
    A successful probe proves parser acceptance, not available sample mappings.
    """
    argv = [perf, '--buildid-dir', diagnostic, 'script', '-h']
    state, data = probe_command(argv, environment, min(deadline, time.monotonic() + 3))
    returncode = state['returncode']
    if state['status'] != 'complete':
        return state, None
    text = data.decode('utf-8', errors='replace')
    options = set(re.findall(r'(?m)^\s*(?:-[A-Za-z],\s*)?--([a-z][a-z0-9-]*)(?=[ <\[=,]|$)', text))
    match = re.search(r'Fields:\s*([^\n]+)', text)
    fields = {f.strip().rstrip('.') for f in match[1].split(',')} if match else set()
    required = {'pid', 'tid', 'event', 'period', 'ip', 'sym', 'dso'}
    state.update(advertised_options=sorted(options & {'inline', 'demangle', 'addr2line', 'max-stack', 'fields'}),
                 required_fields_present=sorted(required & fields), dsoff_advertised='dsoff' in fields)
    if returncode not in (0, 129) or not {'inline', 'fields'} <= options or not required <= fields:
        state['status'] = 'required_capability_missing'
        return state, None
    flags = ['--no-inline']
    for name, values in (('demangle', []), ('addr2line', ['/bin/false']), ('max-stack', ['127'])):
        if name in options:
            flags.extend(['--' + name, *values])
    selected_fields = 'pid,tid,event,period,ip,sym,dso'
    dsoff = 'dsoff' in fields
    if not dsoff:
        field_argv = [perf, '--buildid-dir', diagnostic, 'script', *flags,
                      '--header-only', '-i', str(raw), '-F', selected_fields + ',dsoff']
        field_probe, _ = probe_command(field_argv, environment, min(deadline, time.monotonic() + 3))
        field_probe['argv'] = field_argv[:]
        field_probe['argv'][2] = '<disposable-private-cache>'
        field_probe['scope'] = 'field parser and saved data header only; no sample decoding'
        dsoff = field_probe['status'] == 'complete' and field_probe['returncode'] == 0
        field_probe['accepted'] = dsoff
        state['dsoff_parser_probe'] = field_probe
    if dsoff:
        selected_fields += ',dsoff'
    state.update(status='supported', optional_flags_omitted=sorted({'demangle', 'addr2line', 'max-stack'} - options),
                 file_offset_status='available' if dsoff else 'unverified_no_address_resolution',
                 external_symbolizer='blocked_by_private_PATH_and_no_inline',
                 help_scope='installed parser advertisement; not proof of successful data decode')
    return state, (flags, selected_fields)


def decode(raw, resolver, terms, timeout):
    aggregation = Aggregator(resolver, terms)
    state = {'status': 'starting', 'bytes_read': 0, 'stderr_bytes': 0, 'stderr_head': '', 'stderr_tail': '',
             'parse_scope': 'all samples streamed; max127 frames; no symbol/TID/event filter'}
    started = time.monotonic()
    resolver.deadline = started + timeout
    with tempfile.TemporaryDirectory(prefix='fbthrift-perf-focus-') as diagnostic:
        perf = shutil.which('perf')
        if not perf:
            state.update(status='perf_missing', elapsed_seconds=time.monotonic() - started,
                         invalid_lines=0, sample_headers=0, aggregation_limit=False)
            return aggregation, state
        # Older perf script (including the local openEuler6.6 source) does not
        # expose --addr2line. Never invoke the real external symbolizer anyway.
        blockers = Path(diagnostic) / 'symbolizer-blockers'
        blockers.mkdir()
        for name in ('addr2line', 'llvm-addr2line'):
            (blockers / name).symlink_to('/bin/false')
        environment = dict(os.environ, DEBUGINFOD_URLS='', PERF_CONFIG='/dev/null', PERF_CONFIG_NOSYSTEM='1', PERF_CONFIG_NOGLOBAL='1', LC_ALL='C',
                           PATH=str(blockers) + os.pathsep + os.environ.get('PATH', os.defpath))
        environment.pop('PERF_BUILDID_DIR', None)
        probe, selected = probe_script(perf, diagnostic, environment, resolver.deadline, raw)
        state['capability_probe'] = probe
        if selected is None:
            state.update(status=probe['status'], elapsed_seconds=time.monotonic() - started,
                         invalid_lines=0, sample_headers=0, aggregation_limit=False)
            return aggregation, state
        flags, fields = selected
        if time.monotonic() >= resolver.deadline:
            state.update(status='timeout', elapsed_seconds=time.monotonic() - started,
                         invalid_lines=0, sample_headers=0, aggregation_limit=False)
            return aggregation, state
        argv = [perf, '--buildid-dir', diagnostic, 'script', *flags,
                '-i', str(raw), '-F', fields]
        state['argv'] = argv[:]
        state['argv'][2] = '<disposable-private-cache>'
        process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   env=environment, start_new_session=True)
        selector = selectors.DefaultSelector()
        selector.register(process.stdout, selectors.EVENT_READ, 'stdout')
        selector.register(process.stderr, selectors.EVENT_READ, 'stderr')
        pending, head, tail, reason = b'', b'', b'', None
        try:
            while selector.get_map():
                remaining = timeout - (time.monotonic() - started)
                if remaining <= 0:
                    reason = 'timeout'
                    break
                for key, _ in selector.select(min(.2, remaining)):
                    chunk = os.read(key.fileobj.fileno(), 65536)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    if key.data == 'stderr':
                        state['stderr_bytes'] += len(chunk)
                        head = (head + chunk)[:1024]
                        tail = (tail + chunk)[-1024:]
                        continue
                    state['bytes_read'] += len(chunk)
                    if state['bytes_read'] > MAX_STREAM:
                        reason = 'stream_byte_limit'
                        break
                    pending += chunk
                    lines = pending.split(b'\n')
                    pending = lines.pop()
                    if len(pending) > MAX_LINE or any(len(line) > MAX_LINE for line in lines):
                        reason = 'line_byte_limit'
                        break
                    for line in lines:
                        aggregation.line(line.decode('utf-8', errors='replace'))
                    if aggregation.limit_hit:
                        reason = 'aggregation_limit'
                        break
                if reason:
                    break
            if reason is not None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            returncode = process.wait(timeout=2)
            if reason is None and pending:
                # An unterminated line is not a trustworthy complete sample.
                reason = 'unterminated_output'
            if reason is None and returncode == 0:
                aggregation.flush()
            elif aggregation.current is not None:
                aggregation.current = None  # discard a cut-off final callchain
            state.update(status=reason or ('complete' if returncode == 0 else 'perf_failed'), returncode=returncode,
                         stderr_head=head.decode('utf-8', errors='replace'),
                         stderr_tail=tail.decode('utf-8', errors='replace'),
                         stderr_omitted_bytes=max(0, state['stderr_bytes'] - len(head) - len(tail)),
                         stderr_excerpt_overlap_bytes=max(0, len(head) + len(tail) - state['stderr_bytes']))
        finally:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=2)
            selector.close()
            process.stdout.close()
            process.stderr.close()
    state.update(elapsed_seconds=time.monotonic() - started, invalid_lines=aggregation.invalid_lines,
                 invalid_line_reasons=aggregation.invalid_line_reasons,
                 invalid_line_examples=aggregation.invalid_line_examples,
                 omitted_invalid_line_examples=max(0, aggregation.invalid_lines - len(aggregation.invalid_line_examples)),
                 sample_headers=aggregation.headers, aggregation_limit=aggregation.limit_hit)
    return aggregation, state


def focus(directory, run_id, role, timeout=45, top_addresses=12, top_callers=12, terms=DEFAULT_TERMS, cache=None):
    root = Path(directory).resolve()
    found = []
    for path in run_paths(root):
        run, _ = read_object(root, path)
        if run and run.get('run_id') == run_id:
            found.append((path, run))
    if len(found) != 1:
        raise ValueError('run_id missing or ambiguous')
    path, run = found[0]
    if (run.get('effective_plan') or {}).get('profile', {}).get('mode') != 'perf-record':
        raise ValueError('selected run is not perf-record')
    base = path.parent / role
    raw = inside(root, base / (role + '.perf-record.data'))
    build_text, build_source = read_text(root, base / (role + '.perf-record.buildids.txt'), 1024 * 1024)
    self_text, self_source = read_text(root, base / (role + '.perf-record.self.txt'), REPORT_LIMIT)
    table = parse_perf(self_text, 'self')
    saved, saved_source = read_object(root, base / (role + '.perf-record.decode.json'))
    before = raw.stat()
    resolver = Resolver(buildids(build_text) if not build_source.get('truncated') else {}, cache or Path.home() / '.debug')
    aggregation, state = decode(raw, resolver, terms, timeout)
    after = raw.stat()
    unchanged = (before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) == (after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
    inventory = (saved or {}).get('thread_coverage') or {}
    sample_count = inventory.get('sample_count')
    observed = sum(item['samples'] for item in aggregation.events.values())
    inventory_match = observed == sample_count if type(sample_count) is int else None
    complete = (state['status'] == 'complete' and unchanged and not aggregation.invalid_lines and inventory_match is not False
                and observed > 0 and not aggregation.limit_hit
                and not any(e['invalid_samples'] or e['zero_period_samples'] for e in aggregation.events.values()))
    result = {'event': 'profile_focus', 'schema_version': 1, 'run_id': run_id, 'role': role,
        'status': 'complete' if complete else 'partial', 'source': str(path), 'raw_bytes': before.st_size,
        'raw_stat_unchanged': unchanged, 'parameters': run.get('parameters'),
        'profile': (run.get('effective_plan') or {}).get('profile'),
        'recorded_self': {'source': self_source, 'status': table['status'], 'metadata': table['metadata']},
        'recorded_buildids': build_source, 'decode': state,
        'inventory': {'source': saved_source, 'recorded_sample_count': sample_count,
                      'observed_samples': observed, 'matches': inventory_match},
        'selection': {'symbol_contains_any': list(terms), 'also_include': 'unknown sampled leaves and their direct caller',
                      'top_addresses': top_addresses, 'top_callers': top_callers,
                      'caller_selection': 'round-robin each literal plus unknown-leaf by descending period; final display by period'},
        'events': aggregation.result(complete, top_addresses, top_callers),
        'native_DSO_identities': [{'dso': name, **value} for name, value in sorted(resolver.native.items())][:64],
        'native_identity_limit_lookups': resolver.native_limit_lookups,
        'symbol_ELF_read_bytes': resolver.total_elf_read_bytes,
        'symbol_ELF_function_entries': resolver.symbol_entries,
        'scope': 'Offline captured callchains; adjacent unwound frames are observed caller edges, not proof of unwind fidelity. '
                 'period is the original sample event weight, not ns or CPU utilization. Events never mixed. '
                 'Edges may overlap, are deduplicated per sample, and are not added. '
                 'Leaf period is self; deeper edges are inclusive. Partial streams have null full-event percentages. '
                 'Empty-stack/malformed/depth-exceeded sample classes can overlap; invalid_samples is their union. '
                 'Depth-exceeded means this parser retained at most127 frames; it does not prove corrupt captured data. '
                 'Unknown means this isolated decode lacked a name; it need not equal the earlier self-table unknown set. '
                 'ELF resolution requires recorded buildID, executable segment and nonzero-sized FUNC/IFUNC interval; no nearest-symbol guesses. '
                 'Native perf names are not automatically BuildID verified: per-edge identity and DSO status are explicit. '
                 'Timeout bounds the streamed subprocess; bounded ELF reads and cleanup may slightly exceed it. '
                 'Installed perf capabilities are probed first; missing dsoff disables address resolution without VA guesses. '
                 'perf cache is temporary; existing buildID cache and saved evidence are read only; no addr2line/debuginfod.'}
    return result


def completeness(result):
    """Keep output selection, decode progress and captured stack quality distinct."""
    errors, omitted = [], []
    decode = result.get('decode', {})
    if decode.get('status') != 'complete':
        errors.append({'kind': 'decode', 'status': decode.get('status', 'unavailable')})
    if result.get('raw_stat_unchanged') is not True:
        errors.append({'kind': 'source_changed_or_unverified'})
    if result.get('inventory', {}).get('matches') is not True:
        errors.append({'kind': 'inventory_not_confirmed'})
    if decode.get('invalid_lines'):
        errors.append({'kind': 'invalid_lines', 'count': decode['invalid_lines']})
    for event in result.get('events', []):
        for key in ('invalid_samples', 'empty_stack_samples', 'malformed_frame_samples',
                    'depth_limit_exceeded_samples', 'zero_period_samples'):
            if event.get(key):
                errors.append({'kind': key, 'event': event.get('event'), 'count': event[key]})
        for key in ('omitted_unknown_addresses', 'omitted_direct_callers'):
            if event.get(key):
                omitted.append({'kind': key, 'event': event.get('event'), 'count': event[key]})
    return {'section': 'profile_focus', 'summary_complete': True,
            'evidence_errors': len(errors), 'evidence_error_details': errors,
            'detail_omissions': {key: sum(x['count'] for x in omitted if x['kind'] == key)
                for key in ('omitted_unknown_addresses', 'omitted_direct_callers')},
            'cursor': None, 'scope': '完整输出所选Top摘要不等于调用栈质量完整；空栈等计数可重叠，不能相加。'}


def print_focus_result(result, args):
    section = completeness(result)
    notes = ['这是已有perf.data的只读解码，没有运行RPC。Top之外的调用边和地址按选择限制省略；不相加inclusive调用边。']
    if section['evidence_errors']:
        notes.append('证据质量不完整：' + json.dumps(section['evidence_error_details'], ensure_ascii=False))
    if any(e.get('empty_stack_samples') for e in result.get('events', [])):
        notes.append('空栈未提供可用调用链；重复打印同一文件不能补齐。保留有效具名调用关系与原self表，不能重归一化为完整CPU比例。')
    actions = []
    if result.get('decode', {}).get('status') != 'complete':
        actions.append(diagnostic_action(args.directory, '先只读检查已保存原件和状态；不自动重跑负载。'))
    guidance = build_guidance('所选record的调用关系摘要', 'saved_record_only', [section], actions, notes)
    result['guidance'] = guidance
    encoded = json.dumps(result, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    required = len(encoded.encode()) + 1
    if required > args.max_bytes:
        # A complete command, not a truncated JSON fragment or a vague request
        # to increase an unspecified limit. This re-decodes saved data only.
        next_bytes = min(65536, max(args.max_bytes * 2, required))
        reduce_top = required > 65536 or args.max_bytes == 65536
        command = [sys.executable, '-B', Path(__file__).resolve(), args.directory.resolve(),
                   '--run-id', args.run_id, '--role', args.role,
                   '--timeout-seconds', str(args.timeout_seconds), '--buildid-cache', args.buildid_cache.resolve(),
                   '--top-addresses', str(1 if reduce_top else args.top_addresses),
                   '--top-callers', str(1 if reduce_top else args.top_callers), '--max-bytes', str(next_bytes)]
        for term in args.symbol_contains:
            command.extend(['--symbol-contains', term])
        action = command_action('reprint_saved_focus', command, 'read_only_print',
            '输出预算不足，当前详细摘要未打印。只读重解原件并扩大输出预算；若达到上限则缩小Top，不重新采集RPC。')
        # The fallback must itself fit the requested JSON budget. Error detail
        # classes may repeat over16 events; retain counts, not that full table.
        compact_section = {key: value for key, value in section.items()
                           if key not in ('evidence_error_details', 'scope')}
        compact_section.update(summary_complete=False,
            omitted_error_details=len(section.get('evidence_error_details', [])))
        fallback_guidance = build_guidance('调用关系输出超预算', 'saved_record_only',
            [compact_section], [action],
            ['原解码质量状态不因输出预算改变；重复打印不能补回空栈。',
             '若下一命令仍超预算，停止重复执行并回传摘要；不截断JSON/命令来宣称完整。'])
        guidance = fallback_guidance
        result = {'event': 'profile_focus', 'run_id': args.run_id, 'role': args.role,
                  'status': 'output_budget_exceeded', 'required_bytes': required, 'max_bytes': args.max_bytes,
                  'decoded_status': result.get('status'),
                  'guidance': fallback_guidance}
        encoded = json.dumps(result, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        if len(encoded.encode()) + 1 > args.max_bytes:
            # A long but valid recovery argv is never shortened or broken.
            # Keep it on the separately bounded human guidance channel.
            result = {'event': 'profile_focus', 'run_id': args.run_id, 'role': args.role,
                      'status': 'output_budget_exceeded', 'required_bytes': required,
                      'max_bytes': args.max_bytes, 'summary_complete': False,
                      'guidance_output': '完整后续命令在stderr前台；JSON中未重复长命令',
                      'evidence_error_count': section['evidence_errors']}
            encoded = json.dumps(result, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    print(encoded)
    human_guidance(guidance)
    return 0 if result['status'] == 'complete' else 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--role', choices=('server', 'client'), required=True)
    parser.add_argument('--timeout-seconds', type=float, default=45)
    parser.add_argument('--top-addresses', type=int, default=12)
    parser.add_argument('--top-callers', type=int, default=12)
    parser.add_argument('--max-bytes', type=int, default=32768)
    parser.add_argument('--symbol-contains', action='append', default=[])
    parser.add_argument('--buildid-cache', type=Path, default=Path.home() / '.debug')
    args = parser.parse_args(argv)
    if not (0 < args.timeout_seconds <= 120 and 1 <= args.top_addresses <= 24 and 1 <= args.top_callers <= 24 and 8192 <= args.max_bytes <= 65536):
        parser.error('timeout (0,120]; top counts1..24; max-bytes8192..65536')
    if len(args.symbol_contains) > 8 or any(not 1 <= len(s) <= 160 for s in args.symbol_contains):
        parser.error('at most8 nonempty literals of1..160 characters')
    try:
        result = focus(args.directory, args.run_id, args.role, args.timeout_seconds, args.top_addresses,
                       args.top_callers, tuple(args.symbol_contains) or DEFAULT_TERMS, args.buildid_cache)
        return print_focus_result(result, args)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        guidance = build_guidance('调用关系无法读取', 'unknown',
            [{'section': 'profile_focus', 'summary_complete': False, 'evidence_errors': 1}],
            [diagnostic_action(args.directory, '只读检查原件路径，保留失败；不要重复执行已成功负载。')])
        print(json.dumps({'event': 'profile_focus', 'run_id': args.run_id, 'role': args.role,
                          'status': 'unavailable', 'reason': str(error)[:512], 'guidance': guidance}))
        human_guidance(guidance)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
