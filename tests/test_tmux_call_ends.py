"""A tmux that never answers ends ak's call to it as a refusal, so the tick that asked goes on.

Offline: a fake tmux first on PATH that sleeps far past the ceiling, and a ceiling shortened for
the test.  No real tmux, server or seat.
"""

import os
import select
import signal
import subprocess
import sys
from unittest.mock import patch
import unittest

from fixtures.sandbox import REPO, Sandbox
from agentkit import config, menu, orch

HUNG = "#!/bin/sh\nexec sleep 5\n"   # exec: the timeout's kill reaches the sleeper itself


class TmuxCallEnds(Sandbox):
    def setUp(self):
        super().setUp()
        folder = self.root / "hung-bin"
        folder.mkdir()
        self.tmux = folder / "tmux"
        self.tmux.write_text(HUNG)
        self.tmux.chmod(0o755)
        self.stack.enter_context(patch.dict(
            os.environ, {"PATH": f"{folder}{os.pathsep}{os.environ.get('PATH', '')}"}))
        self.stack.enter_context(patch.object(orch, "TMUX_CEILING", 0.5, create=True))

    def test_a_hangup_of_the_callers_group_cannot_cut_a_reply_short(self):
        self.tmux.write_text(f"#!{sys.executable}\nimport os\nprint(os.getpgrp())\n")

        def switch(*_a, **_kw):
            return orch.tmux_out("capture-pane", "-p", timeout=5)

        with patch.object(orch, "switch_orchestrator", switch):
            rc, group = menu.switch_waited(self.cfg, "acme", "fable")
        self.assertEqual(rc, 0)
        self.assertNotEqual(int(group), os.getpgrp())

        # Cancelling an ordinary listing must take its client too, even under nohup.
        self.addCleanup(signal.signal, signal.SIGHUP, signal.signal(signal.SIGHUP, signal.SIG_IGN))
        self.assertEqual(orch.tmux_out("list-sessions", timeout=5), (0, str(os.getpgrp())))

    def test_a_hangup_during_the_pane_check_cannot_skip_switch(self):
        # A foreground tmux exits successfully before printing pane_dead on hang-up.
        self.tmux.write_text(f"#!{sys.executable}\nimport os\nif os.getpgrp() != {os.getpgrp()}: print(0)\n")
        selected = config.save_session(self.cfg, "acme", "opus", ["astra"])
        asked = []
        with patch.object(orch, "find", return_value={"name": "acme"}), \
                patch.object(orch, "launch_pane", return_value="%7"), \
                patch.object(orch, "switch_orchestrator") as move:
            menu.session_mark(self.cfg, "acme", selected, "fable", 0, {},
                              lambda _q, _m, action: asked.append(action))
        self.assertEqual(asked, ["Switch"])
        move.assert_not_called()

    def test_a_stuck_client_ends_even_when_the_menu_is_killed(self):
        os.mkfifo(self.root / "pid")
        heard = os.open(self.root / "pid", os.O_RDWR)
        self.addCleanup(os.close, heard)
        self.tmux.write_text('#!/bin/sh\necho $$ >"$HOME/pid"\nexec sleep 60\n')
        job = subprocess.Popen([sys.executable, "-c", """
from agentkit import orch
with orch.protect_tmux_from_hangup():
    orch.tmux_out("list-sessions")
"""], cwd=REPO)
        self.addCleanup(job.wait)
        self.addCleanup(job.kill)
        self.assertTrue(select.select([heard], [], [], 15)[0])
        client = os.pidfd_open(int(os.read(heard, 20)))
        self.addCleanup(os.close, client)
        job.kill()
        ended = select.select([client], [], [], 5)[0]
        if not ended:
            signal.pidfd_send_signal(client, signal.SIGKILL)
        self.assertTrue(ended, "tmux outlived its caller")

    def test_a_call_without_a_timeout_ends_as_a_refusal(self):
        rc, out = orch.tmux_out("list-sessions", "-F", "#{session_name}")
        self.assertEqual(rc, 124)
        self.assertEqual(out, "tmux did not answer list-sessions within 0.5 s")

    def test_a_callers_own_timeout_ends_the_same_way(self):
        rc, out = orch.tmux_out("send-keys", "-t", "%1", "-l", "the owner's words", timeout=0.2)
        self.assertEqual(rc, 124)
        self.assertNotIn("owner's words", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
