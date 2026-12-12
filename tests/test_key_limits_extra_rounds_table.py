"""Extra rounds shows the Review rounds rows past the regular limit, numbered from one."""

import unittest

from fixtures.akbin import REAL_TMUX
from test_key_limits_page import EXTRA_HEADING, NAMES, flat
from test_key_limits_rounds_table import TABLE, open_at, over


def rows(screen):
    """The table's cells, ignoring column widths now that the widest usage is gone."""
    _, _, body = screen.partition(f"{EXTRA_HEADING} · last 30 days")
    return [line.split() for line in body.partition("↑↓ limit")[0].splitlines() if line.strip()]


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ExtraRoundsTable(unittest.TestCase):
    def opened(self, review_rounds):
        term = open_at(self, review_rounds)
        term.keys("j", "j", "j")
        term.wait(f"› {NAMES[3]}")
        return term

    def test_only_rounds_four_and_five_show_as_one_and_two(self):
        term = self.opened(3)
        table = [TABLE[0], "1" + TABLE[4][1:], "2" + TABLE[5][1:]]
        for marked in ((2,), (1, 2)):
            term.keys("Left")  # from two extra rounds to one, then off
            want = [line.split() for line in over(table, *marked)]
            term.wait(lambda screen: rows(screen) == want)
        self.opened(0).wait(lambda screen: f"{EXTRA_HEADING} · none yet ↑↓ limit" in flat(screen))


if __name__ == "__main__":
    unittest.main()
