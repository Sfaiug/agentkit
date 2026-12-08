"""`a apply to all sessions` opens on its sessions, each ticked, and Enter there asks its card.

The owner, 1 Dec 2026, picked of two designs "All ticked, untick to keep (Recommended)": a page
that opens on its sessions, each ticked, Enter's word on its key line.  `a` shows the page on
its rows, the first lit, `⏎ apply to 3` and no card over them; Space on a seat's row unticks it,
`⏎ apply to 2`, asking nothing, its model's line `□`; Enter asks the card for the two ticked,
whose `× Apply` gives them new seats' models and efforts, the unticked one as it was.  Esc on
the page as it opens goes back to `c`, every seat as it was.
Black-box: the program `AK_BIN` names, in a person's terminal over seats as ak leaves them, as
tests/test_key_apply_to_all_lists_its_sessions.py stages them; this test fails against
`/bin/false`.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from test_key_apply_to_all_lists_its_sessions import PAGE_KEYS, Sessions
from test_key_defaults_apply_to_all import KEYS, key_line, lines


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ApplyToAllOpensOnItsSessions(Sessions):
    def test_a_seat_unticked_asks_nothing_and_enter_asks_for_the_ticked(self):
        self.page("Down", "Space")
        self.term.wait(lambda screen: key_line(screen) == PAGE_KEYS.replace("3", "2")
                       and lines(screen)[2:5] == [
                           "  Fable 5.1  □ 2 sessions", "›   □ acme-api", "    ■ acme-web"])
        self.applied(("acme-web", "acme-docs"),
                     "Give new seats' models and efforts to 2 sessions?",
                     "acme-docs restarts on Fable 5.1 at xhigh.")

    def test_esc_on_the_page_as_it_opens_goes_back_to_c(self):
        self.page("Escape")
        self.term.wait(lambda screen: key_line(screen) == KEYS)
        self.assertEqual(self.records(), self.before)
        self.assertEqual([seat.lines() for seat in self.seats.values()], [[]] * 3)
        self.assertEqual(self.config.read_text(), self.given)


if __name__ == "__main__":
    unittest.main()
