"""A Subscriptions page a login left comes up anew on a fresh clock, as it does when it opens;
back from `Keep`, the page is drawn as it is.  The owner, 24 Nov 2026: a removed row fades out
and a new one comes up, on every list, Subscriptions among them; a login removed on its own card
is never on screen as it goes, so its page comes up anew instead (2 Dec 2026, "Keep as built").

Black-box: `AK_BIN` in a true-colour terminal on the held `AK_MOTION_CLOCK` of
tests/test_key_a_removed_login_fades_out.py, measured as
tests/test_key_a_list_whose_rows_came_or_went_comes_up.py measures a list coming up: with the
clock not moved after the act, a page coming up has its rows in the background's ink on its first
draw, and one drawn as it is has them at rest.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import plain, settled
import test_key_a_list_whose_rows_came_or_went_comes_up as list_comes_up
import test_key_a_machine_just_added_comes_up as machines
import test_key_a_removed_login_fades_out as removed
from test_key_removed_subscription_signs_out import PAGE, row_at, title

ENV = {"COLORTERM": "truecolor"}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ASubscriptionsPageALoginLeftComesUpAnew(list_comes_up.ComesUp, unittest.TestCase):
    to = removed.ARemovedLoginFadesOut.to
    on_card = removed.ARemovedLoginFadesOut.on_card
    removing = removed.ARemovedLoginFadesOut.removing
    updates = removed.ARemovedLoginFadesOut.updates
    gone = removed.ARemovedLoginFadesOut.gone

    def at(self, seconds):
        self.now = seconds
        removed.ARemovedLoginFadesOut.at(self, seconds)

    def test_removing_a_login_brings_the_page_up_anew(self):
        self.removing(ENV)
        self.term.wait(lambda _: any(removed.ASKED in update for update in self.updates()))
        self.at(removed.PICKED + removed.LEAVES + 0.05)
        first = settled(self.term, lambda screen: "+ add a subscription" in screen
                        and row_at(screen, "Claude II") is None
                        and row_at(screen, "Claude") is not None)
        past = self.comes_up(first, "Claude")
        self.assertTrue(self.gone("\n".join(plain(row) for row in past)))
        self.assertEqual(akconfig.read(self.home)["providers"]["anthropic"]["accounts"],
                         ["default"])

    def test_keeping_a_login_leaves_the_page_at_rest(self):
        self.on_card(ENV)
        self.at(removed.PICKED)
        settled(self.term, removed.ASKED)
        self.term.keys("Enter")
        back = settled(self.term, lambda screen: "+ add a subscription" in screen
                       and row_at(screen, "Claude I") is not None
                       and row_at(screen, "Claude II") is not None)
        self.assertEqual(title("\n".join(plain(row) for row in back)), PAGE)
        for label in ("Claude I", "Claude II"):
            row = machines.row_of(back, label)
            self.assertTrue(all(ink != ground for ink, ground in map(machines.inked, back[row])),
                            f"{label} came up instead of staying at rest")
        self.at(self.now + machines.PAST)
        self.term.keys("x")
        at_past = settled(self.term, PAGE)
        for label in ("Claude I", "Claude II"):
            row = machines.row_of(at_past, label)
            self.assertEqual(back[row], at_past[row], label)
        self.assertEqual(akconfig.read(self.home)["providers"]["anthropic"]["accounts"],
                         ["default", "a1"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
