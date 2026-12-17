"""Every Limits table says `merged` as `your runs` does (tests/test_key_your_runs_range_bar.py):
the rate, then the range its true rate likely lies in, and where the screen has room for every
column and more, that range as a bar from 0 to 100% after it, its dot at the rate.  A width too
short drops the bar first, the rate and range staying, on every row however few its tasks.

The owner, 24 Nov 2026: "Ideally this is all combined, and also visualized, so the best option on
the limits can be chosen."  Black-box on tests/test_key_limits_rounds_table.py's tasks, judged by
the screen without colour; it fails against `/bin/false`.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from test_key_limits_rounds_table import open_at

# each number of rounds (its ROWS): its tasks, its rate, its likely range, and its bar, 0 to 100%
# in tenths, the dot on the rate's nearest tenth and the range bright
SAID = {"1": ("20", "80%", "58–92", "──────━━•━─"), "2": ("20", "50%", "30–70", "───━━•━━───"),
        "3": ("20", "0%", "0–16", "•━━────────"), "4": ("20", "25%", "11–47", "─━•━━━─────"),
        "5": ("5", "0%", "0–43", "•━━━━──────")}
GLYPHS = frozenset("━•─")


def rows(screen):
    """{rounds: the words after it} of the table under `Review rounds` on `screen`."""
    lines = [line.split() for line in screen.split("\n")]
    at = next((at for at, words in enumerate(lines)
               if words[:3] == ["rounds", "tasks", "merged"]), len(lines))
    return {words[0]: words[1:] for words in lines[at + 1:at + 6] if words}


def shows(barred):
    """A test of the screen: each row its tasks, rate and range, then its bar where `barred`,
    else no bar glyph."""
    def test(screen):
        shown = rows(screen)
        return all(
            shown.get(label, [])[:3] == [tasks, rate, likely]
            and (shown[label][3] == bar if barred else not GLYPHS & set("".join(shown[label])))
            for label, (tasks, rate, likely, bar) in SAID.items())
    return test


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class MergeRange(unittest.TestCase):
    def test_a_wide_terminal_draws_each_rows_range_as_a_bar(self):
        open_at(self, 0, size=(118, 40)).wait(shows(barred=True))

    def test_a_narrower_one_drops_the_bar_and_keeps_rate_and_range(self):
        # 117 cells fit every column, not the bar beside them (118)
        open_at(self, 0, size=(117, 40)).wait(shows(barred=False))


if __name__ == "__main__":
    unittest.main()
