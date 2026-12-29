"""`→ log in again` names the subscription's recorded email when known.

Black-box: `AK_BIN` in a terminal (tests/fixtures/akterm.py), its harnesses the fakes of
tests/fixtures/fakeadapter.py.
"""

from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal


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
        term.keys("Down", "Down", "Down", "Down")     # past Codex, 6 Astra and `Models`
        term.wait("› Subscriptions")
        term.keys("Enter")
        term.wait(lambda s: s.startswith("agentkit · config · subscriptions") and "[sign in]" in s)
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
        for label, login in (
                ("plain", {"email": "owner@acme.test", "ends": now + 86400}),
                ("nbsp-padded", {"email": "\u00a0owner@acme.test\u00a0", "ends": now + 86400}),
                ("signed out", {"email": None, "ends": None, "out_since": now - 60,
                                "known": {"email": "owner@acme.test"}})):
            with self.subTest(label), Home() as home:
                term = self._open_subscriptions(home, {"default": {**login, "checked_at": now}})
                term.wait("owner@acme.test")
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
            term.wait(lambda s: "second@acme.test" in s and "[sign in]" in s)
            self.assertEqual(self._opening_line(term, "<two refused>"),
                             "Opening Claude Code to log in as second@acme.test…")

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
