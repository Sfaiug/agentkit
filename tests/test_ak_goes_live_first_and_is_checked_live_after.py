"""Install each tip at once, publish only passes and restore the last pass on two reds."""

import time
import unittest
from unittest.mock import patch

from test_go_live_waits_for_live_checks import HOLD, LIVE, LiveInstall, git, update, versions


class LiveFirst(LiveInstall, unittest.TestCase):
    def setUp(self):
        super().setUp()
        git(self.clone, "remote", "set-url", "--push", "origin", str(self.origin))
        git(self.origin, "update-ref", "refs/heads/live", self.first)

    def published(self):
        return git(self.origin, "rev-parse", "refs/heads/live")

    def test_one_check_runs_at_a_time_and_a_newer_tip_follows_at_once(self):
        new = self.merge("second", live=HOLD)
        self.tick()
        self.held()
        third = self.merge("third", live=LIVE)
        self.tick()
        self.assertEqual((self.head(), self.published()), (third, self.first))
        self.assertEqual([commit for commit, _ in self.checks()], [new])
        (self.root / "release").touch()
        self.finish(new)
        self.tick()
        self.assertEqual(self.published(), new)
        self.finish(third)
        self.tick()
        self.assertEqual(self.published(), third)
        self.assertEqual(self.tick(), [])

    @patch("agentkit.notify.page")
    def test_two_reds_across_moves_restore_the_last_pass_and_hold_for_the_seat(self, page):
        (self.root / "red").touch()
        for tick, title in enumerate(("one", "two")):
            bad = self.merge(title, live=LIVE.replace("live: check 4 red", "FAIL  4: broken"))
            self.tick(now=time.time() + 180 * tick)
            self.assertEqual(self.head(), bad)
            self.finish(bad)
            self.assertEqual(self.handed, [])
        self.tick()
        self.assertEqual((self.head(), self.published()), (self.first, self.first))
        self.assertEqual(self.count("installs"), 3)
        self.assertIsNone(versions.kept())
        self.assertIn(bad, update._failed())
        page.assert_called_once()
        (_, line, _), = self.handed
        for word in (bad[:12], self.first[:12], "FAIL  4: broken"):
            self.assertIn(word, line)
        self.merge("unrelated")
        self.tick()
        self.assertEqual(self.head(), self.first)
        self.assertEqual(len(self.handed), 1)


if __name__ == "__main__":
    unittest.main()
