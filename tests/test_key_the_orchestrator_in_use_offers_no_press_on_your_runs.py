"""On `config · your runs`, the orchestrator row drawn in use lights nothing under the pointer,
and with the keys on that row the key line names no Space.

The owner, 10 Nov 2026: "when hoverign here, it looks and feels like you can press it, but you
cant."  And 28 Nov 2026: "A press that changes nothing blinks nothing".  `docs/cli-design.md`:
"The pointer lights what a click acts on".

Black-box: `AK_BIN` in a terminal in every colour over `tests/test_key_your_runs_screen.py`'s
history, pointer moves and clicks typed as `tests/test_key_one_highlight.py` types them.
Fails on main and against `/bin/false`.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import looks, plain
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import NOVA, home_of
from test_key_one_highlight import BLACK, SELECTION, click, grounds, lit_rows, point
from test_key_the_pointer_lights_nothing_a_click_ignores import unclocked
from test_key_your_runs_highlight import COLOURED, read
from test_key_your_runs_screen import KEYS, ORCH_KEYS, TEAMS, last_line


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class TheOrchestratorInUseOffersNoPressOnYourRuns(unittest.TestCase):
    def setUp(self):
        self.home = home_of(TEAMS)
        self.addCleanup(self.home.close)
        self.config = self.home.path / ".agentkit/config.toml"

    def open_your_runs(self):
        """New seats' `config · your runs`, drawn in every colour on 100 by 30 cells."""
        term = Terminal(self.home, size=(100, 30), env=COLOURED)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait("Your runs")
        term.keys(*["Down"] * 20, "Enter")
        return term

    def calm(self, term, ready):
        """The screen's cell looks once `ready(shown)` holds at rest with no fade mid-frame."""
        seen = []

        def settled(_):
            shown = looks(term.screen(colours=True, blank=True))
            if not (grounds(shown) <= {BLACK, SELECTION} and ready(shown)):
                seen.clear()
                return False
            seen.append(shown)
            return len(seen) >= 2 and seen[-1] == seen[-2]
        term.wait(settled)
        return seen[-1]

    def row_of(self, shown, text):
        """(column, row), from 1, where `text` starts in `shown`."""
        for row, line in enumerate(shown, 1):
            at = plain(line).find(text)
            if at != -1:
                return at + 1, row
        self.fail(f"{text!r} not in screen:\n" + "\n".join(plain(line) for line in shown))

    def tail(self, shown):
        return last_line([plain(line).rstrip() for line in shown])

    def test_the_orchestrator_in_use_neither_lights_nor_offers_space(self):
        term = self.open_your_runs()
        written = self.config.read_bytes()
        # Opens on Nova high (●, the orchestrator in use): key line names no `␣`.
        first = self.calm(term, lambda s: self.tail(s) == ORCH_KEYS
                          and any("REVIEWER" in plain(line) for line in s))
        high_row = self.row_of(first, f"● {NOVA} high")[1]
        low_row = self.row_of(first, f"○ {NOVA} low")[1]
        other_rows = [
            low_row,
            self.row_of(first, "■ Bolt 3 max")[1],
            self.row_of(first, "□ gale high")[1],
            self.row_of(first, "■ Crux 2[ medium")[1],
            self.row_of(first, "□ echo medium")[1],
        ]
        keys_row = self.row_of(first, "esc back")[1]
        blank_row = keys_row - 1
        self.assertEqual(plain(first[blank_row - 1]).strip(), "")
        self.assertEqual(lit_rows(first), {high_row: list(range(1, 101))})
        self.assertNotIn("␣", plain(first[keys_row - 1]))

        # Keys move onto every other row: each names `␣ mark`.
        for row in other_rows:
            term.keys("Down")
            on_row = self.calm(term, lambda s, row=row: lit_rows(s) == {row: list(range(1, 101))})
            self.assertEqual(self.tail(on_row), KEYS)

        # Keys back up to Nova high (●): stops on it, drops `␣` again, Space changes nothing.
        term.keys(*["Up"] * len(other_rows))
        back = self.calm(term, lambda s: lit_rows(s) == {high_row: list(range(1, 101))})
        self.assertEqual(self.tail(back), ORCH_KEYS)
        self.assertNotIn("␣", plain(back[keys_row - 1]))

        # Pointer on another orchestrator row's mark (Nova low, ○): that row lights, as today.
        term.type(point(1, low_row))
        lit_low = self.calm(term, lambda s: lit_rows(s) == {low_row: list(range(1, 101))})
        self.assertEqual(self.tail(lit_low), KEYS)

        # Capture the blank-space reference screen from the same active highlight.
        term.type(point(1, blank_row))
        blank = self.calm(term, lambda s: not lit_rows(s))
        self.assertLessEqual(grounds(blank), {BLACK})

        # Pointer on the orchestrator mark in use (●): nothing lit, no highlight on any row.
        term.type(point(1, low_row))
        self.calm(term, lambda s: lit_rows(s) == {low_row: list(range(1, 101))})
        term.type(point(1, high_row))
        hovered = self.calm(term, lambda s: not lit_rows(s))
        self.assertEqual(unclocked(hovered), unclocked(blank))

        # Clicking it changes nothing; marking Nova low swaps which orchestrator offers no press.
        term.type(click(1, high_row))
        clicked = self.calm(term, lambda s: not lit_rows(s))
        self.assertEqual(unclocked(clicked), unclocked(blank))
        # First Space wakes highlight on Nova low without flipping; second Space marks it in use.
        term.keys("Space", "Space")
        low_now = self.calm(term, lambda s: f"● {NOVA} low" in plain(s[low_row - 1])
                            and lit_rows(s) == {low_row: list(range(1, 101))})
        self.assertEqual(self.tail(low_now), ORCH_KEYS)
        self.assertIn(f"○ {NOVA} high", plain(low_now[high_row - 1]))
        # Pointer on Nova high (now ○) lights it; pointer on Nova low (now ●) lights nothing.
        term.type(point(1, high_row))
        lit_high = self.calm(term, lambda s: lit_rows(s) == {high_row: list(range(1, 101))})
        self.assertEqual(self.tail(lit_high), KEYS)
        term.type(point(1, low_row))
        off_low = self.calm(term, lambda s: not lit_rows(s))
        self.assertEqual(lit_rows(off_low), {})
        self.assertLessEqual(grounds(off_low), {BLACK})
        self.assertEqual(read(term.screen(colours=True))[1], [])
        self.assertEqual(self.config.read_bytes(), written)


if __name__ == "__main__":
    unittest.main(verbosity=2)
