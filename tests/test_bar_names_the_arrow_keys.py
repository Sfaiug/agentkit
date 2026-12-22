"""A seat's bar names the arrow keys before Ctrl-b m only where the rest of line two fits whole."""

import unittest

import test_bar_line_two as line_two


class ArrowKeys(line_two.LineTwo):
    def test_c_both_keys_are_named_only_where_the_rest_fits_whole_beside_them(self):
        self.dress([(0, "moving"), (1, "moving")])
        rest = f"  {line_two.TWO}   {line_two.CREW} "        # and the space before the keys
        both = "Ctrl-b ↑↓  sessions   Ctrl-b m  menu"
        room = len(rest + both) + 2         # a second space before them, and one at the edge
        self.assertEqual((self.line(room), self.line(room - 1)), (rest + both, rest + both[-14:]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
