"""A seat waiting out of usage moves in place to a continue-with orchestrator that can run.

The owner, 1 Dec 2026, of the model marks of every role: "I want the following main models, but
if out of usage, then continue with the following model/s".  That day every Fable seat stood `out
of usage` until its week reset while Opus had usage on the same logins, and the owner moved
twenty seats by hand.  A seat on acme-one, spent on every login, waiting with a turn to go on and
holding beta-one (another harness), acme-bare (a table naming no model), acme-any (its harness's
own pick, which only a launch names) then acme-two (its harness, room on its login) to continue
with, is moved in place by a tick: its record runs acme-two, keeping acme-one to go back to, its
wait is over, and its pane takes the move's lines, then the line telling its turn to go on, once.
One on a login acme-two is spent on, one holding a model that is off, one moved a minute ago and
back on acme-one (its harness refused the move), one holding none and one holding only beta-one
wait as on main.

Black-box: AK_BIN as `ak watch` ticks (tests/fixtures/akbin.py), the readings staged spent on
every login as tests/test_key_a_model_is_spent_only_when_every_login_is.py stages them, each
seat of tests/fixtures/akseat.py on the pane of tests/fixtures/akpane.py, which keeps what it
took, as tests/test_key_a_switch_line_s_confirmation_is_answered.py draws it.
"""

import json
import sys
import time
import unittest
from pathlib import Path
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import Seat
from fixtures.hookdrive import conversation

ACCOUNT_LINE = ("Your turn was cut off when its usage ran out, and there is usage again. "
                "Continue that turn and finish it; do not start over.")
REFUSED = {"type": "assistant", "isApiErrorMessage": True, "apiError": "usage_limit_reached",
           "message": {"role": "assistant", "content": [
               {"type": "text", "text": "Back after a little rest"}]}}
# what each seat continues with, and the login it is on
STAY = {"spent-here": (["acme-two"], "second"), "off": (["acme-off"], "default"),
        "just-moved": (["acme-two"], "default"), "holds-none": (None, "default"),
        "other-harness": (["beta-one"], "default")}


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class ASpentSeatContinuesOnItsContinueWithOrchestrator(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        conf = akconfig.write(home, {name: "claude" for name in (
            "acme-one", "acme-two", "acme-off", "acme-bare")} | {
                "acme-any": {"harness": "claude", "model": "default"}, "beta-one": "codex"},
            workers=["acme-one"], providers={"anthropic": {"accounts": ["default", "second"]}},
            settings={"models_off": ["acme-off"]})
        conf.write_text(conf.read_text().replace('model = "acme-bare"\n', ''))
        fakeadapter.install(home, claude="pass", codex="pass")
        now = time.time()
        cls.seats = {name: cls.seat(name, held, login, now) for name, (held, login) in (
            *STAY.items(),
            ("moves", (["beta-one", "acme-bare", "acme-any", "acme-two"], "default")))}

        def reading(two):     # the week shared, and each model's own cap, `%` used
            meter = {"window_secs": 604800, "resets_at": now + 3 * 86400}
            return {"provider": "anthropic", "resets": 0, "meters": [
                {**meter, "name": "weekly_all", "used": 50},
                *({**meter, "name": "weekly_scoped", "scope": scope, "used": used}
                  for scope, used in (("One", 100), ("Two", two)))]}
        accounts = {"default": reading(20), "second": reading(100)}
        home.write(".agentkit/state/usage.json", {
            "fetched_at": now, "reset_checked_at": now, "providers": {"anthropic": {
                **accounts["default"], "accounts": accounts}}})
        done = home.tick()
        assert done.code == 0, done.out + done.err
        cls.out = done.out

    @classmethod
    def seat(cls, name, held, login, now):
        """A seat on acme-one at its prompt on `login`, its last turn refused for usage ten
        minutes ago and waiting since with that turn to go on, holding `held` to continue with:
        `just-moved` moved to acme-two a minute ago, its harness refusing it put back since."""
        moved = {"back_to": "acme-one", "auto_moved_at": now - 60} if name == "just-moved" else {}
        seat = Seat(cls.home, name, model="acme-one", record={
            "conversation": str(uuid.uuid4()), "account": login, "home_account": login, **moved,
            **({"continue_with": {"orchestrator": held}} if held else {})})
        path = conversation(cls.home, seat)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(turn) + "\n" for turn in (
            {"type": "user", "message": {"role": "user", "content": "go"}}, REFUSED)))
        cls.home.write(f".agentkit/state/seat-{name}.json", {"session": name, "usage_wait": {
            "reason": "anthropic out of usage", "since": now - 600, "until": now + 3 * 86400,
            "continue": True}})
        return seat

    def state(self, name):
        """(the model its record runs, the one it keeps to go back to, whether it waits)"""
        record = json.loads((self.home.path / f".agentkit/state/session-{name}.json").read_text())
        live = json.loads((self.home.path / f".agentkit/state/seat-{name}.json").read_text())
        return record["orchestrator"], record.get("back_to"), bool(live.get("usage_wait"))

    def test_a_tick_moves_it_in_place_ends_its_wait_and_tells_its_turn_to_go_on_once(self):
        self.assertEqual(self.state("moves"), ("acme-two", "acme-one", False))
        self.assertEqual(self.seats["moves"].wait_lines(3),
                         ["/model acme-two", "/effort high", ACCOUNT_LINE])
        moved = [line for line in self.out.splitlines() if "moved moves from acme-one to "
                 "acme-two, which it continues with: anthropic out of usage" in line]
        self.assertEqual(len(moved), 1, self.out)

    def test_one_with_nothing_here_to_continue_with_waits_as_on_main(self):
        for name in STAY:
            back = "acme-one" if name == "just-moved" else None
            self.assertEqual(self.state(name), ("acme-one", back, True), name)
            self.assertEqual(self.seats[name].lines(), [], name)


if __name__ == "__main__":
    unittest.main()
