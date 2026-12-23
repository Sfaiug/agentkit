"""A seat never goes back to a login whose usage can no longer be read, as a cancelled one's."""

import unittest

import test_seat_account as seats
from agentkit import config
from test_subscription_opening_login import failed


class UnavailableHome(unittest.TestCase):
    def setUp(self):
        self.seat = seat = seats.SeatAccount()
        self.addCleanup(seat.doCleanups)
        seat.setUp()
        seat.cfg["providers"]["anthropic"]["accounts"] = ["default", "second", "third"]
        config.save(seat.cfg)
        config.update_session(seats.NAME, account="second", home_account="default")

    def ticks(self, home, second=20):
        """(relaunches, login) once the seat ticked twice with `home` its home's reading."""
        self.seat.meters(20, second)
        self.seat.cached(lambda providers: (logins := providers["anthropic"]["accounts"]).update(
            third=logins["default"], default=home(logins["default"])))
        self.seat.tick()
        self.seat.tick()
        return len(self.seat.commands), config.session_record(seats.NAME)["account"]

    def test_an_idle_seat_goes_home_once_home_reads_again(self):
        now = self.seat.now
        for home in (lambda _: {**failed({}, 403), "exhausted_until": now - 10},
                     lambda read: failed(read, 403, now - 7 * 3600)):
            self.assertEqual(self.ticks(home), (0, "second"))
        self.assertEqual(self.ticks(lambda read: failed(read, 429, now - 60)), (1, "default"))

    def test_a_refused_seat_takes_a_login_that_reads_first(self):
        self.seat.pane = seats.LIMIT
        self.assertEqual(self.ticks(lambda _: failed({}, 403), second=100), (1, "third"))


if __name__ == "__main__":
    unittest.main()
