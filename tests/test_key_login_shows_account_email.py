"""`→ log in again` names the subscription's recorded email when known, on main `ak` and `Ctrl-b m`.

Black-box: `AK_BIN` in a terminal (tests/fixtures/akterm.py) and over a seat's `Ctrl-b m` popup,
its harnesses the fakes of tests/fixtures/fakeadapter.py.
"""

import fcntl
import os
from pathlib import Path
import pty
import re
import struct
import subprocess
import sys
import termios
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, SOCKET, Home
from fixtures.akterm import Terminal


def _until(check, what, bound=20):
    end = time.monotonic() + bound
    while not (got := check()):
        if time.monotonic() > end:
            raise AssertionError(f"never {what}")
        time.sleep(0.02)
    return got


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class LoginShowsAccountEmail(unittest.TestCase):
    def _open_subscriptions(self, home, logins, providers=None):
        fakeadapter.install(home, claude="pass", codex="pass")["claude"].answer("login", "<refused>", 1)
        akconfig.write(home, {"fable": "claude", "astra": "codex"}, providers=providers)
        home.write(".agentkit/state/logins.json", {"anthropic": logins})
        term = Terminal(home, size=(100, 40), env={"NO_COLOR": "1"})
        term.wait("c config")
        term.keys("c")
        term.wait("› Fable 5.1")
        term.keys("Down", "Down", "Down")
        term.wait("› Subscriptions")
        term.keys("Enter")
        term.wait(lambda s: s.startswith("agentkit · config · subscriptions") and "[→ log in again]" in s)
        return term

    def _opening_line(self, term, refused="<refused>"):
        # read once the sign-in is over and its pause asks for Esc: a key sent before is the
        # sign-in's (pty_relay), let go as it ends
        term.keys("Enter")
        lines = [line.rstrip() for line in term.wait(lambda s: refused in s and "esc back" in s)
                 .split("\n") if line.strip()]
        return lines[lines.index(refused) - 1]

    def test_main_ak_shows_account_email_for_single_account(self):
        now = time.time()
        for label, email in (("plain", "owner@acme.test"), ("nbsp-padded", "\u00a0owner@acme.test\u00a0")):
            with self.subTest(label), Home() as home:
                term = self._open_subscriptions(home, {
                    "default": {"email": email, "ends": now + 86400, "checked_at": now}})
                self.assertEqual(self._opening_line(term), "Opening Claude Code to log in as owner@acme.test…")

    def test_main_ak_picks_each_subscriptions_own_email(self):
        with Home() as home:
            now = time.time()
            term = self._open_subscriptions(
                home,
                {"default": {"email": "owner@acme.test", "ends": now + 86400, "checked_at": now},
                 "two": {"email": "second@acme.test", "ends": now + 86400, "checked_at": now}},
                providers={"anthropic": {"mode": "subscription", "accounts": ["default", "two"]}},
            )
            # its own refusal: the screen a sign-in is given shows the last one's until ak clears it
            fakeadapter.Adapter(Path(home.env["AGENTKIT_ADAPTER_DIR"]), "claude").answer(
                "login", "<two refused>", 1, account="two")
            self.assertEqual(self._opening_line(term), "Opening Claude Code to log in as owner@acme.test…")
            term.keys("Escape")
            term.wait(lambda s: s.startswith("agentkit · config · subscriptions") and "Claude II" in s)
            term.keys("Down")
            term.wait(lambda s: "second@acme.test" in s and "[→ log in again]" in s)
            self.assertEqual(self._opening_line(term, "<two refused>"),
                             "Opening Claude Code to log in as second@acme.test…")

    def test_ctrl_b_m_popup_shows_account_email(self):
        with Home() as home:
            fakes = fakeadapter.install(home, claude="pass")
            fakes["claude"].script.write_text(
                "#!/bin/sh\ncase \"$1\" in\n  interactive) echo 'sleep 600' ;;\n"
                "  usage) echo '{\"provider\":\"anthropic\",\"meters\":[]}' ;;\n"
                "  login-end) echo '{\"email\":\"owner@acme.test\",\"ends\":1}' ;;\n"
                "  auth) echo 'ok; logged in as owner@acme.test' ;;\n"
                "  login) echo '<refused>'; exit 1 ;;\nesac\n")
            fakes["claude"].script.chmod(0o755)
            home.fake("claude", "#!/bin/sh\nexec sleep 600\n")
            akconfig.write(home, ["opus"], workers=["opus"])
            home.write(".agentkit/state/logins.json", {
                "anthropic": {"default": {"email": "owner@acme.test", "ends": 1}}})
            done = home.ak("orch", "acme", "--model", "opus", "--workers", "opus", tty=True,
                           env={"NO_COLOR": None})
            self.assertEqual(done.code, 0, done.err)
            mouse = lambda: home.tmux("show-options", "-Av", "-t", "acme", "mouse").out.strip()
            master, slave = pty.openpty()
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
            out = bytearray()
            text = lambda a: re.sub(rb"\x1b\[[0-9;?]*[A-Za-z]", b"", bytes(out[a:]))
            def drain():
                try:
                    while chunk := os.read(master, 65536):
                        out.extend(chunk)
                except OSError:
                    pass
            threading.Thread(target=drain, daemon=True).start()
            env = {**home.env, "TERM": "xterm-256color"}
            env.pop("NO_COLOR", None)
            client = subprocess.Popen(
                [REAL_TMUX, "-L", SOCKET, "attach", "-t", "=acme"],
                stdin=slave, stdout=slave, stderr=slave, env=env,
                preexec_fn=lambda: (os.setsid(), fcntl.ioctl(0, termios.TIOCSCTTY, 0)),
            )
            os.close(slave)
            try:
                _until(lambda: b"Ctrl-b m" in text(0), "seat status bar")
                at = len(out); os.write(master, b"\x02m")
                _until(lambda: b"c config" in text(at) and b"esc leave" in text(at), "popup menu")
                at = len(out); os.write(master, b"c")
                _until(lambda: b"Subscriptions" in text(at) and b"esc back" in text(at), "config screen")
                at = len(out); os.write(master, b"\x1b[B\x1b[B\r")
                _until(lambda: b"config \xc2\xb7 subscriptions" in text(at) and b"log in again" in text(at),
                       "subscriptions screen")
                at = len(out); os.write(master, b"\r")
                _until(lambda: b"<refused>" in text(at) and b"esc back" in text(at), "plain login popup")
                self.assertEqual(mouse(), "off")
                shown = text(at).decode("utf-8", "replace")
                self.assertIn("Opening Claude Code to log in as owner@acme.test…", shown)
                self.assertLess(shown.index("Opening Claude Code to log in as owner@acme.test…"),
                                shown.index("<refused>"))
            finally:
                client.kill()
                client.wait()
                os.close(master)

    def test_missing_or_non_printable_email_falls_back(self):
        now = time.time()
        cases = [
            ("missing", {"ends": now + 86400, "checked_at": now}),
            ("escape", {"email": "\x1b[31mowner@acme.test", "ends": now + 86400, "checked_at": now}),
            ("newline", {"email": "owner@acme.test\ninjected", "ends": now + 86400, "checked_at": now}),
            ("trailing-newline", {"email": "owner@acme.test\n", "ends": now + 86400, "checked_at": now}),
            ("tab", {"email": "owner\t@acme.test", "ends": now + 86400, "checked_at": now}),
        ]
        for label, entry in cases:
            with self.subTest(label), Home() as home:
                term = self._open_subscriptions(home, {"default": entry})
                self.assertEqual(self._opening_line(term), "Opening Claude Code to log in…")
        with self.subTest("malformed-provider"), Home() as home:
            claude = fakeadapter.install(home, claude="pass")["claude"]
            claude.answer("auth", "signed out", code=1, given=("seat",))
            claude.answer("login", "<refused>", 1)
            akconfig.write(home, ["opus"])
            home.write(".agentkit/state/logins.json", {"anthropic": ["no account record"]})
            term = Terminal(home, size=(100, 40), env={"NO_COLOR": "1"})
            term.wait("esc leave")
            term.keys("n")
            term.wait("⏎ start")
            self.assertEqual(self._opening_line(term), "Opening Claude Code to log in…")


if __name__ == "__main__":
    unittest.main()
