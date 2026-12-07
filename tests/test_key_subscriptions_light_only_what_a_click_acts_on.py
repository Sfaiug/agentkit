"""On Subscriptions the pointer lights nothing a click ignores.  The owner, 10 Nov 2026, of a meter
lit under the pointer: "when hovering here, it looks and feels like you can press it, but you
cant"; docs/cli-design.md, Keys: "The pointer lights what a click acts on".  A subscription is open
already on its own page, so a click on its meter acts on nothing, and the pointer there does what
it does past its share: with the keys on a subscription's `− remove`, for that subscription and
for another, the screen with the pointer on its meter is the one with it past its share, colours
and all, no cell of the meter's line on the selection -- `− remove` still lit on the first, the
highlight moved onto the second -- and a click on the meter changes nothing on the screen or in
config.toml.

Black-box: the program AK_BIN names, over the home of tests/test_key_no_name_has_a_colour.py and
read as it reads a screen, the pointer brought each time from the blank line over the key line,
which puts out the keys' highlight, so the highlight back is the pointer's move answered.  Fails
where the pointer lights a subscription's meter on its page.
"""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.aklooks import plain
from test_key_no_name_has_a_colour import LIT, POINT, Screens, cells, meter, row

LABELS = ("Gemini", "ChatGPT")      # the subscription the page opens on, the keys', and another
CLICK = "\x1b[<0;{0};{1}M\x1b[<0;{0};{1}m"     # pressed and let go at a column and line from 1


class SubscriptionsLightOnlyWhatAClickActsOn(Screens):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        saved = cls.config.read_bytes()
        cls.subscriptions()
        cls.term.keys("Right")              # onto Gemini's one act
        shown = cls.rest(lambda text: "⏎ remove" in text)
        # each subscription's screen with the pointer past its share, then on its meter, then
        # there again after a click on it: each from away, so it is the pointer's move answered
        cls.screens = {}
        for label in LABELS:
            away = cls.away("esc back", shown)
            # the line's last cell, under the rule's: past its share and the blanks its cell pads
            cls.term.type(POINT.format(column=len(plain(away[1])), row=cells(away, label)[0] + 1))
            cls.screens[label, "past"] = shown = cls.rest(lambda text: f"› {label} " in text)
            cls.screens[label, "meter"] = shown = cls.point(cls.away("esc back", shown), label,
                                                            f"› {label} ")
            cls.term.type(CLICK.format(*meter(shown, label)))
            cls.screens[label, "clicked"] = shown = cls.point(cls.away("esc back", shown), label,
                                                              f"› {label} ")
        cls.saved = saved, cls.config.read_bytes()

    def assert_same(self, now, was):
        """`now` is `was`, every cell and its look, but the header's, whose clock tells the
        minute."""
        self.assertEqual(len(now), len(was))
        for line, then in list(zip(now, was))[1:]:
            self.assertEqual(line, then, f"{plain(line)!r}, colours and all, was {plain(then)!r}")

    def test_the_pointer_on_a_meter_draws_what_it_draws_past_the_share(self):
        for label in LABELS:
            with self.subTest(label):
                self.assert_same(self.screens[label, "meter"], self.screens[label, "past"])

    def test_no_cell_of_the_meters_line_is_on_the_selection(self):
        for label in LABELS:
            with self.subTest(label):
                lines = self.screens[label, "meter"]
                line = lines[cells(lines, label)[0]]
                self.assertEqual([column for column, (_, shown) in enumerate(line)
                                  if LIT in shown], [], plain(line))

    def test_the_act_the_keys_are_on_stays_lit(self):
        lines = self.screens["Gemini", "meter"]
        act = lines[row(lines, lambda line: "− remove" in line)]
        self.assertTrue([column for column, (_, shown) in enumerate(act) if LIT in shown],
                        plain(act))

    def test_a_click_on_the_meter_changes_nothing(self):
        for label in LABELS:
            with self.subTest(label):
                self.assert_same(self.screens[label, "clicked"], self.screens[label, "meter"])
        self.assertEqual(*self.saved)


if __name__ == "__main__":
    unittest.main()
