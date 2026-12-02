"""On `config · your runs · new seats` ← and → step the highlighted row's model for that role
one effort down or up among the efforts it takes, stopping silently at either end: → on the
reviewer in use at medium of a model taking low, medium and high saves high for its reviews and
highlights its row at high, in use, the key line reading
`↑↓ move   ←→ effort   ␣ mark   ⏎ open   p models   esc back`; → again changes neither the page nor
config.toml's bytes.  Black-box: `AK_BIN` in a terminal in every colour over a history crux
reviewed in at medium, written as tests/test_key_models_own_tables.py writes its own, with a
dead proxy, the highlight read as tests/test_key_your_runs_highlight.py reads it; fails against
/bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import HEADS as OWN_HEADS, NOTE_100, NOVA, home_of
from test_key_your_runs_highlight import COLOURED, rested
from test_key_your_runs_screen import KEYS, last_line
from test_key_your_runs_space_picks_an_orchestrator import HEADS
from test_key_your_runs_space_uses_a_rows_effort import NOW, crux, page

BEFORE = page(NOW, [crux("■", "medium", NOW)])
CRUX_HIGH = f"■ {'Crux 2[ high':<27}0"
AFTER = ["Your team now has no task yet", "",
         f"ORCHESTRATOR{' ' * 13}{OWN_HEADS['ORCHESTRATOR']}", f"● {NOVA} high      0", "",
         f"BUILDER{' ' * 18}{OWN_HEADS['BUILDER']}", f"■ Bolt 3 max{' ' * 17}0", "",
         HEADS[2], CRUX_HIGH, crux("□", "medium", NOW), "", *NOTE_100]


def stepped():
    """A Home over the team now's 24 tasks, crux taking low, medium and high."""
    home = home_of([("now", 24, 18, {})])
    fakes = fakeadapter.install(home, claude="pass", codex="pass")
    fakes["codex"].answer("models", "crux-2\tCrux 2\tlow medium high\n")
    fakes["codex"].manifest.write_text(fakes["codex"].manifest.read_text().replace(
        "[catalog]\n", '[catalog]\n"crux-2" = { efforts = ["low", "medium", "high"] }\n', 1))
    return home


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsEffortSteps(unittest.TestCase):
    def setUp(self):
        """`r your runs` on `c` over `stepped`'s home on 100 by 30 cells, the highlight on crux's
        row at medium."""
        self.home = stepped()
        self.addCleanup(self.home.close)
        self.term = Terminal(self.home, size=(100, 30), env=COLOURED)
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.wait("esc leave")
        self.term.keys("c")
        self.term.wait("r your runs")
        self.term.keys("r")
        self.assertEqual(last_line(rested(self.term, BEFORE[3:4], BEFORE)), KEYS)
        rested(self.term, BEFORE[9:10], BEFORE, "Down", "Down")

    def test_right_on_the_reviewer_saves_high_and_highlights_it_in_use(self):
        self.assertEqual(last_line(rested(self.term, [CRUX_HIGH], AFTER, "Right")), KEYS)
        written = akconfig.read(self.home)
        self.assertEqual(written["defaults"]["reviewers"], ["crux"])
        self.assertEqual({key: value for key, value in written["models"]["crux"].items()
                          if key.endswith("effort")}, {"effort": "medium", "review_effort": "high"})

    def test_right_again_at_the_top_end_changes_neither_page_nor_config(self):
        rested(self.term, [CRUX_HIGH], AFTER, "Right")
        written = (self.home.path / ".agentkit/config.toml").read_bytes()
        self.assertEqual(last_line(rested(self.term, [CRUX_HIGH], AFTER, "Right")), KEYS)
        # the pointer onto the header puts the highlight out while keeping anything → said under
        # the rows; Enter then brings it back where → left it, without moving it
        self.term.type("\x1b[<35;1;1M")
        self.assertEqual(last_line(rested(self.term, [], AFTER)), KEYS)
        self.assertEqual(last_line(rested(self.term, [CRUX_HIGH], AFTER, "Enter")), KEYS)
        self.assertEqual((self.home.path / ".agentkit/config.toml").read_bytes(), written)


if __name__ == "__main__":
    unittest.main()
