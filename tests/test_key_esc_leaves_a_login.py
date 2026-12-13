"""A bare Esc at a login ak runs on its terminal stops it and is back at once on the page it was
opened from: no pause, no note, and a new account's login forgotten (its adapter's `forget`).  A
key whose sequence starts with Esc, or a paste, reaches the login as typed.  The login stopped
exits 0 on ^C, as some CLIs' do, so only the Esc says it did not finish.

Black-box: `AK_BIN` in a terminal (tests/fixtures/akterm.py) and over a seat's `Ctrl-b m` popup,
its harnesses the fakes of tests/fixtures/fakeadapter.py, their login a shell's reading a line.
"""

import fcntl, os, pty, re, struct, subprocess, sys, termios, threading, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, SOCKET, Home
from fixtures.akterm import Terminal

WAITS = "<login waits for a code>"
PAGE, ADD = "agentkit · config · subscriptions", "agentkit · config · add a subscription"
TYPED = "\x1b[B\x1b[200~code\x1b[201~"     # a Down arrow and a bracketed paste, each led by Esc


def login(d):
    """A login writing its account to `account`, then the code it reads to `code`; ^C ends it 0,
    leaving `interrupted`."""
    return (f"trap ': >\"{d}/interrupted\"; exit 0' INT; printf %s \"$AGENTKIT_ACCOUNT\" >\"{d}/account\"; "
            f"echo '{WAITS}'; read -r c; printf %s \"$c\" >\"{d}/code\"; exit 0")


def until(check, what, bound=20):
    end = time.monotonic() + bound
    while not (got := check()):
        if time.monotonic() > end: raise AssertionError(f"never {what}")
        time.sleep(0.02)
    return got


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class EscLeavesALogin(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.claude = fakeadapter.install(self.home, claude="pass", codex="pass")["claude"]
        self.d = self.claude.dir      # its other verbs the fake's own
        self.claude.script.write_text(self.claude.script.read_text().replace(
            "exec ", f'[ "$1" = login ] && {{ {login(self.d)}; }}\nexec ', 1))

    def open(self, models, *keys, shown):
        """The menu over `models`, each key in `keys` sent and what follows it shown, then Enter
        and its login waiting: a wait on `shown`."""
        akconfig.write(self.home, models)
        self.term = Terminal(self.home, size=(100, 40), env={"NO_COLOR": "1"})
        self.term.wait("esc leave")
        for key, then in zip(keys[::2], keys[1::2]):
            self.term.keys(*key.split())
            self.term.wait(then)
        self.term.keys("Enter")
        self.term.wait(WAITS)
        return lambda: self.term.wait(shown)

    def subscriptions(self, *keys, shown=lambda s: s.startswith(PAGE) and "[→ log in again]" in s):
        """Claude's `→ log in again` on `c`'s Subscriptions, or what `keys` then pick, its login waiting."""
        now = time.time()
        self.home.write(".agentkit/state/logins.json", {"anthropic": {"default": {
            "email": "owner@acme.test", "ends": now + 86400, "checked_at": now}}})
        return self.open({"fable": "claude", "astra": "codex"}, "c", "› Fable 5.1", "Down Down Down",
                         "› Subscriptions", "Enter", lambda s: s.startswith(PAGE) and "[→ log in again]" in s,
                         *keys, shown=shown)

    def test_esc_at_log_in_again_is_back_on_subscriptions_at_once(self):
        back = self.subscriptions()
        # a login that exits 0 the harness says it has not: read as finished, it did not finish
        self.claude.answer("auth", "signed out", 1, given=("seat",))
        self.term.keys("Escape")
        self.assertNotIn("did not finish", back())
        self.assertTrue((self.d / "interrupted").exists())

    def test_a_key_and_a_paste_reach_the_login_as_typed(self):
        back = self.subscriptions(shown=lambda s: s.startswith(PAGE))
        self.term.type(TYPED)
        self.term.keys("Enter")
        self.assertNotIn("did not finish", back())
        self.assertEqual((self.d / "code").read_text(), TYPED)
        self.assertFalse((self.d / "interrupted").exists())

    def test_esc_at_a_new_subscription_s_login_forgets_it_and_is_back_on_add(self):
        back = self.subscriptions("Down Down", "› + add a subscription", "Enter",
                                  lambda s: s.startswith(ADD) and "› Claude II" in s,
                                  shown=lambda s: s.startswith(ADD) and "› Claude II" in s)
        config = (self.home.path / ".agentkit/config.toml").read_bytes()
        self.term.keys("Escape")
        self.assertNotIn("is not added", back())
        account = (self.d / "account").read_text()
        self.assertNotIn(account, ("", "default"))
        forgot = lambda: [call["env"].get("AGENTKIT_ACCOUNT") for call in self.claude.calls("forget")]
        self.assertEqual(forgot(), [account])
        self.term.keys("Enter")                   # tried again: an account of its own
        self.term.wait(WAITS)
        self.term.keys("Escape")
        back()
        self.assertEqual(len(set(forgot())), 2)
        self.assertEqual((self.home.path / ".agentkit/config.toml").read_bytes(), config)

    def test_esc_at_a_new_session_s_login_is_back_on_its_row(self):
        self.claude.answer("auth", "signed out", 1, given=("seat",))    # so `start` logs it in
        back = self.open(["opus"], "n", "⏎ start", shown="⏎ start")
        self.term.keys("Escape")
        self.assertNotIn("did not finish", back())

    def test_esc_at_a_login_from_ctrl_b_m_is_back_on_the_popup(self):
        self.claude.script.write_text(
            "#!/bin/sh\ncase \"$1\" in\n  interactive) echo 'sleep 600' ;;\n"
            "  usage) echo '{\"provider\":\"anthropic\",\"meters\":[]}' ;;\n"
            "  login-end) echo '{\"email\":\"owner@acme.test\",\"ends\":1}' ;;\n"
            "  auth) echo 'ok; logged in as owner@acme.test' ;;\n"
            f"  login) {login(self.d)} ;;\nesac\n")
        self.home.fake("claude", "#!/bin/sh\nexec sleep 600\n")
        akconfig.write(self.home, ["opus"], workers=["opus"])
        self.home.write(".agentkit/state/logins.json", {"anthropic": {"default": {"email": "owner@acme.test", "ends": 1}}})
        done = self.home.ak("orch", "acme", "--model", "opus", "--workers", "opus", tty=True, env={"NO_COLOR": None})
        self.assertEqual(done.code, 0, done.err)
        pane = self.home.tmux("list-panes", "-t", "=acme", "-F", "#{pane_id}").out.strip()
        mouse = lambda: self.home.tmux("show-options", "-Av", "-t", "acme", "mouse").out.strip()
        master, slave = pty.openpty(); fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
        out = bytearray(); text = lambda a: re.sub(rb"\x1b\[[0-9;?]*[A-Za-z]", b"", bytes(out[a:]))
        def drain():
            try:
                while chunk := os.read(master, 65536): out.extend(chunk)
            except OSError: pass
        threading.Thread(target=drain, daemon=True).start()
        env = {**self.home.env, "TERM": "xterm-256color"}; env.pop("NO_COLOR", None)
        client = subprocess.Popen([REAL_TMUX, "-L", SOCKET, "attach", "-t", "=acme"], stdin=slave, stdout=slave, stderr=slave,
                                  env=env, preexec_fn=lambda: (os.setsid(), fcntl.ioctl(0, termios.TIOCSCTTY, 0)))
        os.close(slave); self.addCleanup(os.close, master); self.addCleanup(lambda: (client.kill(), client.wait()))
        until(lambda: b"Ctrl-b m" in text(0), "seat status bar")
        for key, *shown in ((b"\x02m", b"c config", b"esc leave"), (b"c", b"Subscriptions", b"esc back"),
                            (b"\x1b[B\x1b[B\r", b"config \xc2\xb7 subscriptions", b"log in again"), (b"\r", WAITS.encode())):
            at = len(out); os.write(master, key)
            until(lambda: all(part in text(at) for part in shown), shown)
        self.assertEqual(mouse(), "off")
        at = len(out); os.write(master, b"\x1b")
        until(lambda: b"config \xc2\xb7 subscriptions" in text(at) and mouse() == "on", "subscriptions back")
        self.assertNotIn(b"did not finish", text(at))
        self.assertTrue((self.d / "interrupted").exists())
        self.assertTrue(self.home.tmux("show-options", "-pqv", "-t", pane, "@ak_floats").out.strip())


if __name__ == "__main__":
    unittest.main()
