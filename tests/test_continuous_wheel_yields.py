"""A wait can check its work between wheel reports and hand off a still-busy keyboard."""

from collections import deque
import os
from pathlib import Path
import select
import sys
import tty
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import terminal
from agentkit.terminal import Key

DOWN = b"\x1b[<65;10;12M"
UP = b"\x1b[<64;10;12M"
SIDE = b"\x1b[<66;10;12M"
POINT = b"\x1b[<35;10;12M"


class ContinuousWheel(unittest.TestCase):
    def setUp(self):
        self.master, self.slave = os.openpty()
        self.addCleanup(os.close, self.master)
        keyboard = self.enterContext(os.fdopen(self.slave, "rb", buffering=0))
        tty.setraw(self.slave)
        os.set_blocking(self.master, False)
        os.set_blocking(self.slave, False)
        self.enterContext(patch.object(sys, "stdin", keyboard))
        self.enterContext(patch.multiple(
            terminal, _TAKEN=SimpleNamespace(fd=self.slave, again=(None,)), _KEYED=b"",
            _NEXT=None, _HELD=None, _PRESSED=False, _AWAY=False, _POINTER=None, _SPOTS={},
            _MOVED=0.0, _POINTED=terminal.Spot(), _HALF_TYPED=b"",
            time=SimpleNamespace(monotonic=lambda: 1.0)))

    def send(self, data):
        self.assertEqual(os.write(self.master, data), len(data))
        self.assertTrue(select.select([self.slave], [], [], 5)[0])

    def stream(self, first, *rest):
        """Replenish the PTY before the reader sees the last byte of each group."""
        self.send(first)
        pending, left, read = deque(rest), len(first), os.read

        def replenish(fd, size):
            nonlocal left
            data = read(fd, size)
            if fd == self.slave:
                left -= len(data)
                if not left and pending:
                    left = len(pending[0])
                    self.send(pending.popleft())
            return data

        self.enterContext(patch.object(os, "read", replenish))
        return pending

    def test_wait_gets_each_report_even_when_they_cancel_or_go_sideways(self):
        pending = self.stream(*([SIDE, UP, DOWN] * 32), b"q")
        with terminal.waiting_input():
            for name in ("wheel-side", "wheel-up", "wheel-down") * 32:
                self.assertEqual(terminal.read_key(0), Key(name))
                if name == "wheel-side":
                    self.assertTrue(pending)
            self.assertEqual(terminal.read_key(0), Key("char", "q"))
            self.assertIsNone(terminal.read_key(0))

    def test_handoff_stops_mid_stream_and_scrolling_resumes_with_every_remaining_notch(self):
        pending = self.stream(*([DOWN * 32] * 256), b"q")
        with terminal.waiting_input():
            keys = list(terminal.queued_keys())
        self.assertGreater(len(pending), 1)     # more whole groups, besides q
        self.assertTrue(keys)
        self.assertEqual(keys, [Key("wheel-down")] * len(keys))
        self.assertEqual(terminal.read_key(0), Key("wheel-down", notches=256 * 32 - len(keys)))
        self.assertEqual(terminal.read_key(0), Key("char", "q"))
        self.assertIsNone(terminal.read_key(0))

    def test_split_reports_and_ordinary_keys_arrive_in_order(self):
        self.stream(b"x\x1b", b"[B" + DOWN[:-2], DOWN[-2:] + b"\x1b[<0;9;4M\x1b[<0;9;", b"4mj ")
        with terminal.waiting_input():
            self.assertEqual(list(terminal.queued_keys()), [
                Key("char", "x"), Key("down"), Key("wheel-down"), Key("click", "", 9, 4),
                Key("char", "j"), Key("space")])
        self.assertIsNone(terminal.read_key(0))

    def test_move_at_the_ceiling_finishes_without_reading_the_next_line(self):
        self.send(DOWN + POINT + b"hello\n")
        with patch.object(terminal, "QUEUE_LIMIT", len(DOWN) + 4), terminal.waiting_input():
            self.assertEqual(list(terminal.queued_keys()),
                             [Key("wheel-down"), Key("point", "", 10, 12)])
        self.assertEqual(os.read(self.slave, 100), b"hello\n")

    def test_move_leaves_the_whole_swipe_for_the_scrolling_page(self):
        self.send(POINT + DOWN * 3 + b"q")
        with terminal.waiting_input():
            self.assertEqual(terminal.read_key(0), Key("point", "", 10, 12))
        self.assertEqual(terminal.read_key(0), Key("wheel-down", notches=3))
        self.assertEqual(terminal.read_key(0), Key("char", "q"))

    def test_back_after_a_paste(self):
        self.send(b"x" * 8192 + b"\x1b")
        with terminal.waiting_input():
            self.assertEqual(list(terminal.queued_keys()), [Key("char", "x")] * 8192 + [Key("esc")])

    def test_ordinary_input_arriving_during_decoding_belongs_to_the_next_page(self):
        self.send(b"x")
        decode = terminal._key

        def typing(fd):
            key = decode(fd)
            self.assertEqual(key, Key("char", "x"))
            self.send(b"y")
            return key

        with terminal.waiting_input(), patch.object(terminal, "_key", typing):
            self.assertEqual(list(terminal.queued_keys()), [Key("char", "x")])
        self.assertEqual(terminal.read_key(0), Key("char", "y"))

    def test_stopping_at_back_leaves_the_next_choice_and_its_line(self):
        self.send(DOWN + b"\x1b1hello\n")
        with terminal.waiting_input():
            keys = terminal.queued_keys()
            self.assertEqual(next(keys), Key("wheel-down"))
            self.assertEqual(next(keys), Key("esc"))
        self.assertEqual(terminal.read_key(0), Key("char", "1"))
        with patch.object(terminal, "_TAKEN", None):
            self.assertEqual(terminal.readline(), "hello")

    def test_line_immediately_after_back_keeps_its_first_byte(self):
        for wait in (False, True):
            with self.subTest(wait=wait):
                self.send(b"\x1bhello\n")
                with terminal.waiting_input():
                    self.assertEqual(next(terminal.queued_keys()), Key("esc"))
                with patch.object(terminal, "_TAKEN", None):
                    if wait:
                        self.assertTrue(terminal.wait_line(1))
                    self.assertEqual(terminal.readline(), "hello")
                self.assertIsNone(terminal.read_key(0))

    def test_a_press_on_the_wait_cannot_click_after_back(self):
        for handoff in (False, True):
            with self.subTest(handoff=handoff):
                self.send(b"\x1b[<0;10;12M\x1b")
                with terminal.waiting_input():
                    if handoff:
                        keys = terminal.queued_keys()
                        self.assertEqual(next(keys), Key("esc"))
                    else:
                        self.assertIsNone(terminal.read_key(0))
                        self.assertEqual(terminal.read_key(0), Key("esc"))
                self.send(b"\x1b[<0;10;12m")
                self.assertEqual(terminal.read_key(0), Key("other"))

    def test_back_restores_coalescing_even_with_the_iterator_still_open(self):
        self.send(b"\x1b" + DOWN * 3)
        with terminal.waiting_input():
            keys = terminal.queued_keys()
            self.assertEqual(next(keys), Key("esc"))
        self.assertEqual(terminal.read_key(0), Key("wheel-down", notches=3))

    def test_error_restores_coalescing(self):
        self.send(DOWN * 4 + UP)
        with self.assertRaises(OSError), terminal.waiting_input():
            self.assertEqual(terminal.read_key(0), Key("wheel-down"))
            raise OSError
        self.assertEqual(terminal.read_key(0), Key("wheel-down", notches=2))


if __name__ == "__main__":
    unittest.main()
