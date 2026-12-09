"""A wait comes round for any of the descriptors it is handed: `terminal.read_key`,
`terminal.wait_line` and `menu.wait_key` take `wake` as None, one descriptor, or a tuple or list
of them -- a live menu's probe pipe beside a hub's.

`select.select` is made a poll that never waits and keeps what each call watched and found, so a
wake left unwatched fails at once instead of waiting out the clock, and no wall clock is read;
`menu.read` raises, so a wait that wrongly answers with a line fails instead of blocking on stdin.
"""

from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import select
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import menu, terminal


class Keyboard(io.TextIOWrapper):
    """A pipe that says it is a terminal: `menu.wait_key`'s single select."""

    def isatty(self):
        return True


class HubWake(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, terminal, "_HALF_TYPED", b"")
        self.keys, _ = self.pipe()
        self.one, self.rung_one = self.pipe()
        self.two, self.rung_two = self.pipe()
        self.polls = []
        real = select.select

        def poll(read, write, error, timeout=None):
            found = real(read, write, error, 0)
            self.polls.append((list(read), found[0]))
            return found

        self.enterContext(patch.object(select, "select", poll))
        self.enterContext(patch.object(menu, "read", side_effect=AssertionError("read a line")))
        self.enterContext(redirect_stdout(io.StringIO()))

    def pipe(self):
        reader, writer = os.pipe()
        self.addCleanup(os.close, writer)
        self.addCleanup(os.close, reader)
        return reader, writer

    def stdin(self, tty=False):
        opened = open(self.keys, "rb", buffering=0, closefd=False)
        keyboard = Keyboard(opened) if tty else io.TextIOWrapper(opened)
        self.addCleanup(keyboard.close)
        self.enterContext(patch.object(sys, "stdin", keyboard))

    def waits(self):
        """Each wait under test: its name, `wait(wake)`, what it answers when nothing typed ends
        it, and whether stdin is a terminal."""
        return [("read_key", lambda wake: terminal.read_key(60, wake), None, False),
                ("wait_line", lambda wake: terminal.wait_line(60, wake), False, False),
                ("wait_key on a terminal", lambda wake: menu.wait_key("> ", 60, wake), None, True),
                ("wait_key on a pipe", lambda wake: menu.wait_key("> ", 60, wake), None, False)]

    def test_wakes_names_none_one_or_each_given(self):
        self.assertEqual(terminal._wakes(None), ())
        self.assertEqual(terminal._wakes(7), [7])
        self.assertEqual(terminal._wakes((7, 9)), [7, 9])
        self.assertEqual(terminal._wakes([7, 9]), [7, 9])
        self.assertEqual(terminal._wakes((None, 9, None)), [9])
        self.assertEqual(terminal._wakes([7, None]), [7])

    def test_either_of_two_wakes_ends_the_wait(self):
        for name, wait, woken, tty in self.waits():
            for rung, ring in ((self.one, self.rung_one), (self.two, self.rung_two)):
                with self.subTest(name, rung=rung):
                    self.polls.clear()
                    self.stdin(tty)
                    os.write(ring, b".")
                    self.assertEqual(wait((self.one, self.two)), woken)
                    self.assertEqual(self.polls, [([self.keys, self.one, self.two], [rung])])
                    os.read(rung, 1)

    def test_none_and_one_wake_still_wait_as_before(self):
        for name, wait, woken, tty in self.waits():
            with self.subTest(name):
                self.polls.clear()
                self.stdin(tty)
                self.assertEqual(wait(None), woken)          # the clock, with nothing to wake it
                os.write(self.rung_one, b".")
                self.assertEqual(wait(self.one), woken)
                self.assertEqual(self.polls, [([self.keys], []),
                                              ([self.keys, self.one], [self.one])])
                os.read(self.one, 1)


if __name__ == "__main__":
    unittest.main()
