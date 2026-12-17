"""A held click on Subscriptions belongs to the login and act drawn when it began."""

from contextlib import redirect_stdout
import io
import json
import os
import sys
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, menu, terminal


class SubscriptionActionRefresh(Sandbox):
    def setUp(self):
        super().setUp()
        self.accounts = ["default", "second", "third"]
        self.cfg["providers"]["anthropic"]["accounts"] = self.accounts
        config.save(self.cfg)
        self.effects = []
        self.stack.enter_context(patch.multiple(
            menu, sign_in=lambda cfg, kb, picked: self.effects.append(("login", *picked[:2])),
            config_remove_provider=lambda cfg, picked: self.effects.append(("remove", *picked[:2])),
            config_spend_reset=lambda cfg, picked, kind, spent: self.effects.append(
                ("spend", *picked[:2], kind)),
            config_add_provider=lambda *_: self.fail("unexpected add")))
        self.stack.enter_context(patch.object(terminal, "width", return_value=120))
        self.stack.enter_context(patch.object(terminal, "utf8", return_value=True))
        self.stack.enter_context(redirect_stdout(io.StringIO()))

    def balance(self, count, kind=None):
        reading = {"resets": count}
        if kind:
            reading["reset_kinds"] = [{"kind": kind, "left": count, "usable": True}]
        (config.STATE / "usage.json").write_text(json.dumps({"providers": {
            "anthropic": {"accounts": dict.fromkeys(self.accounts, reading)}}}))

    def click_across(self, before, change, after, expected, *, same=False):
        """Press on the first action, let the page redraw, release and click afresh."""
        reader, writer = os.pipe()
        self.addCleanup(os.close, writer)
        stdin = self.stack.enter_context(os.fdopen(reader, "rb", buffering=0))
        self.stack.enter_context(patch.object(sys, "stdin", stdin))
        read_key = terminal.read_key

        def send(report):
            os.write(writer, report)
            return read_key(0)

        def position(text):
            return next((terminal.cells(line[:line.index(text)]) + 1, row)
                        for row, line in enumerate(terminal.on_screen(), 1) if text in line)

        def keys():
            col, row = position(before)
            button = f"\x1b[<0;{col};{row}".encode()
            self.assertIsNone(send(button + b"M"))
            change()
            yield None
            self.assertEqual(position(after), (col, row))
            yield send(button + b"m")
            self.assertEqual(self.effects, [expected] if same else [])
            yield send(button + b"M")
            yield send(button + b"m")
            yield send(b"\x1b")

        with patch.object(terminal, "read_key", side_effect=keys()):
            menu.config_subscriptions(self.cfg, None, 2)
        self.assertEqual(self.effects, [expected] * (2 if same else 1))

    def test_a_reset_arrives_under_remove(self):
        self.balance(0)
        self.click_across("remove", lambda: self.balance(1), "spend a reset",
                          ("spend", "anthropic", "second", None))

    def test_the_third_login_takes_the_second_place_and_name(self):
        self.balance(1)

        def remove_second():
            self.accounts.remove("second")
            config.save(self.cfg)

        self.click_across("spend a reset", remove_second, "spend a reset",
                          ("spend", "anthropic", "third", None))

    def test_a_provider_changes_under_the_same_account_name(self):
        rows = [("anthropic", "Acme", {}, None), ("anthropic", "Example", {}, "second")]

        def replace():
            rows[:] = [("openai", label, reading, login) for _, label, reading, login in rows]

        with patch.object(menu, "usage_rows", return_value=rows):
            self.click_across("remove", replace, "remove", ("remove", "openai", "second"))

    def test_the_key_lines_login_action_changes_accounts(self):
        (config.STATE / "logins.json").write_text(json.dumps({"anthropic": {
            login: {"ends": 10001} for login in ("second", "other")}}))

        def replace():
            self.accounts[1] = "other"
            config.save(self.cfg)

        with patch.object(terminal, "utf8", return_value=False):
            self.click_across("enter log in again", replace, "enter log in again",
                              ("login", "anthropic", "other"))

    def test_another_kind_takes_the_same_place(self):
        self.balance(1, "weekly")
        self.click_across("spend a weekly reset", lambda: self.balance(1, "daily"),
                          "spend a daily reset", ("spend", "anthropic", "second", "daily"))

    def test_a_different_count_keeps_the_click(self):
        self.balance(1)
        self.click_across("spend a reset", lambda: self.balance(2), "spend a reset",
                          ("spend", "anthropic", "second", None), same=True)


if __name__ == "__main__":
    unittest.main()
