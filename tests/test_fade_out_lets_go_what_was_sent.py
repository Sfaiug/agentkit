"""What is sent while rows fade out (`menu.fade_out`), keys and clicks alike, is let go: it was
aimed at rows that are going, and the screen after the fade would read it at rows moved under
it.  It is let go however the fade ends -- run out, cut short by a resize, or failing -- and
nothing is where nothing fades.

In-process: the keyboard a pty, what the fade writes held, its clock moved a frame at a time.
"""

import io
import os
from pathlib import Path
import pty
import sys
import tty
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import menu, motion, terminal  # noqa: E402

SENT = b"j\x1b[<0;5;1M\x1b[<0;5;1m"     # a key, then a click on the fading row


class FadeOutLetsGoWhatWasSent(unittest.TestCase):
    def setUp(self):
        self.master, slave = pty.openpty()
        self.addCleanup(os.close, self.master)
        tty.setcbreak(slave)
        keyboard = os.fdopen(slave, "r")
        self.addCleanup(keyboard.close)
        self.now, self.frames = 0.0, 0
        for target, name, value in (
                (sys, "stdin", keyboard), (sys, "stdout", io.StringIO()),
                (terminal, "_TAKEN", SimpleNamespace(fd=slave, again=(None,))),
                (terminal, "_PAINTED", ["  theta", "  beta"]), (terminal, "_OVER", []),
                (terminal, "colour_depth", lambda: 24), (terminal, "width", lambda: 40),
                (terminal, "height", lambda: 10), (motion, "moment", lambda: self.now)):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def fade(self, frame=lambda: None, rows=(1,)):
        """Theta's row faded out, `frame()` run as each of its frames is written, what was sent
        on the keyboard the frame before; what is read after it."""
        over = terminal.over

        def written(*args):
            os.write(self.master, SENT)
            over(*args)
            self.frames += 1
            self.now += motion.LEAVES / 2
            frame()
        with patch.object(terminal, "over", written):
            menu.fade_out(motion.Clock(), list(rows))
        return terminal.read_key(0)

    def test_what_was_sent_while_it_faded_is_let_go_once_it_ends(self):
        self.assertIsNone(self.fade())
        self.assertEqual(self.frames, 3)        # its start, half way, gone

    def test_a_resize_ends_it_at_once_and_still_lets_go(self):
        self.assertIsNone(self.fade(lambda: setattr(terminal, "_ASKED", True)))
        self.assertEqual(self.frames, 1)

    def test_a_fade_that_fails_still_lets_go(self):
        def fails():
            raise OSError("the terminal went away")
        with self.assertRaises(OSError):
            self.fade(fails)
        self.assertIsNone(terminal.read_key(0))

        def clock_fails():
            os.write(self.master, SENT)
            raise OSError("the motion clock could not be read")
        with patch.object(motion, "moment", side_effect=clock_fails):
            with self.assertRaises(OSError):
                menu.fade_out(motion.Clock(), [1])
        self.assertIsNone(terminal.read_key(0))

    def test_nothing_is_let_go_where_nothing_fades(self):
        with patch.object(terminal, "colour_depth", lambda: 8):      # nothing movable
            os.write(self.master, b"k")
            self.assertEqual(self.fade(), terminal.Key("char", "k"))
        os.write(self.master, b"k")
        self.assertEqual(self.fade(rows=(5,)), terminal.Key("char", "k"))     # none standing
        self.assertEqual(self.frames, 0)

    def test_an_untaken_pipe_is_left_alone(self):
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, write_fd)
        piped = os.fdopen(read_fd, "r")
        self.addCleanup(piped.close)
        os.write(write_fd, b"q")
        with patch.object(sys, "stdin", piped), patch.object(terminal, "_TAKEN", None):
            self.assertEqual(self.fade(), terminal.Key("char", "q"))
        self.assertEqual(self.frames, 3)


if __name__ == "__main__":
    unittest.main()
