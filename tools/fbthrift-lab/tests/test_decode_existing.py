import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import decode_profile


class ExistingDecodeTests(unittest.TestCase):
    def test_redecode_preserves_failure_and_raw_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = root / "server.perf-record.data"
            raw.write_bytes(b"original sample data")
            original = root / "run.json"
            original.write_text('{"status":"failed","failure_stage":"profile_decode"}')
            before = {path.name: path.read_bytes() for path in (raw, original)}
            output = root / "retry"
            with mock.patch.object(decode_profile, "decode_perf_file", return_value={"status": "incomplete"}) as decode, \
                 mock.patch.object(decode_profile.subprocess, "run", return_value=mock.Mock(
                     returncode=0, stdout="perf version fixture", stderr="")), \
                 contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                result = decode_profile.main([str(raw), "--output", str(output), "--role", "server",
                                              "--detail", "full", "--inline", "--timeout-seconds", "17"])
            self.assertEqual(result, 2)
            self.assertEqual(before, {path.name: path.read_bytes() for path in (raw, original)})
            evidence = json.loads((output / "decode-source.json").read_text())
            self.assertEqual(evidence["status"], "incomplete")
            self.assertTrue(evidence["input_stat_unchanged"])
            self.assertEqual(evidence["input_identity"]["sha256"], hashlib.sha256(raw.read_bytes()).hexdigest())
            decode.assert_called_once_with(raw.resolve(), output, "server", 17,
                                           per_thread=True, detail="full", inline=True)

    def test_existing_output_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = root / "client.perf-record.data"
            raw.write_bytes(b"data")
            sentinel = root / "decode-source.json"
            sentinel.write_text("older decode evidence")
            with mock.patch.object(decode_profile, "decode_perf_file") as decode, \
                 contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as failure:
                decode_profile.main([str(raw), "--output", str(root), "--role", "client"])
            self.assertEqual(failure.exception.code, 2)
            decode.assert_not_called()
            self.assertEqual(sentinel.read_text(), "older decode evidence")

    def test_changed_input_cannot_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = root / "server.perf-record.data"
            raw.write_bytes(b"first data")
            output = root / "retry"

            def changed(*unused, **options):
                raw.write_bytes(b"changed while decoding")
                return {"status": "valid"}

            with mock.patch.object(decode_profile, "decode_perf_file", side_effect=changed), \
                 mock.patch.object(decode_profile.subprocess, "run", return_value=mock.Mock(
                     returncode=0, stdout="fixture", stderr="")), \
                 contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                result = decode_profile.main([str(raw), "--output", str(output), "--role", "server"])
            self.assertEqual(result, 2)
            self.assertEqual(json.loads((output / "decode-source.json").read_text())["status"], "input_changed")


if __name__ == "__main__":
    unittest.main()
