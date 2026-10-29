#!/usr/bin/env bash
set -euo pipefail
# The entry point uses only Python's standard library and existing host tools.
exec "${FBL_PYTHON:-python3}" - "$0" "$@" <<'PY'
import argparse
import hashlib
import ipaddress
import json
import os
import pathlib
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import time
import uuid

SCRIPT = pathlib.Path(sys.argv[1]).resolve()
ROOT = SCRIPT.parents[2]
sys.path.insert(0, str(ROOT / "tools/fbthrift-lab"))
from host_agent import bpf_capture_evidence
from profile_report import perf_stat
from run import diagnostic_failure_only
from poll_timer_plan import apply as apply_shared_poll_timer
PYTHON = sys.executable
ACTIVE_OUTPUT = None
ACTIVE_WORKFLOW = None


def source_root(root):
    root = pathlib.Path(root).resolve()
    for candidate in (root, root / "fbthrift"):
        if (candidate / "thrift/CMakeLists.txt").is_file() and (candidate / "build/deps/github_hashes").is_dir():
            return candidate
    raise RuntimeError("fbthrift source layout not found under " + str(root))


def clean_checkout(root):
    root = pathlib.Path(root).resolve()
    if not (root / "thrift/CMakeLists.txt").is_file() or not (root / "thrift/lib/cpp2/server/ThriftServer.h").is_file():
        return False
    try:
        top = subprocess.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
        if top.returncode or pathlib.Path(top.stdout.strip()).resolve() != root:
            return False
        status = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "--untracked-files=normal"], capture_output=True, text=True)
        managed = (".fbthrift-lab-results/", ".fbthrift-lab-peer-check/", ".build-fbthrift-lab/", "install/", "results/", "output/", "outputs/", "dist/")
        return status.returncode == 0 and all(line.startswith("?? ") and line[3:].startswith(managed) for line in status.stdout.splitlines())
    except OSError:
        return False


def run(argv, *, log=None, input_text=None, stream=False):
    argv = list(map(str, argv))
    print("+", shlex.join(argv), flush=True)
    if stream:
        if not log or input_text is not None:
            raise ValueError("streaming commands require a log and no input_text")
        with pathlib.Path(log).open("w") as destination:
            process = subprocess.Popen(argv, text=True, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, bufsize=1)
            for line in process.stdout:
                destination.write(line)
                destination.flush()
                print(line, end="", flush=True)
            code = process.wait()
        if code:
            raise RuntimeError(f"command failed ({code}); see {log}")
        return ""
    result = subprocess.run(argv, input=input_text, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if log:
        pathlib.Path(log).write_text(result.stdout)
    if result.returncode:
        print(result.stdout[-12000:], file=sys.stderr)
        raise RuntimeError(f"command failed ({result.returncode}): {shlex.join(argv)}")
    return result.stdout


def digest(path):
    value = hashlib.sha256()
    with pathlib.Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def save(path, value):
    pathlib.Path(path).write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")


def private_root(path):
    path = pathlib.Path(path).resolve()
    if len(path.parts) < 3 or path.parts[1] in (
            "usr", "lib", "lib64", "bin", "sbin", "etc", "proc", "sys", "dev"):
        raise RuntimeError(f"Not a private project directory: {path}")
    if "redis" in path.name.lower() or "valkey" in path.name.lower():
        raise RuntimeError(f"Refusing a Redis/Valkey directory: {path}")
    if any((path / name).exists() for name in ("redis", "valkey", "redis.conf", "valkey.conf")):
        raise RuntimeError(f"Refusing a directory containing Redis/Valkey: {path}")
    return path


def ensure_owned_root(source_bundle_verified):
    root = private_root(ROOT)
    marker = root / ".fbthrift-lab-owned"
    if marker.is_symlink():
        raise RuntimeError("Project ownership marker must not be a symlink")
    if marker.exists():
        if json.loads(marker.read_text()).get("purpose") != "fbthrift-transport-lab":
            raise RuntimeError("Project ownership marker has an unexpected purpose")
        return
    if not source_bundle_verified and not clean_checkout(root):
        raise RuntimeError("Unowned project directory: use a verified bundle or a clean dedicated fbthrift Git checkout")
    with marker.open("x") as stream:
        json.dump({"schema_version": 1, "purpose": "fbthrift-transport-lab",
                   "created_unix_ns": time.time_ns()}, stream)


def cpu_list(text):
    cpus = set()
    for part in text.split(","):
        ends = part.split("-")
        begin, end = int(ends[0]), int(ends[-1])
        if len(ends) > 2 or begin < 0 or end < begin:
            raise ValueError("invalid CPU list")
        cpus.update(range(begin, end + 1))
    return cpus


def header_path(value):
    if value:
        result = pathlib.Path(value).resolve()
        if not (result / "urma_api.h").is_file():
            raise RuntimeError(f"missing {result}/urma_api.h")
        return result
    for candidate in ("/usr/include/urma", "/usr/local/include/urma", "/usr/include"):
        if (pathlib.Path(candidate) / "urma_api.h").is_file():
            return pathlib.Path(candidate)
    raise RuntimeError("Native URMA headers not found; pass --urma-include matching the deployed runtime.")


def library_path(value):
    if value:
        result = pathlib.Path(value).resolve()
        if not result.is_file():
            raise RuntimeError(f"URMA runtime does not exist: {result}")
        return result
    output = run(["ldconfig", "-p"])
    for line in output.splitlines():
        if line.strip().split(" ", 1)[0] == "liburma.so" and "=>" in line:
            candidate = pathlib.Path(line.split("=>", 1)[1].strip())
            if candidate.is_file():
                return candidate.resolve()
    raise RuntimeError("liburma.so not found; pass its absolute path using --urma-library.")


def package_identity(path):
    if shutil.which("rpm"):
        command = ["rpm", "-qf", "--qf", "%{NAME} %{VERSION}-%{RELEASE}\\n", str(path)]
    elif shutil.which("dpkg-query"):
        command = ["dpkg-query", "-S", str(path)]
    else:
        return {"status": "package_manager_not_available"}
    result = subprocess.run(command, capture_output=True, text=True)
    return {"status": "recorded" if result.returncode == 0 else "not_package_owned",
            "output": result.stdout.strip(), "error": result.stderr.strip()}


def device_capabilities(payload, args):
    # Same public inventory contract as the previous Redis two-host tooling;
    # this script does not import or execute anything in the Redis project.
    parts = re.split(r"(?m)^\s*name\s*:\s*(\S+)\s*$", payload)
    blocks = [parts[index + 1] for index in range(1, len(parts), 2)
              if parts[index] == args.urma_device]
    if len(blocks) != 1:
        raise RuntimeError("urma_admin must contain exactly one block for the selected device")
    block = blocks[0]
    values = re.findall(r"(?m)^\s*eid" + str(args.urma_eid_index) + r"\s*:\s*(\S+)\s*$", block)
    if len(values) != 1:
        raise RuntimeError("Selected EID index is missing or ambiguous")
    eid = ipaddress.IPv6Address(values[0])
    if eid.is_unspecified or "%" in values[0]:
        raise RuntimeError("Selected EID must be a nonzero unscoped address")
    if args.expected_eid and eid != ipaddress.IPv6Address(args.expected_eid):
        raise RuntimeError("Selected EID differs from --expected-eid")
    priorities = re.search(r"(?m)^\s*priority\s*:\s*(.+)$", block)
    transports = re.search(r"(?m)^\s*tp_type\s*:\s*(.+)$", block)
    labels = priorities[1].split() if priorities else []
    types = transports[1].split() if transports else []
    if not labels or len(labels) != len(types) or not all(label.isdigit() for label in labels):
        raise RuntimeError("urma_admin did not expose an interpretable priority/TP mapping")
    ctp = [int(label) for label, tp in zip(labels, types) if tp == "CTP"]
    if not ctp:
        raise RuntimeError("Selected device has no CTP priority")
    required = {"max_jfs_depth": 128, "max_jfr_depth": 128, "max_jfc_depth": 256,
                "max_msg_size": 4096, "max_jfs_sge": 2, "max_jfr_sge": 1}
    limits = {}
    for name, minimum in required.items():
        match = re.search(r"(?m)^\s*" + name + r"\s*:\s*(\d+)\s*$", block)
        limits[name] = int(match[1]) if match else None
        if limits[name] is None or limits[name] < minimum:
            raise RuntimeError(f"Selected device requires {name}>={minimum}, inventory reports {limits[name]}")
    for name in ("max_read_size", "max_write_size"):
        match = re.search(r"(?m)^\s*" + name + r"\s*:\s*(\d+)\s*$", block)
        limits[name] = int(match[1]) if match else None
    return {"eid": str(eid), "ctp_priorities": ctp, "limits": limits,
            "scope": "read_only_inventory; native context/RPC validation still required"}


def validate_execution_environment():
    injected = [name for name in ("LD_PRELOAD", "LD_AUDIT") if os.environ.get(name)]
    if injected:
        raise RuntimeError("Native TCP/URMA comparison requires an uninjected process environment; "
                           "unset " + " ".join(injected) + " on this host before rerunning")
    if sys.flags.optimize:
        raise RuntimeError("Python assertions are disabled; unset PYTHONOPTIMIZE and do not use "
                           "python -O/-OO before running functional acceptance")


def memory_inventory(args, *, proc_root=pathlib.Path('/proc'), sys_root=pathlib.Path('/sys')):
    """Read host/NUMA hugepage inventory; never reserve pages or change policy."""
    mode = getattr(args, 'urma_memory_mode', 'system')
    requested = getattr(args, 'urma_hugepage_bytes', 0)
    text = (proc_root / 'meminfo').read_text()
    match = re.search(r'^Hugepagesize:\s+(\d+)\s+kB$', text, re.MULTILINE)
    default = int(match[1]) * 1024 if match else 0
    selected = (requested or default) if mode != 'system' else 0
    sizes = []
    for directory in sorted((sys_root / 'kernel/mm/hugepages').glob('hugepages-*kB')):
        size = re.fullmatch(r'hugepages-(\d+)kB', directory.name)
        if not size:
            continue
        node = sys_root / f'devices/system/node/node{args.server_numa}/hugepages' / directory.name
        row = {'page_bytes': int(size[1]) * 1024}
        for label, base in (('global', directory), ('numa', node)):
            counts = {}
            for name in ('nr_hugepages', 'free_hugepages', 'resv_hugepages', 'surplus_hugepages'):
                try:
                    counts[name] = int((base / name).read_text().strip())
                except (OSError, ValueError):
                    counts[name] = None
            row[label] = counts
        sizes.append(row)
    chosen = next((x for x in sizes if x['page_bytes'] == selected), None)
    result = {'requested_mode': mode, 'requested_hugepage_bytes': requested,
              'base_page_bytes': os.sysconf('SC_PAGE_SIZE'),
              'default_hugepage_bytes': default, 'selected_hugepage_bytes': selected,
              'numa_node': args.server_numa, 'sizes': sizes,
              'scope': 'Read-only inventory; free pages are a snapshot, not a reservation or allocation proof.'}
    result['strict_error'] = None
    if mode == 'hugetlb' and (not selected or chosen is None):
        result['strict_error'] = 'Requested HugeTLB size is unavailable; inspect memory-preflight.json or use prefer_hugetlb for explicit memory fallback'
    # Zero free pages can still permit a surplus allocation. Do not turn a
    # shared inventory snapshot into an allocation verdict. mmap is decisive.
    result['no_free_pages_observed'] = bool(chosen and chosen['numa']['free_hugepages'] == 0)
    return result


def preflight(args, output, *, need_build):
    validate_execution_environment()
    required = ["numactl", "taskset", "readelf", "ldd", "urma_admin"]
    if need_build:
        required += ["cmake", "ninja", "pkg-config", "git"]
    if not args.urma_library:
        required.append("ldconfig")
    missing = [name for name in required if not shutil.which(name)]
    if missing:
        raise RuntimeError("Missing required tools (nothing was installed): " + ", ".join(missing))
    if not hasattr(tarfile, "data_filter"):
        raise RuntimeError("Python needs tarfile.data_filter (Python 3.12+ or a security-backported build).")
    cpus = cpu_list(args.server_cpus)
    allowed = os.sched_getaffinity(0)
    if not cpus <= allowed:
        raise RuntimeError(f"CPU set {sorted(cpus)} is outside allowed CPUs {sorted(allowed)}")
    node_file = pathlib.Path(f"/sys/devices/system/node/node{args.server_numa}/cpulist")
    if not node_file.is_file():
        raise RuntimeError(f"NUMA node {args.server_numa} is not present")
    if not cpus <= cpu_list(node_file.read_text().strip()):
        raise RuntimeError("Requested CPUs are not all on the requested NUMA node.")
    run(["numactl", "--membind", str(args.server_numa),
         "taskset", "--cpu-list", args.server_cpus, "/bin/true"])
    memory = memory_inventory(args)
    save(output / 'memory-preflight.json', memory)
    if memory['strict_error']:
        raise RuntimeError(memory['strict_error'])
    # Pin one requested hugepage size for both hosts/plans when available.
    # prefer_hugetlb can still run with no configured HugeTLB pool.
    if getattr(args, 'urma_memory_mode', 'system') != 'system' and not args.urma_hugepage_bytes:
        args.urma_hugepage_bytes = memory['selected_hugepage_bytes']
    include = header_path(args.urma_include)
    library = library_path(args.urma_library)
    admin = run(["urma_admin", "show", "--all", "--whole"],
                log=output / "urma-devices.txt")
    capabilities = device_capabilities(admin, args)
    headers = {
        path.name: digest(path)
        for path in include.glob("urma*.h") if path.is_file()
    }
    header_digest = hashlib.sha256(
        json.dumps(headers, sort_keys=True).encode()).hexdigest()
    if args.expected_header_digest and header_digest != args.expected_header_digest:
        raise RuntimeError("Peer URMA public headers differ from the headers used for this build.")
    if args.expected_arch and platform.machine() != args.expected_arch:
        raise RuntimeError("Peer architecture differs; private binaries cannot be reused.")
    elf = run(["readelf", "-h", library])
    symbols = run(["readelf", "--wide", "--dyn-syms", library])
    required_symbols = ["urma_" + name for name in (
        "init get_device_by_name query_device create_context delete_context "
        "create_jfce delete_jfce create_jfc delete_jfc modify_jfc create_jfr delete_jfr "
        "create_jetty delete_jetty import_jetty unimport_jetty bind_jetty unbind_jetty "
        "modify_jetty flush_jetty set_context_opt register_seg unregister_seg import_seg unimport_seg post_jetty_send_wr "
        "post_jfr_wr poll_jfc rearm_jfc wait_jfc ack_jfc get_async_event ack_async_event"
    ).split()]
    defined_symbols = {
        line.split()[7].split("@")[0] for line in symbols.splitlines()
        if len(line.split()) >= 8 and line.split()[6] != "UND"
    }
    absent = [symbol for symbol in required_symbols if symbol not in defined_symbols]
    if absent:
        raise RuntimeError("Runtime lacks required symbols: " + ", ".join(absent))
    expected_machine = {"aarch64": "AArch64", "x86_64": "Advanced Micro Devices X86-64"}.get(platform.machine())
    if expected_machine and not re.search(
            r"Machine:\s+" + re.escape(expected_machine) + r"\s*$", elf, re.MULTILINE):
        raise RuntimeError("liburma ELF architecture does not match this host.")
    report = {
        "schema_version": 1, "hostname": platform.node(),
        "architecture": platform.machine(), "kernel": platform.release(),
        "python": sys.version, "libc": platform.libc_ver(),
        "ldd_version": run(["ldd", "--version"]),
        "cpu_set": args.server_cpus, "numa_node": args.server_numa,
        "cpu_allowed": sorted(allowed),
        "numa_hardware": run(["numactl", "--hardware"]),
        "memory": memory,
        "urma": {
            "device": args.urma_device, "eid_index": args.urma_eid_index,
            "bonding": args.urma_bonding,
            "capabilities": capabilities,
            "tp_type": "ctp", "send_chunk_bytes": 4072, "wire_header_bytes": 24,
            "include": str(include), "header_sha256": headers,
            "header_digest": header_digest, "library": str(library),
            "library_sha256": digest(library), "library_elf": elf,
            "header_package": package_identity(include / "urma_api.h"),
            "library_package": package_identity(library),
            "abi_status": "identity_and_symbols_recorded; header equality is necessary, not proof of runtime ABI compatibility; real native RPC tests are required",
        },
    }
    save(output / "preflight.json", report)
    return report, include, library


def current_source_identity():
    # The build helper owns the source/input identity contract. Imported only
    # on server1; deployed peer checks require no source tree or compiler.
    sys.path.insert(0, str(SCRIPT.parent))
    from layout import discover_layout, source_identity
    return source_identity(discover_layout(ROOT))


def verified_build_artifacts(targets, report, output):
    work = ROOT / ".build-fbthrift-lab"
    stamp = work / "completed-build.json"
    if not stamp.is_file():
        raise RuntimeError("No completed-build.json evidence; rerun without --skip-build")
    completed = json.loads(stamp.read_text())
    manifest = work / "build-manifest.json"
    if not manifest.is_file() or digest(manifest) != completed.get("build_manifest_sha256"):
        raise RuntimeError("Build manifest differs from the completed build; rebuild required")
    recorded_source = completed.get("source_identity")
    if not recorded_source:
        raise RuntimeError("Completed build lacks source identity; rebuild required")
    if recorded_source != json.loads(manifest.read_text()).get("source_identity") or recorded_source != current_source_identity():
        raise RuntimeError("Current source differs from the completed build; rebuild required")
    if completed.get("sdk_headers") != report["urma"]["header_sha256"]:
        raise RuntimeError("Current URMA SDK headers differ from the completed build; rebuild required")
    from urmalib import identity as urmalib_identity
    external = completed.get("urmalib")
    if not external or external.get("mode") != "installed":
        raise RuntimeError("Deployment requires completed installed-SDK build evidence; use --urmalib-prefix")
    if urmalib_identity(prefix=external["path"]) != external:
        raise RuntimeError("Installed UrmaLib changed since the completed build; rebuild required")
    artifacts = completed.get("artifacts", {})
    result = {}
    for name in targets:
        entry = artifacts.get(name)
        if not entry:
            raise RuntimeError(f"No completed build evidence for {name}; rebuild this target")
        source = pathlib.Path(entry["path"]).resolve()
        if not source.is_relative_to((work / "build").resolve()):
            raise RuntimeError(f"Recorded artifact is outside the private build directory: {source}")
        if not source.is_file() or digest(source) != entry.get("sha256"):
            raise RuntimeError(f"Built artifact differs from completed-build.json: {name}; rebuild required")
        result[name] = source
    save(output / "verified-build.json", {
        "completed_build_sha256": digest(stamp),
        "build_manifest_sha256": digest(manifest), "source_identity_sha256": recorded_source["sha256"],
        "sdk_headers": completed["sdk_headers"], "urmalib": external,
        "artifacts": {name: artifacts[name] for name in targets},
    })
    return result


def stage_sdk_runtime_libraries(artifacts, output):
    # Dynamic SDKs are deployed next to the executables. The build helper adds
    # $ORIGIN/../lib, so copied apps do not depend on server1's installation path.
    library_dir = ROOT / "install/lib"
    if library_dir.is_symlink():
        raise RuntimeError("Private install/lib must not be a symlink directory")
    library_dir.mkdir(parents=True, exist_ok=True)
    copied_libraries = {}
    for binary in artifacts.values():
        for line in run(["ldd", binary]).splitlines():
            fields = line.strip().split()
            if len(fields) >= 3 and fields[0].startswith("liburmalab_") and fields[1] == "=>":
                source = pathlib.Path(fields[2])
                if not source.is_file():
                    raise RuntimeError("Missing linked UrmaLib dependency: " + line)
                destination = library_dir / fields[0]
                if destination.is_symlink():
                    raise RuntimeError("Refusing shared library symlink destination: " + str(destination))
                shutil.copyfile(source, destination)
                copied_libraries[fields[0]] = digest(destination)
    save(output / "sdk-runtime-libraries.json", copied_libraries)
    return copied_libraries


def check_binaries(directory, output):
    names = [
        "fbthrift_transport_lab_server", "fbthrift_transport_lab_client",
        "fbthrift_transport_lab_histogram_test", "fbthrift_response_factory_test",
        "fbthrift_tcp_tx_buffer_pool_test",
        "fbthrift_transport_lab_client_stage_test",
        "fbthrift_transport_lab_reply_timestamp_test",
        "fbthrift_transport_lab_request_sampling_test", "fbthrift_transport_lab_retirement_wait_test",
        "fbthrift_urma_binding_test", "urma_folly_consumer", "fbthrift_urma_prepared_pool_test",
        "fbthrift_urma_rocket_shutdown_test",
    ]
    result = {}
    for name in names:
        binary = directory / name
        if not binary.is_file():
            raise RuntimeError(f"Missing executable: {binary}")
        linked = run(["ldd", binary])
        if "not found" in linked:
            raise RuntimeError(f"{binary}: shared library dependency is missing")
        result[name] = {"sha256": digest(binary), "ldd": linked,
                        "elf": run(["readelf", "-h", binary])}
    save(output / "binaries.json", result)
    for name in names[2:]:
        run([directory / name], log=output / f"{name}.log")
    return names


def write_plan(args, output, bin_dir, library, *, local):
    hosts = {
        "server1": {"python": PYTHON, "artifact_root": str(output / "agents"),
                    "repositories": [str(source_root(ROOT))],
                    "metadata_files": [str(ROOT / "bundle-manifest.json"),
                                       str(ROOT / ".build-fbthrift-lab/build-manifest.json"),
                                       str(ROOT / ".build-fbthrift-lab/completed-build.json")]},
    }
    if local:
        client_host = "server1"
        address = "127.0.0.1"
        cases = [
            {"transport": "urma", "port": 19391,
             "method": method, "payload_bytes": size}
            for method, size in (("noop_evb", 0), ("noop_cpu", 0), ("echo_evb", 64), ("echo_cpu", 64),
                                 ("echo_cpu", 1024))
        ]
        inflight, connections, repeats = [1, 4], [1], 1
    else:
        client_host = "agent1"
        address = args.address
        hosts["agent1"] = {
            "ssh": args.peer, "python": args.peer_python,
            "agent_dir": str(pathlib.Path(args.peer_root) / "tools/fbthrift-lab"),
            "artifact_root": str(pathlib.Path(args.peer_root) / ".fbthrift-lab-results"),
            "repositories": [],
            "metadata_files": [
                str(pathlib.Path(args.peer_root) / "bundle-manifest.json"),
                str(pathlib.Path(args.peer_root) / ".build-fbthrift-lab/build-manifest.json"),
                str(pathlib.Path(args.peer_root) / ".build-fbthrift-lab/completed-build.json"),
                str(pathlib.Path(args.peer_root) / ".fbthrift-lab-deployment.json"),
            ],
        }
        cases = [
            {"transport": transport, "port": port, "method": method, "payload_bytes": size}
            for method, size in (("noop_evb", 0), ("noop_cpu", 0), ("echo_evb", 64), ("echo_cpu", 64),
                                 ("echo_cpu", 1024))
            for transport, port in (("tcp", 19390), ("urma", 19391))
        ]
        inflight, connections, repeats = [1, 4, 16], [1, 4], args.repeats
    for case in cases:
        case["memory_mode"] = getattr(args, "urma_memory_mode", "system") if case["transport"] == "urma" else "system"
        case["hugepage_bytes"] = getattr(args, "urma_hugepage_bytes", 0) if case["transport"] == "urma" else 0
    common = [
        "--transport={transport}", "--urma_tp_type=1", "--urma_slot_bytes=4072",
        "--urma_tx_slots=128", "--urma_rx_slots=128", "--urma_max_writes=128",
        "--urma_max_connections=128", "--urma_strict_zero_copy=false",
        "--urma_memory_mode={memory_mode}",
        "--urma_hugepage_bytes={hugepage_bytes}",
    ]
    server_flags = common + [
        f"--urma_device={args.urma_device}", f"--urma_eid_index={args.urma_eid_index}",
        f"--urma_bonding={args.urma_bonding}",
        f"--urma_library={library}",
    ]
    client_flags = common + [
        f"--urma_device={args.urma_device if local else args.peer_urma_device}",
        f"--urma_eid_index={args.urma_eid_index if local else args.peer_urma_eid_index}",
        f"--urma_bonding={args.urma_bonding if local else args.peer_urma_bonding}",
        f"--urma_library={library if local else args.peer_urma_library}",
    ]
    plan = {
        "schema_version": 1,
        "expected_transport": "{transport}",
        "urma_requirements": {"memory_mode": "{memory_mode}", "hugepage_bytes": "{hugepage_bytes}"},
        "purpose": "same-EID CTP loopback capability; failure does not establish two-host failure" if local else
                   "same IDL TCP/CTP comparison; 4072-byte URMA payload slots, no zero-copy claim",
        "hosts": hosts,
        "variables": {"bin_dir": str(bin_dir), "address": address},
        "cases": cases,
        "matrix": {"inflight": inflight, "connections": connections},
        "repeats": repeats, "randomize": not local, "random_seed": 20261020,
        "warmup_ms": 300 if local else args.warmup_ms,
        "duration_ms": 700 if local else args.duration_ms,
        "drain_ms": 5000, "timeout_seconds": 30,
        "collector": {"enabled": not local, "interval_ms": 1000, "smaps_interval_ms": 5000},
        "profile": {"mode": "none"},
        "server": {
            "host": "server1", "cpu_set": args.server_cpus,
            "numa_node": args.server_numa, "ready_file": "server.ready",
            "argv": [
                str(bin_dir / "fbthrift_transport_lab_server"),
                "--host={address}", "--port={port}", "--io_threads=1", "--cpu_threads=3",
                "--max_connections=128", "--max_requests=4096",
                "--max_request_bytes=1024", "--max_response_bytes=1024",
                f"--verify_request={'true' if local else 'false'}",
                "--enable_observer=false", "--sample_every=0",
                "--run_id={run_id}", "--ready_file={artifact_dir}/server.ready",
                "--output={artifact_dir}/server.jsonl", *server_flags,
            ],
        },
        "client": {
            "host": client_host,
            "cpu_set": args.server_cpus if local else args.peer_cpus,
            "numa_node": args.server_numa if local else args.peer_numa,
            "argv": [
                str((bin_dir if local else pathlib.Path(args.peer_root) / "install/bin") /
                    "fbthrift_transport_lab_client"),
                "--host={address}", "--port={port}", "--io_threads=1",
                "--connections={connections}", "--inflight={inflight}", "--method={method}",
                "--request_bytes={payload_bytes}", "--response_bytes={payload_bytes}",
                "--warmup_ms={warmup_ms}", "--duration_ms={duration_ms}", "--timeout_ms=3000",
                f"--verify_payload={'true' if local else 'false'}",
                "--sample_every=0", "--run_id={run_id}", "--output={artifact_dir}/client.jsonl",
                *client_flags,
            ],
        },
    }
    apply_shared_poll_timer(plan, getattr(args, "urma_shared_poll_timer", 0))
    path = output / ("local-urma-plan.json" if local else "two-host-plan.json")
    save(path, plan)
    run([PYTHON, ROOT / "tools/fbthrift-lab/run.py", path,
         "--output", output / "unused-validation-target", "--validate-only"])
    return path


def write_strict_plan(args, output, comparison):
    # Reuse the maintained bring-up cases, but derive all host paths and flags
    # from this invocation. Do not rewrite the source plan.
    template = json.loads((ROOT / "tools/fbthrift-lab/plans/two-host-urma-noop.json").read_text())
    plan = json.loads(pathlib.Path(comparison).read_text())
    plan["purpose"] = (
        "legacy strict noop regression at inflight 1/2/4; "
        "not validation of bulk payload zero-copy; use generated v2 plans"
    )
    plan["expected_transport"] = "urma"
    plan["cases"] = [{**case, "transport": "urma", "port": 19391,
                      "memory_mode": getattr(args, "urma_memory_mode", "system"),
                      "hugepage_bytes": getattr(args, "urma_hugepage_bytes", 0)}
                     for case in template["cases"]]
    # Preserve the old bounded regression matrix separately from v2 coverage.
    plan["matrix"] = {**template["matrix"], "inflight": [1, 2, 4], "connections": [1]}
    plan["repeats"] = args.repeats
    for role in ("server", "client"):
        plan[role]["argv"] = [
            arg.replace("--urma_strict_zero_copy=false", "--urma_strict_zero_copy=true")
            for arg in plan[role]["argv"]
        ]
    apply_shared_poll_timer(plan, getattr(args, "urma_shared_poll_timer", 0))
    path = output / "two-host-strict-noop-plan.json"
    save(path, plan)
    run([PYTHON, ROOT / "tools/fbthrift-lab/run.py", path,
         "--output", output / "unused-validation-target", "--validate-only"])
    return path


def write_v2_plans(output, comparison, diagnostic_points="64:1", perf_events=None):
    destination = output / "v2-plans"
    command = [PYTHON, ROOT / "tools/fbthrift-lab/v2_plans.py",
               "--base", comparison, "--output", destination,
               "--diagnostic-points", diagnostic_points]
    if perf_events is not None:
        command += ["--perf-events", perf_events]
    run(command)
    index = json.loads((destination / "index.json").read_text())
    for entry in index["plans"].values():
        path = pathlib.Path(entry["path"]).resolve()
        if not path.is_relative_to(destination.resolve()):
            raise RuntimeError("Generated v2 plan escaped its output directory")
        run([PYTHON, ROOT / "tools/fbthrift-lab/run.py", path,
             "--output", output / "unused-validation-target", "--validate-only"])
    return index


STAGES = ("preflight", "build", "deploy", "run", "analyze")
DIAGNOSTIC_SUITES = ("app", "perf-stat", "perf-record", "bpf-syscalls", "bpf-offcpu")
SUITES = ("functional", "baseline", "pool", *DIAGNOSTIC_SUITES)


def selection(text, allowed, kind):
    result = list(allowed) if text == "all" else text.split(",")
    if not result or any(value not in allowed for value in result):
        raise ValueError(f"Unknown {kind}; choose comma-separated values from {','.join(allowed)}")
    return list(dict.fromkeys(result))


def plan_runs(plan):
    count = len(plan.get("cases", [{}])) * plan.get("repeats", 1)
    for values in plan.get("matrix", {}).values():
        count *= len(values)
    return count


def persist_workflow(output, workflow):
    save(output / "workflow-index.json", workflow)


def prepare_workflow(args, output, bin_dir, library):
    global ACTIVE_WORKFLOW
    comparison = write_plan(args, output, bin_dir, library, local=False)
    # Retain the old regressions as explicitly unselected auxiliary plans.
    write_plan(args, output, bin_dir, library, local=True)
    write_strict_plan(args, output, comparison)
    v2 = write_v2_plans(output, comparison, args.diagnostic_points, args.perf_events)
    destination = output / "connection-plans"
    run([PYTHON, ROOT / "tools/fbthrift-lab/connection_pool_lab.py", "prepare",
         "--base", comparison, "--output", destination,
         "--connections", "1,4" if args.scale == "quick" else "1,4,16,64",
         "--rounds", "5" if args.scale == "quick" else "20", "--repeats", args.repeats],
        log=output / "connection-plan-generation.log")
    v3 = json.loads((destination / "index.json").read_text())
    workflow = {
        "schema_version": 1, "status": "prepared_not_executed",
        "source_root": str(source_root(ROOT)), "project_root": str(ROOT), "artifact_root": str(output),
        "stages_requested": args.stages, "suites_requested": args.suites,
        "scale": args.scale, "two_host": True, "diagnostic_points": v2["diagnostic_points"],
        "diagnostic_campaign": v2.get("diagnostic_campaign"),
        "continue_diagnostics": args.continue_diagnostics,
        "urma_shared_poll_timer": getattr(args, "urma_shared_poll_timer", 0),
        "stage_status": {stage: {"status": "not_executed" if stage in args.stages else "skipped",
                                  "reason": None if stage in args.stages else "not_selected"} for stage in STAGES},
        "plans": [],
        "notes": ["Plan preparation never proves host capability or benchmark success.",
                  "Functional v2 and v3 validation gates every selected workload suite.",
                  "Application/perf/BPF diagnostics are separate runs; do not merge their throughput with baseline.",
                  "Profilers cover their own lifetimes, not the exact application measurement window.",
                  "full changes baseline/pool scale; codec/polling/batch/moderation remain auxiliary plans."]}
    # Put both functional gates before any baseline or diagnostic task.
    ordered = [("v2", "functional", "functional"), ("v3", "functional", "functional"),
               ("v2", "functional-send-large", "functional"), ("v2", "comparison", "baseline")]
    ordered += [("v3", name, "pool") for name in ("active", "churn", "churn-pause", "prepared")]
    ordered += [("v2", "diagnostic-control", "diagnostic-control")]
    ordered += [("v2", name, name) for name in DIAGNOSTIC_SUITES]
    seen = {(generation, name) for generation, name, _ in ordered}
    ordered += [("v2", name, "auxiliary") for name in v2["plans"] if ("v2", name) not in seen]
    for generation, name, suite in ordered:
        source_index = v2 if generation == "v2" else v3
        if name not in source_index["plans"]:
            continue
        path = pathlib.Path(source_index["plans"][name]["path"])
        plan = json.loads(path.read_text())
        if name == "comparison":
            if args.scale == "quick":
                plan["cases"] = [case for case in plan["cases"] if case["payload_bytes"] <= 65536]
            plan.update(warmup_ms=args.warmup_ms, duration_ms=args.duration_ms, repeats=args.repeats)
        elif generation == "v3" and name == "active":
            plan.update(warmup_ms=args.warmup_ms, duration_ms=args.duration_ms, repeats=args.repeats)
        elif suite not in ("functional", "auxiliary"):
            plan["repeats"] = args.repeats
        if generation == "v3" and name == "prepared" and args.scale == "quick":
            plan["cases"] = [case for case in plan["cases"] if case["connections"] == 1]
        apply_shared_poll_timer(plan, getattr(args, "urma_shared_poll_timer", 0))
        save(path, plan)
        source_index["plans"][name].update(sha256=digest(path), actual_process_pair_runs=plan_runs(plan))
        count_key = "estimated_rounds" if generation == "v2" else "process_pair_runs"
        source_index["plans"][name][count_key] = plan_runs(plan)
        if generation == "v3":
            source_index["plans"][name]["client_connection_attempts"] = sum(
                case["connections"] * case["connection_rounds"] for case in plan["cases"]) * plan["repeats"]
        run([PYTHON, ROOT / "tools/fbthrift-lab/run.py", path,
             "--output", output / "unused-validation-target", "--validate-only"])
        selected = suite in args.suites or suite == "functional" and bool(args.suites)
        if suite == "diagnostic-control":
            selected = any(mode in args.suites for mode in DIAGNOSTIC_SUITES)
        entry = {
            "id": generation + "-" + name, "suite": suite, "generation": generation,
            "plan": str(path), "plan_relative": str(path.relative_to(output)),
            "plan_sha256": digest(path), "selected": selected,
            "status": "not_executed" if selected else "skipped",
            "reason": None if selected else "not_selected",
            "result_dir": str(output / "results" / (generation + "-" + name)),
            "result_relative": "results/" + generation + "-" + name,
            "process_pair_runs": plan_runs(plan), "warmup_ms": plan["warmup_ms"],
            "duration_ms": plan["duration_ms"], "repeats": plan["repeats"],
            "run_command": [PYTHON, str(ROOT / "tools/fbthrift-lab/run.py"), str(path),
                            "--output", str(output / "results" / (generation + "-" + name))],
            "analysis_status": "not_executed",
        }
        if name == "functional-send-large":
            entry["requires"] = {"max_jfr_depth": 1024, "max_jfc_depth": 1040}
        if args.diagnostic_points == "overview" and suite in ("diagnostic-control", *DIAGNOSTIC_SUITES):
            entry["capacity_filter"] = "per_case_queue_depths"
        workflow["plans"].append(entry)
    selected = [entry for entry in workflow["plans"] if entry["selected"]]
    workflow["campaign_budget"] = {
        "requested_process_pair_runs": sum(entry["process_pair_runs"] for entry in selected),
        "diagnostic_process_pair_runs": sum(entry["process_pair_runs"] for entry in selected
            if entry["suite"] in ("diagnostic-control", *DIAGNOSTIC_SUITES)),
        "diagnostic_warmup_and_measure_seconds": sum(
            entry["process_pair_runs"] * (entry["warmup_ms"] + entry["duration_ms"]) / 1000
            for entry in selected if entry["suite"] in ("diagnostic-control", *DIAGNOSTIC_SUITES)),
        "scope": "Requested load windows only; excludes startup, drain, cleanup, retrieval and decoding. Not a wall-time or disk-space bound.",
    }
    from v2_plans import diagnostic_campaign
    v2["diagnostic_campaign"] = diagnostic_campaign(
        {name: json.loads(pathlib.Path(item["path"]).read_text())
         for name, item in v2["plans"].items()}, args.diagnostic_points)
    workflow["diagnostic_campaign"] = v2["diagnostic_campaign"]
    save(output / "v2-plans/index.json", v2)
    save(destination / "index.json", v3)
    ACTIVE_WORKFLOW = workflow
    persist_workflow(output, workflow)
    return workflow


def capture_quality(entry):
    """Both endpoints must provide actual capture evidence, not just exit zero."""
    if entry["suite"] not in DIAGNOSTIC_SUITES:
        return {"status": "not_requested"}
    results = []
    for path in sorted(pathlib.Path(entry["result_dir"]).glob("*/run.json")):
        execution = json.loads(path.read_text())
        row = {"run_id": execution["run_id"], "roles": {}}
        for role in ("server", "client"):
            if entry["suite"] == "app":
                raw = path.parent / role / (role + ".jsonl")
                records = [json.loads(line) for line in raw.read_text().splitlines()] if raw.is_file() else []
                kind = "processor_sample" if role == "server" else "request"
                count = sum(record.get("record_type") == kind for record in records)
                row["roles"][role] = {"status": "recorded" if count else "incomplete", "sample_kind": kind, "samples": count}
                continue
            mode = entry["suite"]
            metadata = execution.get("profiles", {}).get(role, {})
            suffix = ".data" if mode == "perf-record" else ".txt"
            raw = path.parent / role / (role + "." + mode + suffix)
            nonempty = raw.is_file() and raw.stat().st_size > 0
            sampled = nonempty
            event_evidence = None
            if mode == "perf-stat":
                text = raw.read_text(errors="replace") if nonempty else ""
                event_evidence = perf_stat(text)
                sampled = event_evidence["status"] == "parsed"
            if nonempty and mode.startswith("bpf"):
                event_evidence = bpf_capture_evidence(raw.read_text(errors="replace"), mode)
                sampled = event_evidence["sample_evidence"]
            if mode == "perf-record":
                decoded = path.parent / role / (role + ".perf-record.script.txt")
                sampled = decoded.is_file() and any(line.strip() and not line.startswith("#") for line in decoded.read_text(errors="replace").splitlines())
                decode = metadata.get("decode", {})
                coverage = decode.get("thread_coverage", {})
                complete_decode = decode.get("status") == "valid" and all(
                    decode.get(name, {}).get("status") == "valid"
                    and (path.parent / role / f"{role}.perf-record.{name}.txt").is_file()
                    for name in ("header", "buildids", "self", "children", "script"))
                complete_threads = (coverage.get("status") == "valid"
                    and coverage.get("inventory_complete") is True
                    and bool(coverage.get("sampled_tids"))
                    and coverage.get("reported_tids") == coverage.get("sampled_tids")
                    and coverage.get("omitted_due_to_limit") == 0)
                sampled = sampled and complete_decode and complete_threads
            ok = metadata.get("status") == "valid_tool_exit" and nonempty and sampled
            row["roles"][role] = {"status": "recorded" if ok else "incomplete", "profiler": metadata,
                                   "artifact": str(raw), "nonempty": nonempty, "sample_evidence": sampled,
                                   "event_evidence": event_evidence}
        results.append(row)
    ok = bool(results) and all(value["status"] == "recorded" for row in results for value in row["roles"].values())
    return {"status": "recorded" if ok else "incomplete", "runs": results,
            "scope": "Capture presence and tool validity only; inspect loss, multiplexing and sampled windows before causal claims."}


def filter_capacity_cases(output, entry, limits):
    """Keep the requested plan immutable and make capacity omissions reviewable."""
    plan_path = pathlib.Path(entry["plan"])
    plan = json.loads(plan_path.read_text())
    eligible, skipped = [], []
    for case in plan["cases"]:
        required = ({"max_jfs_depth": case["tx_slots"], "max_jfr_depth": case["rx_slots"],
                     "max_jfc_depth": case["tx_slots"] + case["rx_slots"]}
                    if case.get("transport") == "urma" else {})
        if all(all(type(cap.get(key)) is int and cap[key] >= value
                   for key, value in required.items()) for cap in limits):
            eligible.append(case)
        else:
            skipped.append({"parameters": case, "required": required,
                            "reason": "device_capacity_unavailable_or_insufficient"})
    entry["planned_process_pair_runs"] = entry["process_pair_runs"]
    entry["skipped_cases"] = skipped
    entry["capacity_observed"] = limits
    if not skipped:
        return True
    entry["skipped_process_pair_runs"] = len(skipped) * plan["repeats"]
    if not eligible:
        entry.update(status="skipped", reason="device_capacity", process_pair_runs=0)
        return False
    plan["cases"] = eligible
    executable = output / "eligible-plans" / (entry["id"] + ".json")
    executable.parent.mkdir(exist_ok=True)
    save(executable, plan)
    entry["executable_plan"] = str(executable)
    entry["executable_plan_sha256"] = digest(executable)
    entry["run_command"] = [*entry["run_command"][:2], str(executable), *entry["run_command"][3:]]
    entry["process_pair_runs"] = plan_runs(plan)
    return True


def execute_workflow(output, workflow, report):
    failed = False
    halt = False
    for entry in workflow["plans"]:
        if not entry["selected"]:
            continue
        if halt:
            entry.update(status="blocked", reason="prior_selected_plan_failed")
            continue
        if entry.get("capacity_filter"):
            peer = json.loads((output / "peer-preflight.json").read_text())
            limits = [r["urma"]["capabilities"]["limits"] for r in (report, peer)]
            eligible = filter_capacity_cases(output, entry, limits)
            if entry.get("skipped_cases"):
                failed = True
                persist_workflow(output, workflow)
            if not eligible:
                continue
        required = entry.get("requires")
        if required:
            peer = json.loads((output / "peer-preflight.json").read_text())
            limits = [r["urma"]["capabilities"]["limits"] for r in (report, peer)]
            if not all(all((cap.get(key) or 0) >= count for key, count in required.items()) for cap in limits):
                entry.update(status="skipped", reason="device_capacity", required=required, observed=limits)
                persist_workflow(output, workflow)
                continue
        entry["status"] = "running"
        persist_workflow(output, workflow)
        try:
            command = list(entry["run_command"])
            if entry["suite"] in DIAGNOSTIC_SUITES and workflow.get("continue_diagnostics", False):
                command.append("--continue-diagnostics")
            runner_error = None
            try:
                run(command, log=output / (entry["id"] + ".log"), stream=True)
            except Exception as error:
                runner_error = error
            records = [json.loads(path.read_text()) for path in pathlib.Path(entry["result_dir"]).glob("*/run.json")]
            diagnostic_failed = [record for record in records if diagnostic_failure_only(record)]
            if any(record.get("status") != "completed" and not diagnostic_failure_only(record) for record in records):
                raise RuntimeError("Runner workload/cleanup failed; inspect run.json")
            expected_count = entry["process_pair_runs"]
            stopped_on_diagnostic = (diagnostic_failed and not workflow.get("continue_diagnostics", False)
                                     and 0 < len(records) < expected_count)
            if len(records) != expected_count and not stopped_on_diagnostic:
                raise RuntimeError("Runner case count/status does not match the planned matrix")
            if runner_error is not None and not diagnostic_failed:
                raise runner_error
            if diagnostic_failed and entry["suite"] not in DIAGNOSTIC_SUITES:
                raise RuntimeError("Diagnostic failure outside a diagnostic suite")
            if stopped_on_diagnostic:
                entry["unexecuted_process_pair_runs"] = expected_count - len(records)
            entry["capture"] = capture_quality(entry)
            if diagnostic_failed or entry["capture"]["status"] == "incomplete":
                entry.update(status="diagnostic_incomplete", reason="Profiler evidence is incomplete on one or both endpoints")
                failed = True
                halt = not workflow.get("continue_diagnostics", False)
            else:
                entry["status"] = "passed"
        except Exception as error:
            entry.update(status="failed", reason=str(error))
            failed = True
            halt = True
        persist_workflow(output, workflow)
    workflow["stage_status"]["run"] = {"status": "failed" if failed else "passed"}
    persist_workflow(output, workflow)
    return not failed


def relocate_results(workflow, results_root):
    results_root = pathlib.Path(results_root).resolve()
    old_root = workflow.get("artifact_root")
    if old_root is None and workflow["plans"]:
        first = workflow["plans"][0]
        path = pathlib.Path(first["result_dir"])
        if path.parent.name != "results" or path.name != first["id"]:
            raise RuntimeError("Older index lacks a safe artifact-root mapping")
        old_root = str(path.parent.parent)
    for entry in workflow["plans"]:
        old_path = pathlib.Path(entry["result_dir"])
        if old_root:
            try:
                derived = old_path.relative_to(pathlib.Path(old_root))
            except ValueError as error:
                raise RuntimeError("Recorded result path escapes the original workflow root") from error
        else:
            derived = pathlib.Path(entry.get("result_relative", ""))
        relative = pathlib.Path(entry.get("result_relative", derived))
        if relative.is_absolute() or ".." in relative.parts or relative != derived:
            raise RuntimeError("Invalid or inconsistent result_relative in workflow index")
        target = (results_root / relative).resolve()
        if not target.is_relative_to(results_root):
            raise RuntimeError("Relocated result symlink escapes the supplied results directory")
        entry["recorded_result_dir"] = str(old_path)
        entry["result_dir"] = str(target)
    workflow["recorded_artifact_root"] = old_root
    workflow["artifact_root"] = str(results_root)


def analyze_workflow(output, workflow):
    analysis_dir = output / "analysis"
    analysis_dir.mkdir(exist_ok=True)
    failed = False
    analyzed = 0
    for entry in workflow["plans"]:
        result = pathlib.Path(entry["result_dir"])
        if not result.is_dir() or not any(result.glob("*/run.json")):
            entry["analysis_status"] = "skipped_no_execution_evidence"
            continue
        try:
            destination = analysis_dir / (entry["id"] + ".json")
            run([PYTHON, ROOT / "tools/fbthrift-lab/analyze.py", result, "--output", destination],
                log=analysis_dir / (entry["id"] + ".log"))
            entry["analysis"] = str(destination)
            if entry["generation"] == "v3":
                connections = analysis_dir / (entry["id"] + "-connections.json")
                run([PYTHON, ROOT / "tools/fbthrift-lab/connection_pool_lab.py", "analyze", result, "--output", connections],
                    log=analysis_dir / (entry["id"] + "-connections.log"))
                entry["connection_analysis"] = str(connections)
            entry["capture"] = capture_quality(entry)
            entry["analysis_status"] = "written"
            analyzed += 1
        except Exception as error:
            entry.update(analysis_status="failed", analysis_error=str(error))
            failed = True
        persist_workflow(output, workflow)
    workflow["stage_status"]["analyze"] = {"status": "failed" if failed else ("passed" if analyzed else "skipped_no_execution_evidence"),
        "analyzed_plans": analyzed,
        "scope": "Analysis preserves failed/partial runs and does not convert them into valid measurements."}
    persist_workflow(output, workflow)
    return not failed


def remote(args, command, *, input_path=None, log=None, stderr_log=None):
    # SSH banners and diagnostics belong to stderr. In particular, do not use
    # run(), which merges streams for human-readable build logs: stdout here
    # also carries reports that must remain parseable JSON. Disable a tty even
    # when the user's SSH configuration requests one.
    argv = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
            args.peer, shlex.join(list(map(str, command)))]
    print("+", shlex.join(argv), flush=True)
    if input_path is None:
        result = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True)
    else:
        with pathlib.Path(input_path).open("rb") as stream:
            result = subprocess.run(argv, stdin=stream, capture_output=True)
    if log:
        pathlib.Path(log).write_bytes(result.stdout + result.stderr)
    if stderr_log:
        pathlib.Path(stderr_log).write_bytes(result.stderr)
    if result.stderr and not (log or stderr_log):
        print(result.stderr.decode(errors="replace"), end="", file=sys.stderr)
    if result.returncode:
        detail = (result.stderr or result.stdout).decode(errors="replace")[-2000:].strip()
        location = f"; see {log or stderr_log}" if log or stderr_log else ""
        raise RuntimeError(f"SSH command failed ({result.returncode}) on {args.peer}{location}: {detail}")
    return result.stdout.decode()


def deploy_peer(args, output, names, report):
    if args.peer.startswith("-") or any(c.isspace() for c in args.peer):
        raise RuntimeError("--peer must be one SSH host, optionally user@host")
    peer_root = pathlib.PurePosixPath(args.peer_root)
    if not peer_root.is_absolute() or ".." in peer_root.parts or len(peer_root.parts) < 4:
        raise RuntimeError("--peer-root must name an absolute private project directory, such as /home/bty/dev_fbthrift")
    if peer_root.parts[1] in ("usr", "lib", "lib64", "bin", "sbin", "etc", "proc", "sys", "dev"):
        raise RuntimeError("--peer-root must not be a system directory")
    files = [ROOT / "install/bin" / name for name in names]
    files += [p for p in (ROOT / "tools/fbthrift-lab").rglob("*")
              if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"]
    files += [p for p in (ROOT / "install/lib").glob("liburmalab_*.so*") if p.is_file()]
    files += [SCRIPT]
    for name in ("bundle-manifest.json", ".build-fbthrift-lab/build-manifest.json",
                 ".build-fbthrift-lab/completed-build.json"):
        path = ROOT / name
        if path.is_file():
            files.append(path)
    identity = {str(path.relative_to(ROOT)): digest(path) for path in files}
    deployment = output / "deployment.json"
    save(deployment, {"files": identity, "source_architecture": platform.machine()})
    archive = output / "peer-private-deployment.tar"
    with tarfile.open(archive, "w") as tar:
        for path in files:
            tar.add(path, arcname=str(path.relative_to(ROOT)), recursive=False)
        tar.add(deployment, arcname=".fbthrift-lab-deployment.json")
    extract = """
import json,pathlib,sys,tarfile,time,subprocess,hashlib
if not hasattr(tarfile,'data_filter'):
    raise RuntimeError('Python needs tarfile.data_filter')
p=pathlib.Path(sys.argv[1]).resolve()
if len(p.parts)<3 or p.parts[1] in ('usr','lib','lib64','bin','sbin','etc','proc','sys','dev'):
    raise RuntimeError('Refusing system destination: '+str(p))
if 'redis' in p.name.lower() or 'valkey' in p.name.lower():
    raise RuntimeError('Refusing Redis/Valkey destination: '+str(p))
if any((p/x).exists() for x in ('redis','valkey','redis.conf','valkey.conf')):
    raise RuntimeError('Destination contains Redis/Valkey: '+str(p))
marker=p/'.fbthrift-lab-owned'
if marker.is_symlink():
    raise RuntimeError('Ownership marker is a symlink')
if marker.exists():
    if json.loads(marker.read_text()).get('purpose')!='fbthrift-transport-lab':
        raise RuntimeError('Unexpected project ownership marker')
elif p.exists() and any(p.iterdir()):
    top=subprocess.run(['git','-C',str(p),'rev-parse','--show-toplevel'],capture_output=True,text=True)
    clean=subprocess.run(['git','-C',str(p),'status','--porcelain','--untracked-files=normal'],capture_output=True,text=True)
    if (not (p/'thrift/CMakeLists.txt').is_file() or not (p/'thrift/lib/cpp2/server/ThriftServer.h').is_file() or top.returncode or pathlib.Path(top.stdout.strip()).resolve()!=p or clean.returncode or clean.stdout.strip()):
        raise RuntimeError('Nonempty peer directory is not an owned deployment or clean dedicated fbthrift clone')
    with marker.open('x') as stream:
        json.dump({'schema_version':1,'purpose':'fbthrift-transport-lab','created_unix_ns':time.time_ns()},stream)
else:
    p.mkdir(parents=True,exist_ok=True)
    with marker.open('x') as stream:
        json.dump({'schema_version':1,'purpose':'fbthrift-transport-lab','created_unix_ns':time.time_ns()},stream)
is_clone=(p/'.git').exists()
archive=tarfile.open(fileobj=sys.stdin.buffer,mode='r|')
for member in archive:
    if not member.isfile(): raise RuntimeError('Deployment only accepts regular files')
    target=p/member.name
    parts=pathlib.PurePosixPath(member.name).parts
    symlink=any(p.joinpath(*parts[:i]).is_symlink() for i in range(1,len(parts)+1))
    if symlink or not target.resolve().is_relative_to(p):
        raise RuntimeError('Deployment destination escapes private root')
    # A clone may receive binaries and metadata; tracked source is never changed.
    tracked=is_clone and subprocess.run(['git','-C',str(p),'ls-files','--error-unmatch','--',member.name],capture_output=True).returncode==0
    if tracked:
        data=archive.extractfile(member).read()
        if not target.is_file() or hashlib.sha256(data).digest()!=hashlib.sha256(target.read_bytes()).digest():
            raise RuntimeError('Peer tracked source differs; checkout matching revision first: '+member.name)
    else:
        archive.extract(member,p,filter='data')
print(json.dumps({'destination_realpath':str(p),'ownership_verified':True}))
"""
    remote(args, [args.peer_python, "-c", extract, args.peer_root],
           input_path=archive, log=output / "peer-deploy.log")
    check_peer(args, output, report)


def check_peer(args, output, report):
    # Output basenames are not run identities: the guide deliberately uses a
    # fresh parent directory with the same child name, "run". Give every peer
    # check its own directory, including a second check of one local output.
    check_id = uuid.uuid4().hex
    peer_output = pathlib.PurePosixPath(args.peer_root) / ".fbthrift-lab-peer-check" / ("check-" + check_id)
    save(output / "peer-check.json", {
        "schema_version": 1, "check_id": check_id,
        "local_output": str(output.resolve()), "peer_host": args.peer,
        "peer_output": str(peer_output), "started_unix_ns": time.time_ns(),
    })
    command = [
        "env", f"FBL_PYTHON={args.peer_python}", "bash",
        pathlib.Path(args.peer_root) / "tools/fbthrift-build/run-server1.sh",
        "--role=peer", "--output", peer_output,
        "--server-cpus", args.peer_cpus, "--server-numa", args.peer_numa,
        "--urma-device", args.peer_urma_device, "--urma-eid-index", args.peer_urma_eid_index,
        "--urma-bonding", args.peer_urma_bonding,
        "--expected-eid", args.peer_expected_eid,
        "--urma-library", args.peer_urma_library,
        "--urma-include", args.peer_urma_include,
        "--expected-arch", platform.machine(),
        "--expected-header-digest", report["urma"]["header_digest"],
        "--urma-memory-mode", getattr(args, 'urma_memory_mode', 'system'),
        "--urma-hugepage-bytes", getattr(args, 'urma_hugepage_bytes', 0),
    ]
    peer_error = None
    try:
        remote(args, command, log=output / "peer-preflight.log")
    except Exception as error:
        peer_error = error
    # A failed preflight may still produce useful reports. Retrieve them before
    # raising the original error; a missing/corrupt report must not mask it.
    retrieval = {}
    reports = {}
    for name in ("preflight.json", "binaries.json", "status.json"):
        destination = output / ("peer-" + name)
        try:
            content = remote(args, [args.peer_python, "-c",
                "import pathlib,sys; p=pathlib.Path(sys.argv[1]); print(p.read_text() if p.is_file() else '',end='')",
                peer_output / name], stderr_log=destination.with_name(destination.name + ".ssh-stderr.log"))
            if not content.strip():
                retrieval[name] = "not_created"
                continue
            try:
                value = json.loads(content)
                if not isinstance(value, dict):
                    raise ValueError("expected a JSON object")
            except ValueError as error:
                invalid = destination.with_name(destination.name + ".invalid.txt")
                invalid.write_text(content)
                retrieval[name] = f"invalid_json: {error}; raw stdout: {invalid.name}"
                continue
            destination.write_text(content)
            reports[name] = value
            retrieval[name] = "retrieved"
        except Exception as error:
            retrieval[name] = "retrieval_failed: " + str(error)
    save(output / "peer-report-retrieval.json", retrieval)
    if peer_error is not None:
        raise peer_error
    failed = [f"{name}: {status}" for name, status in retrieval.items() if status != "retrieved"]
    if failed:
        raise RuntimeError("Peer report retrieval failed: " + "; ".join(failed) +
                           f"; see {output / 'peer-report-retrieval.json'}")
    if reports["status.json"].get("status") != "peer_preflight_and_unit_tests_passed":
        raise RuntimeError(f"Peer preflight did not report success; see {output / 'peer-status.json'}")
    local = json.loads((output / "binaries.json").read_text())
    peer = reports["binaries.json"]
    for name, identity in local.items():
        peer_identity = peer.get(name)
        if not isinstance(peer_identity, dict) or peer_identity.get("sha256") != identity["sha256"]:
            raise RuntimeError("Peer binary differs from verified local build: " + name)


def main():
    global ACTIVE_OUTPUT, ACTIVE_WORKFLOW
    from v2_plans import DEFAULT_PERF_EVENTS, checked_perf_events, canonical_diagnostic_points
    parser = argparse.ArgumentParser(description="Build and test an isolated fbthrift lab on server1.")
    parser.add_argument("--stages", default="preflight,build,deploy,run,analyze", help="comma-separated preflight,build,deploy,run,analyze; analyze-only is offline")
    parser.add_argument("--suites", default="functional,baseline,pool", help="functional,baseline,pool,app,perf-stat,perf-record,bpf-syscalls,bpf-offcpu or all")
    parser.add_argument("--scale", choices=("quick", "full"), default="quick")
    parser.add_argument("--diagnostic-points", default="64:1",
                        help="app/perf/BPF loads: overview, baseline or size:inflight pairs; overview spans modes/load/dispatch/polling")
    parser.add_argument("--continue-diagnostics", action="store_true",
                        help="continue later layers after incomplete capture; workload/cleanup errors still stop and missing evidence never passes")
    parser.add_argument("--perf-events", default=DEFAULT_PERF_EVENTS,
                        help="perf-stat event/group expression; unsupported events are not silently removed")
    parser.add_argument("--results", type=pathlib.Path, help="existing workflow output for offline --stages=analyze")
    parser.add_argument("--role", choices=("server", "peer"), default="server")
    parser.add_argument("--output", type=pathlib.Path)
    parser.add_argument("--plan-only", action="store_true")
    parser.add_argument("--preflight-only", action="store_true")
    parser.add_argument("--local-only", action="store_true")
    parser.add_argument("--skip-build", action="store_true")
    parser.add_argument("--compiler", default=os.environ.get("CXX"))
    parser.add_argument("--c-compiler", default=os.environ.get("CC"))
    parser.add_argument("--linker", choices=["auto", "lld", "default"], default="auto")
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--address", default="76.53.151.39")
    parser.add_argument("--server-cpus", default="48-51")
    parser.add_argument("--server-numa", type=int, default=1)
    parser.add_argument("--urma-device", default="bonding_dev_0")
    parser.add_argument("--urma-eid-index", type=int, default=0)
    parser.add_argument("--expected-eid", default="4245:4944:0000:0000:0000:0000:0100:0000")
    parser.add_argument("--urma-bonding", choices=("none", "standalone-iodie"),
                        default="standalone-iodie")
    parser.add_argument("--urmalib-prefix", default=os.environ.get("URMALIB_PREFIX", ""),
                        help="installed independent SDK including Folly/native")
    parser.add_argument("--urma-include", default="")
    parser.add_argument("--urma-library", default="")
    parser.add_argument("--urma-shared-poll-timer", type=int, choices=(0, 1), default=0,
                        help="explicit independent/shared timer for all generated plans; both endpoint flags and observed URMA evidence checked")
    parser.add_argument("--urma-memory-mode", choices=("system", "hugetlb", "prefer_hugetlb"), default="system",
                        help="URMA arena: system allocator, strict HugeTLB, or prefer HugeTLB with recorded memory fallback")
    parser.add_argument("--urma-hugepage-bytes", type=int, default=0,
                        help="HugeTLB page size in bytes; 0 resolves the host default, never assumes 2 MiB")
    parser.add_argument("--peer", default="root@76.53.151.40")
    parser.add_argument("--peer-root", default=str(ROOT))
    parser.add_argument("--peer-python", default="python3")
    parser.add_argument("--peer-cpus", default="0-3")
    parser.add_argument("--peer-numa", type=int, default=0)
    parser.add_argument("--peer-urma-device", default="bonding_dev_0")
    parser.add_argument("--peer-urma-eid-index", type=int, default=0)
    parser.add_argument("--peer-expected-eid", default="4245:4944:0000:0000:0000:0000:0200:0000")
    parser.add_argument("--peer-urma-bonding", choices=("none", "standalone-iodie"),
                        default="standalone-iodie")
    parser.add_argument("--peer-urma-library", default="")
    parser.add_argument("--peer-urma-include", default="")
    parser.add_argument("--expected-arch", default="")
    parser.add_argument("--expected-header-digest", default="")
    parser.add_argument("--warmup-ms", type=int, default=1000)
    parser.add_argument("--duration-ms", type=int, default=3000)
    parser.add_argument("--repeats", type=int, default=None, help="default: quick=1, full=2; applied to non-functional plans")
    args = parser.parse_args(sys.argv[2:])
    try:
        args.stages = selection(args.stages, STAGES, "stages")
        args.suites = selection(args.suites, SUITES, "suites")
        args.diagnostic_points = canonical_diagnostic_points(args.diagnostic_points)
        args.perf_events = checked_perf_events(args.perf_events)
    except ValueError as error:
        parser.error(str(error))
    if args.preflight_only:
        args.stages = ["preflight"]
    if args.skip_build and "build" in args.stages:
        args.stages.remove("build")
    if not args.stages:
        parser.error("No stages remain after --skip-build")
    if args.repeats is None:
        args.repeats = 1 if args.scale == "quick" else 2
    if args.jobs < 1 or args.duration_ms < 1 or args.warmup_ms < 0 or args.repeats < 1:
        parser.error("jobs/duration/repeats must be positive; warmup must be nonnegative")
    if args.urma_eid_index < 0 or args.peer_urma_eid_index < 0:
        parser.error("EID indices must be nonnegative")
    page = args.urma_hugepage_bytes
    if page and (page < 4096 or page > (1 << 62) or page & (page - 1)):
        parser.error('urma-hugepage-bytes must be 0 or a power of two in 4096..2^62')
    if args.urma_memory_mode == 'system' and page:
        parser.error('urma-hugepage-bytes requires hugetlb or prefer_hugetlb mode')
    if args.plan_only and args.urma_memory_mode == 'hugetlb' and not page:
        parser.error('strict HugeTLB plan-only needs explicit --urma-hugepage-bytes; plan-only does not read host memory configuration')
    analysis_only = args.stages == ["analyze"]
    if analysis_only and not args.results:
        parser.error("--stages=analyze requires --results pointing to a workflow output")
    if args.results and not analysis_only:
        parser.error("--results is only valid with --stages=analyze")
    if not args.plan_only and not analysis_only:
        private_root(ROOT)
    output = (args.output or ROOT / ".fbthrift-lab-results" /
              time.strftime("server1-%Y%m%d-%H%M%S")).resolve()
    if output.is_relative_to(ROOT):
        relative = output.relative_to(ROOT)
        if not relative.parts or (not relative.parts[0].startswith((".build", ".fbthrift-lab"))
                                  and relative.parts[0] not in ("results", "output", "outputs", "dist")):
            parser.error("Within the checkout, --output must use .fbthrift-lab-results/ or another build/results directory; keep generated logs out of source identity")
    output.mkdir(parents=True, exist_ok=False)
    ACTIVE_OUTPUT = output
    save(output / "invocation.json", {key: str(value) if isinstance(value, pathlib.Path) else value
                                       for key, value in vars(args).items()} | {"output": str(output)})
    if analysis_only:
        original = args.results.resolve() / "workflow-index.json"
        workflow = json.loads(original.read_text())
        relocate_results(workflow, args.results)
        workflow["analysis_source"] = str(original)
        workflow["stages_requested"] = args.stages
        workflow["stage_status"] = {stage: {"status": "not_executed" if stage == "analyze" else "skipped",
                                           "reason": "offline_analysis"} for stage in STAGES}
        ACTIVE_WORKFLOW = workflow
        ok = analyze_workflow(output, workflow)
        workflow["status"] = ("analysis_written" if workflow["stage_status"]["analyze"]["analyzed_plans"] else "no_execution_evidence") if ok else "failed"
        persist_workflow(output, workflow)
        save(output / "status.json", {"status": workflow["status"], "execution_evidence": str(original),
                                      "note": "Offline analysis; no hardware, SSH, build or new load."})
        if not ok:
            raise RuntimeError("One or more analyses failed")
        return
    bin_dir = ROOT / "install/bin"
    if args.plan_only:
        args.peer_urma_library = args.peer_urma_library or args.urma_library or "/usr/lib64/liburma.so"
        library = args.urma_library or "/usr/lib64/liburma.so"
        workflow = prepare_workflow(args, output, bin_dir, library)
        workflow["status"] = "prepared_not_executed"
        persist_workflow(output, workflow)
        save(output / "status.json", {"status": "prepared_not_executed", "hardware_accessed": False,
                                      "ssh_executed": False, "workflow_index": str(output / "workflow-index.json")})
        print("Plan validation artifacts:", output)
        return
    ACTIVE_WORKFLOW = {"schema_version": 1, "status": "starting", "plans": [],
                       "stage_status": {stage: {"status": "not_executed"} for stage in STAGES}}
    persist_workflow(output, ACTIVE_WORKFLOW)
    manifest = ROOT / ("bundle-manifest.json" if args.role == "server" else ".fbthrift-lab-deployment.json")
    if manifest.is_file():
        for name, expected in json.loads(manifest.read_text())["files"].items():
            path = (ROOT / name).resolve()
            if not path.is_relative_to(ROOT) or digest(path) != expected:
                raise RuntimeError(f"Bundle/deployment digest mismatch: {name}")
    ensure_owned_root(manifest.is_file() and args.role == "server")
    report, include, library = preflight(args, output, need_build="build" in args.stages and args.role == "server")
    ACTIVE_WORKFLOW["stage_status"]["preflight"] = {"status": "passed", "required_by": "selected_non_analysis_stages"}
    if args.role == "peer":
        check_binaries(bin_dir, output)
        save(output / "status.json", {"status": "peer_preflight_and_unit_tests_passed"})
        return
    args.peer_urma_library = args.peer_urma_library or str(library)
    args.peer_urma_include = args.peer_urma_include or str(include)
    workflow = prepare_workflow(args, output, bin_dir, library)
    workflow["stage_status"]["preflight"] = {"status": "passed", "required_by": "selected_non_analysis_stages"}
    if args.stages == ["preflight"]:
        workflow["status"] = "preflight_passed"
        persist_workflow(output, workflow)
        save(output / "status.json", {"status": "preflight_passed", "build_or_load_executed": False})
        return
    targets = [
        "fbthrift_transport_lab_server", "fbthrift_transport_lab_client",
        "fbthrift_transport_lab_histogram_test", "fbthrift_response_factory_test",
        "fbthrift_tcp_tx_buffer_pool_test",
        "fbthrift_transport_lab_client_stage_test",
        "fbthrift_transport_lab_reply_timestamp_test",
        "fbthrift_transport_lab_request_sampling_test", "fbthrift_transport_lab_retirement_wait_test",
        "fbthrift_urma_binding_test", "urma_folly_consumer", "fbthrift_urma_prepared_pool_test",
        "fbthrift_urma_rocket_shutdown_test",
    ]
    if "build" in args.stages:
        workflow["stage_status"]["build"] = {"status": "running"}
        persist_workflow(output, workflow)
        # build.py owns selection and the C/C++20 compile/link check for both entries.
        command = [PYTHON, ROOT / "tools/fbthrift-build/build.py", "--lab", "--urma",
                   "--urma-include", include, "--urmalib-prefix", args.urmalib_prefix, "--jobs", args.jobs, "--linker", args.linker]
        if args.compiler:
            command += ["--compiler", args.compiler]
        if args.c_compiler:
            command += ["--c-compiler", args.c_compiler]
        run([*command, "--target", *targets], log=output / "build.log", stream=True)
        workflow["stage_status"]["build"] = {"status": "passed"}
    artifacts = verified_build_artifacts(targets, report, output)
    workflow["build_evidence"] = str(output / "verified-build.json")
    if any(path.is_symlink() for path in (ROOT / "install", bin_dir)):
        raise RuntimeError("Private install/bin must not contain symlink directories")
    if not bin_dir.resolve().is_relative_to(ROOT):
        raise RuntimeError("Private install/bin resolves outside the project directory")
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name in targets:
        destination = bin_dir / name
        if destination.is_symlink():
            raise RuntimeError(f"Refusing to overwrite a symlink in private install/bin: {destination}")
        shutil.copy2(artifacts[name], destination)
    stage_sdk_runtime_libraries(artifacts, output)
    names = check_binaries(bin_dir, output)
    if "build" in args.stages or "run" in args.stages:
        run([PYTHON, source_root(ROOT) / "thrift/benchmark/transport_lab/smoke_test.py",
             "--bin-dir", bin_dir, "--artifacts", output / "tcp-functional"],
            log=output / "tcp-functional.log", stream=True)
        run([PYTHON, source_root(ROOT) / "thrift/transport/urma_rpc/handshake_smoke.py",
             "--bin-dir", bin_dir, "--artifacts", output / "handshake-functional"],
            log=output / "handshake-functional.log", stream=True)
    if args.local_only:
        workflow["two_host"] = False
        for entry in workflow["plans"]:
            entry.update(status="skipped", reason="local_only")
        if "run" in args.stages:
            try:
                run([PYTHON, ROOT / "tools/fbthrift-lab/run.py", output / "local-urma-plan.json",
                     "--output", output / "local-urma-functional"],
                    log=output / "local-urma-functional.log", stream=True)
            except Exception as error:
                save(output / "loopback-status.json", {"status": "failed", "two_host_status": "not_tested",
                    "note": "CTP same-EID loopback may be unsupported; no two-host failure conclusion."})
                raise RuntimeError("Same-EID loopback failed; two-host status remains not_tested: " + str(error)) from error
            save(output / "loopback-status.json", {"status": "passed", "two_host_status": "not_tested"})
        workflow["status"] = "local_only_completed"
        persist_workflow(output, workflow)
        save(output / "status.json", {"status": workflow["status"], "two_host_executed": False})
        return
    if any(stage in args.stages for stage in ("deploy", "run")):
        if not shutil.which("ssh"):
            raise RuntimeError("ssh is required for peer deployment/verification; no remote work attempted")
        if "deploy" in args.stages:
            workflow["stage_status"]["deploy"] = {"status": "running"}
            persist_workflow(output, workflow)
            deploy_peer(args, output, names, report)
            workflow["stage_status"]["deploy"] = {"status": "passed"}
        else:
            check_peer(args, output, report)
            workflow["peer_reuse"] = "preflight_and_exact_binary_hash_verified"
    ok = True
    if "run" in args.stages:
        ok = execute_workflow(output, workflow, report)
    if "analyze" in args.stages:
        ok = analyze_workflow(output, workflow) and ok
    workflow["status"] = "completed" if ok else "failed"
    persist_workflow(output, workflow)
    save(output / "status.json", {"status": workflow["status"], "two_host_executed": "run" in args.stages,
          "workflow_index": str(output / "workflow-index.json"),
          "note": "Inspect each plan, profiler coverage and analysis validity before making performance claims."})
    if not ok:
        raise RuntimeError("A selected workload or analysis failed; inspect workflow-index.json")
    print("All artifacts:", output)


try:
    main()
except Exception as error:
    if ACTIVE_OUTPUT is not None:
        if ACTIVE_WORKFLOW is not None:
            ACTIVE_WORKFLOW["status"] = "failed"
            ACTIVE_WORKFLOW["error"] = str(error)
            for stage in ACTIVE_WORKFLOW.get("stage_status", {}).values():
                if stage["status"] == "running":
                    stage.update(status="failed", reason=str(error))
            persist_workflow(ACTIVE_OUTPUT, ACTIVE_WORKFLOW)
        save(ACTIVE_OUTPUT / "status.json", {"status": "failed", "error": str(error)})
    print("fbthrift server1 entry failed:", error, file=sys.stderr)
    sys.exit(1)
PY
