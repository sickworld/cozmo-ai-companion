import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cosmobot.sdk_robot import connect_sdk
from cosmobot.terminal_log import DiagnosticLog, TeeStream, TimestampStream, open_diagnostic_log


class TimestampStreamTests(unittest.TestCase):
    def test_timestamps_multiline_and_partial_writes_without_duplicating_sdk_timestamps(self):
        target = io.StringIO()
        stream = TimestampStream(target)
        stream.write("Cozmo: ")
        stream.write("Ja?\nNächste Zeile\n")
        stream.write("2026-12-02 11:09:50,928 cozmo.general INFO Verbunden\n")
        lines = target.getvalue().splitlines()
        stamp = r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3} "
        self.assertRegex(lines[0], "^" + stamp + r"Cozmo: Ja\?$")
        self.assertRegex(lines[1], "^" + stamp + r"Nächste Zeile$")
        self.assertEqual(lines[2], "2026-12-02 11:09:50,928 cozmo.general INFO Verbunden")

    def test_log_is_private_and_contains_the_timestamped_terminal_output(self):
        with tempfile.TemporaryDirectory() as root:
            path, file = open_diagnostic_log(root)
            try:
                terminal = io.StringIO()
                stream = TimestampStream(TeeStream(terminal, DiagnosticLog(file)))
                stream.write("Du: Hallo Cozmo\n")
                stream.flush()
                self.assertEqual(path.parent, Path(root) / ".diagnostics")
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(path.read_text(encoding="utf-8"), terminal.getvalue())
                self.assertIn("Du: Hallo Cozmo", terminal.getvalue())
            finally:
                file.close()

    def test_sdk_diagnostics_are_relayed_to_parent_stderr(self):
        process = SimpleNamespace(stdin=io.StringIO(), stdout=io.StringIO(), stderr=io.StringIO("SDK: Gesichtsausdruck gestartet\n"),
                                  poll=lambda: None, wait=lambda timeout: 0)
        terminal = io.StringIO()
        with patch("cosmobot.sdk_robot.subprocess.Popen", return_value=process) as popen, \
             patch("cosmobot.sdk_robot.SDKRobot.receive", return_value={"status": "ready"}), \
             patch("sys.stderr", terminal):
            with connect_sdk():
                pass
        self.assertIn("SDK: Gesichtsausdruck gestartet", terminal.getvalue())
        self.assertIsNotNone(popen.call_args.kwargs["stderr"])


if __name__ == "__main__":
    unittest.main()
