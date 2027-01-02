"""A waiting seat no login takes reopens on a model of its provider it continues with, on a login
with room for it.

The owner, 1 Dec 2026, of the model marks of every role: "I want the following main models, but
if out of usage, then continue with the following model/s"; 19 Nov 2026: "Obvisouly the account
should switch if another has usage remaining. This should happen as fast as possible."  A seat
on acme-one, spent on every login, on login `second`, cut mid-turn and waiting, continues with
acme-two, spent on `second` and with room on `default`.  A tick reopens it on acme-two on
`default`, on the same conversation: its record runs acme-two there keeping acme-one to go back
to and when it moved, its wait is over, and its adapter opened on the line telling its turn to go
on, once.  The same seat with a draft in its field stays where it was, waiting, nothing launched.
The same seat continuing first with acme-two and then with an entry for its harness's default
model that has room on `second` (which only a restart reaches, never a move in place) also
reopens on acme-two on `default`.

Black-box: AK_BIN as `ak watch` ticks, the Home staged as
tests/test_key_a_waiting_seat_restarts_on_another_provider_s_continue_with_model.py stages its
seats, the conversation where both logins read it, as the adapter's `share` links them.
"""

import json
import sys
import time
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import Seat
from fixtures.hookdrive import conversation

ACCOUNT_LINE = ("Your turn was cut off when its usage ran out or its login ended, and it can go on now. "
                "Continue that turn and finish it; do not start over.")
REFUSED = {"type": "assistant", "isApiErrorMessage": True, "apiError": "usage_limit_reached",
           "message": {"role": "assistant", "content": [
               {"type": "text", "text": "Back after a little rest"}]}}


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class WaitingSeats(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        akconfig.write(home, {"acme-one": "claude", "acme-two": "claude",
                              "acme-any": {"harness": "claude", "model": "default"}},
                       workers=["acme-one"],
                       providers={"anthropic": {"accounts": ["default", "second"]}})
        cls.claude = fakeadapter.install(home, claude="pass")["claude"]
        (home.path / ".claude/projects").mkdir(parents=True)
        (home.path / ".claude-second").mkdir()
        (home.path / ".claude-second/projects").symlink_to(home.path / ".claude/projects")
        now = time.time()
        cls.seats = {name: cls.seat(name, held, now) for name, held in (
            ("moves", ["acme-two"]), ("draft", ["acme-two"]),
            ("default-after", ["acme-two", "acme-any"]))}
        cls.seats["draft"].show("claude-draft-pane.txt")
        meter = {"window_secs": 604800, "resets_at": now + 3 * 86400}

        def reading(two):     # the week shared, and each model's own cap, `%` used
            return {"provider": "anthropic", "resets": 0, "meters": [
                {**meter, "name": "weekly_all", "used": 50},
                *({**meter, "name": "weekly_scoped", "scope": scope, "used": used}
                  for scope, used in (("One", 100), ("Two", two)))]}
        accounts = {"default": reading(20), "second": reading(100)}
        home.write(".agentkit/state/usage.json", {
            "fetched_at": now, "reset_checked_at": now, "providers": {"anthropic": {
                **accounts["default"], "accounts": accounts}}})

    @classmethod
    def seat(cls, name, held, now):
        """A seat on acme-one at its prompt on login `second`, its home, its last turn refused
        for usage ten minutes ago and waiting since with that turn to go on, continuing with
        `held`."""
        seat = Seat(cls.home, name, model="acme-one", record={
            "conversation": str(uuid.uuid4()), "account": "second", "home_account": "second",
            "continue_with": {"orchestrator": held}})
        conversation(cls.home, seat).parent.mkdir(parents=True, exist_ok=True)
        conversation(cls.home, seat).write_text("".join(json.dumps(turn) + "\n" for turn in (
            {"type": "user", "message": {"role": "user", "content": "go"}}, REFUSED)))
        cls.home.write(f".agentkit/state/seat-{name}.json", {"session": name, "usage_wait": {
            "reason": "anthropic out of usage", "since": now - 600, "until": now + 3 * 86400,
            "continue": True}})
        return seat


class AWaitingSeatContinuesOnAnotherLogin(WaitingSeats):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        done = cls.home.tick()
        assert done.code == 0, done.out + done.err

    def state(self, name):
        """(the model its record runs, its login, the model it keeps to go back to, whether it
        moved by itself, its conversation, whether it waits)"""
        record = json.loads((self.home.path / f".agentkit/state/session-{name}.json").read_text())
        live = json.loads((self.home.path / f".agentkit/state/seat-{name}.json").read_text())
        return (record["orchestrator"], record.get("account"), record.get("back_to"),
                "auto_moved_at" in record, record["conversation"], bool(live.get("usage_wait")))

    def launched(self, name):
        """(argv, login, first prompt) of each launch of that seat's harness."""
        return [(call["argv"], call["env"].get("AGENTKIT_ACCOUNT") or "default",
                 call["env"].get("AGENTKIT_FIRST_PROMPT"))
                for call in self.claude.calls("interactive")
                if call["env"].get("AGENTKIT_SESSION") == name]

    def test_it_reopens_on_acme_two_on_the_login_with_room_and_its_turn_goes_on_once(self):
        for name in ("moves", "default-after"):
            with self.subTest(name):
                kept = self.seats[name].record["conversation"]
                self.assertEqual(self.state(name),
                                 ("acme-two", "default", "acme-one", True, kept, False))
                self.assertEqual(self.launched(name), [(["acme-two", "high", kept], "default",
                                                        ACCOUNT_LINE)])

    def test_with_a_draft_in_its_field_it_stays_where_it_was_waiting(self):
        kept = self.seats["draft"].record["conversation"]
        self.assertEqual(self.state("draft"), ("acme-one", "second", None, False, kept, True))
        self.assertEqual(self.launched("draft"), [])


if __name__ == "__main__":
    unittest.main()
