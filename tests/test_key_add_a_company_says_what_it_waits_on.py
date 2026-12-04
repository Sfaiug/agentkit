"""`a` on the company list while its boards are read, with no company yet to list, says what it
waits on beside the spinner, as every wait does, and offers only `esc back`; once the boards land
it lists the companies and offers `⏎ add`, as it does one a lineup stored meanwhile lists, or,
with every company yours, still offers only `esc back`.  On a screen too short for the words it
keeps its title over none.  Esc while they are read goes back to the company list.
The owner, 24 Nov 2026: "Every wait shows the header rule's light".

Black-box: `AK_BIN` in a true-colour terminal on a held `AK_MOTION_CLOCK`, over the home and
boards of tests/test_key_models_company_list.py, the boards' read held at its write of the matrix
(`matrix.lock`) until the test lets it go.  Fails against /bin/false.
"""

import fcntl
import re
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.akboards import ENV, lines
from test_key_models_company_list import ADD_KEYS, ADDING, KEYS, TITLE, Opened

WAITS = re.compile(r"(?m)^  [▖▘▝▗] reading the benchmark scores$")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AddACompanySaysWhatItWaitsOn(Opened):
    def menu(self, width=100, env=ENV, **settings):
        """Opened's menu in true colour on a clock held at 1000 s, the boards' read held until
        `release`."""
        clock = self.home.root / "clock"
        clock.write_text("1000.0")
        lock = (self.home.path / ".agentkit/state/matrix.lock").open("a")
        self.addCleanup(lock.close)
        fcntl.flock(lock, fcntl.LOCK_EX)
        self.release = lock.close
        coloured = {k: v for k, v in env.items() if k != "NO_COLOR"}
        coloured.update(COLORTERM="truecolor", AK_MOTION_CLOCK=str(clock))
        return super().menu(width, env=coloured, **settings)

    def waiting(self, **settings):
        """`a` on the company list, none of its companies listed yet: the terminal, and its screen
        once it says what it waits on over `esc back`."""
        term, _ = self.open(last=ADDING, **settings)
        term.keys("a")
        said = WAITS.search(term.wait(WAITS.search))[0]
        return term, self.whole(term, said, last="  esc back")

    def test_a_says_what_it_waits_on_then_lists_the_companies(self):
        term, shown = self.waiting()
        self.assertTrue(shown[0].startswith(TITLE + " · add a company"), shown[0])
        self.assertNotIn("⏎ add", "\n".join(shown))
        self.release()
        shown = self.whole(term, last=ADD_KEYS)
        self.assertEqual(shown[2:4], ["› Dyne  2 models  Dyne Ultra 4", "  Bolt  1 model   Bolt 3"])

    def test_a_lineup_another_read_stores_meanwhile_is_listed(self):
        term, _ = self.open(last=ADDING)
        self.release()
        self.whole(term, last=KEYS)
        stored = self.home.path / ".agentkit/state/matrix.json"
        lineup = stored.read_text()         # what another read stores, while this menu's is held
        term, _ = self.waiting()
        part = stored.with_suffix(".part")
        part.write_text(lineup)
        part.replace(stored)
        term.keys("Right")                  # drawn again at once, not a tick on
        shown = self.whole(term, last=ADD_KEYS)
        self.assertEqual(shown[2:4], ["› Dyne  2 models  Dyne Ultra 4", "  Bolt  1 model   Bolt 3"])

    def test_once_they_land_with_every_company_yours_it_offers_only_esc(self):
        term, _ = self.waiting(companies=["Acme", "Crux", "Dyne", "Bolt"])
        self.release()
        term.wait(lambda screen: screen.startswith(TITLE + " · add a company")
                  and [line for line in lines(screen)[2:] if line] == ["  esc back"])

    def test_on_five_rows_it_keeps_its_title_over_no_words(self):
        term, _ = self.waiting()
        term.resize(100, 5)
        term.wait(lambda screen: screen.startswith(TITLE + " · add a company")
                  and [line for line in lines(screen)[2:] if line] == ["  esc back"])

    def test_esc_while_it_waits_goes_back_to_the_company_list(self):
        term, _ = self.waiting()
        term.keys("Escape")
        self.whole(term, "› + add a company", last=ADDING)


if __name__ == "__main__":
    unittest.main()
