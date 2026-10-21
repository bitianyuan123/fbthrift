#!/usr/bin/env python3
"""Observe stop outcomes using owned children, without SSH or URMA devices."""
from __future__ import annotations

import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
from host_agent import Agent  # noqa: E402


class AgentShutdownTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="fbthrift-stop-test-")
        self.agent = Agent()
        self.agent.root = Path(self.temporary.name)

    def tearDown(self):
        # Test cleanup uses retained Popen children and never a supplied PID.
        for item in self.agent.children.values():
            process = item["process"]
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
        self.temporary.cleanup()

    def start(self, source, *arguments):
        self.agent.request({"op": "start", "role": "server",
                            "argv": [sys.executable, "-c", source, *map(str, arguments)]})
        return self.agent.children["server"]["process"]

    def ready_child(self, ignore_term=False):
        ready = self.agent.root / "ready"
        handler = "signal.SIG_IGN" if ignore_term else "lambda *_: sys.exit(0)"
        process = self.start(
            "import signal,sys\nfrom pathlib import Path\n"
            f"signal.signal(signal.SIGTERM, {handler})\n"
            "Path(sys.argv[1]).write_text('ready')\n"
            "while True: signal.pause()\n", ready)
        deadline = time.monotonic() + 5
        while not ready.is_file():
            self.assertIsNone(process.poll(), "child exited before installing signal handler")
            if time.monotonic() >= deadline:
                self.fail("child did not install its signal handler")
            time.sleep(0.01)
        return process

    def assert_evidence(self, result, process, *, running, term, forced, expired):
        self.assertEqual(result["pid"], process.pid)
        self.assertEqual(result["returncode"], process.returncode)
        value = result["termination"]
        self.assertEqual(value["was_running"], running)
        self.assertEqual(value["term_sent"], term)
        self.assertEqual(value["forced_kill"], forced)
        self.assertEqual(value["grace_expired"], expired)
        self.assertEqual(value["start_ticks"], self.agent.children["server"]["start_ticks"])
        self.assertGreaterEqual(value["elapsed_seconds"], 0)

    def test_already_successful_exit_sends_no_signal(self):
        process = self.start("pass")
        self.assertEqual(process.wait(timeout=5), 0)
        with mock.patch("host_agent.os.killpg") as killpg:
            result = self.agent.stop("server")
        killpg.assert_not_called()
        self.assert_evidence(result, process, running=False, term=False, forced=False, expired=False)
        self.assertEqual(result["termination"]["grace_seconds"], 3)

    def test_already_failed_exit_is_preserved_without_signal(self):
        process = self.start("raise SystemExit(17)")
        self.assertEqual(process.wait(timeout=5), 17)
        with mock.patch("host_agent.os.killpg") as killpg:
            result = self.agent.stop("server")
        killpg.assert_not_called()
        self.assert_evidence(result, process, running=False, term=False, forced=False, expired=False)
        self.assertEqual(result["returncode"], 17)

    def test_term_handler_exits_normally_and_records_signal(self):
        process = self.ready_child()
        result = self.agent.request({"op": "stop", "role": "server"})
        self.assertEqual(result["returncode"], 0)
        self.assert_evidence(result, process, running=True, term=True, forced=False, expired=False)
        self.assertEqual(result["termination"]["grace_seconds"], 3)

    def test_term_ignored_requires_kill_after_configured_grace(self):
        process = self.ready_child(ignore_term=True)
        result = self.agent.stop("server", grace_seconds=0.1)
        self.assertEqual(result["returncode"], -signal.SIGKILL)
        self.assert_evidence(result, process, running=True, term=True, forced=True, expired=True)
        self.assertEqual(result["termination"]["grace_seconds"], 0.1)
        self.assertGreaterEqual(result["termination"]["elapsed_seconds"], 0.1)

    def test_changed_identity_refuses_signal(self):
        process = self.ready_child()
        ticks = self.agent.children["server"]["start_ticks"]
        self.assertIsNotNone(ticks)
        with mock.patch("host_agent.process_start", return_value=ticks + 1), \
                mock.patch("host_agent.os.killpg") as killpg:
            with self.assertRaisesRegex(RuntimeError, "identity mismatch"):
                self.agent.stop("server")
        killpg.assert_not_called()
        self.assertIsNone(process.poll())

    def test_escalation_rechecks_identity_before_sigkill(self):
        process = mock.Mock(pid=12345)
        process.poll.return_value = None
        process.wait.side_effect = subprocess.TimeoutExpired("owned child", 0.1)
        agent = Agent()
        agent.children["server"] = {"process": process, "start_ticks": 123}
        with mock.patch("host_agent.process_start", side_effect=[123, 124]), \
                mock.patch("host_agent.os.killpg") as killpg:
            with self.assertRaisesRegex(RuntimeError, "identity mismatch"):
                agent.stop("server", 0.1)
        killpg.assert_called_once_with(12345, signal.SIGTERM)

    def test_unknown_identity_and_unowned_role_cannot_be_signalled(self):
        process = mock.Mock(pid=12345)
        process.poll.return_value = None
        agent = Agent()
        agent.children["server"] = {"process": process, "start_ticks": None}
        with mock.patch("host_agent.os.killpg") as killpg:
            with self.assertRaisesRegex(RuntimeError, "identity mismatch"):
                agent.stop("server")
            with self.assertRaises(KeyError):
                agent.stop("12345")
        killpg.assert_not_called()

    def test_invalid_grace_is_rejected_before_signalling(self):
        process = self.ready_child()
        for value in (-1, float("inf"), float("nan")):
            with self.subTest(value=value), mock.patch("host_agent.os.killpg") as killpg:
                with self.assertRaisesRegex(ValueError, "finite and nonnegative"):
                    self.agent.stop("server", value)
                killpg.assert_not_called()
        self.assertIsNone(process.poll())


if __name__ == "__main__":
    unittest.main()
