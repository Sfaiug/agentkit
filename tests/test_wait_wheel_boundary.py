"""A wait leaves a fresh swipe for the table but reaches Back behind an accepted one."""

import unittest
from unittest.mock import patch

import test_continuous_wheel_yields as wheel
from agentkit import terminal
from agentkit.terminal import Key
from fixtures.unread import unread


class WaitWheelBoundary(unittest.TestCase):
    setUp = wheel.ContinuousWheel.setUp
    send = wheel.ContinuousWheel.send
    stream = wheel.ContinuousWheel.stream

    def check_groups(self, groups, report=wheel.DOWN, name="wheel-down"):
        group = report * 32
        pending = self.stream(*([group] * groups))
        with terminal.waiting_input() as queued:
            keys = list(queued)
        self.assertEqual(len(keys), 32)
        self.assertEqual(keys, [Key(name)] * 32)
        self.assertEqual(len(pending), groups - 2)
        self.assertEqual(unread(self.slave), len(group))
        self.assertEqual(terminal.read_key(0), Key(name, notches=(groups - 1) * 32))
        self.assertIsNone(terminal.read_key(0))

    def test_eight_groups(self):
        self.check_groups(8)

    def test_256_groups(self):
        self.check_groups(256)

    def test_short_reports(self):
        self.check_groups(3, b"\x1b[<64;1;2M", "wheel-up")

    def test_long_reports(self):
        self.check_groups(3, b"\x1b[<65;1234;567M")

    def test_keys_behind_a_swipe_in_one_write(self):
        burst = wheel.DOWN * 350
        for tail, keys in [(b"\x1b", [Key("esc")]), (b"j ", [Key("char", "j"), Key("space")])]:
            with self.subTest(tail=tail):
                self.send(burst + tail)
                self.assertLess(unread(self.slave), len(burst))
                with terminal.waiting_input() as queued:
                    self.assertEqual(list(queued), [Key("wheel-down")] * 350 + keys)

    def test_back_click_behind_a_paste_in_one_write(self):
        paste = b"x" * 8192
        self.send(paste + b"\x1b[<0;9;4M\x1b[<0;9;4m")
        self.assertLess(unread(self.slave), len(paste))
        with terminal.waiting_input() as queued:
            self.assertEqual(list(queued), [Key("char", "x")] * len(paste) + [Key("click", "", 9, 4)])

    def check_ceiling(self):
        with patch.object(terminal, "QUEUE_LIMIT", 3 * len(wheel.DOWN) - 1), \
                terminal.waiting_input() as queued:
            self.assertEqual(list(queued), [Key("wheel-down")] * 3)
        self.assertEqual(terminal.read_key(0), Key("wheel-down", notches=5))
        self.assertIsNone(terminal.read_key(0))

    def test_ceiling_when_every_refill_splits_a_report(self):
        head, tail = wheel.DOWN[:4], wheel.DOWN[4:]
        self.stream(head, *([tail + head] * 7), tail)
        self.check_ceiling()

    def test_ceiling_without_a_byte_count(self):
        self.stream(*([wheel.DOWN] * 8))
        with patch.object(terminal.fcntl, "ioctl", side_effect=OSError):
            self.check_ceiling()


if __name__ == "__main__":
    unittest.main()
