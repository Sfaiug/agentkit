"""A turn after a failed probe reopens only the windows it measured."""

import unittest
from unittest.mock import patch

from test_subscription_measured_windows import NOW, SESSION, SubscriptionProbe
from agentkit import usage


class CarriedWindows(SubscriptionProbe):
    def test_session_after_probe(self):
        week = self.meter("weekly_all", 90)
        for meters, reply in (([], {"error": "HTTP 429"}), ([], {"credits": 42}),
                              ([week, {"used": "bad"}], {})):
            with self.subTest(meters=meters, reply=reply):
                probe = self.ask(meters, NOW + 60, **reply)
                self.roundtrip(usage._kept(self.ask([week], NOW), probe, NOW + 60))

                def turn(at, meter):
                    with patch.object(usage.time, "time", return_value=at):
                        self.assertTrue(usage.record_turn_meters(self.cfg, "acme", [meter]))
                    return usage._cached_provider("acme")

                # The host clock stepped back after the probe.
                for at, used in ((NOW + 45, 25), (NOW + 120, 35)):
                    row = turn(at, self.meter("session", used, SESSION))
                    self.assertEqual([m["used"] for m in row["meters"]], [90, used])
                    shown = usage.display_reading(row, at)["meters"]
                    self.assertEqual(shown, row["meters"] if meters else row["meters"][1:])
                reset = NOW + SESSION
                self.assertEqual(usage.display_reading(row, reset)["meters"], shown[:-1])
                row = turn(reset, self.meter("weekly_all", 50))
                self.assertEqual(usage.display_reading(row, reset)["meters"][0]["used"], 50)


if __name__ == "__main__":
    unittest.main()
