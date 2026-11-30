"""A refusal on the login a Muse seat was just moved to is settled at its failed turn.

A seat moved to another login for a refusal stays under its `midturn` `account` mark until the
tick's `switched turns` pass (`continue_turns`), after `seat health`.  Muse keeps no error record
of its own (`keeps_errors` is false), so `moved_failed` makes no comparison with one: a `failed`
hook fact with words, heard after a prompt stamped after the mark was made, lets `seat_account`
settle the seat at once from that fact's words, while a failed turn with no prompt stamped since
the move leaves the second login unparked.  Black-box: the program `AK_BIN` names runs from
outside through tests/fixtures/akbin.py, on a Muse seat built as
tests/test_key_muse_tells_ak_of_a_failed_turn.py builds one, on a two-login `meta` provider with
room on both logins, each event heard in its pane through the adapter's `hook`, no tick run.
"""

import json
from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import Terminal
from test_key_muse_hooks import FIXTURES, settings
from test_key_muse_tells_ak_of_a_failed_turn import (
    WITH_FAILURE, fire, install_fake, refusal,
)


def ready(home, argv, term, name="acme"):
    """Wait until fake muse wrote its argv and drew its prompt in the seat's pane."""
    deadline = time.monotonic() + 60
    while True:
        if argv.exists():
            try:
                loaded = json.loads(argv.read_text())
            except ValueError:
                loaded = None
            screen = home.tmux("capture-pane", "-p", "-t", f"={name}:").out
            if loaded is not None and "❯" in screen and "YOLO" in screen:
                return settings(loaded)
        if time.monotonic() > deadline:
            raise AssertionError(f"muse never drew its prompt for {name}:\n{term.screen()}")
        time.sleep(0.05)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AMuseRefusalOnTheLoginMovedToIsSettledAtItsFailedTurn(unittest.TestCase):
    def parked(self, home):
        done = home.ak("usage", "--json")
        self.assertEqual(done.code, 0, done.out + done.err)
        accounts = json.loads(done.out)["providers"]["meta"]["accounts"]
        return {login: bool(entry.get("exhausted")) for login, entry in accounts.items()}

    def account(self, home, name="acme"):
        return json.loads(
            (home.path / f".agentkit/state/session-{name}.json").read_text()).get("account")

    def moved(self, home):
        """Seat acme on `default`, both `meta` logins with room; its first refusal parks
        `default` and reopens the seat on `second` under its `midturn` `account` mark."""
        akconfig.write(home, ["spark"], providers={"meta": {
            "mode": "subscription", "usage_model": "spark", "usage_effort": "minimal",
            "accounts": ["default", "second"]}})
        install_fake(home, WITH_FAILURE)
        (home.root / "question.txt").write_text((FIXTURES / "muse-prompt-pane.txt").read_text())
        home.write(".config/muse/auth.json", {"providers": {"meta": {"api_key": "acme-key"}}})
        home.write(".muse-second/muse/auth.json",
                   {"providers": {"meta": {"api_key": "second-key"}}})
        now = time.time()
        meters = [
            {"name": "window", "used": 10, "window_secs": 18000, "resets_at": now + 10800},
            {"name": "weekly", "used": 20, "window_secs": 604800, "resets_at": now + 3 * 86400},
        ]
        reading = {"provider": "meta", "meters": meters, "error": None, "fetched_at": now}
        home.write(".agentkit/state/usage-meta-probe.json", reading)
        home.write(".agentkit/state/usage-meta.second-probe.json", reading)
        home.write(".agentkit/state/usage.json", {
            "fetched_at": now, "reset_checked_at": now,
            "providers": {"meta": {**reading, "accounts": {
                "default": reading, "second": reading}}}})
        home.write(".agentkit/state/gc.json", {"started_at": now})
        argv = home.root / "argv-acme.json"
        term = Terminal(home, "orch", "acme", "--model", "spark", "--workers", "spark",
                        size=(120, 40))
        hooks = ready(home, argv, term)
        until = now + 3600
        payload = refusal(until)
        fire(home, hooks, {"hook_event_name": "SessionStart",
                           "session_id": payload["session_id"]})
        argv.unlink()
        fire(home, hooks, {**payload, "hook_event_name": "UserPromptSubmit", "prompt": "go"})
        fire(home, hooks, payload)
        self.assertEqual(self.parked(home), {"default": True, "second": False})
        self.assertEqual(self.account(home), "second")
        return ready(home, argv, term), payload, until

    def test_a_refusal_on_the_moved_login_parks_it_at_its_failed_turn(self):
        with Home() as home:
            hooks, payload, _ = self.moved(home)
            fire(home, hooks, {**payload, "hook_event_name": "UserPromptSubmit", "prompt": "go"})
            fire(home, hooks, payload)
            self.assertEqual(self.parked(home), {"default": True, "second": True})

    def test_a_failed_turn_with_no_prompt_since_the_move_leaves_the_second_login_unparked(self):
        with Home() as home:
            hooks, payload, until = self.moved(home)
            fire(home, hooks, payload)
            self.assertEqual(self.parked(home), {"default": True, "second": False})
            # Distinct wording so `usage_refusal`'s handled-line check cannot mask the prompt check.
            fire(home, hooks, refusal(until + 3600))
            self.assertEqual(self.parked(home), {"default": True, "second": False})


if __name__ == "__main__":
    unittest.main()
