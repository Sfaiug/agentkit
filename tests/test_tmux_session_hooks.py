"""A bare `tmux new-session`, `rename-session` or `kill-session` on ak's server touches
`live_sync.seats_moved_path()` (`orch.hook_options`), so the live hub wakes before its next list;
a STATE or HOME taken away stays away.  On a real throwaway server, under a HOME holding spaces,
quotes and `#[archive]`; a server waits for its hook jobs before it exits, so one gone has run
them all."""

import os
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config, guard, live_sync, orch

@unittest.skipUnless(shutil.which(guard.real("tmux")), "no tmux")
class SessionHooksTouchSeatsMoved(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = patch.object(config, "HOME", Path(tmp.name) / "a 'b' \"c\" #[archive]" / ".agentkit")
        home.start()
        self.addCleanup(home.stop)
        self.mark, self.socket, self.pidfd = live_sync.seats_moved_path(), None, None
        self.addCleanup(self.stop)

    def tmux(self, *args, input=None):
        return subprocess.run(orch.tmux_argv(self.socket, *args), input=input, text=True,
                              capture_output=True, timeout=30)

    def start(self, exit_empty="on"):
        """A fresh STATE and a server holding one session `a`, then ak's conf loaded into it."""
        self.stop()
        shutil.rmtree(config.HOME, ignore_errors=True)
        config.STATE.mkdir(parents=True)
        self.socket = f"ak-test-{uuid.uuid4().hex}"
        self.assertEqual(self.tmux("-f", "/dev/null", "new-session", "-d", "-s", "a").returncode, 0)
        self.tmux("set", "-g", "exit-empty", exit_empty)
        self.pidfd = os.pidfd_open(int(self.tmux("display", "-p", "#{pid}").stdout))
        self.assertEqual(self.tmux("source-file", "-", input=orch.server_conf()).returncode, 0)

    def stop(self):
        """Kill the server and wait for it to exit, which waits for its hook jobs."""
        if self.socket:
            self.tmux("kill-server")
        if self.pidfd is not None:
            self.assertTrue(select.select([self.pidfd], [], [], 60)[0], "tmux server still up")
            os.close(self.pidfd)
            self.pidfd = None

    def touched(self, old, *args):
        """Run that tmux command on no marker, or on an `old` one stamped at 0, and wait for its
        hook to stamp it."""
        self.mark.unlink(missing_ok=True)
        if old:
            self.mark.touch()
            os.utime(self.mark, (0, 0))
        self.assertEqual(self.tmux(*args).returncode, 0)
        deadline = time.monotonic() + 60
        while not (self.mark.exists() and self.mark.stat().st_mtime):
            self.assertLess(time.monotonic(), deadline, f"{args} left {self.mark} alone")
            time.sleep(0.05)

    def test_conf_sets_each_session_hook(self):
        conf = orch.server_conf()
        for hook in ("session-created", "session-closed", "session-renamed"):
            self.assertIn(hook, orch.hook_options())
            self.assertIn(f"set -gq {hook} ", conf)

    def test_new_rename_and_kill_session_touch_the_marker(self):
        self.start()
        for old in (False, True):
            self.touched(old, "new-session", "-d", "-s", "b")
            self.touched(old, "rename-session", "-t", "=b", "c")
            self.touched(old, "kill-session", "-t", "=c")

    def test_closing_the_only_session_touches_the_marker(self):
        for exit_empty in ("on", "off"):
            with self.subTest(exit_empty=exit_empty):
                self.start(exit_empty)
                tracker = live_sync.ChangeTracker()
                tracker.poll()
                self.assertEqual(self.tmux("kill-session", "-t", "=a").returncode, 0)
                self.stop()
                self.assertTrue(self.mark.exists())
                self.assertTrue(tracker.poll()["sessions"])

    def test_a_home_or_state_taken_away_stays_away(self):
        for gone in ("STATE", "HOME"):
            with self.subTest(gone=gone):
                self.start()
                shutil.rmtree(getattr(config, gone))
                self.assertEqual(self.tmux("new-session", "-d", "-s", "b").returncode, 0)
                self.assertEqual(self.tmux("rename-session", "-t", "=b", "c").returncode, 0)
                self.stop()
                self.assertFalse(getattr(config, gone).exists())


if __name__ == "__main__":
    unittest.main()
