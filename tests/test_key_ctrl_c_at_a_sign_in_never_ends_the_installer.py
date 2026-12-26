"""Ctrl-C at any sign-in the installer starts skips that sign-in, never the install.

Seen on 9 Dec 2026 on fresh Ubuntu servers: at Codex's device-code sign-in, one Ctrl-C ended
the whole install.  install.sh runs every sign-in under one SIGINT trap, so Ctrl-C at Codex's
(codex 0.163 catches it and exits 0), at `sudo tailscale up` and at `claude setup-token` ends
that program, and the install goes on as where that sign-in fails: its note, its closing-list
line, and exit 0.

Offline: the real `install.sh --server` on a pty of its own, as
tests/test_install_ctrl_c_skips_a_sign_in.py runs it, with gh signed in, Claude's seat login
good, and fake `codex login --device-auth`, `tailscale up` and `claude setup-token` waiting on
the terminal in its usual (cooked) mode.
"""

import os
import shutil
import signal
import unittest

from test_install_ctrl_c_skips_a_sign_in import REPO, InstallPty, _alive
from test_key_install_says_what_this_machine_is import shell_quote

# Each fake answers `$*` == its sign-in by recording its PID and waiting on a line; anything
# else (`--version`, `tailscale status`) exits at once: tailscale not up, the others fine.
WAITS = """#!/bin/sh
[ "$*" = "{signin}" ] || exit {other}
{trap}echo $$ >"{pid}"
printf '%s ' "{name} is waiting"
IFS= read -r _
exit 1
"""


class CtrlCAtASignIn(InstallPty):
    def setUp(self):
        super().setUp()
        self._fake("gh", "#!/bin/sh\nexit 0\n")
        self._fake("sudo", '#!/bin/sh\n[ "$*" = "-n true" ] && exit 0\n[ "$*" = "tailscale up" ] && exec "$@"\nexit 1\n')
        # codex 0.163 exits 0 when its device-code sign-in is cut short with Ctrl-C
        for name, signin, other, trap in (("codex", "login --device-auth", 0, "trap 'exit 0' INT\n"),
                                          ("tailscale", "up", 1, ""),
                                          ("claude", "setup-token", 0, "")):
            self._fake(name, WAITS.format(signin=signin, other=other, trap=trap, name=name,
                                          pid=self.root / f"{name}.pid"))
        # `adapters/claude.sh auth seat` reads the seat login's expiry with jq
        (self.bindir / "jq").unlink()
        (self.bindir / "jq").symlink_to(shutil.which("jq"))
        (self.home / ".claude").mkdir()
        (self.home / ".claude" / ".credentials.json").write_text(
            '{"claudeAiOauth": {"accessToken": "sk-ant-oat01-acme", "expiresAt": 4102444800000}}')

    def test_ctrl_c_ends_each_sign_in_and_the_install_finishes(self):
        pids = {}

        def interrupt(name):
            def action(master, vintr):
                pids[name] = int((self.root / f"{name}.pid").read_text())
                self.assertTrue(_alive(pids[name]), f"{name} should be waiting before Ctrl-C")
                os.write(master, vintr)
            return f"{name} is waiting", action

        rc, out = self._run_pty([
            ("Which other subscriptions do you have", b"\n"),
            interrupt("codex"), interrupt("tailscale"), interrupt("claude"),
            ("Paste the token it printed", b"\n"),
        ], timeout=60)
        self.assertEqual(sorted(pids), ["claude", "codex", "tailscale"], out)
        for name, pid in pids.items():
            self.assertFalse(_alive(pid), f"{name} must have ended on Ctrl-C")
        self.assertEqual(rc, 0, out)
        rerun = f"{shell_quote(str(REPO / 'install.sh'))} --server"
        for line in (
            f"note: codex login did not finish; run {rerun} again to retry",
            f"  codex login -- run `{shell_quote(str(REPO / 'adapters/codex.sh'))} login` in a terminal (device code)",
            "note: tailscale up did not finish",
            "  tailscale -- `sudo tailscale up` (or the app), so the client can reach the server",
            "note: claude setup-token did not finish",
            "  claude worker token -- run `claude setup-token` in a terminal and write it to "
            f"{self.home}/.agentkit/secrets/claude_oauth_token, so a worker never shares the seat's login",
        ):
            self.assertIn(line, out)

    def test_ctrl_c_at_a_question_after_sign_ins_ends_the_install(self):
        # one catches Ctrl-C and exits 0, one fails, one dies of Ctrl-C; each puts back the trap it
        # found, so a trap any of them leaves is still there at the question
        rc, out = self._run_pty([
            ("Which other subscriptions do you have", b"\n"),
            ("codex is waiting", "INTR"), ("tailscale is waiting", b"\n"), ("claude is waiting", "INTR"),
            ("Paste the token it printed", "INTR"),
        ], timeout=60)
        self.assertEqual(rc, 128 + signal.SIGINT, out)
        self.assertNotIn("summary: server;", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
