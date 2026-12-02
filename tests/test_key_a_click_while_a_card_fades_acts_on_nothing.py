"""A click sent while a Remove card fades out acts on nothing after it: the screen drawn after the
fade would read it at rows that moved under it.  The owner, 10 Nov 2026: "Make sure every screen
feels and is operated in the same sort of way."

On past sessions, `x` on the first and a click on `× Remove`, then, the clock held inside the
card's fade, a click where a session's row stands once the list is back: past the fade the list
is back without the first, and Esc, read after that click had it been kept, leaves it, no session
reopened.  On `Subscriptions`, `Remove` picked and a click on `✓ Keep`'s cell inside the fade:
past it the page is `Subscriptions`, and Up, read after that click had it been kept, moves its
highlight there.

Black-box: the program `AK_BIN` names, in a true-colour terminal (tests/fixtures/akterm.py) on
the held motion clock (tests/fixtures/clock.py), each update it writes read by `pipe-pane`.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import plain, settled
from fixtures.akterm import SERVER
import test_key_a_removed_login_fades_out as login
import test_key_a_seats_row_fades_out as seats
from test_key_a_removed_login_fades_out import ASKED, LEAVES, OPENED, PICKED
from test_key_past_sessions_by_day import KEYS, lines, opened
from test_key_removed_subscription_signs_out import PAGE, row_at, title

GONE = PICKED + LEAVES + 0.05       # past the card's fade


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AClickWhileACardFadesActsOnNothing(unittest.TestCase):
    to, on_card, removing, gone = (
        login.ARemovedLoginFadesOut.to, login.ARemovedLoginFadesOut.on_card,
        login.ARemovedLoginFadesOut.removing, login.ARemovedLoginFadesOut.gone)
    at, updates = seats.ARemovedPastSessionFadesOut.at, seats.ARemovedPastSessionFadesOut.updates

    def click(self, column, row):
        at = f"{column};{row}"
        self.term.type(f"\x1b[<0;{at}M\x1b[<0;{at}m")

    def click_while_fading(self, asked, column, row):
        """Once `asked`'s fade has written its first frame, click `(column, row)` and let the fade
        write a frame past it, so the click is queued in the terminal while it still fades."""
        self.term.wait(lambda _: any(asked in update for update in self.updates()))
        seen = len(self.updates())
        self.click(column, row)
        self.at(PICKED + LEAVES / 2)
        self.term.wait(lambda _: len(self.updates()) > seen)

    def test_on_past_sessions_a_click_where_a_row_comes_reopens_nothing(self):
        self.home, self.term, _ = opened(self, held=OPENED, COLORTERM="truecolor")
        self.term.keys("x")
        self.term.wait("› ✓ Keep")
        self.at(PICKED)
        card = [plain(line) for line in settled(self.term, "× Remove")]
        remove, below = (next(n for n, line in enumerate(card) if text in line)
                         for text in ("× Remove", "It can no longer be reopened."))
        self.raw = self.home.root / "raw"
        self.raw.touch()
        self.home.tmux("pipe-pane", "-t", self.term.pane, f"cat >{self.raw}", server=SERVER)
        self.click(card[remove].index("×") + 1, remove + 1)
        self.click_while_fading("Remove fix-api", 3, below + 1)
        self.at(GONE)
        screen = self.term.wait(lambda screen: (KEYS in screen and "fix-api" not in screen)
                                or "reopened conv-" in screen)
        self.assertNotIn("reopened conv-", screen)
        self.assertRegex(lines(screen)[below], r"^. \d+  old-search ")
        self.term.keys("Escape")        # read after that click, had it been kept
        left = self.term.wait(lambda screen: "esc leave" in screen or "reopened conv-" in screen)
        self.assertIn("esc leave", left)

    def test_on_subscriptions_a_click_on_keep_opens_nothing(self):
        before = self.removing({"COLORTERM": "truecolor"})
        keep = next(n for n, line in enumerate(before) if "✓ Keep" in plain(line))
        self.click_while_fading(ASKED, plain(before[keep]).index("✓") + 1, keep + 1)
        self.at(GONE)
        self.term.wait(lambda screen: "+ add a subscription" in screen or "⏎ add" in screen)
        self.at(GONE + 1.0)             # past the Subscriptions page's rise back up
        shown = self.term.wait(lambda screen: self.gone(screen)
                               or "add a subscription" in title(screen))
        self.assertEqual(title(shown), PAGE)
        self.term.keys("Up")            # read after that click, had it been kept
        after = self.term.wait(lambda screen: title(screen) != PAGE
                               or row_at(screen, "Claude", "›") is not None)
        self.assertEqual(title(after), PAGE)


if __name__ == "__main__":
    unittest.main(verbosity=2)
