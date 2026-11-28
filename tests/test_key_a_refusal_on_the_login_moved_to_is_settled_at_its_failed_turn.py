"""A refusal on the login a seat was just moved to is settled at its failed turn.

A seat moved to another login for a refusal stays under its `midturn` `account` mark until the
tick's `switched turns` pass (`continue_turns`), after `seat health`.  Where the login moved to
refuses that very turn, `watch.seat_account` still settles it once its last hook fact is a
`failed` event with words, heard after a prompt stamped after the mark was made, and the error
words its record ends on are that fact's; where any of those does not hold, the mark still keeps
it from being settled.  Black-box: the program `AK_BIN` names runs from outside through
tests/fixtures/akbin.py, on the Claude Code seat of tests/test_key_a_limit_menu_is_dismissed.py
with both logins having room as in tests/test_key_a_tick_passes_over_a_seat_asked_for.py, no
tick run.
"""

import json
from pathlib import Path
import re
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from test_key_a_limit_menu_is_dismissed import CONVERSATION, REFUSED, LimitSeat

LIMIT = REFUSED["message"]["content"][0]["text"]
SECOND_LIMIT = "You've hit your weekly limit · resets Nov 22, 1am (Europe/Berlin)"
SECOND_REFUSED = {**REFUSED, "message": {"role": "assistant", "content": [
    {"type": "text", "text": SECOND_LIMIT}]}}
SERVER_ERROR = "API Error: 500 Internal Server Error"


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class ARefusalOnTheLoginMovedToIsSettledAtItsFailedTurn(LimitSeat, unittest.TestCase):
    def parked(self):
        done = self.home.ak("usage", "--json")
        self.assertEqual(done.code, 0, done.err)
        accounts = json.loads(done.out)["providers"]["anthropic"]["accounts"]
        return {login: bool(entry.get("exhausted")) for login, entry in accounts.items()}

    def account(self):
        return json.loads((self.home.path / ".agentkit/state/session-acme.json").read_text()).get(
            "account")

    def moved(self):
        """Seat acme on `default`, both logins with room; its first refusal parks `default` and
        moves the seat to `second` under its `midturn` `account` mark, with no tick run."""
        seat = self.seat("claude-prompt-pane.txt", second=True)
        folder = re.sub(r"[^A-Za-z0-9]", "-", str(seat.cwd))
        transcript = self.home.write(
            f".claude/projects/{folder}/{CONVERSATION}.jsonl",
            json.dumps({"type": "user", "message": {"role": "user", "content": "go"}}) + "\n")
        # every login reads the usual one's conversations, as Claude's adapter links them
        (self.home.path / ".claude-second").mkdir()
        (self.home.path / ".claude-second/projects").symlink_to(self.home.path / ".claude/projects")
        now = time.time()
        reading = {"provider": "anthropic", "resets": 0, "meters": [
            {"name": "weekly_all", "used": 10, "window_secs": 604800,
             "resets_at": now + 3 * 86400}]}
        self.home.write(".agentkit/state/usage.json", {
            "fetched_at": now, "reset_checked_at": now, "providers": {"anthropic": {
                **reading, "accounts": {"default": reading, "second": reading}}}})
        self.fake.answer("usage", json.dumps(reading))
        with transcript.open("a") as out:
            out.write(json.dumps(REFUSED) + "\n")
        self.fire("StopFailure", {"error": "rate_limit", "last_assistant_message": LIMIT},
                  pane=seat)
        self.assertEqual(self.parked(), {"default": True, "second": False})
        self.assertEqual(self.account(), "second")
        # wait for the reopened pane's prompt to draw so the next look reads a settled screen
        deadline = time.monotonic() + 30
        while "❯" not in seat.capture():
            self.assertLess(time.monotonic(), deadline, "reopened seat never drew its prompt")
            time.sleep(0.05)
        seat._settle()
        return seat, transcript

    def test_a_refusal_on_the_moved_login_parks_it_at_its_failed_turn(self):
        seat, transcript = self.moved()
        line = self.fake.calls("interactive")[0]["env"].get("AGENTKIT_FIRST_PROMPT") or "go"
        self.fire("UserPromptSubmit", {"prompt": line}, pane=seat)
        with transcript.open("a") as out:
            out.write(json.dumps(REFUSED) + "\n")
        self.fire("StopFailure", {"error": "rate_limit", "last_assistant_message": LIMIT},
                  pane=seat)
        self.assertEqual(self.parked(), {"default": True, "second": True})

    def test_a_failed_turn_whose_words_the_record_does_not_hold_leaves_the_second_login_unparked(
            self):
        seat, transcript = self.moved()
        line = self.fake.calls("interactive")[0]["env"].get("AGENTKIT_FIRST_PROMPT") or "go"
        self.fire("UserPromptSubmit", {"prompt": line}, pane=seat)
        with transcript.open("a") as out:
            out.write(json.dumps(REFUSED) + "\n")
        self.fire("StopFailure", {"error": "server_error", "last_assistant_message": SERVER_ERROR},
                  pane=seat)
        self.assertEqual(self.parked(), {"default": True, "second": False})

    def test_a_failed_turn_with_no_prompt_since_the_move_leaves_the_second_login_unparked(self):
        seat, transcript = self.moved()
        # Distinct wording so `usage_refusal`'s handled-line check cannot mask the prompt check.
        with transcript.open("a") as out:
            out.write(json.dumps(SECOND_REFUSED) + "\n")
        self.fire("StopFailure", {"error": "rate_limit", "last_assistant_message": SECOND_LIMIT},
                  pane=seat)
        self.assertEqual(self.parked(), {"default": True, "second": False})


if __name__ == "__main__":
    unittest.main()
