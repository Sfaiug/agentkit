"""Several rows coming or going at once land at once: two features gone from a project's `list`
together leave the rows that stay, and `+ add a machine` finding two machines draws both, each in
its own colour from its first write, never coming up out of the background.  The owner, 6 Dec
2026, "Keep the rule": "A single change animates and a batch lands at once, so a list never jumps
about with several rows fading and shifting together.  It works the same way on every list."

Black-box: `AK_BIN` in colour on a held `AK_MOTION_CLOCK`, every write read from tmux's
`pipe-pane` from its first as tests/test_key_every_screen_comes_up.py reads inks, over
tests/test_key_features_screen.py's home and tests/test_key_a_machine_that_ran_the_line_is_added_
by_itself.py's Tailscale peers.  A page coming up writes its rows first in the background's ink
while the clock stands, so the clock never moved after the change tells the two apart.
"""

from pathlib import Path
import re
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.akterm import SERVER, Terminal
from test_key_a_list_whose_rows_came_or_went_comes_up import ADDED
from test_key_a_machine_just_added_comes_up import PAST
import test_key_a_machine_that_ran_the_line_is_added_by_itself as ran_the_line
import test_key_every_screen_comes_up as every_screen
import test_key_features_screen as features_screen

TWO = ("acme-two", True, "linux", 1)        # a second peer that ran the line


class LandsAtOnce:
    at, inks, as_it_is = (every_screen.Screens.at, every_screen.Screens.inks,
                          every_screen.Screens.as_it_is)

    def piped(self, home, *args, env=None, size=(100, 40), **kw):
        """The fixture's terminal in every colour on the key's clock, every write read from the
        first into `raw`; each look at the screen moves the clock a second on, past whatever comes
        up, as time would, until `hold`."""
        self.clock, self.raw, self.sized = home.root / "clock", home.root / "raw", 0
        self.at(1000.0)
        term = Terminal(home, *args, size=size, **kw, env={
            "COLORTERM": "truecolor", "AK_MOTION_CLOCK": str(self.clock)})
        self.raw.touch()        # before pipe-pane's shell opens it, which a read may come before
        piped = home.tmux("pipe-pane", "-O", "-t", term.pane, f"cat >>{self.raw}", server=SERVER)
        self.assertEqual(piped.code, 0, piped.err)
        read = term.screen
        term.screen = lambda *args, **kw: self.at(self.now + 1) or read(*args, **kw)
        return term

    def hold(self):
        """The clock past FADE, short of TICK, then held: where the pane was written to."""
        del self.term.screen
        self.at(self.now + 1)
        return self.raw.stat().st_size

    def landed(self, since, *texts):
        """Each of `texts` written since byte `since` in its colour at rest from its first write,
        the screen's background never: still so after a key and the whole screen drawn again."""
        deadline = time.monotonic() + 30
        while not (found := re.search(rb"\x1b\[48;2;(\d+);(\d+);(\d+)(?:;[\d;]*)?m",
                                      self.raw.read_bytes())):
            assert time.monotonic() < deadline, "screen background never written"
            time.sleep(0.05)
        background = tuple(map(int, found.groups()))
        for text in texts:
            with self.subTest(text=text):
                ink = self.inks(text, since)[0]
                self.assertNotEqual(ink, background)
                self.as_it_is(["x"], text, ink, resized=True)
                self.assertEqual(set(self.inks(text, since)), {ink})


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class TwoFeaturesGoneLandAtOnce(LandsAtOnce, unittest.TestCase):
    leave = features_screen.FeaturesScreen.leave

    @classmethod
    def setUpClass(cls):
        features_screen.FeaturesScreen.setUpClass.__func__(cls)

    def setUp(self):
        features_screen.FeaturesScreen.setUp(self)
        self.home.write("acme-features/features.json", [*features_screen.ROWS, ADDED])

    def test_the_rows_left_are_written_as_they_are(self):
        with mock.patch.object(features_screen, "Terminal", self.piped):
            self.term = features_screen.FeaturesScreen.menu(self)
        self.term.keys("k")
        features_screen.steady(self.term, "› ACME")
        self.term.keys("Enter")
        features_screen.steady(self.term, "Fast mode")
        since = self.hold()
        # the first two gone: the two left move up, the highlight onto the first of them
        self.home.write("acme-features/features.json", [features_screen.ROWS[2], ADDED])
        self.at(self.now + PAST)        # past TICK: the screen asks `list` again, then holds
        self.term.wait(lambda screen: "Fast mode" in screen and "Dark mode" not in screen
                       and "Beta search" not in screen)
        self.landed(since, "Locked", "Fast mode")
        self.leave(self.term, "2 hidden features")


@unittest.skipUnless(ran_the_line.REAL_SSH and ran_the_line.REAL_TMUX, "no tmux or ssh here")
class TwoMachinesFoundLandAtOnce(LandsAtOnce, unittest.TestCase):
    setUp = ran_the_line.AMachineThatRanTheLineIsAddedByItself.setUp
    open, leave = (ran_the_line.AMachineThatRanTheLineIsAddedByItself.open,
                   ran_the_line.AMachineThatRanTheLineIsAddedByItself.leave)
    let_in = ran_the_line.AMachineThatRanTheLineIsAddedByItself.let_in

    def test_both_machines_found_are_written_as_they_are(self):
        self.status.write_text(ran_the_line.status(ran_the_line.NEW, TWO))
        self.let_in(ran_the_line.NEW, TWO)
        with mock.patch.object(ran_the_line, "Terminal", self.piped):
            self.open()
        since = self.hold()
        self.term.keys("Enter")         # nothing typed: ak finds both
        self.term.wait(lambda screen: f"{ran_the_line.NEW[0]} " in screen
                       and f"{TWO[0]} " in screen and "curl" not in screen)
        self.landed(since, ran_the_line.NEW[0], TWO[0])
        self.leave()


if __name__ == "__main__":
    unittest.main(verbosity=2)
