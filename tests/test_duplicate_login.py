"""A login cannot take another subscription's email, even one added while it was open."""

import json
import os
import subprocess
import unittest
from unittest.mock import Mock, patch

from fixtures.sandbox import REPO, Sandbox
from test_provider_named import CONFIG
from agentkit import config, logins, menu, orch

EMAIL = "owner@acme.test"
BOTH = CONFIG.replace("[providers.acme]", '[providers.acme]\naccounts = ["default", "two"]')
ADAPTER = """#!/bin/sh
case "$1" in
  login-end) [ "$AGENTKIT_PROVIDER" = acme ] && echo '{"email":"owner@acme.test"}' ;;
  login) cd "$HOME" || exit 1
         [ -f next ] || exit 0
         mv next "$AGENTKIT_GUARD_CONFIG" || exit 1
         [ -f staged ] || exit 0
         exec python3 "$STAGE" commit staged live --json email 2>error ;;
esac
"""


class DuplicateLogin(Sandbox):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, clear=True, PATH=os.environ["PATH"], HOME=str(self.root),
                                     AGENTKIT_ADAPTER_DIR=str(self.root), AGENTKIT_PROVIDER="zeta",
                                     STAGE=str(REPO / "tools/stage_login.py")))
        self.adapter = self.root / "relay.sh"
        self.adapter.write_text(ADAPTER)
        self.adapter.chmod(0o755)
        self.path = config.HOME / config.CONFIG_NAME
        self.path.write_text(CONFIG)
        self.cfg = config.load()
        self.keys = Mock()
        self.enterContext(patch.object(menu, "_tty_fd", return_value=None))
        self.auth = self.enterContext(patch.object(menu, "harness_plugin")).return_value.seat_auth
        self.auth.return_value = (True, "")
        self.pause = self.enterContext(patch.object(menu, "pause"))
        self.printed = self.enterContext(patch("builtins.print"))
        self.run_adapter = self.enterContext(patch.object(subprocess, "run", wraps=subprocess.run))

    def test_a_missing_answer_is_never_guessed(self):
        self.assertEqual(logins.other_emails(self.cfg, "acme"), {EMAIL: "Acme"})
        self.assertIsNone(logins.duplicate_of({}, "acme", others={}))
        self.assertEqual(logins.duplicate_of(self.cfg, "acme", others={" OWNER@ACME.TEST ": "A"}),
                         (EMAIL, "A"))
        accounts = self.cfg["providers"]["acme"]["accounts"] = ["default", "two", "three"]
        logins.path().write_text(json.dumps({"acme": dict.fromkeys(accounts, {"email": EMAIL})}))
        with patch.object(logins, "_ask", side_effect=[{"email": None}, None, None]):
            with self.assertRaisesRegex(config.Error, "whose login Acme II is"):
                logins.other_emails(self.cfg, "acme")
            self.assertIsNone(logins.duplicate_of(self.cfg, "acme", others={EMAIL: "Acme II"}))
        self.assertEqual(logins.forbid_env({"a": "A\t I", "b": "B\x1b", "c\n": "C", 1: ""}),
                         {logins.FORBID_EMAILS_ENV: "a\tA I\nb"})
        self.assertEqual(logins.forbid_env({}), {logins.FORBID_EMAILS_ENV: ""})

    def test_install_never_gets_a_guard(self):
        os.environ.update(AGENTKIT_FORBID_EMAILS="old", AGENTKIT_GUARD_NAME="old")
        with patch.object(logins, "forbid_env") as forbid:
            menu._adapter_verbs(self.keys, "relay", ("install",), "Acme", provider="acme", cfg=self.cfg)
        forbid.assert_not_called()
        env = self.run_adapter.call_args.kwargs["env"]
        self.assertNotIn(logins.FORBID_EMAILS_ENV, env)
        self.assertNotIn("AGENTKIT_GUARD_NAME", env)

    def sign_in(self):
        return menu.sign_in(self.cfg, self.keys, ("acme", None, "Acme"))

    def test_sole_login_stages_and_keeps_its_credential_when_another_arrives(self):
        (self.root / "live").write_text("prior")
        (self.root / "staged").write_text(json.dumps({"email": EMAIL}))
        (self.root / "next").write_text(BOTH)
        self.assertEqual(self.sign_in(), "Acme's sign-in did not finish")
        env = self.run_adapter.call_args.kwargs["env"]
        self.assertEqual(env[logins.FORBID_EMAILS_ENV], "\n")
        self.assertEqual(env["AGENTKIT_GUARD_ADAPTER"], str(self.adapter))
        self.assertEqual(env["AGENTKIT_GUARD_STATE"], str(config.STATE))
        self.assertEqual(env["AGENTKIT_GUARD_NAME"], "Acme")
        self.assertEqual(json.loads(env["AGENTKIT_LOGIN_HOMES"])[config.ADAPTER_DIR_ENV], str(self.root))
        self.assertIn("already added as Acme II", (self.root / "error").read_text())
        self.assertEqual((self.root / "live").read_text(), "prior")
        self.pause.assert_called_once_with()

    def test_successful_exit_still_checks_the_current_subscriptions(self):
        (self.root / "next").write_text(BOTH)
        message = f"{EMAIL} is already added as Acme II"
        with patch.object(menu, "_renewed") as renewed:
            self.assertEqual(self.sign_in(), message)
            renewed.assert_not_called()
        self.pause.assert_called_once_with(message)
        self.assertNotIn(message, str(self.printed.call_args_list))

    def test_duplicate_addition_is_forgotten(self):
        self.assertEqual(menu._add_subscription(self.cfg, self.keys, "acme", ["default", "two"],
                                                "Acme II"), f"{EMAIL} is already added as Acme")
        login, forget = self.run_adapter.call_args_list
        self.assertEqual(login.kwargs["env"][logins.FORBID_EMAILS_ENV], f"{EMAIL}\tAcme")
        self.assertEqual(forget.args[0][1], "forget")
        self.assertNotIn(logins.FORBID_EMAILS_ENV, forget.kwargs["env"])
        self.assertEqual(config.accounts(self.cfg, "acme"), [])

    def test_a_login_is_not_opened_beside_one_nobody_can_name(self):
        self.adapter.write_text("#!/bin/sh\nexit 1\n")
        add = lambda: menu._add_subscription(self.cfg, self.keys, "acme", ["default", "two"], "Acme II")
        self.assertEqual(add(), "cannot tell whose login Acme is; try again")
        self.run_adapter.assert_not_called()
        self.assertEqual(config.accounts(self.cfg, "acme"), [])

    def test_duplicate_cannot_start_a_session(self):
        self.path.write_text(BOTH)
        born = dict(cfg=self.cfg, typed="", name="fix-api", selected={"orchestrator": "rocket"})
        self.auth.side_effect = [(False, ""), (True, "")]
        with patch.object(orch, "taken_names", return_value=set()), patch.object(orch, "create") as create, \
                patch.object(orch, "refuse_start", return_value=None):
            self.assertIsNone(menu.start_born(born, False, self.keys))
            create.assert_not_called()
        self.assertEqual(born["said"], f"{EMAIL} is already added as Acme II")

    def test_cancel_skips_verification(self):
        with patch.object(menu, "_tty_fd", side_effect=[0, 1]), patch.object(logins, "duplicate_of") as check, \
                patch.object(menu.pty_relay, "run_cancellable", return_value=(0, True)):
            self.assertEqual(self.sign_in(), "")
            check.assert_not_called()
            self.pause.assert_not_called()


if __name__ == "__main__":
    unittest.main()
