"""A worker's security key request on Subscriptions lasts until recovery releases its receipt.

Black-box: AK_BIN's menu in a terminal over a temporary HOME. The fake adapters pass ordinary
auth and wait for a line at sign-in.
"""

import json
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import AK, REAL_TMUX, Home
from fixtures.akterm import SERVER, Terminal
from test_key_esc_leaves_a_login import WAITS, login
from test_key_log_in_again_only_when_needed import LIT, UNLIT, acts, lines

LINK = "https://acme.test/login"


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class SubscriptionReauthentication(unittest.TestCase):
    def open(self, named=False, interrupt=None):
        self.home = Home()
        self.addCleanup(self.home.close)
        fakes = fakeadapter.install(self.home, claude="pass", codex="pass", relay="pass")
        self.harness = "relay" if named else "codex"
        self.account = "two" if named else "default"
        self.label = "ChatGPT II" if named else "ChatGPT"
        self.fake = fakes[self.harness]
        self.fake.answer("login", LINK, code=None)
        fakes["codex"].answer("login-end", '{"email":"new@acme.test"}')
        providers = {"openai": {"mode": "subscription", "accounts": ["default", "two"]}}
        akconfig.write(self.home, {"fable": "claude", "astra": "codex"},
                       providers=providers if named else None)
        now = time.time()
        login = {"email": "owner@acme.test", "ends": now + 60 * 86400, "checked_at": now}
        self.logins = self.home.write(".agentkit/state/logins.json", {
            "openai": dict.fromkeys(("default", self.account), login)})
        week = {"meters": [{"name": "weekly", "used": 40, "window_secs": 604800}], "resets": 1}
        self.home.write(".agentkit/state/usage.json", {"fetched_at": now, "providers": {
            "openai": {"accounts": {"default": week, "two": week}} if named else week}})
        env = {"NO_COLOR": "1"}
        self.term = (Terminal(self.home, "-c", 'stty intr "$1" && exec "$0"', AK, interrupt,
                              program="/bin/sh", env=env) if interrupt else Terminal(self.home, env=env))
        self.addCleanup(self.home.tmux, "respawn-pane", "-k", "-t", self.term.pane,
                        "sleep 86400", server=SERVER)
        self.term.wait("esc leave")
        self.term.keys("c")
        self.term.wait("› Fable 5.1")
        self.term.keys("Down", "Down", "Down")
        self.term.wait("› Subscriptions")
        self.term.keys("Enter")
        self.term.wait(lambda s: acts(s, "Claude") == ["− remove"])

    def receipt(self, run="fix-api", **extra):
        wait = {"provider": "openai", "account": self.account, "after": time.time_ns(), "extra": 1}
        return self.home.write(f".agentkit/runs/{run}/run.json", {
            "state": "waiting_login", "waiting_for": self.harness, "login_wait": wait, **extra})

    def update(self, receipt, **changes):
        state = json.loads(receipt.read_text())
        self.home.write(receipt.with_suffix(".tmp"), {**state, **changes}).replace(receipt)

    def offered(self, pending, label=None):
        expected = ["→ spend a reset", "− remove"]
        if pending:
            expected.insert(0, "[→ log in again]")
        keys = LIT.format("log in again") if pending else UNLIT
        self.term.wait(lambda s: keys in lines(s) and acts(s, label or self.label) == expected
                       and ("physical security key" in s) == pending)

    def start(self):
        self.term.keys("Enter")
        shown = self.term.wait(LINK)
        self.assertIn("private window", shown)
        self.assertIn("device with your physical security key", shown)

    def finish(self):
        self.term.keys("Enter")
        self.offered(True)   # success alone does not release a worker
        self.assertEqual(json.loads(self.logins.read_text())["openai"][self.account]["email"],
                         "new@acme.test")
        call = self.fake.calls("login")[-1]
        self.assertEqual((call["argv"], call["env"]["AGENTKIT_PROVIDER"],
                          call["env"]["AGENTKIT_ACCOUNT"]),
                         (["again"], "openai", "" if self.account == "default" else self.account))

    def test_only_the_named_login_until_the_last_wait_is_released(self):
        self.open(named=True)
        first = self.receipt()
        second = self.receipt("fix-ui")
        self.term.keys("Down")
        self.offered(False, "ChatGPT I")
        self.term.keys("Down")
        self.offered(True)
        before = self.logins.read_bytes()
        self.start()
        self.term.keys("Escape")
        self.offered(True)
        self.assertEqual(self.logins.read_bytes(), before)
        self.update(first, login_back_at=time.time())
        self.start()
        self.finish()
        self.update(second, login_back_at=time.time())
        self.offered(False)

    def test_waits_come_and_go_on_the_open_default_login(self):
        self.open()
        self.receipt("nested", unattended=True)
        self.home.write(".agentkit/runs/expired/run.json",
                        {"state": "waiting_login", "waiting_for": "codex"})
        self.term.keys("Down")
        self.offered(False)
        receipt = self.receipt()
        self.offered(True)
        self.start()
        self.finish()
        receipt.unlink()
        self.offered(False)
        receipt = self.receipt()
        self.offered(True)
        self.update(receipt, state="running")
        self.offered(False)

    def test_a_login_cannot_renew_a_different_harness_waiting_by_the_time_it_finishes(self):
        self.open()
        self.receipt()
        self.term.keys("Down")
        self.offered(True)
        before = self.logins.read_bytes()
        self.start()
        self.receipt(waiting_for="relay")
        self.term.keys("Enter")
        self.offered(True)
        self.assertEqual(self.logins.read_bytes(), before)

    def interrupt_login(self, key, interrupt=None):
        self.open(interrupt=interrupt)
        self.receipt()
        self.term.keys("Down")
        self.offered(True)
        before = self.logins.read_bytes()
        script = self.fake.script
        script.write_text(script.read_text().replace(
            "exec ", f'[ "$1" = login ] && {{ {login(self.fake.dir)}; }}\nexec ', 1))
        self.term.keys("Enter")
        self.term.wait(WAITS)
        self.term.keys(key)
        self.offered(True)
        self.assertTrue((self.fake.dir / "interrupted").exists())
        self.assertEqual(self.logins.read_bytes(), before)

    def test_ctrl_c_cannot_renew_the_old_login_even_when_the_adapter_exits_zero(self):
        self.interrupt_login("C-c")

    def test_the_configured_interrupt_cannot_renew_the_old_login(self):
        self.interrupt_login("C-x", "^X")


if __name__ == "__main__":
    unittest.main()
