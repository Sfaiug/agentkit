"""A tmux that never answers ends ak's call to it as a refusal, so the tick that asked goes on.

Offline: a fake tmux first on PATH that sleeps far past the ceiling, and a ceiling shortened for
the test.  No real tmux, server or seat.
"""

import os
import signal
import sys
from unittest.mock import patch
import unittest

from fixtures.sandbox import Sandbox
from agentkit import menu, orch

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
