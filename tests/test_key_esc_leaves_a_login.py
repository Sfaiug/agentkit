"""A bare Esc at a login ak runs on its terminal stops it and is back at once on the page it was
opened from: no pause, no note, and a new account's login forgotten (its adapter's `forget`).  A
key whose sequence starts with Esc, or a paste, reaches the login as typed.  The login stopped
exits 0 on ^C, as some CLIs' do, so only the Esc says it did not finish.

Black-box: `AK_BIN` in a terminal (tests/fixtures/akterm.py), its harnesses the fakes of
tests/fixtures/fakeadapter.py, their login a shell's reading a line.
"""

import sys, time, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal
from test_key_new_subscription_signs_in_afresh import ADD, PAGE, title

WAITS = "<login waits for a code>"
TYPED = "\x1b[B\x1b[200~code\x1b[201~"     # a Down arrow and a bracketed paste, each led by Esc


def login(d):
    """A login writing its account to `account`, then the code it reads to `code`; ^C ends it 0,
    leaving `interrupted`."""
    return (f"trap ': >\"{d}/interrupted\"; exit 0' INT; printf %s \"$AGENTKIT_ACCOUNT\" >\"{d}/account\"; "
            f"echo '{WAITS}'; read -r c; printf %s \"$c\" >\"{d}/code\"; exit 0")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class EscLeavesALogin(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        self.claude = fakeadapter.install(self.home, claude="pass", codex="pass")["claude"]
        self.d = self.claude.dir      # its other verbs the fake's own
        self.claude.script.write_text(self.claude.script.read_text().replace(
            "exec ", f'[ "$1" = login ] && {{ {login(self.d)}; }}\nexec ', 1))

    def open(self, models, *keys, shown, waits=WAITS, **config):
        """The menu over `models`, each key in `keys` sent and what follows it shown, then Enter
        and its login waiting, or `waits`: a wait on `shown`."""
        akconfig.write(self.home, models, **config)
        self.term = Terminal(self.home, size=(100, 40), env={"NO_COLOR": "1"})
        self.term.wait("esc leave")
        for key, then in zip(keys[::2], keys[1::2]):
            self.term.keys(*key.split())
            self.term.wait(then)
        self.term.keys("Enter")
        self.term.wait(waits)
        return lambda: self.term.wait(shown)

    def subscriptions(self, *keys, shown=lambda s: s.startswith(PAGE) and "[sign in]" in s, **more):
        """Claude's `→ log in again` on `c`'s Subscriptions, or what `keys` then pick, its login waiting."""
        now = time.time()
        self.home.write(".agentkit/state/logins.json", {"anthropic": {"default": {
            "email": "owner@acme.test", "ends": now + 86400, "checked_at": now}}})
        # past Codex, 6 Astra and `Models`
        return self.open({"fable": "claude", "astra": "codex"}, "c", "› Fable 5.1",
                         "Down Down Down Down", "› Subscriptions", "Enter",
                         lambda s: s.startswith(PAGE) and "[sign in]" in s, *keys, shown=shown, **more)

    def checking(self):
        """Hold the checks before and after the login so both waits are drawn."""
        self.claude.script.write_text(self.claude.script.read_text().replace("exec ", f"""\
if [ "$1" = login-end ]; then
    until [ -e "{self.d}/release" ]; do sleep .05; done
    : >"{self.d}/answered"
elif [ "$1 $2" = "auth seat" ] && [ -e "{self.d}/account" ]; then
    until [ -e "{self.d}/checked" ]; do sleep .05; done
fi
exec """, 1))
        providers = {"anthropic": {"mode": "subscription", "accounts": ["default", "work"]}}
        return self.subscriptions(waits=lambda s: "'s subscriptions" in s and "esc back" in s,
                                  providers=providers)

    def test_esc_while_the_other_logins_are_asked_is_back_too(self):
        back = self.checking()
        self.term.keys("Escape")
        self.assertNotIn("did not finish", back())
        # the answer nobody waits for opens no login: the page still takes the keys after it
        (self.d / "release").touch()
        until = time.monotonic() + 30
        while not (self.d / "answered").exists() and time.monotonic() < until:
            time.sleep(.05)
        self.term.keys("Down", "Down", "Down")
        self.term.wait("› + add a subscription")
        self.assertTrue((self.d / "answered").exists())
        self.assertFalse((self.d / "account").exists())

    def test_control_keys_are_ignored_and_the_next_check_keeps_the_page_title(self):
        self.checking()
        self.term.keys("C-c", "C-s", "C-d", "x", "Enter")
        (self.d / "release").touch()
        self.term.wait(WAITS)
        self.term.keys("y", "Enter")
        checked = self.term.wait("checking the Claude Code login")
        (self.d / "checked").touch()
        self.assertEqual((self.d / "code").read_text(), "y")
        self.assertEqual(title(checked), PAGE + " · signing in")
        self.assertNotIn("esc back", checked)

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


if __name__ == "__main__":
    unittest.main()
