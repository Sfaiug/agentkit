"""A seat continuing on a continue-with orchestrator goes back to its main once the main has usage.

The owner, 3 Dec 2026: "when the main model comes back, then the system should switch
automatically back from the fallback model".  A seat on acme-two, which its record continues
with, moved there off acme-one (`back_to`) over an hour ago, acme-one with usage on its login
again, is moved back in place by a tick: its record runs acme-one and keeps acme-one to go back
to, its pane takes the move's lines, and a second tick types nothing more.  One on a login
acme-one is spent on, one whose main is off, one moved a minute ago, one no move stamped, one
holding no main and one on acme-two that its record does not continue with stay on acme-two,
nothing typed.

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

HOUR = 3600     # usage.DRY_FOR
BACK = ["/model acme-one", "/effort high"]
# its main, what it continues with, how long ago it moved (None: no move stamped) and its login
SEATS = {"goes-back": ("acme-one", "acme-two", HOUR + 60, "default"),
         "spent-here": ("acme-one", "acme-two", HOUR + 60, "second"),
         "main-off": ("acme-off", "acme-two", HOUR + 60, "default"),
         "just-moved": ("acme-one", "acme-two", 60, "default"),
         "never-stamped": ("acme-one", "acme-two", None, "default"),
         "no-main": (None, "acme-two", HOUR + 60, "default"),
         "not-continued": ("acme-one", "acme-three", HOUR + 60, "default")}


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class ASeatGoesBackToItsMainOrchestrator(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        akconfig.write(home, {name: "claude" for name in (
            "acme-one", "acme-two", "acme-three", "acme-off")}, workers=["acme-one"],
            providers={"anthropic": {"accounts": ["default", "second"]}},
            settings={"models_off": ["acme-off"]})
        fakeadapter.install(home, claude="pass")
        now = time.time()
        cls.seats = {name: Seat(home, name, model="acme-two", record={
            "conversation": str(uuid.uuid4()), "account": login, "home_account": login,
            **({"back_to": main} if main else {}),
            **({"auto_moved_at": now - ago} if ago else {}),
            "continue_with": {"orchestrator": [held]}})
            for name, (main, held, ago, login) in SEATS.items()}

        def reading(one):     # the week shared, and each model's own cap, `%` used
            meter = {"window_secs": 604800, "resets_at": now + 3 * 86400}
            return {"provider": "anthropic", "resets": 0, "meters": [
                {**meter, "name": "weekly_all", "used": 50},
                *({**meter, "name": "weekly_scoped", "scope": scope, "used": used}
                  for scope, used in (("One", one), ("Two", 20), ("Three", 20)))]}
        accounts = {"default": reading(20), "second": reading(100)}
        home.write(".agentkit/state/usage.json", {
            "fetched_at": now, "reset_checked_at": now, "providers": {"anthropic": {
                **accounts["default"], "accounts": accounts}}})
        cls.out = cls.tick()
        cls.first = cls.state("goes-back")
        cls.first_lines = cls.seats["goes-back"].wait_lines(2)
        cls.out += cls.tick()

    @classmethod
    def tick(cls):
        done = cls.home.tick()
        assert done.code == 0, done.out + done.err
        return done.out

    @classmethod
    def state(cls, name):
        """(the model its record runs, the one it keeps to go back to)"""
        record = json.loads((cls.home.path / f".agentkit/state/session-{name}.json").read_text())
        return record["orchestrator"], record.get("back_to")

    def test_one_whose_main_has_usage_again_goes_back_once_and_keeps_its_main(self):
        self.assertEqual(self.first, ("acme-one", "acme-one"))
        self.assertEqual(self.first_lines, BACK)
        self.assertEqual(self.seats["goes-back"].lines(), BACK)
        self.assertEqual(self.state("goes-back"), ("acme-one", "acme-one"))
        moved = [line for line in self.out.splitlines() if "moved goes-back from acme-two to "
                 "acme-one, its main, which has usage again" in line]
        self.assertEqual(len(moved), 1, self.out)

    def test_one_whose_main_is_spent_off_just_left_unstamped_none_or_not_continued_from_stays(
            self):
        for name, (main, *_) in SEATS.items():
            if name != "goes-back":
                self.assertEqual(self.state(name), ("acme-two", main), name)
                self.assertEqual(self.seats[name].lines(), [], name)


if __name__ == "__main__":
    unittest.main()
