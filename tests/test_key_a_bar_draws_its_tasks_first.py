"""A seat's bar draws its tasks first: line two opens with how many are at each stage.

They stand right under the progress line where the whole line fits there beside the buttons, else
at the left edge, where a narrow client keeps them.  A seat that needs you for a reason no chat
shows draws it three cells after them, cut with one `…` where they and `menu` leave it too little.
Black-box: a person attaches to a seat of tests/fixtures/akseat.py by `AK_BIN`'s `ak orch NAME`
(tests/fixtures/akterm.py), two runs start in flight, records like those `ak run` writes, and
`ak orch why` writes its bar, read on a wide client and then on one too narrow for all three;
in a Home of its own the tick has found gh logged out too, as it leaves that in watch.json.
"""

import re
import subprocess
import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX, Home, owner
from fixtures.akseat import Seat
from fixtures.akterm import Terminal

OPENS = 60      # a loaded host makes a first draw slow
GH = "GitHub is logged out: run `gh auth login -p https -w`"
KEY = "↑  ↓  menu"
LINE = " 1 ──────── 1 ───────────"    # one building, one in review
WIDE = re.compile(rf"^ +{LINE} +║ pause  models  □ first  stop   {KEY}$")
REASONED = re.compile(rf"^ +{LINE}   {re.escape(GH)} .*  {KEY}$")
NARROW = re.compile(rf"^ +{LINE}   (.+)… *menu$")


def line_two(screen):
    return screen.rstrip("\n").split("\n")[-1].rstrip()


@unittest.skipUnless(REAL_TMUX and Path("/proc/stat").exists(), "no tmux, or no /proc")
class Attached(unittest.TestCase):
    """The seat attached, its two runs in flight, and its bar written once the tick's `found`
    is in watch.json."""
    found = None

    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        akconfig.write(home, ["opus", "spark"])
        loop = subprocess.Popen(["sleep", "600"])
        cls.addClassCleanup(loop.wait)
        cls.addClassCleanup(loop.kill)
        Seat(home, "fix-api", screen="claude-working-pane.txt",
             record={"workers": ["spark"], "reviewers": ["opus"]})
        cls.seat = Terminal(home, "orch", "fix-api", size=(100, 30))
        # The attaching message names the seat before `ak orch` finishes writing watch.json.
        cls.seat.wait("Baking…", bound=OPENS)
        for run, step in (("0900-aaaa", "executor"), ("0901-bbbb", "reviewer")):
            home.write(f".agentkit/runs/20261117-{run}/run.json",
                       {"state": "running", "step": step, "launched_session": "fix-api",
                        "started_at": time.time(), **owner(loop.pid)})
        if cls.found:
            home.write(".agentkit/state/watch.json", cls.found)
        written = home.ak("orch", "why", "fix-api")
        assert written.code == 0, written.err


class ABarDrawsItsTasksFirst(Attached):
    def test_a_wide_client_explains_the_squares_before_the_buttons(self):
        self.seat.resize(100, 30)
        self.seat.wait(lambda screen: WIDE.match(line_two(screen)), bound=OPENS)


class AReasonNoChatShowsFollowsTheSquares(Attached):
    found = {"gh_out": {"at": time.time() - 300}}

    def test_a_wide_client_draws_the_squares_then_the_reason_then_the_buttons(self):
        self.seat.wait(lambda screen: REASONED.match(line_two(screen)), bound=OPENS)

    def test_then_a_narrow_client_keeps_the_squares_and_menu_whole_and_cuts_the_reason(self):
        self.seat.resize(60, 30)
        line = line_two(self.seat.wait(lambda screen: NARROW.match(line_two(screen)), bound=OPENS))
        cut = NARROW.match(line)[1]
        self.assertTrue(GH.startswith(cut) and len(cut) < len(GH), line)


if __name__ == "__main__":
    unittest.main()
