"""A login removed on `Subscriptions` fades out where it stands before it goes: `remove` on
`Claude II`, Claude's second login, and `yes` picked, part way through `motion.LEAVES`
the question stands on its row in an ink between its own and the screen's background;
past it the Subscriptions page is up without `Claude II`, Claude's first login on it, and
config.toml lists that login alone.  At 8 colours nothing fades.  Even when the save waits on
the config lock, only the sign-out wait (tests/test_key_signing_a_login_in_or_out_moves_the_rule.py)
may come between the pick and that page.

Black-box: the program `AK_BIN` names, in a person's terminal (tests/fixtures/akterm.py) on the
injected motion clock (tests/fixtures/clock.py), each update it writes read by `pipe-pane`.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, clock, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.aklooks import look, plain, settled
from fixtures.akterm import SERVER, Terminal
import test_key_a_seats_row_fades_out as seats
from test_key_a_seats_row_fades_out import between, rgb
import test_key_removed_subscription_signs_out as subscriptions
from test_key_removed_subscription_signs_out import MAIN_KEYS, PAGE, lines, row_at, title
import test_key_saving_roles_and_the_config_waits_with_the_rule as saving

EIGHT = {"TERM": "xterm", "COLORTERM": ""}
LEAVES = 0.2                    # motion.LEAVES
OPENED, PICKED = 1000.0, 1005.0     # the page up; `yes` picked, the row at rest, no redraw due
ASKED = "remove it?"
SIGNING_OUT = "signing out Claude II"   # its sign-out's wait, which may come first


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ARemovedLoginFadesOut(unittest.TestCase):
    to = subscriptions.Subscriptions.to
    held = saving.SavingTheConfigWaitsWithTheRule.held
    at, shows, updates = (seats.ARemovedPastSessionFadesOut.at,
                          seats.ARemovedPastSessionFadesOut.shows,
                          seats.ARemovedPastSessionFadesOut.updates)

    def on_card(self, env):
        """`Claude II`'s row asking in a terminal with `env`, `no` lit."""
        self.home = Home()
        self.addCleanup(self.home.close)
        fakeadapter.install(self.home, claude="pass")
        akconfig.write(self.home, {"fable": "claude"}, providers={
            "anthropic": {"mode": "subscription", "accounts": ["default", "a1"]}})
        clock.standing(self.home, "AK_MOTION_CLOCK", 0.0)
        self.term = Terminal(self.home, size=(100, 30), env=env)
        self.term.wait(lambda screen: MAIN_KEYS in lines(screen))
        self.term.keys("c")
        self.term.wait("› Fable 5.1")
        self.to("Subscriptions")
        self.term.keys("Enter")
        self.term.wait("+ add a subscription")
        self.at(OPENED)
        self.term.wait(lambda screen: title(screen) == PAGE)
        self.to("Claude II")
        self.term.keys("Right", "Right", "Enter")          # `remove`, last on its line
        self.term.wait("⏎ no")

    def removing(self, env, *, hold_save=False):
        """`yes` picked on `Claude II`'s row in a terminal with `env`: the screen's looks as
        the pick found them, at rest."""
        self.on_card(env)
        self.term.keys("Left")
        self.term.wait("⏎ yes")
        self.at(PICKED)
        before = settled(self.term, ASKED)
        self.raw = self.home.root / "raw"
        self.raw.touch()
        self.home.tmux("pipe-pane", "-t", self.term.pane, f"cat >{self.raw}", server=SERVER)
        if hold_save:
            with self.held(self.home.path / ".agentkit", "Enter"):
                self.term.wait(lambda _: self.updates())    # force the wait before letting go
        else:
            self.term.type("\r")
        return before

    def gone(self, screen):
        """Whether `screen` is the Subscriptions page without `Claude II`, Claude's first login
        on it."""
        return (title(screen) == PAGE and row_at(screen, "Claude II") is None
                and row_at(screen, "Claude") is not None)

    def test_the_row_fades_out_and_then_the_login_is_gone(self):
        before = self.removing({"COLORTERM": "truecolor"})
        row = next(n for n, line in enumerate(before) if ASKED in plain(line))
        ink, ground = rgb(look([before[row]], ASKED)), rgb(look(before, "config"), 48)
        self.term.wait(lambda _: any(ASKED in update for update in self.updates()))
        self.at(PICKED + LEAVES / 2)
        self.shows(lambda rows: plain(rows[row]) == plain(before[row])
                   and between(rgb(look([rows[row]], ASKED)), ink, ground))
        self.at(PICKED + LEAVES + 0.05)
        self.term.wait(lambda screen: row_at(screen, "Claude") is not None)     # the page anew
        self.at(PICKED + LEAVES + 1.0)     # past the Subscriptions page's rise back up
        self.term.wait(self.gone)
        self.assertEqual(akconfig.read(self.home)["providers"]["anthropic"]["accounts"],
                         ["default"])

    def test_at_eight_colours_the_first_screen_after_the_pick_is_the_page(self):
        self.removing(EIGHT)
        self.assert_page_first()

    def test_at_eight_colours_a_slow_save_never_brings_the_question_back(self):
        self.removing(EIGHT, hold_save=True)
        self.assert_page_first()

    def assert_page_first(self):
        # pipe-pane may lag the pane
        self.term.wait(lambda _: any(map(self.gone, self.updates())))
        shown = self.updates()
        first = next(n for n, update in enumerate(shown) if self.gone(update))
        self.assertTrue(all(SIGNING_OUT in update for update in shown[:first]), shown[:first])


if __name__ == "__main__":
    unittest.main(verbosity=2)
