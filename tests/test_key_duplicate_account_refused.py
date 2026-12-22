"""One account is one subscription of its provider: `+ add a subscription` and `→ log in again`
refuse an email another of the provider's subscriptions holds, naming that one, and leave the
config and every login as they were.  The same email at another provider, and a subscription's own
email again, are taken.

Black-box: `AK_BIN`'s menu in a terminal (tests/fixtures/akterm.py).  Adding runs over fakes
(tests/fixtures/fakeadapter.py) that ignore the emails ak forbids, so ak's own check answers;
logging in again runs the real adapters/claude.sh over a fake `claude`, its logins in files.
"""

import json
import os
from pathlib import Path
import re
import shutil
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.measured import measured_menu

PAGE, ADD = "agentkit · config · subscriptions", "agentkit · config · add a subscription"
OWNER, SECOND, OTHER = "owner@acme.test", "second@acme.test", "other@acme.test"
# Claude Code's sign-in, always as the owner, into the directory it is given
CLAUDE = """#!/bin/sh
[ "$1 $2" = "auth login" ] || exit 0
printf '%s' '{creds}' >"$CLAUDE_CONFIG_DIR/.credentials.json"
printf '%s' '{who}' >"$CLAUDE_CONFIG_DIR/.claude.json"
"""


def on(page, *shown):
    return lambda screen: screen.startswith(page) and all(part in screen for part in shown)


def creds(token):
    now = time.time()
    return json.dumps({"claudeAiOauth": {
        "accessToken": token, "expiresAt": int((now + 7200) * 1000),
        "refreshTokenExpiresAt": int((now + 80000) * 1000)}})


def who(email):
    return json.dumps({"oauthAccount": {"emailAddress": email}})


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class DuplicateAccountRefused(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)

    def logins(self, **providers):
        """logins.json: each provider's {account: email}, every login ending within a day."""
        now = time.time()
        self.home.write(".agentkit/state/logins.json", {provider: {
            account: {"email": email, "ends": int(now + 80000), "checked_at": now}
            for account, email in accounts.items()} for provider, accounts in providers.items()})

    def subscriptions(self, models):
        """The menu's Subscriptions page, its first row lit."""
        self.term = measured_menu(self, self.home, env={"NO_COLOR": "1"})
        self.term.keys("c")
        self.term.wait("› Fable 5.1")
        self.term.keys(*["Down"] * (models + 1))        # past the models and `Models`
        self.term.wait("› Subscriptions")
        self.term.keys("Enter")
        self.term.wait(on(PAGE, "[→ log in again]"))

    def add(self, label):
        """`label` picked under `+ add a subscription`, Claude and ChatGPT each held once."""
        self.fakes = fakeadapter.install(self.home, claude="pass", codex="pass")
        for harness, held in (("claude", OWNER), ("codex", OTHER)):
            self.fakes[harness].answer("login-end", json.dumps({"email": held}), account="default")
        # whoever signs in anew is the owner, whose email no letter's case makes another
        self.fakes["claude"].answer("login-end", json.dumps({"email": OWNER.replace("owner", "OWNER")}))
        self.fakes["codex"].answer("login-end", json.dumps({"email": OWNER}))
        self.config = akconfig.write(self.home, {"fable": "claude", "astra": "codex"}, providers={
            name: {"mode": "subscription", "accounts": ["default"]} for name in ("anthropic", "openai")})
        self.before = self.config.read_bytes()
        self.logins(anthropic={"default": OWNER}, openai={"default": OTHER})
        self.subscriptions(2)
        self.term.keys("Down", "Down")
        self.term.wait("› + add a subscription")
        self.term.keys("Enter")
        rows = [line[2:].strip() for line in self.term.wait(on(ADD, label)).split("\n")[2:]
                if line[:2] in ("  ", "› ")]             # no company's heading
        self.term.keys(*["Down"] * rows.index(label))
        self.term.wait(on(ADD, f"› {label}"))
        self.term.keys("Enter")

    def real(self):
        """Claude I and Claude II signed in under the real adapter, on Subscriptions."""
        path = self.home.env["PATH"]
        if shutil.which("security", path=path):          # macOS: its Keychain is the person's own
            tools = self.home.root / "tools"
            tools.mkdir()
            for tool in (tool for folder in path.split(os.pathsep) if Path(folder).is_dir()
                         for tool in Path(folder).iterdir()):
                if tool.name != "security" and not (tools / tool.name).is_symlink():
                    (tools / tool.name).symlink_to(tool)
            self.home.env["PATH"] = str(tools)
        self.home.fake("claude", CLAUDE.format(creds=creds("tok-fresh"), who=who(OWNER)))
        self.one = [self.home.write(".claude/.credentials.json", creds("tok-one")),
                    self.home.write(".claude.json", who(OWNER))]
        self.two = [self.home.write(".claude-two/.credentials.json", creds("tok-two")),
                    self.home.write(".claude-two/.claude.json", who(SECOND))]
        self.kept = [path.read_bytes() for path in self.two]
        akconfig.write(self.home, ["fable"], providers={
            "anthropic": {"mode": "subscription", "accounts": ["default", "two"]}})
        self.logins(anthropic={"default": OWNER, "two": SECOND})
        self.subscriptions(1)

    def test_adding_an_email_its_provider_has_is_refused_and_forgotten(self):
        self.add("Claude II")
        refused = re.compile(r"OWNER@acme\.test is already added as Claude\s*$", re.M)
        self.term.wait(lambda screen: refused.search(screen) and "esc back" in screen
                       and not screen.startswith("agentkit"))
        self.term.keys("Enter")
        self.term.wait(lambda screen: screen.startswith(PAGE) and refused.search(screen))
        self.assertEqual(self.config.read_bytes(), self.before)
        [login], [forgot] = (self.fakes["claude"].calls(verb) for verb in ("login", "forget"))
        fresh = login["env"]["AGENTKIT_ACCOUNT"]
        self.assertNotIn(fresh, ("", "default"))
        self.assertEqual(forgot["env"]["AGENTKIT_ACCOUNT"], fresh)

    def test_an_email_another_provider_has_is_added(self):
        self.add("ChatGPT II")
        added = self.term.wait(on(PAGE, "› ChatGPT II", f"    {OWNER}"))
        self.assertNotIn("already added", added)
        [login] = self.fakes["codex"].calls("login")
        self.assertEqual(akconfig.read(self.home)["providers"]["openai"]["accounts"],
                         ["default", login["env"]["AGENTKIT_ACCOUNT"]])
        self.assertEqual(self.fakes["codex"].calls("forget"), [])

    def test_logging_in_again_as_another_subscription_keeps_the_login_it_had(self):
        self.real()
        self.term.keys("Down")
        self.term.wait(on(PAGE, "› Claude II", "[→ log in again]"))
        self.term.keys("Enter")
        self.term.wait(lambda screen: f"{OWNER} is already added as Claude I\n" in screen
                       and "esc back" in screen)
        self.term.keys("Enter")
        self.term.wait(on(PAGE, "Claude II's sign-in did not finish"))
        self.assertEqual([path.read_bytes() for path in self.two], self.kept)
        kept = json.loads((self.home.path / ".agentkit/state/logins.json").read_text())
        self.assertEqual(kept["anthropic"]["two"]["email"], SECOND)

    def test_logging_in_again_with_its_own_email_renews_it(self):
        self.real()
        self.term.keys("Enter")
        token = lambda: json.loads(self.one[0].read_text())["claudeAiOauth"]["accessToken"]
        self.term.wait(lambda _: token() == "tok-fresh")    # by now the page it left is cleared
        back = self.term.wait(on(PAGE, "› Claude I "))
        self.assertNotIn("already added", back)
        self.assertNotIn("did not finish", back)
        self.assertEqual([path.read_bytes() for path in self.two], self.kept)


if __name__ == "__main__":
    unittest.main()
