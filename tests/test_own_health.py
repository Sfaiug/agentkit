"""agentkit's own change is live once this host's installation, ~/agentkit, holds it, its
install.sh has passed and the ak it installed works (tests/test_key_health_needs_a_working_ak.py).

The tick moves ~/agentkit before checking its tests/live.sh (`update.go_live`) and
keeps `agentkit-install-pending` until install.sh passes (`update.update_agentkit`), so a merged
change of ak's waits there; this `health:` makes that wait ak's own step, which the stop hook
and the seat's word read (`watch.awaiting_live`), and one still not installed when the window
closes is told as broken.  The run's own checkout says nothing: it may be any source checkout.

Offline: a temporary HOME and the tick's own probe.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, gitcall, live_sync, menu, record, watch
from fixtures.sandbox import Sandbox


class OwnHealth(unittest.TestCase):
    def test_live_once_this_host_installed_the_merge(self):
        command = gitcall.front_value((REPO / "AGENTS.md").read_text(), "health")
        self.assertTrue(command, "AGENTS.md declares no health:")
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"HOME": tmp}), \
                patch.object(config, "HOME", Path(tmp) / ".agentkit"):
            installed, source = Path(tmp) / "agentkit", Path(tmp) / "code"
            subprocess.run(["git", "init", "-q", str(installed)], check=True)
            for message in ("installed", "merged"):
                subprocess.run(["git", "-C", str(installed), "-c", "user.name=acme", "-c",
                                "user.email=acme@example.com", "commit", "-q", "--allow-empty",
                                "-m", message], check=True)
            merged = gitcall.git(installed, "rev-parse", "HEAD")
            ak = installed / "bin" / "ak"
            ak.parent.mkdir()
            ak.write_text("#!/bin/sh\nexit 0\n")
            ak.chmod(0o755)
            subprocess.run(["git", "clone", "-q", str(installed), str(source)], check=True)
            gitcall.git(installed, "checkout", "-q", "--detach", "HEAD~1")
            self.assertFalse(watch.health_command(source, merged, command)[0],
                             "a merge this host has not installed reads live from a source checkout")
            gitcall.git(installed, "checkout", "-q", "--detach", merged)
            pending = config.STATE / "agentkit-install-pending"
            pending.parent.mkdir(parents=True)
            pending.touch()
            self.assertFalse(watch.health_command(source, merged, command)[0],
                             "a merge whose install.sh has not passed reads live")
            pending.unlink()
            passed, output = watch.health_command(source, merged, command)
            self.assertTrue(passed, output)

            def during_doctor(script):
                ak.write_text('#!/bin/sh\n[ "$1" = doctor ] || exit 1\n' + script + "\n")
                self.assertFalse(watch.health_command(source, merged, command)[0], script)

            during_doctor('touch "$HOME/.agentkit/state/agentkit-install-pending"')
            self.assertTrue(pending.is_file())
            pending.unlink()

            during_doctor('git -C "$HOME/agentkit" checkout -q --detach HEAD~1')
            self.assertEqual(gitcall.git(installed, "rev-parse", "HEAD"),
                             gitcall.git(source, "rev-parse", "HEAD~1"))
            gitcall.git(installed, "checkout", "-q", "--detach", merged)

            during_doctor('mv "$HOME/agentkit" "$HOME/old" && mv "$HOME/code" "$HOME/agentkit"')
            self.assertTrue((Path(tmp) / "old/bin/ak").is_file())
            self.assertEqual(gitcall.git(installed, "rev-parse", "HEAD"), merged)


class ProbeMenus(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(watch.history, "_write", return_value=None))
        self.directory = config.RUNS / "acme"
        self.directory.mkdir()
        self.sha = "a" * 40
        self.state = dict(run_id=self.directory.name, state="pass", repo=str(self.root),
                          launched_session="api", merged=True,
                          merge_sha=self.sha, finished_at=9999, health={"command": "false"},
                          deployed="true")
        self.checked = self.directory, None, "health", self.sha

    def test_menu_sees_both_edges_without_a_run_write(self):
        path = self.directory / "run.json"
        path.write_text(json.dumps(self.state))
        before = path.stat().st_mtime_ns, path.read_bytes()
        tracker = live_sync.ChangeTracker()
        tracker.poll()
        seen, reaped = [], watch.box.reaped

        def notice():
            if (tracker.poll() or {}).get("runs"):
                seen.extend(menu.own_tasks([(self.directory, self.state)]))

        def during(*args, **kw):
            notice()
            return reaped(*args, **kw)

        with patch.object(watch.box, "reaped", during):
            self.assertEqual(watch.health_command(self.root, self.sha, "false", self.checked),
                             (False, ""))
            notice()
            deployed = self.directory, None, "deployed", self.sha
            with patch.object(record, "read_state") as read:
                self.assertEqual(watch.health_command(self.root, self.sha, "true", deployed,
                                                      attempt=self.state), (True, ""))
                read.assert_not_called()
            notice()
        self.assertEqual(seen, [(2, "moving"), (2, "waiting")] * 2)
        self.assertEqual((path.stat().st_mtime_ns, path.read_bytes()), before)

    def test_only_a_seat_waiting_for_this_merge_needs_a_wakeup(self):
        for change in (None, dict(launched_session="  "), dict(launched_session="bad/name"),
                       dict(live_at=9999), dict(finished_at=9999 - watch.AFTER_MERGE_WINDOW),
                       dict(state="stopped"), dict(merge_sha="b" * 40)):
            attempt = self.state | change if change else None
            with self.subTest(change=change), watch._probe_scope(self.checked, self.sha, attempt):
                self.assertFalse(config.runs_moved_path().exists())
            self.assertFalse(config.runs_moved_path().exists())

    def test_notice_failure_cannot_change_a_verdict_or_swallow_a_stop(self):
        with patch.object(config, "runs_moved_path", side_effect=RuntimeError):
            self.assertEqual(watch.health_command(self.root, self.sha, "echo ok", self.checked,
                                                  attempt=self.state), (True, "ok"))
            with self.assertRaises(record.StopRequested), \
                    watch._probe_scope(self.checked, self.sha, self.state):
                raise record.StopRequested
        with patch.object(config, "runs_moved_path", side_effect=record.StopRequested), \
                self.assertRaises(record.StopRequested):
            with watch._probe_scope(self.checked, self.sha, self.state):
                pass


if __name__ == "__main__":
    unittest.main()
