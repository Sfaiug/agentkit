"""A queued launch follows the installed revision through changes in Git's display settings."""

import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import waiter
from fixtures.akbin import Home
from fixtures.gitrig import Rig
from test_a_queued_run_waits_on_the_installed_code import Replaced
from test_a_stale_queue_wakes_one_waiter import AT, LINE, POLL


class WaiterHead(unittest.TestCase):
    def test_an_unreadable_install_has_no_version(self):
        with Home() as home:
            self.assertEqual(waiter.head(str(home.path / "missing"), home.env), "")
            self.assertEqual(waiter.head(str(home.path), home.env), "")
        for error in (OSError(), subprocess.TimeoutExpired("git", 10), ValueError()):
            with self.subTest(error=error), patch.object(subprocess, "run", side_effect=error):
                self.assertEqual(waiter.head("acme"), "")

    def test_each_probe_asks_git_only_for_the_full_verified_head(self):
        with Home() as home:
            rig = Rig(home)
            repo = str(rig.path)
            original = rig.head()
            for abbrev in ("5", "12"):
                rig.git("config", "core.abbrev", abbrev)
                with self.subTest(abbrev=abbrev), patch.object(
                        subprocess, "run", wraps=subprocess.run) as probe:
                    version = waiter.head(repo, home.env)
                    probe.assert_called_once_with(
                        ["git", "-C", repo, "rev-parse", "--verify", "HEAD"],
                        capture_output=True, encoding="utf-8", errors="replace",
                        timeout=10, stdin=subprocess.DEVNULL, env=home.env)
                    self.assertEqual(version, original)
            rig.git("checkout", "--detach")
            changed = rig.commit({}, push=False)
            self.assertNotEqual(changed, original)
            self.assertEqual(waiter.head(repo, home.env), changed)

    def test_the_waiter_returns_on_a_move_or_an_old_short_mark(self):
        with Home() as home, patch.dict(os.environ, home.env, clear=True):
            rig = Rig(home)
            repo = str(rig.path)
            queue = home.write(".slots.queue", {"at": AT, "queue": LINE})
            rig.commit({}, push=False)
            rig.git("config", "core.abbrev", "5")

            def wait(version, *changes):
                polls, mono, due = iter(changes), 0.0, 0.0

                def sleep(seconds):
                    nonlocal mono, due
                    mono += seconds
                    if mono >= due + POLL / len(LINE):
                        due = mono
                        rig.git(*next(polls))

                os.environ[waiter.SLOT_WAIT_ENV] = f"{AT} 0"
                with patch.object(waiter, "time") as clock, \
                        patch.object(waiter, "count", return_value=42.0) as count, \
                        patch.object(os, "execv", side_effect=Replaced) as replace:
                    clock.time.return_value = AT
                    clock.monotonic.side_effect = lambda: mono
                    clock.sleep.side_effect = sleep
                    with self.assertRaises(Replaced):
                        waiter.main([str(queue), "history.db", LINE[1], str(POLL),
                                     repo, version, "ak", "run"])
                    self.assertEqual(count.call_count, len(changes))
                    replace.assert_called_once_with("ak", ["ak", "run"])
                    self.assertEqual(os.environ[waiter.SLOT_WAIT_ENV], f"{AT} 42.0")

            wait(rig.git("rev-parse", "--short", "HEAD"), ("checkout", "--detach"))
            wait(waiter.head(repo), ("config", "core.abbrev", "12"),
                 ("checkout", "--detach", "HEAD~"))


if __name__ == "__main__":
    unittest.main()
