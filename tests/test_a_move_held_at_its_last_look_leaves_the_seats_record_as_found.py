"""A move its last look holds for a draft leaves the seat's record as the tick found it.

A seat on a spent login, at an empty field under its refusal, moves to a login with room; a draft
typed as ak freezes the pane keeps the old harness, and the seat waits for an empty field as one
whose draft the first look saw.  test_seat_account's offline seat: fake tmux, meters and pane.
"""

import unittest

import test_seat_account as seats
from agentkit import config, orch, watch

NAME = seats.NAME
# its refusal above the input field Claude Code draws between two rules
EMPTY = "Usage limit reached\n─────\n❯\n─────"
DRAFT = EMPTY.replace("❯", "❯ the owner is typing")


class HeldAtItsLastLook(unittest.TestCase):
    setUp, meters, type_into, tick = (
        seats.SeatAccount.setUp, seats.SeatAccount.meters, seats.SeatAccount.type_into,
        seats.SeatAccount.tick)
    drafted = False     # whether the owner types from the move's last look on

    def tmux(self, *args, **kwargs):
        if self.drafted and args[:2] == ("set-option", "-p") and orch.FROZEN_OPTION in args:
            self.pane = DRAFT       # typed as ak froze the pane, drawn before its last look
        return seats.SeatAccount.tmux(self, *args, **kwargs)

    def record(self):
        seat = watch.seat_read(NAME)
        return (config.session_records()[NAME]["account"], seat.get("usage_refusal"),
                seat.get("usage_wait"))

    def test_the_seat_waits_with_its_record_as_found_and_moves_once_its_field_is_empty(self):
        self.pane, self.drafted = EMPTY, True
        watch.seat_write(NAME, usage_refusal={"line": "Usage limit reached", "at": self.now - 60})
        found = self.record()
        for _ in range(2):      # the move's last look, then a first look, see the draft
            self.tick()
            self.assertEqual((self.record(), self.typed, self.commands), (found, [], []))
            self.assertEqual(self.pane, DRAFT)
        self.assertFalse([line for line in self.logs if "reopen failed" in line])
        self.pane, self.drafted = EMPTY, False
        self.tick()
        self.assertEqual((self.record()[0], len(self.commands)), ("second", 1))


if __name__ == "__main__":
    unittest.main()
