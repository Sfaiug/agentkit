"""A resize queued alongside a key is drained when `terminal.read_key` reads the key: the key's
draw lays the screen out whole at the new size (`_UP` cleared), no stale wake stays queued after
it, and `written` clears `_ASKED` once that draw runs.  Before that draw, `menu.blink`,
`menu.fade_out`, `terminal.put_back`, and a nested `menu.moving` still see the resize.
"""

from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import select
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agentkit import menu, motion, terminal  # noqa: E402


class ResizeAlongsideKey(unittest.TestCase):
    def setUp(self):
        self.key_r, self.key_w = os.pipe()
        self.winch_r, self.winch_w = os.pipe()
        self.addCleanup(os.close, self.key_w)
        self.addCleanup(os.close, self.winch_r)
        self.addCleanup(os.close, self.winch_w)
        self.keyboard = os.fdopen(self.key_r, "r")
        self.addCleanup(self.keyboard.close)
        for target, name, value in (
                (sys, "stdin", self.keyboard),
                (terminal, "_TAKEN", SimpleNamespace(fd=self.key_r, again=(self.winch_r,))),
                (terminal, "_KEYED", b""), (terminal, "_NEXT", None), (terminal, "_HELD", None),
                (terminal, "_PRESSED", False), (terminal, "_ASKED", False),
                (terminal, "_UNSEEN", False), (terminal, "_AWAY", False),
                (terminal, "_POINTER", None), (terminal, "_SPOTS", {}),
                (terminal, "_UP", ["old"]), (terminal, "_UP_OF", ("probe", 1, "000000")),
                (terminal, "_WHOLE", 1e12),
                (terminal, "width", lambda: 101), (terminal, "height", lambda: 40)):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_key_and_resize_drains_wake_and_draws_whole(self):
        before = terminal._RESIZES
        os.write(self.key_w, b"x")
        os.write(self.winch_w, b"w")
        self.assertEqual(terminal.read_key(0), terminal.Key("char", "x"))
        self.assertEqual(terminal._RESIZES, before + 1)
        self.assertEqual(terminal._UP, [])
        self.assertTrue(terminal._ASKED)
        self.assertFalse(select.select([self.winch_r], [], [], 0)[0])
        out = io.StringIO()
        with redirect_stdout(out):
            terminal.written(["header", terminal.rule_line()], screen="probe")
        self.assertIn("\x1b[H", out.getvalue())
        self.assertIn("─" * 101, out.getvalue())
        self.assertFalse(terminal._ASKED)

    def test_non_key_input_alongside_resize_returns_none_without_blocking(self):
        before = terminal._RESIZES
        os.write(self.key_w, b"\x1b[<0;5;1M")       # button down alone is no key
        os.write(self.winch_w, b"w")
        self.assertIsNone(terminal.read_key(5))
        self.assertEqual(terminal._RESIZES, before + 1)
        self.assertTrue(terminal._ASKED)
        self.assertFalse(select.select([self.winch_r], [], [], 0)[0])

    def test_blink_fade_put_back_and_moving_see_undrawn_resize_then_proceed_after_draw(self):
        os.write(self.key_w, b" ")
        os.write(self.winch_w, b"w")
        self.assertEqual(terminal.read_key(0), terminal.Key("space"))
        # Before a draw: put_back refuses to restore stale rows, moving forgets immediately,
        # and blink aborts without writing a frame at stale cells.
        with patch.object(terminal, "_PAINTED", ["  old"]), \
                patch.object(terminal, "over") as over, \
                patch.object(motion, "movable", return_value=True):
            with terminal.put_back():
                terminal._PAINTED = ["  saving"]
            self.assertEqual(terminal._PAINTED, ["  saving"])
            clock = motion.Clock()
            clock.up = True
            self.assertIsNone(menu.moving(clock, timeout=5))
            self.assertFalse(clock.up)
            # Re-arm an undrawn resize and check blink skips it.
            terminal._ASKED = True
            menu.blink([(1, 1, 5)])
            over.assert_not_called()
        # Once written draws the screen, _ASKED is clear and a following blink runs.
        with redirect_stdout(io.StringIO()):
            terminal.written(["  new"], screen="probe")
        self.assertFalse(terminal._ASKED)
        with patch.object(terminal, "on_screen", return_value=["  new"]), \
                patch.object(terminal, "over") as over, \
                patch.object(motion, "movable", return_value=True), \
                patch.object(motion, "moment", side_effect=[1000.0, 1001.0]):
            menu.blink([(1, 1, 5)])
            over.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
