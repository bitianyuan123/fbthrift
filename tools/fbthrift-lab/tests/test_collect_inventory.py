#!/usr/bin/env python3
"""Shared host counters and PMU inventory retain their coverage limits."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collect


class CollectorInventoryTests(unittest.TestCase):
    def test_thread_enumeration_failures_do_not_masquerade_as_zero_threads(self):
        for failure, status in ((PermissionError("restricted procfs"), "permission_denied"),
                                (FileNotFoundError(), "not_found"),
                                (OSError("process disappeared"), "error")):
            with self.subTest(status=status), \
                    mock.patch("collect.Path.iterdir", side_effect=failure), \
                    mock.patch("collect.read", return_value={"status": "not_found"}), \
                    mock.patch("collect.parsed_stat", return_value={"status": "not_found"}):
                result = collect.process_snapshot(123)
            self.assertEqual(result["threads"], {})
            self.assertEqual(result["thread_enumeration"]["status"], status)
            self.assertNotIn("enumerated_count", result["thread_enumeration"])
            self.assertIn("no per-thread coverage", result["thread_coverage"])

    def test_thread_disappearing_after_enumeration_keeps_existing_thread_shape(self):
        with mock.patch("collect.Path.iterdir", return_value=iter([Path("/proc/123/task/124")])), \
                mock.patch("collect.read", return_value={"status": "not_found"}), \
                mock.patch("collect.parsed_stat", return_value={"status": "not_found"}):
            result = collect.process_snapshot(123)
        self.assertEqual(result["thread_enumeration"], {"status": "valid", "enumerated_count": 1})
        self.assertEqual(set(result["threads"]["124"]), {"stat", "schedstat", "status"})
        self.assertEqual(result["threads"]["124"]["stat"]["status"], "not_found")

    def test_host_snapshot_encloses_disk_interrupt_and_page_reads(self):
        with mock.patch("collect.time.monotonic_ns", side_effect=[100, 200]) as clock:
            def read(path):
                self.assertEqual(clock.call_count, 1, "end timestamp preceded data collection")
                return {"status": "valid", "text": str(path)}

            def bounded(path, limit):
                self.assertEqual(clock.call_count, 1)
                self.assertEqual(limit, 1048576)
                return {"status": "not_found" if path == "/proc/interrupts" else "valid",
                        "text": "disk counters" if path == "/proc/diskstats" else ""}

            def pages():
                self.assertEqual(clock.call_count, 1)
                return {"scope": "shared page pools"}

            with mock.patch("collect.read", side_effect=read), \
                    mock.patch("collect.read_bounded", side_effect=bounded), \
                    mock.patch("collect.page_configuration", side_effect=pages):
                result = collect.host_snapshot()
        self.assertEqual(result["monotonic_begin_ns"], 100)
        self.assertEqual(result["monotonic_end_ns"], 200)
        self.assertEqual(result["files"]["/proc/diskstats"]["text"], "disk counters")
        self.assertEqual(result["files"]["/proc/interrupts"]["status"], "not_found")
        self.assertIn("/proc/softirqs", result["files"])
        self.assertIn("/proc/net/dev", result["files"])
        self.assertEqual(result["scope"], "host_or_network_namespace_shared_with_other_workloads")

    def test_bounded_reads_report_truncation_without_trusting_stat_size(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "counter"
            path.write_bytes(b"12345678excess")
            result = collect.read_bounded(path, 8)
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["text"], "12345678")
            self.assertEqual(result["included_bytes"], 8)
            self.assertTrue(result["truncated"])
            self.assertEqual(result["omitted_bytes_at_least"], 1)
            path.write_bytes(b"12345678")
            result = collect.read_bounded(path, 8)
            self.assertEqual(result["status"], "valid")
            self.assertFalse(result["truncated"])
            self.assertEqual(result["omitted_bytes_at_least"], 0)
            self.assertEqual(collect.read_bounded(path.parent / "missing", 8)["status"], "not_found")
        with mock.patch("collect.Path.open", side_effect=PermissionError("restricted procfs")):
            self.assertEqual(collect.read_bounded("/proc/interrupts", 8)["status"], "permission_denied")

    def test_pmu_inventory_supports_sysfs_links_and_non_x86_names(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            devices = root / "devices"
            devices.mkdir()
            actual = root / "actual-pmu"
            actual.mkdir()
            (actual / "type").write_text("9\n")
            (actual / "cpumask").write_text("0-31\n")
            (actual / "events").mkdir()
            (actual / "events/cycles").write_text("event=0x11\n")
            (actual / "events/cycles.scale").write_text("1\n")
            (devices / "armv8_pmuv3_0").symlink_to(actual, target_is_directory=True)
            result = collect.pmu_inventory(devices)
            self.assertEqual(result["listing"]["status"], "valid")
            pmu = result["devices"]["armv8_pmuv3_0"]
            self.assertEqual(pmu["files"]["type"]["text"], "9\n")
            self.assertEqual(pmu["files"]["cpumask"]["text"], "0-31\n")
            self.assertEqual(pmu["files"]["cpus"]["status"], "not_found")
            self.assertEqual(pmu["event_files"]["names"], ["cycles", "cycles.scale"])
            self.assertIn("not proof", result["scope"])
            self.assertIn("time_enabled/time_running", result["scope"])

    def test_pmu_device_event_and_value_limits_are_explicit(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in ("z-pmu", "b-pmu", "a-pmu", "c-pmu"):
                pmu = root / name
                (pmu / "events").mkdir(parents=True)
                (pmu / "type").write_text("12\n")
                (pmu / "cpumask").write_text("0-9999\n")
                for event in ("d", "c", "b", "a"):
                    (pmu / "events" / event).write_text("not-read\n")
            (root / "not-a-device").write_text("ignored")
            result = collect.pmu_inventory(root, device_limit=2, event_limit=2, value_limit_bytes=4)
        self.assertEqual(result["listing"]["names"], ["a-pmu", "b-pmu"])
        self.assertEqual(result["listing"]["entry_count"], 4)
        self.assertEqual(result["listing"]["omitted_count"], 2)
        self.assertEqual(result["listing"]["status"], "partial")
        for pmu in result["devices"].values():
            self.assertEqual(pmu["files"]["cpumask"]["status"], "partial")
            self.assertEqual(pmu["files"]["cpumask"]["included_bytes"], 4)
            self.assertEqual(pmu["event_files"]["names"], ["a", "b"])
            self.assertEqual(pmu["event_files"]["omitted_count"], 2)
            self.assertTrue(pmu["event_files"]["truncated"])
        self.assertNotIn("not-read", json.dumps(result))

    def test_inventory_missing_and_permission_denied_are_explicit(self):
        with tempfile.TemporaryDirectory() as temp:
            result = collect.pmu_inventory(Path(temp) / "missing")
            self.assertEqual(result["listing"]["status"], "not_found")
            self.assertEqual(result["devices"], {})
        with mock.patch("collect.os.scandir", side_effect=PermissionError("restricted sysfs")):
            result = collect.pmu_inventory()
        self.assertEqual(result["listing"]["status"], "permission_denied")
        self.assertEqual(result["devices"], {})

    def test_inventory_does_not_upgrade_a_denied_perf_probe(self):
        pmus = {"listing": {"status": "valid"}, "devices": {"cpu": {}}}
        with mock.patch("collect.run_tool", side_effect=[
                {"status": "failed", "returncode": 255, "stderr": "No permission to enable task-clock event."},
                {"status": "valid", "stdout": "bpftrace v1"}]) as run, \
                mock.patch("collect.pmu_inventory", return_value=pmus), \
                mock.patch("collect.read", return_value={"status": "not_found"}):
            result = collect.capabilities()
        self.assertEqual(result["perf_task_clock_probe"]["status"], "permission_denied")
        self.assertEqual(result["pmu_inventory"], pmus)
        self.assertEqual(result["bpf_attach_permission"], "not_tested_until_requested")
        self.assertEqual(run.call_args_list[0].args[0],
                         ["perf", "stat", "-e", "task-clock", "--", "sleep", "0.02"])
        self.assertEqual(run.call_count, 2)


if __name__ == "__main__":
    unittest.main()
