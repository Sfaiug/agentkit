"""A line for a seat out of usage waits until that is due back: a turn begun before is refused.
Offline: `fixtures.seats`, and `test_seat_account`'s for the pass that dates the wait.
"""

import json
import unittest

from fixtures.seats import NOW, SEAT, Seats
import test_seat_account as seats
from agentkit import config, usage, watch


class LineWaitsForUsage(Seats):
    def out(self, until):
        watch.seat_write(SEAT, usage_wait={"reason": "anthropic out of usage", "since": NOW - 600,
                                           "until": until, "continue": False})

    def test_a_line_waits_until_its_usage_is_due_back(self):
        self.wait_line()        # its `ak wait` on a merged run is over
        self.out(NOW + 3600)
        self.tick()
        self.assertEqual((self.typed, watch.untyped(self.seat)), ([], ("its usage is out", False)))
        self.out(NOW)           # due back, though no reading has said so yet
        self.tick()
        self.assertEqual(len(self.typed), 1)

    def test_a_move_to_another_model_is_typed_meanwhile(self):
        self.out(NOW + 3600)
        self.assertTrue(watch.type_at_prompt(self.seat, "/model opus", lambda _: None, switch=True))
        self.assertEqual(self.typed, ["/model opus"])


class TheWaitOfASeatOwedALine(unittest.TestCase):
    setUp, meters, tmux, type_into, tick = (
        seats.SeatAccount.setUp, seats.SeatAccount.meters, seats.SeatAccount.tmux,
        seats.SeatAccount.type_into, seats.SeatAccount.tick)

    def test_a_held_line_may_move_the_seat_and_tells_it_of_no_turn_cut_off(self):
        self.meters(100, 100)
        self.tick()
        self.assertIs(watch.settle_account(self.cfg, self.seat, self.logs.append), True)
        self.assertFalse(watch.type_at_prompt(self.seat, "a run ended", self.logs.append))
        for _ in range(2):      # owed until the wait is over
            self.assertEqual(watch.settle_account(self.cfg, self.seat, self.logs.append), "spent")
        self.meters(20, 20)
        self.tick()
        live = watch.seat_read(seats.NAME)
        self.assertEqual((live["usage_wait"], live.get("midturn"), self.typed), (None, None, []))

    def test_a_spent_reading_naming_no_reset_holds_no_line_past_the_moment_named(self):
        self.meters(100, 100)
        self.tick()
        self.assertTrue(watch.usage_out(seats.NAME))
        path = config.STATE / "usage.json"
        data = json.loads(path.read_text())
        anthropic = data["providers"]["anthropic"]
        for reading in (anthropic, *anthropic["accounts"].values()):
            for meter in reading["meters"]:
                meter["resets_at"] = None
        self.now = watch.seat_read(seats.NAME)["usage_wait"]["until"]
        data.update(fetched_at=self.now, reset_checked_at=self.now)
        path.write_text(json.dumps(data))
        for _ in range(2):      # guessed, then kept while still ahead
            self.tick()
            self.assertEqual(watch.seat_read(seats.NAME)["usage_wait"]["until"],
                             self.now + usage.DRY_FOR)
            self.assertFalse(watch.usage_out(seats.NAME))


if __name__ == "__main__":
    unittest.main()
