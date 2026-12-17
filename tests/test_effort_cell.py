"""The closed cell `c` draws for one model's role (effort_row.cell), the one answer its drawing
and a click on it read.  One effort, a single mark or else the role's scalar, is its word after
its level, a cell for each effort the model offers, full up to it; several are their words in
marked order with no level.  Where the words do not fit their room, counted in terminal cells,
they are their count with no level.  Words are drawn as the checklist draws them, so without
UTF-8 every character is ASCII and no two words alike.  Pure drawing: no model, no file.
"""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import effort_row, terminal

LEVELS = ["low", "medium", "high", "xhigh"]


def closed(chosen, fallback="low", room=40, utf8=True, offered=LEVELS):
    with patch.object(terminal, "utf8", return_value=utf8), \
            patch.object(terminal, "colour_depth", return_value=0):
        return effort_row.cell(offered, chosen, fallback, room)


class EffortCell(unittest.TestCase):
    def test_one_effort_is_its_word_after_its_level(self):
        # a single mark, not the role's other scalar
        self.assertEqual(closed(["high"], "low"), ("high", ["━", "━", "━", "─"]))
        self.assertEqual(closed(["high"], "low", utf8=False), ("high", ["=", "=", "=", "-"]))
        for unmarked in ([], None):
            self.assertEqual(closed(unmarked, "medium"), ("medium", ["━", "━", "─", "─"]))
        # a held effort no longer offered fills nothing, and one offered alone is no level
        self.assertEqual(closed(["minimal"]), ("minimal", ["─", "─", "─", "─"]))
        self.assertEqual(closed(["high"], offered=["high"]), ("high", []))

    def test_several_are_their_words_in_marked_order_with_no_level(self):
        offered, chosen = list(LEVELS), ["xhigh", "high"]
        self.assertEqual(closed(chosen, offered=offered), ("xhigh + high", []))
        self.assertEqual((offered, chosen), (LEVELS, ["xhigh", "high"]))
        self.assertEqual(closed(["high", "minimal"]), ("high + minimal", []))
        # two words a plain terminal could draw alike stay apart, and ASCII
        self.assertEqual(closed(["低", r"\u4f4e"], utf8=False), (r"\u4f4e + \x5cu4f4e", []))

    def test_words_one_cell_short_of_their_room_are_their_count(self):
        wide = ["low", "星"]
        for utf8, offered, chosen, text, level, count in (
                (True, LEVELS, ["high"], "high", ["━", "━", "━", "─"], "1 effort"),
                (False, LEVELS, ["high"], "high", ["=", "=", "=", "-"], "1 effort"),
                (True, wide, ["星"], "星", ["━", "━"], "1 effort"),
                (False, wide, ["星"], r"\u661f", ["=", "="], "1 effort"),
                (True, wide, ["low", "星"], "low + 星", [], "2 efforts"),
                (False, wide, ["low", "星"], r"low + \u661f", [], "2 efforts"),
                (True, LEVELS, ["low", "high", "xhigh"], "low + high + xhigh", [], "3 efforts")):
            with self.subTest(utf8=utf8, chosen=chosen):
                room = terminal.cells(text)
                self.assertEqual(closed(chosen, room=room, utf8=utf8, offered=offered),
                                 (text, level))
                self.assertEqual(closed(chosen, room=room - 1, utf8=utf8, offered=offered),
                                 (count, []))
        # the role's scalar unmarked is one effort too
        self.assertEqual(closed([], "medium", room=5), ("1 effort", []))


if __name__ == "__main__":
    unittest.main()
