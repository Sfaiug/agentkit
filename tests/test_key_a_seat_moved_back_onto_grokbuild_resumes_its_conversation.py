"""A seat the tick moves back onto a Grok Build main resumes the conversation it left there.

Seats on acme-one (claude) between turns, their main beta-one (grokbuild), moved off it over an
hour ago, beta-one with usage.  One whose `left` holds a grokbuild conversation under its
directory and login held by that login's sessions/ is launched on beta-one resuming it, on the
usual login and on `second` keeping its own sessions/.  One whose left conversation that
sessions/ does not hold, and one whose `left` holds none of grokbuild's, open a new conversation.

Black-box: AK_BIN as `ak watch` ticks, the seats staged as
tests/test_key_a_seat_moved_back_resumes_the_conversation_it_left.py stages its seats.
"""

import json
import os
from pathlib import Path
import sys
import time
import unittest
from urllib.parse import quote
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import Seat

HOUR = 3600     # usage.DRY_FOR
# the harness of the conversation each left, and the Grok home holding its session directory
SEATS = {"resumes": ("grokbuild", ".grok"), "unheld": ("grokbuild", None),
         "none-there": ("opencode", ".grok")}
SECOND = {"second": ("grokbuild", ".grok-second"), "second-unheld": ("grokbuild", ".grok")}


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class ASeatMovedBackOntoGrokbuildResumesItsConversation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.homes, cls.grok, cls.left, cls.acme = {}, {}, {}, {}
        cls.stage(SEATS)
        cls.stage(SECOND, login="second")

    @classmethod
    def stage(cls, seats, login=None):
        home = Home()
        cls.addClassCleanup(home.close)
        akconfig.write(home, {"beta-one": "grokbuild", "acme-one": "claude"}, workers=["beta-one"],
                       providers={"xai": {"accounts": [login]}} if login else None)
        fake = fakeadapter.install(home, grokbuild="pass", claude="pass")["grokbuild"]
        now = time.time()
        for name, (harness, store) in seats.items():
            cwd = home.path / f"code/{name}"
            cls.homes[name], cls.grok[name] = home, fake
            cls.left[name], cls.acme[name] = str(uuid.uuid4()), str(uuid.uuid4())
            if store:
                home.write(f"{store}/sessions/{quote(str(cwd), safe='')}/{cls.left[name]}/"
                           "chat_history.jsonl", "")
            seat = Seat(home, name, model="acme-one", record={
                "conversation": cls.acme[name], "back_to": "beta-one",
                "auto_moved_at": now - HOUR - 60, "continue_with": {"orchestrator": ["acme-one"]},
                "left": [{"harness": harness, "conversation": cls.left[name], "cwd": str(cwd),
                          "account": login}]})
            tty = home.tmux("display-message", "-p", "-t", seat.pane, "#{pane_tty}").out.strip()
            os.utime(tty, (now - 600,) * 2)     # its terminal given no key for ten minutes
        meter = {"name": "weekly_all", "window_secs": 604800, "resets_at": now + 3 * 86400}
        read = {provider: {"provider": provider, "resets": 0, "meters": [{**meter, "used": 20}]}
                for provider in ("anthropic", "xai")}
        if login:
            read["xai"]["accounts"] = {login: dict(read["xai"])}
        home.write(".agentkit/state/usage.json",
                   {"fetched_at": now, "reset_checked_at": now, "providers": read})
        assert (done := home.tick()).code == 0, done.out + done.err

    def record(self, name):
        return json.loads((self.homes[name].path / f".agentkit/state/session-{name}.json")
                          .read_text())

    def launched(self, name):
        return [call["argv"][2:] for call in self.grok[name].calls("interactive")
                if call["env"].get("AGENTKIT_SESSION") == name]

    def test_one_whose_conversation_its_login_holds_resumes_it_keeping_both_left(self):
        for name in ("resumes", "second"):
            record = self.record(name)
            self.assertEqual(self.launched(name), [[self.left[name]]], name)
            self.assertEqual((record["orchestrator"], record["conversation"]),
                             ("beta-one", self.left[name]), name)
            self.assertEqual([(was["harness"], was["conversation"]) for was in record["left"]],
                             [("grokbuild", self.left[name]), ("claude", self.acme[name])], name)

    def test_one_whose_conversation_is_not_held_or_left_none_opens_a_new_one(self):
        for name in ("unheld", "none-there", "second-unheld"):
            record = self.record(name)
            [(conversation, new)] = self.launched(name)
            self.assertEqual((new, record["orchestrator"], record["conversation"]),
                             ("new", "beta-one", conversation), name)
            self.assertNotEqual(conversation, self.left[name], name)


if __name__ == "__main__":
    unittest.main()
