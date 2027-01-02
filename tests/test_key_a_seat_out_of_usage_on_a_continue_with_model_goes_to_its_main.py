"""A seat waiting out of usage on a continue-with orchestrator moves to its main first.

The owner, 3 Dec 2026: "when the main model comes back, then the system should switch
automatically back from the fallback model".  A seat on acme-two, which its record continues
with, moved there off acme-one (`back_to`) over an hour ago, waiting out of usage with a turn to
go on, acme-two spent and acme-one with usage on its login, is moved in place by a tick to
acme-one, though acme-three it continues with has usage too: its record runs acme-one and keeps
acme-one to go back to, its wait is over, and its pane takes the move's lines, then the line
telling its turn to go on, once.  One on a login acme-one is spent on moves to acme-three,
keeping acme-one; one holding no main, one holding a list as its main, and two on acme-two that
their records do not continue with, one continuing with acme-three and one with acme-one, move
as on main: to the first they continue with that can run, as one they continue with.

Black-box: AK_BIN as `ak watch` ticks (tests/fixtures/akbin.py), the readings and seats staged
as tests/test_key_a_spent_seat_continues_on_its_continue_with_orchestrator.py stages them.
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

HOUR = 3600     # usage.DRY_FOR
ACCOUNT_LINE = ("Your turn was cut off when its usage ran out or its login ended, and it can go on now. "
                "Continue that turn and finish it; do not start over.")
REFUSED = {"type": "assistant", "isApiErrorMessage": True, "apiError": "usage_limit_reached",
           "message": {"role": "assistant", "content": [
               {"type": "text", "text": "Back after a little rest"}]}}
MAIN, HELD = "its main, which has usage again", "which it continues with: anthropic out of usage"
# its main, what it continues with, its login, and after a tick the model it runs, its main and
# why it moved
SEATS = {"goes-main": ("acme-one", ["acme-two", "acme-three"], "default", "acme-one", MAIN),
         "main-spent": ("acme-one", ["acme-two", "acme-three"], "second", "acme-three", HELD),
         "no-main": (None, ["acme-two", "acme-three"], "default", "acme-three", HELD),
         "list-main": (["acme-one"], ["acme-two", "acme-three"], "default", "acme-three", HELD),
         "not-continued": ("acme-one", ["acme-three"], "default", "acme-three", HELD),
         "main-held": ("acme-one", ["acme-one"], "default", "acme-one", HELD)}


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class ASeatOutOfUsageOnAContinueWithModelGoesToItsMain(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        akconfig.write(home, {name: "claude" for name in ("acme-one", "acme-two", "acme-three")},
                       workers=["acme-one"],
                       providers={"anthropic": {"accounts": ["default", "second"]}})
        fakeadapter.install(home, claude="pass")
        now = time.time()
        cls.seats = {}
        for name, (main, held, login, *_) in SEATS.items():
            seat = cls.seats[name] = Seat(home, name, model="acme-two", record={
                "conversation": str(uuid.uuid4()), "account": login, "home_account": login,
                **({"back_to": main} if main else {}), "auto_moved_at": now - HOUR - 60,
                "continue_with": {"orchestrator": held}})
            path = conversation(home, seat)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("".join(json.dumps(turn) + "\n" for turn in (
                {"type": "user", "message": {"role": "user", "content": "go"}}, REFUSED)))
            home.write(f".agentkit/state/seat-{name}.json", {"session": name, "usage_wait": {
                "reason": "anthropic out of usage", "since": now - 600, "until": now + 3 * 86400,
                "continue": True}})

        def reading(one):     # the week shared, and each model's own cap, `%` used
            meter = {"window_secs": 604800, "resets_at": now + 3 * 86400}
            return {"provider": "anthropic", "resets": 0, "meters": [
                {**meter, "name": "weekly_all", "used": 50},
                *({**meter, "name": "weekly_scoped", "scope": scope, "used": used}
                  for scope, used in (("One", one), ("Two", 100), ("Three", 20)))]}
        accounts = {"default": reading(20), "second": reading(100)}
        home.write(".agentkit/state/usage.json", {
            "fetched_at": now, "reset_checked_at": now, "providers": {"anthropic": {
                **accounts["default"], "accounts": accounts}}})
        cls.out = cls.tick()
        cls.first = {name: cls.state(name) for name in SEATS}
        for seat in cls.seats.values():
            seat.wait_lines(3)
        cls.out += cls.tick()

    @classmethod
    def tick(cls):
        done = cls.home.tick()
        assert done.code == 0, done.out + done.err
        return done.out

    @classmethod
    def state(cls, name):
        """(the model its record runs, the one it keeps to go back to, whether it waits)"""
        record = json.loads((cls.home.path / f".agentkit/state/session-{name}.json").read_text())
        live = json.loads((cls.home.path / f".agentkit/state/seat-{name}.json").read_text())
        return record["orchestrator"], record.get("back_to"), bool(live.get("usage_wait"))

    def test_each_moves_once_its_main_first_where_it_continues_with_the_one_it_is_on(self):
        for name, (main, _, _, model, why) in SEATS.items():
            with self.subTest(name):
                self.assertEqual(self.first[name], (model, main or "acme-two", False))
                self.assertEqual(self.seats[name].lines(),
                                 [f"/model {model}", "/effort high", ACCOUNT_LINE])
                moved = [line for line in self.out.splitlines()
                         if f"moved {name} from acme-two to {model}, {why}" in line]
                self.assertEqual(len(moved), 1, self.out)


if __name__ == "__main__":
    unittest.main()
