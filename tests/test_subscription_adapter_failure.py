"""An adapter error can repeat a cached week without measuring it again."""

import unittest
from itertools import product
from unittest.mock import patch

from test_subscription_measured_windows import NOW, SESSION, SubscriptionProbe
from agentkit import usage


class SubscriptionAdapterFailure(SubscriptionProbe):
    def test_repeated_week_stays_hidden_until_measured(self):
        week = self.meter("weekly_all", 90)
        at = NOW + 60
        for error, logged_in in product(("HTTP 403", "expired subscription"), (True, False)):
            with self.subTest(error=error, logged_in=logged_in):
                first = self.roundtrip(self.ask([week], NOW))
                with patch.object(usage.history, "keep_readings") as history:
                    failed = self.ask([week], at, error=error, auth_ok=(logged_in, ""),
                                      plan="pro", retry_after=30, credits=12, currency="USD")
                    usage._keep_probed("acme", None, first, failed)
                    history.assert_not_called()
                self.auth.assert_called_once_with("fake", account=None, provider="acme")
                self.assertEqual(failed["meters"], [])
                self.assertNotIn("probed_meters", failed)
                self.assertEqual((failed["credits"], failed["currency"]), (12, "USD"))
                row = self.roundtrip(usage._kept(first, failed, at))
                self.assertIs(row["logged_in"], logged_in)
                self.assertEqual(row["probe_error"], error)
                self.assertEqual((row["plan"], row["retry_after"]), ("pro", 30))
                self.assertEqual(row["meters"], first["meters"])
                self.assertEqual(row["fetched_at"], NOW)
                self.assertEqual(row["probed_meters"], {"weekly_all": NOW})
                self.assertEqual(usage.display_reading(row, at)["meters"], [])

                session = self.meter("session", 25, SESSION)
                self.assertTrue(usage.record_turn_meters(self.cfg, "acme", [session], now=at + 60))
                row = usage._cached_provider("acme")
                self.assertEqual(row["meters"][0]["measured_at"], NOW)
                shown = usage.display_reading(row, at + 60)["meters"]
                self.assertEqual([m["used"] for m in shown], [25])

                # AK diagnoses the bad sibling after accepting the measured week.
                fresh = self.ask([self.meter("weekly_all", 35), {"used": "bad"}],
                                 at + 120, error="")
                self.auth.assert_not_called()
                row = self.roundtrip(usage._kept(row, fresh, at + 120))
                self.assertEqual(row["probed_meters"], {"weekly_all": at + 120})
                shown = usage.display_reading(row, at + 120)["meters"]
                self.assertEqual([m["used"] for m in shown], [35])


if __name__ == "__main__":
    unittest.main()
