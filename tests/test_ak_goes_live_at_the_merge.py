"""A recorded merge wakes the installed ak, even during another move. No tick runs."""

import os
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from fixtures.akbin import Home, REPO
from fixtures.akinstall import Install, INSTALL

sys.path.insert(0, str(REPO))
from agentkit import back, config, orch, record, versions, watch


class LiveAtMerge(unittest.TestCase):
    def setUp(self):
        self.home = home = self.enterContext(Home())
        self.install = Install(home)
        self.enterContext(patch.dict(os.environ, home.env, clear=True))
        self.enterContext(patch.object(config, "HOME", home.path / ".agentkit"))
        config.ensure_dirs()
        self.enterContext(patch.object(orch, "user_manager", return_value=False))
        self.children = []
        popen = subprocess.Popen

        def start(cmd, **kw):
            child = popen(cmd, **kw)
            if cmd[0] == sys.executable and "--go-live" in cmd:
                self.children.append(child)
            return child

        self.enterContext(patch.object(subprocess, "Popen", start))

    def merge(self, name, project="acme/agentkit"):
        run = config.RUNS / name
        run.mkdir(exist_ok=True)
        record.save_state(run, dict(run_id=name, state="pass", merged=True,
                                    pr=f"https://github.com/{project}/pull/1"))
        self.assertTrue(record.read_state(run)["merged"])

    def finish(self):
        self.assertEqual(self.children.pop().wait(60), 0, watch.log_path().read_text())

    def test_only_the_first_record_of_our_merge_wakes_the_install(self):
        tip = self.install.advance()
        self.merge("other", "other/agentkit")
        self.merge("fix-api", "Acme/Agentkit")
        self.merge("fix-api")
        self.finish()
        self.assertEqual((self.children, self.install.head()), ([], tip))
        self.assertIsNotNone(versions.kept())

    def test_old_config_keys_are_renamed_before_the_pass_reads_them(self):
        kept = self.home.write(".agentkit/config.toml", "rounds = 3\n")
        self.merge("fix-api")
        self.finish()
        self.assertEqual(kept.read_text(), "review_rounds = 3\n")

    def test_a_different_checkout_a_test_home_and_a_client_cannot_move_the_install(self):
        before = self.install.head()
        self.install.advance()
        self.assertEqual(self.home.ak("watch", "--go-live").code, 0)
        with patch.object(config, "HOME", self.home.root / "other"):
            config.ensure_dirs()
            self.merge("test")
        server = self.home.write(".agentkit/state/server", "acme")
        self.merge("client")
        self.assertEqual(self.home.run(self.install.ak, "watch", "--go-live").code, 0)
        server.unlink()     # its record lost, a client's own update goes nowhere either
        self.assertEqual(self.home.run(sys.executable, "-m", "agentkit.update", "--follow",
                                       cwd=self.install.path).code, 0)
        self.assertEqual((self.children, self.install.head()), ([], before))

    def test_a_lost_start_leaves_the_merge_and_its_follower_alone(self):
        with patch.object(orch, "detached_in_slice", side_effect=OSError) as launch, \
                patch.object(watch, "start_live_probe") as follow:
            run = config.RUNS / "fix-api"
            run.mkdir()
            record.save_state(run, dict(state="pass", merged=True, repo=str(self.install.path),
                                        health={"command": "probe"}))
            launch.assert_called_once()
            follow.assert_called_once_with(run)
            self.assertTrue(record.read_state(run)["merged"])

    def test_a_keeper_on_another_version_hands_the_lock_to_the_install(self):
        before = self.install.head()
        tip = self.install.advance()

        def during(*_args):
            self.merge("fix-api")
            self.finish()
            self.assertEqual(self.install.head(), before)
            return 0

        with patch.object(back, "put_back", during):
            self.assertEqual(back.main(["--when-broken"]), 0)
        self.assertEqual(self.install.head(), tip)

    def test_a_merge_during_the_menu_update_goes_live_before_the_menu_finishes(self):
        self.overlap(menu=True)

    def test_the_holder_picks_up_a_merge_during_install_and_keeps_the_first_deadline(self):
        self.overlap(menu=False)

    def overlap(self, menu):
        before = self.install.head()
        (self.install.seed / "install.sh").write_text(
            INSTALL + 'while test -e "$HOME/hold"; do sleep 0.02; done\n')
        first = self.install.advance()
        hold = self.home.write("hold", "")
        self.addCleanup(hold.unlink, missing_ok=True)
        if menu:
            self.children.append(subprocess.Popen(
                [sys.executable, "-m", "agentkit.update", "--agentkit"], cwd=self.install.path,
                env=self.home.env, stdout=subprocess.DEVNULL))
        else:
            self.merge("fix-a")
        deadline = time.monotonic() + 60
        while not self.install.installs() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(self.install.head(), first)
        link = versions.keep_link()
        then = time.time() - 61 * 60
        os.utime(link, (then, then), follow_symlinks=False)
        second = self.install.advance()
        self.merge("fix-b")
        self.finish()  # leaves the lock to the first, which is still inside install.sh
        hold.unlink()
        self.finish()
        self.assertEqual((self.install.head(), self.install.installs()), (second, 2))
        done = self.home.run(str(link), "back", "--when-broken")
        self.assertEqual(done.code, 0, done.err)
        self.assertEqual(self.install.head(), before)


if __name__ == "__main__":
    unittest.main()
