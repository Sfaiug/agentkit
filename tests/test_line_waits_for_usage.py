"""A line for a seat out of usage waits until that is due back: a turn begun before is refused.
Offline: `fixtures.seats`.
"""

import unittest

from fixtures.seats import NOW, SEAT, Seats
from agentkit import watch


class LineWaitsForUsage(Seats):
    def out(self, until):
        watch.seat_write(SEAT, usage_wait={"reason": "anthropic out of usage", "since": NOW - 600,
                                           "until": until, "continue": True})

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


if __name__ == "__main__":
    unittest.main()
