"""The row the owner points at on the main screen ends in its seat's `first` option: the arrows and
Space or Enter, or a click, turn it, its seat left closed and nothing else moved."""

import json
import unittest
from unittest.mock import patch

import test_menu_keys as pty
from agentkit import menu, seat_options, terminal
from fixtures.sandbox import Sandbox
from test_hover import move
from test_open_line_only_while_pointed import row
from test_pages_turn import LEFT, RIGHT
from test_unsent_text_whole import seat

THERE = seat_options.ALONG.index("first")       # arrow presses from the row itself to the option


class FirstOption(unittest.TestCase):
    def open(self, names=("seat-01", "seat-02", "seat-03"), **how):
        self.menu = pty.Menu(self, names, saved=True, **how)
        return self.menu.frame()

    def lit(self, name, option, key):
        """The menu once `name`'s row is lit and says `option`, Enter's place saying `key`."""
        return self.menu.frame(lambda lines: key in lines[-1] and any(
            line.startswith("›") and name in line and option in line for line in lines))

    def record(self, name):
        state = self.menu.seats.parent / ".agentkit/state"
        return json.loads((state / f"session-{name}.json").read_text())

    def test_the_arrows_reach_it_and_space_and_enter_turn_it(self):
        self.assertNotIn("□", "".join(self.open()))     # at rest
        self.menu.send(pty.DOWN)
        self.lit("seat-02", "□ first", "move   ⏎ open   n new")
        self.menu.send(RIGHT * THERE)
        self.lit("seat-02", "□ first", "move   ␣ mark   n new")
        for key, option in ((b" ", "■ first"), (pty.ENTER, "□ first")):
            self.menu.send(key)
            self.lit("seat-02", option, "␣ mark")
            self.assertEqual("seat_first" in self.record("seat-02"), option == "■ first")
        self.menu.send(LEFT * THERE)
        self.lit("seat-02", "□ first", "⏎ open")
        self.assertNotIn("<opened", self.menu.text())
        self.menu.send(pty.ENTER)
        self.menu.saw("<opened seat-02>")

    def test_a_click_on_it_turns_it_and_one_elsewhere_on_the_row_opens_the_seat(self):
        number = row(self.open(), "seat-02")
        first = self.menu.highlighted(self.menu.after_key(move(10, number))).index("□") + 1
        self.menu.send(move(first, number))
        self.lit("seat-02", "□ first", "␣ mark")
        self.menu.click(first, number)
        self.lit("seat-02", "■ first", "␣ mark")
        self.assertIn("seat_first", self.record("seat-02"))
        self.assertNotIn("<opened", self.menu.text())
        self.menu.click(30, number)
        self.menu.saw("<opened seat-02>")

    def test_of_more_pages_than_one_the_options_come_first_once_the_row_is_pointed_at(self):
        self.open([f"seat-{n:02}" for n in range(30)], rows=14)
        self.menu.send(RIGHT)               # at rest: the next page
        lines = self.menu.frame(lambda lines: "seat-00" not in "".join(lines))
        self.assertNotIn("first", "".join(lines))
        name = self.menu.highlighted(lines).split()[2]
        self.menu.send(pty.DOWN + b"k" + RIGHT * THERE)
        self.lit(name, "□ first", "␣ mark")
        self.menu.send(RIGHT * (len(seat_options.OPTIONS) + 1 - THERE))
        self.menu.frame(lambda lines: name not in "".join(lines) and "⏎ open" in lines[-1])

    def test_lit_on_a_seat_that_goes_it_is_lit_on_no_other(self):
        self.open(tick=0.2)
        self.menu.send(pty.DOWN + RIGHT * THERE)
        self.lit("seat-02", "□ first", "␣ mark")
        self.menu.set_seats(["seat-01", "seat-03"])
        self.lit("seat-01", "□ first", "⏎ open")
        self.menu.send(RIGHT * THERE + b"n")    # nor on the way back from what a key opens
        self.menu.frame(pty.born_row, tip="tab models")
        self.menu.send(pty.ESC)
        self.lit("seat-01", "□ first", "⏎ open")

    def test_a_press_that_cannot_be_written_says_why_and_marks_nothing(self):
        self.open()
        state = self.menu.seats.parent / ".agentkit/state"
        (state / "session-seat-02.tmp").mkdir()       # in the way of the new record
        (state / "session-seat-03.json").unlink()
        for name, why in ("seat-02", "Is a directory"), ("seat-03", "has no record"):
            self.menu.send(pty.DOWN + RIGHT * THERE + b" ")
            self.menu.saw(why)
            self.menu.send(pty.ESC)
            self.lit(name, "□ first", "␣ mark")


class Drawn(Sandbox):
    def row(self, width, pointing=True, utf8=True):
        """The screen row the one seat's progress line is on, drawn `width` columns wide."""
        info = dict(seat(1, "acme-api", "working"), bar=(3, 8), first=False)
        with patch.object(terminal, "written"), \
                patch.object(terminal, "utf8", return_value=utf8), \
                patch.object(terminal, "width", return_value=width), \
                patch.object(terminal, "height", return_value=30):
            groups = [{"name": "acme", "checkout": None, "seats": [info]}], [info], 0, 0
            menu.draw(self.cfg, [], drawn={}, look=False, cursor="acme-api", groups=groups,
                      pointing=pointing)
            return next(line for line in (terminal.plain(line, spaced=True)
                                          for line in terminal.on_screen()) if "3 of 8" in line)

    def test_it_stands_at_the_right_edge_and_takes_its_room_from_the_progress_line_alone(self):
        for width in (146, 100, 80, 50, 40):
            rest, lit = self.row(width, pointing=False), self.row(width)
            self.assertEqual(terminal.cells(lit), min(width, 120))
            self.assertEqual(lit.index("━"), rest.index("━"))
            said, now = ([part for part in line.split() if part[0] not in "━─"]
                         for line in (rest, lit))
            self.assertEqual(now, [*said, "□", "first"])
        self.assertTrue(self.row(120).startswith(self.row(120, pointing=False).rstrip()))
        self.assertTrue(self.row(80, utf8=False).endswith("- first "))


if __name__ == "__main__":
    unittest.main()
