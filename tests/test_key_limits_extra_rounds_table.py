"""Extra rounds marks rows past the chosen limit, including every row when off."""

import unittest

from fixtures.akbin import REAL_TMUX
from test_key_limits_arrow_steps import KEY_LINE
from test_key_limits_page import EXTRA_HEADING, NAMES, TASK_NOTE, flat
from test_key_limits_rounds_table import TABLE, open_at, over


def rows(screen):
    """The table's cells once its note and key line follow, ignoring column widths."""
    _, _, body = screen.partition(f"{EXTRA_HEADING} · last 30 days")
    shown = [line.split() for line in body.splitlines() if line.strip()]
    return shown[:-2] if shown[-2:] == [TASK_NOTE.split(), KEY_LINE.split()] else []


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ExtraRoundsTable(unittest.TestCase):
    def opened(self, review_rounds):
        term = open_at(self, review_rounds, size=(117, 40))
        term.keys("j", "j", "j")
        term.wait(f"› {NAMES[3]}")
        return term

    def test_only_rounds_four_and_five_show_as_one_and_two(self):
        term = self.opened(3)
        # 5 of the 25 tasks that took extra rounds merged in round 1: 20% by either row
        table = [TABLE[0], "1" + TABLE[4][1:].replace("36%", "20%"),
                 "2" + TABLE[5][1:].replace("36%", "20%")]
        for marked in ((2,), (1, 2)):
            term.keys("Left")  # from two extra rounds to one, then off
            want = [line.split() for line in over(table, *marked)]
            term.wait(lambda screen: rows(screen) == want)
        want = f"{EXTRA_HEADING} · none yet {TASK_NOTE} {flat(KEY_LINE)}"
        self.opened(0).wait(lambda screen: want in flat(screen))


if __name__ == "__main__":
    unittest.main()
