"""A seat's login check asks about its own provider, so a second OpenCode subscription signed
in to that provider alone takes new and reopened seats even where OpenCode runs another
provider too.

Review of the named OpenCode login task, 2 Dec 2026, found a seat kept on a spent usual login
while a second subscription had room.  Black-box: `ak orch` from outside through
tests/fixtures/akbin.py on fakeadapter.py, whose `auth seat` says no for the usual login and
for `second` says yes only where AGENTKIT_PROVIDER names `acme` alone.
"""

import json, shlex, sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat

SIGNED_OUT = "opencode: no login for provider; run opencode auth login"
MODELS = {"alpha": {"harness": "opencode", "model": "acme/alpha", "provider": "acme"},
          "gamma": {"harness": "opencode", "model": "beta/gamma", "provider": "beta"}}


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ASeatOpensOnASubscriptionSignedInToItsProviderAlone(unittest.TestCase):
    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        self.configure(["default", "second"])
        self.fake = fakeadapter.install(home, opencode="pass")["opencode"]
        self.fake.answer("auth", SIGNED_OUT, 1, given=("seat",))
        self.fake.answer("auth", "opencode: logged in for acme", 0,
                         given=("seat",), account="second", provider="acme")
        Seat(home, "closed", alive=False, model="alpha", record={
            "account": "removed", "home_account": "removed", "conversation": "ses_closed1"})
        self.path = home.path / ".agentkit/state/session-closed.json"

    def configure(self, accounts):
        akconfig.write(self.home, MODELS, providers={
            "acme": {"mode": "subscription", "accounts": accounts}, "beta": {"mode": "subscription"}})

    def recorded(self):
        record = json.loads(self.path.read_text())
        return record["account"], record["home_account"]

    def test_new_seat_dry_run_prints_command_on_second(self):
        done = self.home.ak("orch", "fresh", "--model", "alpha", "--workers", "alpha", "--dry-run")
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertIn("AGENTKIT_ACCOUNT=second", shlex.split(done.out.splitlines()[-1]))
        asked = [c["env"].get("AGENTKIT_PROVIDER") for c in self.fake.calls("auth") if c["argv"] == ["seat"]]
        self.assertEqual(set(asked), {"acme"})

    def test_closed_seat_on_unlisted_login_reopens_on_second(self):
        done = self.home.ak("orch", "closed")
        self.assertEqual(done.code, 0, done.out + done.err)
        self.assertEqual(self.recorded(), ("second", "second"))
        self.assertEqual([c["env"].get("AGENTKIT_ACCOUNT") for c in self.fake.calls("interactive")], ["second"])

    def test_with_second_signed_out_as_well_it_refuses_in_one_line(self):
        self.fake.answer("auth", SIGNED_OUT, 1, given=("seat",), account="second", provider="acme")
        reopen = self.home.ak("orch", "closed")
        self.assertNotEqual(reopen.code, 0, reopen.out)
        self.assertEqual(len(reopen.err.splitlines()), 1, reopen.err)
        self.assertEqual(self.recorded(), ("removed", "removed"))
        # On `["default", "second"]`, `opening_account` opens `default` so the owner can sign in;
        # without `default` listed, the new seat refuses in one line, as today.
        fallback = self.home.ak("orch", "fresh", "--model", "alpha", "--workers", "alpha", "--dry-run")
        self.assertEqual(fallback.code, 0, fallback.out + fallback.err)
        self.assertNotIn("AGENTKIT_ACCOUNT=second", shlex.split(fallback.out.splitlines()[-1]))
        self.configure(["second"])
        refused = self.home.ak("orch", "fresh", "--model", "alpha", "--workers", "alpha", "--dry-run")
        self.assertNotEqual(refused.code, 0, refused.out)
        self.assertEqual(len(refused.err.splitlines()), 1, refused.err)


if __name__ == "__main__":
    unittest.main()
