"""The clock at the top right is always whole, on every width and under every screen name."""

import io
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("AGENTKIT_HOME", "/nonexistent-agentkit-home")

from agentkit import motion, terminal  # noqa: E402


class ClockWhole(unittest.TestCase):
    def test_a_long_name_gives_way_to_the_clock(self):
        name = "fix-api-with-a-very-long-session-name models"
        for width in range(5, 131):
            with self.subTest(width=width):
                line = terminal.header_line(name, "13:02", width)
                self.assertTrue(line.endswith("13:02"), line)
                self.assertEqual(terminal.cells(line), terminal.layout_width(width))

    def test_a_narrower_terminal_than_the_clock_keeps_what_fits(self):
        self.assertEqual(terminal.cells(terminal.header_line("config", "13:02", 3)), 3)

    def test_a_line_is_cleared_after_it_is_written_unless_it_fills_the_row(self):
        # a clear after a line that fills the last column erases that column
        out = io.StringIO()
        with mock.patch.object(terminal, "taken", return_value=True), \
                mock.patch.object(terminal, "width", return_value=40), \
                mock.patch.object(sys, "stdout", out):
            terminal.frame("fix-api-with-a-long-name models", ["  a row"], "esc back")
        written = out.getvalue()
        lines = written.partition("\033[H")[2].partition("\033[J")[0].split("\n")[:-1]
        self.assertTrue(lines)
        for line in lines:
            self.assertEqual(line.endswith("\033[K"), terminal.cells(line) < 40, repr(line))
        self.assertTrue(terminal.plain(lines[0]).endswith(":" + lines[0][-2:]))

    def test_header_rule_and_frame_stay_ascii_without_utf8(self):
        with mock.patch.object(terminal, "utf8", return_value=False), \
                mock.patch.object(terminal, "colour_depth", return_value=0):
            header40 = terminal.header_line("config · current sessions", "12:00", 40)
            self.assertEqual(header40, "agentkit - current sessions        12:00")
            header100 = terminal.header_line("config · current sessions", "12:00", 100)
            self.assertTrue(header100.startswith("agentkit - config - current sessions "))
            self.assertEqual(terminal.cells(header100), 100)
            self.assertEqual(terminal.plain(motion.titled(header40, 0)).split(),
                             ["agentkit", "12:00"])
            self.assertEqual(motion.titled(header40, 1), header40)
            for name, width in (("config · café", 40),
                                ("config · a-very-long-screen-name-exceeding-forty-columns", 40),
                                ("config", 3)):
                shown = terminal.header_line(name, "12:00", width)
                self.assertTrue(shown.isascii(), repr(shown))
                self.assertEqual(terminal.cells(shown), terminal.layout_width(width))
            self.assertEqual(terminal.rule_line(10), "-" * 10)
            self.assertEqual(terminal.rule_line(10, filled=0.3), "=" * 3 + "-" * 7)
        env = {**os.environ, "LC_ALL": "C", "PYTHONIOENCODING": "ascii",
               "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
        proc = subprocess.run(
            [sys.executable, "-c",
             "from agentkit import terminal\n"
             "assert not terminal.utf8()\n"
             "terminal.frame('config \\u00b7 current sessions', (r'  # caf\\xe9 (1)  Only caf\\xe9',))"],
            env=env, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(proc.stdout.isascii(), repr(proc.stdout))
        self.assertIn(r"  # caf\xe9 (1)  Only caf\xe9", proc.stdout)


if __name__ == "__main__":
    unittest.main()
