"""On Subscriptions the pointer lights nothing a click ignores.  The owner, 10 Nov 2026, of a meter
lit under the pointer: "when hovering here, it looks and feels like you can press it, but you
cant"; docs/cli-design.md, Keys: "The pointer lights what a click acts on".  A click on the start
of a subscription's week acts on nothing, and the pointer there does what
it does past it: with the keys on a subscription's `remove`, for that subscription and
for another, the screen with the pointer on its week is the one with it past its week, colours
and all, no cell of the row on the selection -- `remove` still lit on the first, the
highlight moved onto the second -- and a click on the week changes nothing on the screen or in
config.toml.

Black-box: the program AK_BIN names, over the home and screens of
tests/test_key_no_name_has_a_colour.py: the pointer brought each time from the blank line over the
key line, which puts out the keys' highlight, so the highlight back is the pointer's move
answered; the screen a click leaves taken once it rests, the pointer still on the week, and
config.toml read after each click.  Fails where the pointer lights a subscription's week on its
page.
"""

import re
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.aklooks import plain
from test_key_no_name_has_a_colour import LIT, PAGE, Screens, row, row_end

CLOCK = re.compile(r"\d\d:\d\d")        # the header's clock, telling the minute


def unclocked(lines):
    """`lines` with the digits of the header's clock blanked, every look kept."""
    told = {at for found in CLOCK.finditer(plain(lines[0])) for at in range(*found.span())}
    return [[(" " if at in told else char, look) for at, (char, look) in enumerate(lines[0])],
            *lines[1:]]


class SubscriptionsLightOnlyWhatAClickActsOn(Screens):
    def assert_same(self, now, was):
        """`now` is `was`, every cell and its look, the header's clock aside."""
        self.assertEqual(len(now), len(was))
        for line, then in zip(unclocked(now), unclocked(was)):
            self.assertEqual(line, then, f"{plain(line)!r}, colours and all, was {plain(then)!r}")

    def test_the_pointer_on_a_week_draws_what_it_draws_past_it(self):
        for label in PAGE:
            with self.subTest(label):
                self.assert_same(self.screens[f"page week {label}"],
                                 self.screens[f"page past {label}"])

    def test_no_cell_of_the_row_is_on_the_selection(self):
        for label in PAGE:
            with self.subTest(label):
                lines = self.screens[f"page week {label}"]
                end, at = row_end(self.screens["page away"], label)
                line = lines[at - 1][:end]
                self.assertEqual([column for column, (_, shown) in enumerate(line)
                                  if LIT in shown], [], plain(line))

    def test_the_act_the_keys_are_on_stays_lit(self):
        lines = self.screens[f"page week {PAGE[0]}"]
        act = lines[row(lines, lambda line: " remove" in line)]
        self.assertTrue([column for column, (_, shown) in enumerate(act) if LIT in shown],
                        plain(act))

    def test_a_click_on_the_week_changes_nothing(self):
        for label in PAGE:
            with self.subTest(label):
                self.assert_same(self.screens[f"page clicked {label}"],
                                 self.screens[f"page week {label}"])
                self.assertEqual(self.saved[label], self.saved["keyed"])


if __name__ == "__main__":
    unittest.main()
