"""On `config · your runs` each row says the share of its tasks that merged, in whole percents,
and where the page has room draws it as a bar of ten cells, half a cell a half one, aligned across
the three tables: its part in the colour of the row's mark, so a model in use stands out, the rest
in the frame's (`border`); a row that says no share draws none.  On a narrower terminal a role's
own columns go first, then the bars, and every row keeps its tasks and its share.
Black-box: `AK_BIN` in a terminal in every colour over TEAMS, with a dead proxy; fails against
/bin/false."""

import re
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import ink, plain, settled
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import NOVA, home_of
from test_key_your_runs_highlight import COLOURED

# The team now (nova orchestrating, bolt building, crux reviewing) 40 tasks, 20 live; gale
# building 400 under crux, 100 live; and echo reviewing 20 of gale's, so under the builder in
# use none: its row counts those and says they were with others
TEAMS = [("now", 40, 20, {}), ("gale", 400, 100, {"executor": "gale", "executor_effort": "high"}),
         ("echo", 20, 10, {"reviewer": "echo", "executor": "gale", "executor_effort": "high"})]
HALF, QUARTER = "━━━━━─────", "━━╸───────"
BAR_GLYPHS = frozenset("━╸─")


def fg(shown):
    """The foreground colour of a cell's look (ignoring bold and background)."""
    return next((part for part in ink(shown) if part.startswith("38;")), None)


def row(shown, name):
    """`name`'s row of `shown` (`looks`), and the words after its name but its bar."""
    for line in shown:
        words = plain(line).replace("›", " ", 1).split()
        if " ".join(words[1:]).startswith(f"{name} "):
            return line, [word for word in words[1 + len(name.split()):]
                          if not set(word) <= BAR_GLYPHS]


def bar_of(line):
    """`(column, cells)` of the bar on `line` (a row of `looks`), or None where it draws none."""
    drawn = re.search("[━╸─]+", plain(line))
    return drawn and (drawn.start(), line[drawn.start():drawn.end()])


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsMergedBar(unittest.TestCase):
    def open_your_runs(self, teams, size):
        home = home_of(teams)
        self.addCleanup(home.close)
        term = Terminal(home, size=size, env=COLOURED)
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.open("Your runs")
        return term

    def test_a_wide_page_draws_each_share_s_bar_or_says_with_others_and_a_narrow_one_the_numbers(self):
        term = self.open_your_runs(TEAMS, (120, 40))
        wide = settled(term, lambda s: "esc back" in s and "━" in s)
        self.assertTrue(any(plain(line).startswith("  Your team   40 tasks    50% merged")
                            for line in wide), [plain(line) for line in wide])
        frame, expected = fg(wide[1][0][1]), {
            f"{NOVA} high": (["40", "50%"], HALF), "Bolt 3 max": (["40", "50%"], HALF),
            "gale high": (["400", "25%"], QUARTER), "Crux 2[ medium": (["40", "50%"], HALF)}
        columns, inks = set(), {}
        for name, (numbers, bar) in expected.items():
            line, said = row(wide, name)
            self.assertEqual(said[:2], numbers, name)
            column, cells = bar_of(line)
            columns.add(column)
            self.assertEqual("".join(ch for ch, _ in cells), bar, name)
            inks[name] = fg(next(shown for ch, shown in line if ch in "●○■□"))
            self.assertEqual([fg(shown) for _, shown in cells],
                             [frame if ch == "─" else inks[name] for ch in bar], name)
        self.assertEqual(len(columns), 1, f"bars not aligned across tables: {columns}")
        # one colour for the three in use, another for gale, neither the frame's
        self.assertEqual(len({*inks.values(), frame, None}), 4, (inks, frame))
        self.assertEqual({name for name in inks if inks[name] == inks["gale high"]}, {"gale high"})
        # what another builder's tasks gave says so in the bar's place
        line, said = row(wide, "echo medium")
        self.assertEqual((said[:4], bar_of(line)), (["20", "with", "others", "50%"], None))

        # Narrower than the bars beside what every row has: they go, the numbers stay
        term.resize(64, 40)
        narrow = settled(term, lambda s: "esc back" in s and "━" not in s)
        for name, (numbers, _) in expected.items():
            line, said = row(narrow, name)
            self.assertEqual((said[:2], bar_of(line)), (numbers, None), name)
        self.assertEqual(row(narrow, "echo medium")[1][:2], ["20", "50%"])

    def test_a_table_with_no_share_does_not_suppress_bars_that_fit(self):
        # runs launched by hand give builders and reviewers a share while the orchestrator has 0
        # tasks: at 108 cells its table fits without a bar and the others' with theirs
        seatless = {"orchestrator": None, "orchestrator_effort": None}
        teams = [("seatless", 40, 20, seatless),
                 ("echo", 20, 20, {**seatless, "reviewer": "echo", "executor": "gale",
                                   "executor_effort": "high"})]
        term = self.open_your_runs(teams, (108, 40))
        shown = settled(term, lambda s: "esc back" in s and "━" in s)
        bars = [bar_of(row(shown, name)[0]) for name in ("Bolt 3 max", "Crux 2[ medium")]
        self.assertEqual([plain(cells) for _, cells in bars], [HALF] * 2)
        self.assertEqual(bars[0][0], bars[1][0])
        self.assertEqual(row(shown, "echo medium")[1][:3], ["20", "others", "100%"])
        self.assertIn(f"› under 20 tasks {NOVA} high", [" ".join(plain(line).split()) for line in shown])


if __name__ == "__main__":
    unittest.main()
