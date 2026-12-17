"""A press on blank space of Subscriptions' key line is no click on the Esc a redraw puts under
it, and a whole click on esc back still leaves the page: the short screen of
tests/test_subscription_action_refresh.py, read from real mouse reports."""

import unittest

import test_subscription_action_refresh as refresh


class SubscriptionFooter(refresh.SubscriptionActionRefresh):
    def test_removing_the_last_login_moves_esc_back_under_a_press_past_it(self):
        # ten columns past esc back's first, blank till `⏎ open` comes before it and Esc's second
        # cell is there
        self.remove_last_on_short_screen("esc back", "esc back", col=25, into=1, expected=("back",))


if __name__ == "__main__":
    unittest.main()
