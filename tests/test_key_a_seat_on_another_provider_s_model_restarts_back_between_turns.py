"""A seat on another provider's model it continues with restarts back onto its main between turns.

The owner, 8 Dec 2026: "Yes, restart both ways": a session continuing on another provider's
continue-with model "restarts back onto its main once the main has usage", and it "moves back
only between turns, so nothing is cut".  Seats on beta-one (grokbuild), waiting for nothing,
their main acme-one (claude), moved off it over an hour ago: while acme-one is out of usage a
tick restarts none.  Once it has usage, a tick restarts the one at its prompt between turns on
acme-one, opening on no line, its record running acme-one and keeping no main; the one in a
turn stays, until a tick finds that turn ended and moves it the same way; one moved a minute
ago stays, nothing launched.  One whose main beta-two is of beta-one's provider, on opencode,
restarts on it the same way.

Black-box: AK_BIN as `ak watch` ticks, the Home staged as
tests/test_key_a_waiting_seat_restarts_on_another_provider_s_continue_with_model.py stages its
seats.
"""

import json
import os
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
MOVED = "from beta-one to acme-one, its main, which has usage again"
# its screen, and how long ago it moved off acme-one
SEATS = {"between": ("grok-prompt-pane.txt", HOUR + 60),
         "busy": ("grok-working-pane.txt", HOUR + 60),
         "just-moved": ("grok-prompt-pane.txt", 60)}


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class ASeatOnAnotherProvidersModelRestartsBackBetweenTurns(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        akconfig.write(home, {"acme-one": "claude", "beta-one": "grokbuild",
                              "beta-two": {"harness": "opencode", "provider": "xai"}},
                       workers=["acme-one"])
        cls.fakes = fakeadapter.install(home, claude="pass", grokbuild="pass", opencode="pass")
        now = time.time()
        cls.seats = {name: Seat(home, name, model="beta-one", screen=screen, composer="│ ❯",
                                record={"conversation": str(uuid.uuid4()), "back_to": main,
                                        "auto_moved_at": now - ago,
                                        "continue_with": {"orchestrator": ["beta-one"]}})
                     for name, (screen, ago, main) in {
                         **{name: (*held, "acme-one") for name, held in SEATS.items()},
                         "same-provider": ("grok-prompt-pane.txt", HOUR + 60, "beta-two")}.items()}
        for seat in cls.seats.values():
            cls.untouched(seat)
        cls.read(100)
        cls.tick()
        cls.spent = {name: (cls.state(name), cls.launched(name)) for name in SEATS}
        cls.same = cls.state("same-provider"), cls.launched("same-provider", "opencode")
        cls.read(20)
        cls.out = cls.tick()
        cls.moved = {name: (cls.state(name), cls.launched(name)) for name in SEATS}
        cls.seats["busy"].show("grok-prompt-pane.txt")     # its turn ended
        cls.untouched(cls.seats["busy"])
        cls.ended = cls.tick()
        cls.busy = cls.state("busy"), cls.launched("busy")

    @classmethod
    def read(cls, used):
        """acme-one's provider `used`% into its week, beta-one's and beta-two's with usage."""
        now, meter = time.time(), {"name": "weekly_all", "window_secs": 604800}
        cls.home.write(".agentkit/state/usage.json", {
            "fetched_at": now, "reset_checked_at": now, "providers": {
                provider: {"provider": provider, "resets": 0, "meters": [
                    {**meter, "used": spent, "resets_at": now + 3 * 86400}]}
                for provider, spent in (("anthropic", used), ("xai", 20))}})

    @classmethod
    def untouched(cls, seat):
        """Its terminal given no key for ten minutes."""
        tty = cls.home.tmux("display-message", "-p", "-t", seat.pane, "#{pane_tty}").out.strip()
        os.utime(tty, (time.time() - 600,) * 2)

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

    @classmethod
    def launched(cls, name, harness="claude"):
        """The first prompt of each launch of that harness, acme-one's, for that seat."""
        return [call["env"].get("AGENTKIT_FIRST_PROMPT")
                for call in cls.fakes[harness].calls("interactive")
                if call["env"].get("AGENTKIT_SESSION") == name]

    def test_none_moves_while_its_main_is_out_of_usage(self):
        for name in SEATS:
            self.assertEqual(self.spent[name], (("beta-one", "acme-one"), []), name)

    def test_one_between_turns_restarts_on_its_main_on_no_line_keeping_none(self):
        self.assertEqual(self.moved["between"], (("acme-one", None), [""]))
        moved = [line for line in self.out.splitlines() if line.endswith(f"moved between {MOVED}")]
        self.assertEqual(len(moved), 1, self.out)

    def test_one_in_a_turn_stays_until_that_turn_ended(self):
        self.assertEqual(self.moved["busy"], (("beta-one", "acme-one"), []))
        self.assertEqual(self.busy, (("acme-one", None), [""]))
        moved = [line for line in self.ended.splitlines() if line.endswith(f"moved busy {MOVED}")]
        self.assertEqual(len(moved), 1, self.ended)

    def test_one_moved_a_minute_ago_stays(self):
        self.assertEqual(self.moved["just-moved"], (("beta-one", "acme-one"), []))
        self.assertEqual(self.state("just-moved"), ("beta-one", "acme-one"))
        self.assertEqual(self.launched("just-moved"), [])

    def test_one_whose_main_is_of_its_own_provider_on_another_harness_restarts_on_it(self):
        self.assertEqual(self.same, (("beta-two", None), [""]))


if __name__ == "__main__":
    unittest.main()
