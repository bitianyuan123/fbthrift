"""Bounded owned-SDK-process observations; no profiler and no global changes."""
from __future__ import annotations

from collections import Counter
import os
from pathlib import Path
import re
import time

from collect import key_values, parse_stat, read_bounded

STATUS_FIELDS = ('Cpus_allowed_list', 'Mems_allowed_list', 'VmRSS', 'Threads',
                 'voluntary_ctxt_switches', 'nonvoluntary_ctxt_switches')


def snapshot(pid, expected_start_ticks, proc=Path('/proc'), sys=Path('/sys')):
    """The caller verifies retained-child ownership before and after this read."""
    begin = time.monotonic_ns()
    base = proc / str(pid)
    files = {name: read_bounded(base / name, 8192 if name != 'numa_maps' else 32768)
             for name in ('stat', 'status', 'schedstat', 'sched', 'numa_maps')}
    result = {'status': 'unavailable', 'pid': pid, 'expected_start_ticks': expected_start_ticks,
              'monotonic_begin_ns': begin, 'realtime_ns': time.time_ns(),
              'clock_ticks_per_second': os.sysconf('SC_CLK_TCK'), 'files': files,
              'boot_id': read_bounded(proc / 'sys/kernel/random/boot_id', 128),
              'sched_schedstats': read_bounded(proc / 'sys/kernel/sched_schedstats', 128)}
    try:
        stat = parse_stat(files['stat']['text'])
        if files['stat']['status'] != 'valid' or stat['start_ticks'] != expected_start_ticks:
            raise ValueError('process identity differs or stat is incomplete')
        result.update(status='valid', stat=stat)
    except (KeyError, ValueError, IndexError) as error:
        result['error'] = str(error)[:256]
        result['monotonic_end_ns'] = time.monotonic_ns()
        return result
    status = key_values(files['status'].get('text', '')) if files['status']['status'] == 'valid' else {}
    result['placement_and_status'] = {key: status.get(key) for key in STATUS_FIELDS}
    sched = files['schedstat']
    values = sched.get('text', '').split()
    result['schedstat'] = ({'status': 'valid', 'runtime_ns': int(values[0]),
                           'runqueue_ns': int(values[1]), 'timeslices': int(values[2])}
                          if sched['status'] == 'valid' and len(values) == 3 and
                          all(x.isdigit() for x in values) else {'status': sched['status'] if
                              sched['status'] != 'valid' else 'unrecognized'})
    sched_text = files['sched'].get('text', '')
    migrations = re.search(r'^\s*(?:se\.)?nr_migrations\s*:\s*(\d+)\s*$', sched_text, re.M)
    result['main_thread_migrations'] = int(migrations[1]) if migrations and files['sched']['status'] == 'valid' else None
    numa = files['numa_maps']
    pages = Counter()
    for node, count in re.findall(r'\bN(\d+)=(\d+)\b', numa.get('text', '')):
        pages[node] += int(count)
    result['numa_mapping_pages'] = {'status': numa['status'], 'pages_by_node': dict(pages),
        'scope': 'Process mappings, including shared mappings; counts may use different page sizes. '
                 'Partial input gives lower bounds, not RDMA-arena placement or bytes.'}
    cpu = stat.get('last_cpu')
    if type(cpu) is int and cpu >= 0:
        cpu_root = sys / 'devices/system/cpu' / ('cpu' + str(cpu))
        nodes = [p.name for p in sorted(cpu_root.glob('node[0-9]*'))][:8]
        result['last_cpu_info'] = {'cpu': cpu,
            'numa_nodes': nodes, 'numa_nodes_status': 'observed' if nodes else 'unavailable',
            'frequency_files': {name: read_bounded(cpu_root / 'cpufreq' / name, 128)
                                for name in ('scaling_cur_freq', 'cpuinfo_cur_freq', 'scaling_governor')},
            'scope': 'One sampled CPU and sysfs frequency observation, not migration history or effective cycle frequency.'}
    result['cpu_pressure'] = read_bounded(proc / 'pressure/cpu', 1024)
    result['monotonic_end_ns'] = time.monotonic_ns()
    return result


def summarize(samples, errors=()):
    """Use only one process generation and an explicit sampled elapsed window."""
    usable = [s for s in samples if s.get('status') == 'valid']
    result = {'status': 'insufficient_samples', 'observations': len(samples),
              'valid_samples': len(usable), 'errors': list(errors)[:4],
              'omitted_errors': max(0, len(errors) - 4),
              'observation_states': dict(Counter(s.get('status', 'unknown') for s in samples)),
              'scope': 'Approximate first-to-last observed process window, includes warmup/cooldown. '
                       'Not the perftest bandwidth window; no CPU/operation normalization. '
                       'stat CPU is process-wide; schedstat, migrations and context switches describe the main thread.',
              'delta': None}
    if len(usable) < 2:
        return result
    first, last = usable[0], usable[-1]
    identity = {(s.get('pid'), s.get('stat', {}).get('start_ticks'), s.get('clock_ticks_per_second'))
                for s in usable}
    if len(identity) != 1 or any(s.get('stat', {}).get('start_ticks') != s.get('expected_start_ticks') for s in usable):
        result['status'] = 'identity_mismatch'
        return result
    elapsed = last['monotonic_begin_ns'] - first['monotonic_begin_ns']
    hz = first.get('clock_ticks_per_second')
    if elapsed <= 0 or not isinstance(hz, int) or hz <= 0:
        result['status'] = 'invalid_window'
        return result

    def delta(a, b, key):
        left, right = a.get(key), b.get(key)
        return right - left if type(left) is int and type(right) is int and right >= left else None

    counts = {name: delta(first['stat'], last['stat'], name)
              for name in ('user_ticks', 'system_ticks', 'minor_faults', 'major_faults')}
    if any(value is None for value in counts.values()):
        result['status'] = 'counter_reset_or_missing'
        return result
    cpu_ns = (counts['user_ticks'] + counts['system_ticks']) * 1e9 / hz
    counts.update(user_seconds=counts['user_ticks'] / hz, system_seconds=counts['system_ticks'] / hz,
                  average_cpu_cores=cpu_ns / elapsed)
    for name in ('voluntary_ctxt_switches', 'nonvoluntary_ctxt_switches'):
        counts[name] = delta(first.get('placement_and_status', {}), last.get('placement_and_status', {}), name)
    counts['main_thread_migrations'] = delta(first, last, 'main_thread_migrations')
    for name in ('runtime_ns', 'runqueue_ns', 'timeslices'):
        counts['main_thread_' + name] = delta(first.get('schedstat', {}), last.get('schedstat', {}), name)
    result.update(status='valid' if not errors else 'partial', delta=counts,
        window={'begin_ns': first['monotonic_begin_ns'], 'end_ns': last['monotonic_begin_ns'],
                'elapsed_seconds': elapsed / 1e9, 'first_read_end_ns': first.get('monotonic_end_ns'),
                'last_read_end_ns': last.get('monotonic_end_ns')},
        identity={'pid': first['pid'], 'start_ticks': first['stat']['start_ticks'],
                  'clock_ticks_per_second': hz, 'boot_id': first.get('boot_id')},
        sched_schedstats=first.get('sched_schedstats'),
        placement={'cpu_allowed_observed': sorted({str(s['placement_and_status']['Cpus_allowed_list'])
            for s in usable if s.get('placement_and_status', {}).get('Cpus_allowed_list') is not None}),
                   'mems_allowed_observed': sorted({str(s['placement_and_status']['Mems_allowed_list'])
            for s in usable if s.get('placement_and_status', {}).get('Mems_allowed_list') is not None}),
                   'missing_placement_samples': {key: sum(s.get('placement_and_status', {}).get(key) is None
                        for s in usable) for key in ('Cpus_allowed_list', 'Mems_allowed_list')},
                   'last_cpus_observed': sorted({s['stat']['last_cpu'] for s in usable
                                                if type(s['stat'].get('last_cpu')) is int}),
                   'max_observed_thread_count': max(s['stat'].get('thread_count', 0) for s in usable),
                   'scope': 'Sampled main-thread last_cpu is not a complete CPU residency or migration trace.'},
        memory={'first_mapping_pages': first.get('numa_mapping_pages'), 'last_mapping_pages': last.get('numa_mapping_pages')},
        last_cpu_info=last.get('last_cpu_info'), cpu_pressure_first=first.get('cpu_pressure'),
        cpu_pressure_last=last.get('cpu_pressure'),
        shared_counter_scope='CPU pressure is host/shared; zero schedstat waiting with disabled or unknown sched_schedstats does not prove no waiting.',
        unsupported_or_partial_files=sorted({name + ':' + entry.get('status', 'unknown')
            for s in usable for name, entry in s.get('files', {}).items() if entry.get('status') != 'valid'}))
    return result
