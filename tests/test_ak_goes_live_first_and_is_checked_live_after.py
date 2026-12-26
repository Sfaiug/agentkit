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

    @patch.object(update, "may_push", return_value=False)
    def test_a_follower_installs_each_pass_even_when_live_has_moved_on(self, _push):
        previous = self.first
        for n in range(3):
            published = self.merge(f"release {n}")
            git(self.origin, "update-ref", "refs/heads/live", published)
            self.tick(now=time.time() + 180 * n)
            self.assertEqual(self.head(), previous)
            self.finish(published)
            previous = published
        self.tick()
        self.assertEqual(self.head(), previous)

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
        self.merge("third")
        self.seat = None
        self.tick()
        self.assertEqual((self.head(), self.published()), (self.first, self.first))
        self.assertEqual(self.count("installs"), 4)
        self.assertIsNone(versions.kept())
        self.assertIn(bad, update._failed())
        page.assert_called_once()
        (_, line, _), = self.handed
        for word in (f"failed at {bad[:12]}", f"went back to {self.first[:12]}", "FAIL  4: broken"):
            self.assertIn(word, line)
        self.tick()
        self.assertEqual(self.head(), self.first)
        self.merge("unrelated")
        self.tick()
        self.assertEqual(self.head(), self.first)
        self.seat = True
        self.tick()
        self.tick()
        self.assertEqual(self.head(), self.first)
        self.assertEqual([attempt for _, attempt, _ in self.handed], [line] * 4)
        (self.root / "red").unlink()
        fix = self.merge("fix")
        run = dict(launched_session="acme", started_at=time.time(), repo=str(self.clone),
                   merged=True, merge_sha=fix)
        with patch.object(update.run_record, "runs", return_value=[(None, run)]):
            self.tick()
        self.assertEqual(self.head(), fix)
        self.finish(fix)


if __name__ == "__main__":
    unittest.main()
