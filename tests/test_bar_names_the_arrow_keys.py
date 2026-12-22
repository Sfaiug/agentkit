"""A seat's bar names the arrow keys before Ctrl-b m only where the rest of line two fits whole, in
words on a client without UTF-8, and the write that names them binds them."""

import unittest

import test_bar_line_two as line_two
from agentkit import orch


class ArrowKeys(line_two.LineTwo):
    def test_c_both_keys_are_named_only_where_the_rest_fits_whole_beside_them(self):
        self.dress([(0, "moving"), (1, "moving")])
        rest = f"  {line_two.TWO}   {line_two.CREW} "        # and the space before the keys
        menu = "Ctrl-b m  menu"
        for utf8, arrows in ((True, "↑↓"), (False, "up/down")):
            both = f"Ctrl-b {arrows}  sessions   {menu}"
            room = len(rest + both) + 2     # a second space before them, and one at the edge
            self.assertEqual((self.line(room, utf8), self.line(room - 1, utf8)),
                             (rest + both, rest + menu))
        for key in ("Up", "Down"):      # on a server that loaded no config of ak's
            self.assertIn("seat-switch", orch.tmux_out("list-keys", "-T", "prefix", key)[1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
