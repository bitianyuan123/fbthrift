#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Bounded attribution of sendto on an explicitly selected diagnostic process."""
import argparse, json, os, pathlib, re, select, signal, subprocess, sys, tempfile, time

parser = argparse.ArgumentParser(description=(
    'Inspect one explicitly selected diagnostic RPC process. Add --capture to '
    'trace sendto for 10 seconds; never starts or stops the target workload.'))
parser.add_argument('pid', type=int, help='PID from this diagnostic workload, never inferred by name')
parser.add_argument('--capture', action='store_true', help='explicitly enable the bounded BPF diagnostic')
args = parser.parse_args()
if args.pid <= 1:
    parser.error('pid must be greater than 1')
pid = args.pid; proc = pathlib.Path('/proc') / str(pid)
out = pathlib.Path(tempfile.mkdtemp(prefix='fbthrift-sendto-'))
def emit(kind, **values):
    print(json.dumps(dict(event=kind, **values), ensure_ascii=False), flush=True)
def read_limited(path, limit):
    with open(path, 'rb') as f: data = f.read(limit + 1)
    return data[:limit], len(data) > limit
def identity():
    text = (proc / 'stat').read_text(); fields = text[text.rfind(')') + 2:].split()
    exe = (proc / 'exe').stat()
    return dict(pid=pid, start_ticks=int(fields[19]), exe=os.readlink(proc/'exe'),
                exe_dev=exe.st_dev, exe_inode=exe.st_ino,
                boot_id=pathlib.Path('/proc/sys/kernel/random/boot_id').read_text().strip())
def command(name, argv, seconds=10):
    try:
        r = subprocess.run(argv, capture_output=True, timeout=seconds)
        code, stdout, stderr = r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired as e:
        code, stdout, stderr = 124, e.stdout or b'', e.stderr or b''
    (out/(name+'.stdout')).write_bytes(stdout); (out/(name+'.stderr')).write_bytes(stderr)
    emit('tool', name=name, argv=argv, returncode=code)
    for label, value in [('stdout', stdout), ('stderr', stderr)]:
        print('--- '+name+' '+label+' ---', flush=True)
        print(value.decode(errors='replace'), flush=True)
    if code: raise RuntimeError(name+' failed; see retained tool output')
    return stdout.decode(errors='replace')
def snapshot(label):
    result = dict(identity=identity(), local_socket_rows=[], socket_fds=[], warnings=[])
    tids = list((proc/'task').iterdir()); result['thread_count'] = len(tids)
    if len(tids) > 128: raise RuntimeError('more than 128 threads: use a smaller diagnostic workload')
    env, cut = read_limited(proc/'environ', 1024*1024)
    allowed = {b'URMA_LOG_LEVEL', b'UDMA_LOG_LEVEL'}
    result['environment'] = {k.decode(): 'unset' for k in allowed}
    for entry in env.split(b'\0'):
        key, sep, val = entry.partition(b'=')
        if sep and key in allowed: result['environment'][key.decode()] = val[:128].decode(errors='replace')
    if cut: result['warnings'].append('environ read truncated; unset values may be unknown')
    fds = list((proc/'fd').iterdir())
    if len(fds) > 512: raise RuntimeError('more than 512 descriptors: use a smaller diagnostic workload')
    inodes = set()
    for fd in fds:
        try: target = os.readlink(fd)
        except OSError as e:
            result['warnings'].append('fd '+fd.name+': '+str(e)); continue
        match = re.fullmatch(r'socket:\[(\d+)\]', target)
        if match:
            result['socket_fds'].append(dict(fd=int(fd.name), inode=match[1])); inodes.add(match[1])
    for family in ['unix', 'tcp', 'tcp6', 'udp', 'udp6']:
        try: data, cut = read_limited(proc/'net'/family, 4*1024*1024)
        except OSError as e:
            result['warnings'].append(family+': '+str(e)); continue
        if cut: result['warnings'].append(family+' table truncated at 4 MiB')
        for line in data.decode(errors='replace').splitlines()[1:]:
            columns = line.split(); index = 6 if family == 'unix' else 9
            if len(columns) > index and columns[index] in inodes:
                result['local_socket_rows'].append(dict(table=family, row=line[:1024]))
    (out/(label+'.json')).write_text(json.dumps(result, ensure_ascii=False, indent=2)+'\n')
    emit('proc_snapshot', label=label, **result)
    return result['identity']

child = None; pidfd = None; status = 'failed'; failure = ''; started = time.monotonic()
try:
    initial = identity()
    if not hasattr(os, 'pidfd_open'): raise RuntimeError('Python os.pidfd_open is required to reject target exit/PID reuse')
    pidfd = os.pidfd_open(pid); watch = select.poll(); watch.register(pidfd, select.POLLIN)
    if identity() != initial or watch.poll(0): raise RuntimeError('target changed while opening pidfd')
    emit('scope', output_directory=str(out), target=initial, collection='diagnostic only; not control throughput', capture_requested=args.capture,
         duration_seconds=10, stack_samples_per_tid=4, stack_depth=16, map_keys=512, printed_top=64)
    if snapshot('initial') != initial or watch.poll(0):
        raise RuntimeError('target changed during inspection')
    if not args.capture:
        status = 'inspected_no_capture'
    else:
        version = command('version', ['bpftrace', '--version'])
        help_text = command('help', ['bpftrace', '--help'])
        command('sendto_fields', ['bpftrace', '-lv', 'tracepoint:syscalls:sys_enter_sendto'])
        command('sendto_exit_fields', ['bpftrace', '-lv', 'tracepoint:syscalls:sys_exit_sendto'])
        for name, required in [('sys_enter_sendto', ['fd', 'len']), ('sys_exit_sendto', ['ret'])]:
            candidates = [pathlib.Path(root)/'events/syscalls'/name/'format' for root in
                          ['/sys/kernel/tracing', '/sys/kernel/debug/tracing']]
            path = next((p for p in candidates if p.exists()), None)
            if path is None: raise RuntimeError(name+' tracepoint format unavailable')
            fmt = path.read_text(); (out/(name+'.format')).write_text(fmt)
            print('--- '+name+' format ---\n'+fmt, flush=True)
            if any(not re.search(r'field:[^;\n]*\b'+field+r'\s*;', fmt) for field in required):
                raise RuntimeError('tracepoint fields differ; inspect format before changing this script')
        if snapshot('before') != initial or watch.poll(0): raise RuntimeError('target changed before attach')
        initializers = ' '.join('@samples['+x.name+']=0; @active['+x.name+']=0; @fd['+x.name+']=0;' for x in (proc/'task').iterdir())
        script = r'''BEGIN { INITIALIZERS @timed_stop=0; @stop=0; @begin=nsecs; @collecting=1; printf("SENDTO_READY target=PID_VALUE\n"); }
    tracepoint:syscalls:sys_enter_sendto /pid == PID_VALUE && @collecting/ {
      @total = count(); @calls[tid, comm, args->fd] = count();
      @requested_bytes[tid, comm, args->fd] = sum(args->len);
      @active[tid] = 1; @fd[tid] = args->fd;
      if (@samples[tid] < 4) {
        @samples[tid] = @samples[tid] + 1;
        @stacks[tid, comm, args->fd, ustack(16)] = count();
      }
    }
    tracepoint:syscalls:sys_exit_sendto /pid == PID_VALUE && @collecting && @active[tid]/ {
      @returned = count();
      if (args->ret < 0) { @errors[tid, comm, @fd[tid], args->ret] = count(); }
      else { @returned_bytes[tid, comm, @fd[tid]] = sum(args->ret); }
      delete(@fd[tid]); delete(@active[tid]);
    }
    interval:s:10 { @collecting=0; @stop=nsecs; @timed_stop=1; exit(); }
    END {
      @collecting=0; if (@stop == 0) { @stop=nsecs; }
      printf("SENDTO_END window_ns=%llu timed_stop=%llu\n", @stop-@begin, @timed_stop);
      print(@total); print(@returned); print(@samples, 64);
      print(@calls, 64); print(@requested_bytes, 64); print(@returned_bytes, 64);
      print(@errors, 64); print(@stacks, 64);
      clear(@total); clear(@returned); clear(@samples); clear(@calls);
      clear(@requested_bytes); clear(@returned_bytes); clear(@errors); clear(@stacks);
      clear(@fd); clear(@active); clear(@begin); clear(@timed_stop); clear(@collecting); clear(@stop);
    }
    '''.replace('PID_VALUE', str(pid)).replace('INITIALIZERS', initializers)
        (out/'sendto.bt').write_text(script)
        env = os.environ.copy()
        # 0.19 uses MAP_KEYS_MAX; newer bpftrace uses MAX_MAP_KEYS.
        map_limit_key = 'BPFTRACE_MAX_MAP_KEYS' if 'BPFTRACE_MAX_MAP_KEYS' in help_text else 'BPFTRACE_MAP_KEYS_MAX'
        env.pop('BPFTRACE_MAP_KEYS_MAX', None); env.pop('BPFTRACE_MAX_MAP_KEYS', None)
        env[map_limit_key] = '512'
        with (out/'bpf.stdout').open('wb') as stdout, (out/'bpf.stderr').open('wb') as stderr:
            child = subprocess.Popen(['bpftrace', '-k', '-B', 'line', str(out/'sendto.bt')],
                                     stdout=stdout, stderr=stderr, env=env, start_new_session=True)
            deadline = time.monotonic()+45; middle_done=False
            while child.poll() is None:
                if watch.poll(0): raise RuntimeError('target exited during capture; reject the complete capture')
                if identity() != initial: raise RuntimeError('target identity changed during capture')
                if time.monotonic() >= deadline: raise RuntimeError('45s supervisor deadline, including BPF startup')
                if any((out/f).stat().st_size > 2*1024*1024 for f in ['bpf.stdout','bpf.stderr']):
                    raise RuntimeError('BPF output exceeded 2 MiB threshold; capture stopped, preserve errors')
                if not middle_done and time.monotonic() > deadline-40:
                    if snapshot('during') != initial: raise RuntimeError('target changed at midpoint')
                    middle_done=True
                time.sleep(.1)
        if snapshot('after') != initial or watch.poll(0): raise RuntimeError('target exited/changed before final verification')
        raw = (out/'bpf.stdout').read_bytes()
        if child.returncode != 0 or b'SENDTO_READY' not in raw or not re.search(rb'SENDTO_END window_ns=\d+ timed_stop=1', raw):
            raise RuntimeError('BPF did not report a complete timer-bounded capture')
        status = 'captured_review_required'
except KeyboardInterrupt:
    failure = 'interrupted by operator; capture rejected'
except Exception as error:
    failure = str(error)
finally:
    if child is not None and child.poll() is None:
        try:
            os.killpg(child.pid, signal.SIGINT)
        except ProcessLookupError:
            pass
        try: child.wait(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait()
    if pidfd is not None: os.close(pidfd)
    for name in ['bpf.stdout','bpf.stderr']:
        path=out/name
        if path.exists():
            raw, cut=read_limited(path, 192*1024)
            print('--- '+name+' ---\n'+raw.decode(errors='replace'), flush=True)
            emit('printed_file', path=str(path), bytes=path.stat().st_size,
                 printed_bytes=len(raw), truncated=cut)
    result=dict(status=status, failure=failure, target_pid=pid, output_directory=str(out),
                bpf_returncode=None if child is None else child.returncode,
                elapsed_seconds=time.monotonic()-started,
                limitation='top64 maps and first4 stacks/TID; helper errors, unresolved stacks or missing FD mappings require review')
    (out/'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2)+'\n');emit('result',**result)
if status not in ('captured_review_required', 'inspected_no_capture'): raise SystemExit(1)
