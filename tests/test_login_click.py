"""A click on a meter on the ak screen opens its row on Subscriptions, lit on `→ log in again`
where its login ends soon and on nothing else, and Enter there hands the terminal to that
login's `login again`, the ak screen back from the page with the meter grey once the login it
made stands.  `menu.loop` in-process, its keys scripted, with a fake Claude adapter whose
`login again` makes a login 30 days out, or fails where $FAKE/fail exists.
"""

from contextlib import redirect_stdout
import fcntl
import io
import json
import os
import sys
import unittest
from unittest.mock import Mock, patch

from fixtures.sandbox import Sandbox
from fixtures.subscriptions import number
from test_claude_usage_polite import CONFIG
from agentkit import config, logins, menu, terminal, usage

DAY = 86400
WEEK = {"name": "weekly", "resets_at": 10000 + 3 * DAY, "window_secs": 604800, "used": 50}
ADAPTER = r"""#!/usr/bin/env bash
case "$*" in
  "login again") echo "again ${AGENTKIT_ACCOUNT:-default}" >>"$FAKE/calls"
                 [ ! -e "$FAKE/fail" ] || exit 1
                 cp "$FAKE/renewed" "$FAKE/standing" ;;
  login-end) cat "$FAKE/standing" ;;
  usage) cat "$FAKE/usage" ;;
  *) exit 2 ;;
esac
"""


class LoginClick(Sandbox):
    def setUp(self):
        super().setUp()
        self.fake = self.root / "fake"
        self.fake.mkdir()
        (self.fake / "claude.sh").write_text(ADAPTER)
        (self.fake / "claude.sh").chmod(0o755)
        soon = {"email": "owner@acme.test", "ends": 10000 + 2 * DAY}
        (self.fake / "standing").write_text(json.dumps(soon))
        (self.fake / "renewed").write_text(json.dumps({**soon, "ends": 10000 + 30 * DAY}))
        (config.STATE / "usage.json").write_text(json.dumps({"fetched_at": 10000, "providers": {
            "anthropic": {"meters": [WEEK], "resets": 1}, "openai": {"meters": [WEEK]}}}))
        (config.STATE / "logins.json").write_text(json.dumps(
            {"anthropic": {"default": {**soon, "checked_at": 10000}}}))
        self.stack.enter_context(patch.dict(os.environ, {
            "FAKE": str(self.fake), config.ADAPTER_DIR_ENV: str(self.fake)}))
        for target, name, value in ((menu.orch, "listing", []), (menu.orch, "job_notices", []),
                                    (menu.Live, "probe", False), (sys.stdin, "isatty", True)):
            self.stack.enter_context(patch.object(target, name, return_value=value))
        self.stack.enter_context(patch.object(menu.usage, "collect", return_value={}))
        for target, name in ((menu.Live, "watch"), (terminal, "sense")):
            self.stack.enter_context(patch.object(target, name))
        self.stack.enter_context(patch.object(terminal, "Keyboard",
                                              return_value=Mock(**{"take.return_value": True})))
        self.stack.enter_context(patch.object(terminal, "width", return_value=100))

    def click(self, drawn, label):
        """A click on the middle of `label`'s cell in the grid as `drawn`."""
        cell = ("usage", menu.subscription(menu.usage_rows(self.cfg)[number(self.cfg, label) - 1]))
        return next(terminal.Key("click", col=(first + last) // 2, row=row)
                    for row, (_, places, *_) in drawn["spots"].items()
                    for first, last, at, *_ in places if at == cell)

    def signed_in(self):
        """The meters amber on the last screen drawn, and the login kept, as the owner clicks
        the grey meter and goes back from its row, then clicks the amber one and presses Enter
        on its row, then goes back and leaves."""
        draws, amber, opened = [], [], []
        real, page = menu.draw, menu.matrix_key

        def draw(*args, **kwargs):
            draws.append(args[5])         # what the screen drew, read back as the loop does
            amber.append([number for number, (note, *_) in enumerate(
                menu.login_notes(menu.usage_rows(args[0])), 1) if note])
            return real(*args, **kwargs)

        def matrix_key(title, body, places, rows, here, top, said, keys, **kwargs):
            # the row it is on, the acts on its line and what Enter does
            acts = [act[1][0] for row, spots in places.values() if row == here
                    for *_, act in spots if act]
            opened.append((title, here, acts, keys))
            return page(title, body, places, rows, here, top, said, keys, **kwargs)
        script = iter([lambda: self.click(draws[-1], "ChatGPT"),   # grey: no login ends soon
                       lambda: terminal.Key("esc"),                # back from its row
                       lambda: self.click(draws[-1], "Claude"),    # amber: it ends in 2 days
                       lambda: terminal.Key("enter"), lambda: terminal.Key("esc"),
                       lambda: terminal.Key("esc")])

        def key(*_a, **_kw):          # the ak screen's, and Subscriptions'
            return next(script)()
        with patch.object(menu, "draw", side_effect=draw), \
                patch.object(menu, "matrix_key", side_effect=matrix_key), \
                patch.object(menu, "moving", side_effect=key), \
                patch.object(terminal, "read_key", side_effect=key), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(menu.loop(self.cfg, dry_run=True), 0)
        page = "config · subscriptions"
        self.assertEqual(opened[:2], [
            (page, ("sub", number(self.cfg, "ChatGPT")), ["remove"],
             terminal.keys("esc back", enter=None)),
            (page, ("sub", number(self.cfg, "Claude")),
             ["login", "spend", "remove"],
             terminal.keys("esc back", enter="sign in"))])
        calls = self.fake / "calls"
        self.assertEqual(calls.read_text() if calls.exists() else "", "again default\n")
        self.assertEqual(len(draws), 3)   # the ak screen, and back from each row it opened
        return amber[-1], logins.read()["anthropic"]["default"]

    def test_a_click_on_the_amber_meter_comes_back_with_it_grey(self):
        amber, kept = self.signed_in()
        self.assertEqual(amber, [])                 # no meter amber, before any tick asked
        self.assertEqual(kept["ends"], 10000 + 30 * DAY)

    def test_a_login_that_failed_leaves_its_meter_amber(self):
        (self.fake / "fail").touch()
        amber, kept = self.signed_in()
        self.assertEqual(amber, [number(self.cfg, "Claude")])
        self.assertEqual(kept["ends"], 10000 + 2 * DAY)

    def test_a_login_made_again_is_read_at_once(self):
        """However lately the one it replaced was asked, and however long that was told to wait."""
        (config.STATE / "usage.json").write_text(json.dumps({"fetched_at": 10000, "providers": {
            "anthropic": {"meters": [], "error": "unknown: HTTP 401", "logged_in": False}}}))
        (config.STATE / "anthropic-probe.lock").write_text("9990")
        (config.STATE / "anthropic-probe.retry").write_text("10600")
        (self.fake / "usage").write_text(json.dumps({"meters": [WEEK]}))
        self.assertEqual(self.left_after_sign_in(), [50])

    def left_after_sign_in(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(menu.sign_in(self.cfg, Mock(), ("anthropic", None, "Claude")), "")
        return [left for provider, _, left, _ in menu.usage_cells(config.load())
                if provider == "anthropic"]

    def test_a_refusal_the_replaced_login_was_still_waiting_for_holds_nothing_back(self):
        (self.fake / "usage").write_text(json.dumps({"meters": [WEEK]}))
        flock = fcntl.flock

        def refused(file, mode):    # the ask ahead of this one ends as its lock is given up
            flock(file, mode)
            if file.name == str(usage._lock("anthropic")):
                (config.STATE / "anthropic-probe.lock").write_text("9999")
                (config.STATE / "anthropic-probe.retry").write_text("11200")
        with patch.object(fcntl, "flock", refused):
            self.assertEqual(self.left_after_sign_in(), [50])
        self.assertFalse((config.STATE / "anthropic-probe.retry").exists())

    def test_a_login_another_screen_read_since_is_not_asked_again(self):
        (self.fake / "usage").write_text(json.dumps({"meters": [WEEK]}))
        renewed = menu._renewed

        def read_elsewhere(*args):
            renewed(*args)
            menu.time.time.return_value = 10001
            usage._probe_gently(self.cfg, "anthropic")
            (self.fake / "usage").write_text(json.dumps(
                {"meters": [], "error": "unknown: HTTP 429", "retry_after": 900}))
        with patch.object(menu, "_renewed", read_elsewhere):
            self.assertEqual(self.left_after_sign_in(), [50])

    def test_a_subscription_added_during_the_sign_in_keeps_its_reading(self):
        (self.fake / "usage").write_text(json.dumps({"meters": [WEEK]}))

        def added(*_a, **_kw):
            (config.HOME / config.CONFIG_NAME).write_text(CONFIG)
            usage.record_turn_meters(config.load(), "anthropic", [{**WEEK, "used": 20}], "second")
            return ""
        with patch.object(menu, "_adapter_verbs", added):
            self.assertEqual(self.left_after_sign_in(), [50, 80])


if __name__ == "__main__":
    unittest.main()
