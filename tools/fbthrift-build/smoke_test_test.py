#!/usr/bin/env python3
"""Check smoke failure evidence and the nonresponding peer without RPC binaries."""

import importlib.util
import json
from pathlib import Path
import socket
import sys
import tempfile
import time
import unittest
from unittest import mock


SOURCE = (Path(__file__).resolve().parents[2]
          / "thrift/benchmark/transport_lab/smoke_test.py")
SPEC = importlib.util.spec_from_file_location("transport_lab_smoke", SOURCE)
SMOKE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SMOKE)


class SmokeEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="fbthrift-smoke-tools-")
        self.output = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def command(self, source):
        return [sys.executable, "-B", "-c", source]

    def metadata(self, case):
        return json.loads((self.output / (case + "-process.json")).read_text())

    def test_expected_exit_preserves_both_streams_and_command(self):
        command = self.command(
            "import sys; print('client output'); print('client diagnostic', "
            "file=sys.stderr); sys.exit(2)")
        result = SMOKE.run_client(command, self.output, "expected-error", expected=2)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "client output\n")
        self.assertEqual(result.stderr, "client diagnostic\n")
        self.assertEqual((self.output / "expected-error.stdout").read_text(), result.stdout)
        self.assertEqual((self.output / "expected-error.stderr").read_text(), result.stderr)
        evidence = self.metadata("expected-error")
        self.assertEqual(evidence["command"], command)
        self.assertEqual(evidence["returncode"], 2)
        self.assertEqual(evidence["expected_returncode"], 2)
        self.assertEqual(Path(evidence["stdout_path"]), self.output / "expected-error.stdout")
        self.assertEqual(Path(evidence["stderr_path"]), self.output / "expected-error.stderr")

    def test_unexpected_success_with_empty_stderr_is_explained(self):
        with self.assertRaises(RuntimeError) as raised:
            SMOKE.run_client(self.command("pass"), self.output, "wrong-status", expected=2)
        message = str(raised.exception)
        for value in ("wrong-status", "0", "2", str(self.output / "wrong-status.stderr")):
            self.assertIn(value, message)
        self.assertEqual((self.output / "wrong-status.stderr").read_text(), "")
        evidence = self.metadata("wrong-status")
        self.assertEqual(evidence["returncode"], 0)
        self.assertEqual(evidence["expected_returncode"], 2)

    def test_nonzero_exit_keeps_full_output_but_limits_error_excerpt(self):
        with self.assertRaises(RuntimeError) as raised:
            SMOKE.run_client(self.command(
                "import sys; print('x' * 50000); "
                "print('stderr sentinel', file=sys.stderr); sys.exit(7)"),
                self.output, "failed", expected=0)
        message = str(raised.exception)
        self.assertIn("failed", message)
        self.assertIn("7", message)
        self.assertIn("stderr sentinel", message)
        self.assertLess(len(message), 16000)
        self.assertEqual((self.output / "failed.stdout").stat().st_size, 50001)
        self.assertEqual(self.metadata("failed")["returncode"], 7)

    def test_process_deadline_preserves_partial_streams_and_metadata(self):
        with self.assertRaises(RuntimeError) as raised:
            SMOKE.run_client(self.command(
                "import sys,time; print('before deadline', flush=True); "
                "print('diagnostic before deadline', file=sys.stderr, flush=True); "
                "time.sleep(10)"), self.output, "deadline", expected=0, timeout=1)
        message = str(raised.exception)
        self.assertIn("deadline", message)
        self.assertRegex(message.lower(), r"timeout|timed out")
        self.assertIn(str(self.output / "deadline.stderr"), message)
        self.assertEqual((self.output / "deadline.stdout").read_text(), "before deadline\n")
        self.assertEqual((self.output / "deadline.stderr").read_text(),
                         "diagnostic before deadline\n")
        evidence = self.metadata("deadline")
        self.assertIsNone(evidence["returncode"])
        self.assertEqual(evidence["expected_returncode"], 0)
        self.assertTrue(evidence["timed_out"])

    def test_missing_client_keeps_launch_failure_evidence(self):
        missing = self.output / "client-does-not-exist"
        with self.assertRaises(RuntimeError) as raised:
            SMOKE.run_client([str(missing)], self.output, "missing", expected=0)
        self.assertIn("missing", str(raised.exception))
        evidence = self.metadata("missing")
        self.assertIsNone(evidence["returncode"])
        self.assertFalse(evidence["timed_out"])
        self.assertIn(str(missing), evidence["launch_error"])
        self.assertTrue((self.output / "missing.stderr").read_text())

    def test_timeout_case_keeps_peer_evidence_after_client_error(self):
        with mock.patch.object(SMOKE, "run_client",
                               side_effect=RuntimeError("unexpected successful client")):
            with self.assertRaisesRegex(RuntimeError, "unexpected successful client"):
                SMOKE.check_timeout_and_drain(self.output / "unused-client", self.output)
        peer = json.loads((self.output / "timeout-peer.json").read_text())
        self.assertFalse(peer["accepted"])
        self.assertEqual(peer["received_bytes"], 0)
        self.assertTrue(peer["thread_joined"])
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", peer["port"]), timeout=0.2)


class UnresponsivePeerTests(unittest.TestCase):
    def test_peer_accepts_and_receives_without_reply_then_closes(self):
        connection = None
        try:
            with SMOKE.unresponsive_peer() as peer:
                self.assertGreater(peer["port"], 0)
                connection = socket.create_connection(("127.0.0.1", peer["port"]), timeout=3)
                payload = b"test request requiring a response"
                connection.sendall(payload)
                deadline = time.monotonic() + 3
                while peer["received_bytes"] < len(payload) and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(peer["accepted"])
                self.assertEqual(peer["received_bytes"], len(payload))
                self.assertFalse(peer["error"])
                connection.settimeout(0.1)
                with self.assertRaises(socket.timeout):
                    connection.recv(1)
            connection.settimeout(3)
            self.assertEqual(connection.recv(1), b"")
            with self.assertRaises(OSError):
                socket.create_connection(("127.0.0.1", peer["port"]), timeout=0.2)
            self.assertFalse(peer["error"])
            self.assertTrue(peer["thread_joined"])
        finally:
            if connection is not None:
                connection.close()

    def test_peer_cleanup_when_no_client_connects(self):
        with SMOKE.unresponsive_peer() as peer:
            self.assertFalse(peer["accepted"])
            self.assertEqual(peer["received_bytes"], 0)
        self.assertFalse(peer["error"])
        self.assertTrue(peer["thread_joined"])
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", peer["port"]), timeout=0.2)

    def test_peer_cleanup_preserves_body_exception(self):
        with self.assertRaisesRegex(ValueError, "client failed before launch"):
            with SMOKE.unresponsive_peer() as peer:
                raise ValueError("client failed before launch")
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", peer["port"]), timeout=0.2)
        self.assertTrue(peer["thread_joined"])


if __name__ == "__main__":
    unittest.main()
