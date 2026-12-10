"""On a wide `config · your runs` each row with a likely range draws it after its numbers as a
bar from 0 to 100%, aligned across the three tables: a dot at the rate, the cells of the range
bright (`text`) and the rest dim (`border`, as a meter's bar is drawn); a row of 40 tasks, 20 live
has a longer bright part than one of 400, 200 live, and a row with no range draws none.  On a
narrower terminal too short for every column and the bar, the bar drops first and every row keeps
its numbers, the first line and the note staying as they are.
Black-box: `AK_BIN` in a terminal in every colour over tests/test_key_your_runs_likely_range.py's
TEAMS, with a dead proxy; fails against /bin/false."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import ink, plain, settled
from fixtures.akterm import SERVER, Terminal
from test_key_models_own_tables import NOVA, WENT_LIVE, home_of
from test_key_your_runs_highlight import COLOURED
from test_key_your_runs_likely_range import TEAMS

BAR_GLYPHS = frozenset("━•─")


def fg(shown):
    """The foreground colour of a cell's look (ignoring bold and background)."""
    return next((part for part in ink(shown) if part.startswith("38;")), None)


def bar_of(line, name):
    """`(column, cells)` of the bar token immediately after `name`'s `went live` range on `line`
    (a row of `looks`), or None where that token holds no bar glyph."""
    text = plain(line).rstrip()
    after = text.index(name) + len(name)
    parts = text[after:].split()
    if len(parts) < 4 or not set(parts[3]) <= BAR_GLYPHS:
        return None
    start = text.index(parts[3], after)
    return start, line[start:start + len(parts[3])]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class YourRunsRangeBar(unittest.TestCase):
    def open_your_runs(self, teams, size):
        home = home_of(teams)
        self.addCleanup(home.close)
        term = Terminal(home, size=size, env=COLOURED)
        self.addCleanup(home.tmux, "respawn-pane", "-k", "-t", term.pane, "sleep 86400",
                        server=SERVER)
        term.wait("esc leave")
        term.keys("c")
        term.wait("Your runs")
        term.keys(*["Down"] * 20, "Enter")
        return term

    def test_wide_terminal_draws_range_bars_and_narrow_drops_them_keeping_numbers(self):
        term = self.open_your_runs(TEAMS, (120, 40))
        wide = settled(term, lambda s: "esc back" in s and "REVIEWER" in s and "•" in s)
        wide_text = [plain(line).rstrip() for line in wide]

        def row(screen_lines, name):
            return next(line for line in screen_lines if plain(line)[2:].startswith(f"{name} "))

        def fields(screen_lines, name):
            text = plain(row(screen_lines, name)).rstrip()
            return text[2 + len(name):].split()

        # The first line and the note stay as they are
        self.assertTrue(any(line.startswith("Your team now: 20 of 40 tasks went live,")
                            for line in wide_text), wide_text)
        self.assertTrue(any(WENT_LIVE in line for line in wide_text), wide_text)

        # The frame's rule carries `border` (dim), and a row's numbers carry `text` (bright)
        dim_fg = fg(wide[1][0][1])
        bolt_row = row(wide, "Bolt 3 max")
        bright_fg = fg(bolt_row[plain(bolt_row).index("50%")][1])
        self.assertIsNotNone(dim_fg)
        self.assertIsNotNone(bright_fg)
        self.assertNotEqual(dim_fg, bright_fg)

        # All four rows with a range keep their numbers and carry aligned bars from 0 to 100%
        expected = {f"{NOVA} high": ["40", "50%", "35–65"],
                    "Bolt 3 max": ["40", "50%", "35–65"],
                    "gale high": ["400", "50%", "45–55"],
                    "Crux 2[ medium": ["40", "50%", "35–65"]}
        columns, bright_lengths = set(), {}
        for name, numbers in expected.items():
            self.assertEqual(fields(wide, name)[:3], numbers, name)
            found = bar_of(row(wide, name), name)
            self.assertIsNotNone(found, f"{name} drew no bar: {plain(row(wide, name))!r}")
            col, cells = found
            columns.add(col)
            glyphs = "".join(ch for ch, _ in cells)
            self.assertEqual(glyphs.count("•"), 1, (name, glyphs))
            self.assertEqual(glyphs.index("•"), len(glyphs) // 2, (name, glyphs))
            for ch, shown in cells:
                self.assertEqual(fg(shown), bright_fg if ch in "━•" else dim_fg, (name, ch, shown))
            bright_lengths[name] = sum(1 for _, shown in cells if fg(shown) == bright_fg)
        self.assertEqual(len(columns), 1, f"bars not aligned across tables: {columns}")
        # 20 of 40 (35–65) has a strictly longer bright part than 200 of 400 (45–55)
        self.assertGreater(bright_lengths["Bolt 3 max"], bright_lengths["gale high"],
                           bright_lengths)
        # A row with no range draws no bar
        self.assertEqual(fields(wide, "echo medium"), ["0"])

        # Narrower than every column plus the bar: the bar drops first, keeping every number
        term.resize(100, 40)
        narrow = settled(term, lambda s: "esc back" in s and "REVIEWER" in s and "•" not in s)
        for name, numbers in expected.items():
            self.assertEqual(fields(narrow, name)[:3], numbers, name)
            self.assertIsNone(bar_of(row(narrow, name), name), plain(row(narrow, name)))
            self.assertFalse(set(plain(row(narrow, name))) & BAR_GLYPHS, plain(row(narrow, name)))
        self.assertEqual(fields(narrow, "echo medium"), ["0"])

    def test_a_table_with_no_ranges_does_not_suppress_bars_that_fit(self):
        # Seatless runs give builders and reviewers ranges while ORCHESTRATOR has 0 tasks:
        # at 104 cells ORCHESTRATOR fits without a bar column and BUILDER/REVIEWER fit with bars
        teams = [("seatless", 40, 20, {"orchestrator": None, "orchestrator_effort": None})]
        term = self.open_your_runs(teams, (104, 40))
        shown = settled(term, lambda s: "esc back" in s and "REVIEWER" in s and "•" in s)
        bolt = next(line for line in shown if plain(line)[2:].startswith("Bolt 3 max "))
        crux = next(line for line in shown if plain(line)[2:].startswith("Crux 2[ medium "))
        nova = next(line for line in shown if plain(line)[2:].startswith(f"{NOVA} high "))
        self.assertIsNotNone(bar_of(bolt, "Bolt 3 max"), plain(bolt))
        self.assertIsNotNone(bar_of(crux, "Crux 2[ medium"), plain(crux))
        self.assertEqual(bar_of(bolt, "Bolt 3 max")[0], bar_of(crux, "Crux 2[ medium")[0])
        self.assertTrue(plain(nova).rstrip().endswith(" 0"), plain(nova))


if __name__ == "__main__":
    unittest.main()
