"""~/agentkit half an hour short of going live at a commit it owes is a stall the audit is told.

The first landing or checked release still waiting dates the stall. Later landings and
failed installs keep its key. A harness upgrade holds the alert until it ends.
Uses test_go_live_retries_install's offline clone.
"""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_go_live_retries_install as base
from agentkit import back, config, notify, stuck, update, versions

git = base.git
DAY = 86400


class StallGoingLive(unittest.TestCase):
    setUp = base.GoLiveRetriesInstall.setUp

    def stall(self, now):
        return [found for found in stuck.stalls(now) if found[0].startswith("live:")]

    def landed(self):
        git(self.clone, "fetch", "-q", "origin", "main")
        return int(git(self.clone, "log", "-1", "--format=%ct", self.new))

    def land(self, at):
        seed = self.root / "seed"
        with patch.dict(os.environ, GIT_COMMITTER_DATE=f"{at} +0000"):
            git(seed, "commit", "-q", "--allow-empty", "-m", f"at {at}")
        git(seed, "push", "-q", "origin", "main")
        return git(seed, "rev-parse", "HEAD")

    def passed(self, commit, started, ended):
        check = config.STATE / update.LIVE / f"{commit}-{started}"
        check.mkdir(parents=True)
        (check / "exit").write_text("0\n")
        os.utime(check / "exit", (ended,) * 2)

    def test_a_commit_not_live_half_an_hour_after_it_landed_or_passed_is_a_stall(self):
        landed, key = self.landed(), f"live:{self.new}"
        self.assertEqual(self.stall(landed + stuck.FLOOR - 60),
                         [(key, "the stall of ak going live", None)])
        (found, what, line), = self.stall(landed + stuck.FLOOR + 60)
        self.assertEqual(found, key)
        self.assertIn(f"has not gone live at {self.new[:12]} for 31m;", line)
        (self.clone / "notes").write_text("mine\n")
        self.assertIn("for 31m, and it is dirty;", self.stall(landed + stuck.FLOOR + 60)[0][2])
        self.passed(self.new, landed, landed + 600)
        self.assertEqual(self.stall(landed + stuck.FLOOR + 60), [(key, "the stall of ak going live", None)])

    def test_main_moving_on_is_the_same_stall(self):
        # Even a host without push rights takes main directly when it has no tests/live.sh.
        self.enterContext(patch.object(update, "may_push", return_value=False))
        landed, before = self.landed(), git(self.clone, "rev-parse", "HEAD")
        (self.clone / "notes").write_text("mine\n")         # no move at all
        for minutes in (20, 40, 60, 80):
            at = landed + minutes * 60
            tip = self.land(at)
            if minutes == 60:       # from here on each moves HEAD on, and none installs
                (self.clone / "notes").unlink()
                (self.root / "broken").touch()
            update.go_live(lambda line: None, now=at)
            moved = git(self.clone, "rev-parse", "HEAD") == tip
            self.assertEqual(moved, minutes >= 60)
            (key, _what, line), = self.stall(at + 60)
            self.assertEqual((key, bool(line)), (f"live:{self.new}", minutes > 20), minutes)
        self.assertIn("for 1h;", line)
        with patch.object(notify, "page"):
            back.put_back("")       # and the version put back installs no better
        self.assertEqual(self.stall(at + DAY)[0][0], f"live:{before}")
        (self.root / "broken").unlink()
        update.go_live(lambda line: None, now=at)
        self.assertEqual(self.stall(at + DAY), [])

    def test_an_install_ends_the_stall_before_the_move_is_final(self):
        (config.STATE / update.MAY_PUSH).write_text("true\n")
        start = self.landed()
        update.go_live(lambda line: None, now=start)
        self.assertIsNone(update.owed_live(start))
        at = start + 40 * 60
        third = self.land(at)
        (self.root / "broken").touch()
        update.go_live(lambda line: None, now=at)
        self.assertEqual(git(self.clone, "rev-parse", "HEAD"), third)
        self.assertEqual(update.owed_live(at + 60), (third, at))

    def test_a_swap_interrupted_after_linking_still_owes_that_install(self):
        start = self.landed()
        with (patch.object(versions, "exchange", side_effect=KeyboardInterrupt),
              self.assertRaises(KeyboardInterrupt)):
            update.go_live(lambda line: None, now=start)
        (self.root / "broken").touch()
        update.go_live(lambda line: None, now=start + 180)
        self.assertEqual(git(self.clone, "rev-parse", "HEAD"), self.new)
        self.assertEqual(update.owed_live(start + DAY), (self.new, start))

    def test_a_failed_install_of_the_fix_does_not_revive_a_held_landing(self):
        start = self.landed()
        git(self.clone, "update-ref", update.FAILED + self.new, self.new)
        self.land(start + 300)
        fix = self.land(start + 600)
        self.landed()
        (config.STATE / update.MAY_PUSH).write_text("true\n")
        with patch.object(update, "_hold", return_value={"fix": fix}):
            self.assertEqual(update.owed_live(start + DAY), (fix, start + 600))
            (self.root / "broken").touch()
            update.go_live(lambda line: None, now=start + DAY)
        self.assertEqual(git(self.clone, "rev-parse", "HEAD"), fix)
        self.assertEqual(update.owed_live(start + DAY), (fix, start + 600))

    def test_a_pass_still_owed_through_the_second_parent_of_a_merge(self):
        seed, start = self.root / "seed", self.landed()
        (seed / "tests").mkdir()
        (seed / "tests/live.sh").write_text("exit 0\n")
        git(seed, "add", "tests")
        git(seed, "commit", "-qm", "publish")

        def publish(at):
            git(seed, "push", "-q", "origin", "HEAD:main", "HEAD:live")
            git(self.clone, "fetch", "-q", "origin")
            commit = git(seed, "rev-parse", "HEAD")
            self.passed(commit, at, at + 1)
            self.assertEqual(update.live_target(pushes=False), commit)
            return commit

        first = publish(start)
        self.assertEqual(update.owed_live(start + DAY), (first, start + 1))
        git(seed, "checkout", "-qb", "release", self.new)
        git(seed, "commit", "-q", "--allow-empty", "-m", "release")
        git(seed, "merge", "--no-ff", "-qm", "sync main into release", "main")
        publish(start + 2400)
        self.assertEqual(update.owed_live(start + DAY), (first, start + 1))

    def test_live_owes_none_an_owed_install_does_and_an_upgrade_holds_it(self):
        landed = self.landed()
        update.go_live(lambda line: None)
        self.assertEqual(git(self.clone, "rev-parse", "HEAD"), self.new)
        self.assertEqual(self.stall(landed + DAY), [])
        (config.STATE / update.PENDING).touch()
        self.assertIn(f"has not gone live at {self.new[:12]} for 1d;", self.stall(landed + DAY)[0][2])
        with patch.object(update, "upgrading", return_value=True):
            self.assertEqual(self.stall(landed + DAY), [(f"live:{self.new}", "the stall of ak going live", None)])

    def test_an_install_a_pass_left_owed_is_dated_from_that_pass(self):
        now = self.landed() + DAY
        self.passed(self.new, now - 600, now - 120)
        (self.root / "broken").touch()
        for _ in range(2):          # the second tick finds HEAD at the commit the pass moved it to
            update.go_live(lambda line: None, now=now)
        self.assertEqual(git(self.clone, "rev-parse", "HEAD"), self.new)
        self.assertEqual(self.stall(now), [(f"live:{self.new}", "the stall of ak going live", None)])


if __name__ == "__main__":
    unittest.main(verbosity=2)
