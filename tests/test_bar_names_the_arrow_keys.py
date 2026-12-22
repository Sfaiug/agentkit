"""A seat's bar names the arrow keys before Ctrl-b m only once its server has them, and only where
the rest of line two fits whole; a client without UTF-8 reads them as words."""

import unittest

import test_bar_line_two as line_two
from agentkit import orch


class ArrowKeys(line_two.LineTwo):
    def test_c_both_keys_are_named_only_where_the_rest_fits_whole_beside_them(self):
        self.dress([(0, "moving"), (1, "moving")])
        rest = f"  {line_two.TWO}   {line_two.CREW} "        # and the space before the keys
        menu = "Ctrl-b m  menu"
        self.assertEqual(self.line(200), rest + menu)       # a server without the bindings
        orch.set_hook_options()
        for utf8, arrows in ((True, "↑↓"), (False, "up/down")):
            both = f"Ctrl-b {arrows}  sessions   {menu}"
            room = len(rest + both) + 2     # a second space before them, and one at the edge
            self.assertEqual((self.line(room, utf8), self.line(room - 1, utf8)),
                             (rest + both, rest + menu))


if __name__ == "__main__":
    unittest.main(verbosity=2)
