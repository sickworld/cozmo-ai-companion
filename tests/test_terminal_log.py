import io
import unittest

from cosmobot.terminal_log import TimestampStream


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


if __name__ == "__main__":
    unittest.main()
