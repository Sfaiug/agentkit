"""A fresh run pays for the menu only if it draws a seat's bar."""

from pathlib import Path
import subprocess
import sys
import unittest


class HeadlessRun(unittest.TestCase):
    def test_terminal_wrapper_reaches_the_run_loop_only_when_needed(self):
        subprocess.run([sys.executable, "-c", """
from pathlib import Path
import runpy
import sys
import tempfile
import time

wrapper = runpy.run_path("tools/idle-compact.py")
assert wrapper["parse_args"](["--", "echo"])[1] == ["echo"]
assert "agentkit.run" not in sys.modules

from agentkit import config, watch
with tempfile.TemporaryDirectory() as home:
    config.STATE = Path(home)
    (config.STATE / "git-housekeeping").write_text(str(time.time()))
    line, _ = watch.tick_health()
    assert "git housekeeping" in line, line
"""], cwd=Path(__file__).resolve().parents[1], check=True)

    def test_run_import_and_first_bar(self):
        # A fresh interpreter keeps the test independent of who drew a bar earlier.
        subprocess.run([sys.executable, "-c", """
import sys
from agentkit import run, statusbar

assert "agentkit.menu" not in sys.modules
lines = statusbar.whys({"word": "needs you", "sentence": "Pick a branch"})
assert lines == ["Pick a branch"] * len(statusbar.WHYS)
"""], cwd=Path(__file__).resolve().parents[1], check=True)


if __name__ == "__main__":
    unittest.main()
