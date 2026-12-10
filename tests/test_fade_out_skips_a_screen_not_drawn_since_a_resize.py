"""Rows fade out (`menu.fade_out`) only on a screen drawn since the terminal last changed under
it: a resize or a return from ^Z read, or the terminal given and taken again, leaves it showing
something else, over which a fade would paint the departed row's text alone; a draw held back
for the pointer leaves it showing the one before, whose rows a fade would paint over with text
never drawn.  Until a draw follows, a fade writes nothing and returns at once, its row landing
with that draw.

In-process: a `terminal.Keyboard` taken on a pty, its own signal pipe, what the fade writes held.
"""

import io
import os
from pathlib import Path
import pty
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import menu, motion, terminal  # noqa: E402

ROWS = ["  theta", "  beta"]


class FadeOutSkipsAScreenNotDrawnSinceAResize(unittest.TestCase):
    def setUp(self):
        self.master, slave = pty.openpty()
        self.addCleanup(os.close, self.master)
        keys, screen = os.fdopen(slave, "r"), os.fdopen(os.dup(slave), "w")
        self.addCleanup(keys.close)
        self.addCleanup(screen.close)
        self.out, self.now = io.StringIO(), 0.0
        with patch.object(sys, "stdin", keys), patch.object(sys, "stdout", screen), \
                patch.dict(os.environ, {"TERM": "xterm-256color"}):
            self.keyboard = terminal.Keyboard()
        self.addCleanup(self.keyboard.close)
        for target, name, value in (
                (sys, "stdin", keys), (sys, "stdout", self.out),
                (terminal, "colour_depth", lambda: 24), (terminal, "width", lambda: 40),
                (terminal, "height", lambda: 10), (motion, "moment", lambda: self.now)):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.assertTrue(self.keyboard.take())
        terminal.show(ROWS, {})

    def fade(self):
        """What fading theta's row out writes, its clock moved half the fade at each frame."""
        over = terminal.over

        def frame(*args):
            over(*args)
            self.now += motion.LEAVES / 2
        self.out.seek(0)
        self.out.truncate()
        with patch.object(terminal, "over", frame):
            menu.fade_out(motion.Clock(), [1])
        return self.out.getvalue()

    def assert_fades_only_once_drawn(self):
        self.assertEqual(self.fade(), "")
        terminal.show(ROWS, {})
        self.assertIn("\033[1;1H\033[K", self.fade())     # its last frame: the row gone

    def test_a_resize_read_with_no_draw_since(self):
        os.write(self.keyboard.again[1], b".")             # as a resize, or a return from ^Z
        self.assertIsNone(terminal.read_key(0))
        self.assert_fades_only_once_drawn()

    def test_the_terminal_given_and_taken_again_with_no_draw_since(self):
        self.keyboard.give()
        self.assertTrue(self.keyboard.take())
        self.assert_fades_only_once_drawn()

    def test_a_draw_held_back_for_the_pointer(self):
        terminal.show(ROWS, {1: ("theta", [(3, 7, None)])})
        terminal._point(terminal.Key("point", col=4, row=1))
        terminal.show(["  phantom", "  beta"], {1: ("theta", [(1, 0, None)])})  # off the pointer
        self.assert_fades_only_once_drawn()


if __name__ == "__main__":
    unittest.main()
