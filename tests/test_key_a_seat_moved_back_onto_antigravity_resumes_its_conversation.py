"""A seat the tick moves back onto an Antigravity main resumes the conversation it left there.

Seats on acme-one (claude) between turns, their main gem-one (antigravity) on the login `second`
alone, moved off it over an hour ago, gem-one with usage.  `second` keeps conversations/ of its
own, as one made before the adapter linked it to the usual store.  One whose `left` holds an
antigravity conversation under its directory and login whose `<id>.db` is in that store is
launched on gem-one resuming it.  One whose left conversation is only in the usual store, and one
whose `left` holds none of antigravity's, open a new conversation, as on main: agy is handed no
id (adapters/antigravity.sh `interactive` refuses `new`).

Black-box: AK_BIN as `ak watch` ticks, the seats staged as
tests/test_key_a_seat_moved_back_resumes_the_conversation_it_left.py stages its seats.
"""

import json
import os
from pathlib import Path
import sys
import time
import unittest
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import Seat

HOUR = 3600     # usage.DRY_FOR
# the harness of the conversation each left, and the store its `<id>.db` is in
SEATS = {"resumes": ("antigravity", "antigravity-cli-second"),
         "unheld": ("antigravity", "antigravity-cli"), "none-there": ("claude", "antigravity-cli")}


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class ASeatMovedBackOntoAntigravityResumesItsConversation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        akconfig.write(home, {"gem-one": "antigravity", "acme-one": "claude"},
                       workers=["gem-one"], providers={"google": {"accounts": ["second"]}})
        cls.agy = fakeadapter.install(home, antigravity="pass", claude="pass")["antigravity"]
        cls.agy.answer("interactive", "", 3, given=["new"])     # as agy: no id for a new one
        now, cls.left = time.time(), {}
        for name, (harness, store) in SEATS.items():
            cwd, cls.left[name] = home.path / f"code/{name}", str(uuid.uuid4())
            home.write(f".gemini/{store}/conversations/{cls.left[name]}.db", "")
            seat = Seat(home, name, model="acme-one", record={
                "conversation": str(uuid.uuid4()), "back_to": "gem-one",
                "auto_moved_at": now - HOUR - 60, "continue_with": {"orchestrator": ["acme-one"]},
                "left": [{"harness": harness, "conversation": cls.left[name], "cwd": str(cwd),
                          "account": "second"}]})
            tty = home.tmux("display-message", "-p", "-t", seat.pane, "#{pane_tty}").out.strip()
            os.utime(tty, (now - 600,) * 2)     # its terminal given no key for ten minutes
        meter = {"name": "weekly_all", "window_secs": 604800, "resets_at": now + 3 * 86400}
        read = {provider: {"provider": provider, "resets": 0, "meters": [{**meter, "used": 20}]}
                for provider in ("anthropic", "google")}
        read["google"]["accounts"] = {"second": dict(read["google"])}
        home.write(".agentkit/state/usage.json",
                   {"fetched_at": now, "reset_checked_at": now, "providers": read})
        done = home.tick()
        assert done.code == 0, done.out + done.err

    def record(self, name):
        return json.loads((self.home.path / f".agentkit/state/session-{name}.json").read_text())

    def launched(self, name):
        """What each launch of gem-one for that seat was given after its model and effort."""
        return [call["argv"][2:] for call in self.agy.calls("interactive")
                if call["env"].get("AGENTKIT_SESSION") == name]

    def test_one_whose_conversation_its_login_holds_resumes_it(self):
        record = self.record("resumes")
        self.assertEqual(self.launched("resumes"), [[self.left["resumes"]]])
        self.assertEqual((record["orchestrator"], record["account"], record["conversation"]),
                         ("gem-one", "second", self.left["resumes"]))

    def test_one_whose_conversation_its_login_does_not_hold_or_left_none_opens_a_new_one(self):
        for name in ("unheld", "none-there"):
            record = self.record(name)
            self.assertEqual(self.launched(name)[-1], [], name)
            self.assertNotIn([self.left[name]], self.launched(name), name)
            self.assertEqual((record["orchestrator"], record.get("conversation")),
                             ("gem-one", None), name)


if __name__ == "__main__":
    unittest.main()
