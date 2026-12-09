"""A seat the tick moves back onto its main resumes the conversation it left there.

The owner, 8 Dec 2026, approved for a seat that continued on another provider's model: "on the
way back the main resumes its own original conversation" and "gets only what happened on the
fallback".  Seats on beta-one (grokbuild) between turns, their main acme-one (claude), moved off
it over an hour ago, acme-one with usage on its usual login.  One whose `left` holds a
conversation of claude's under its own directory and that login, its transcript on disk, is
launched on acme-one resuming it: its record is on that one, its `left` holding it and the one it
left on beta-one.  So is one whose acme-one runs on the login `second` alone, its conversation
left under it, whose `projects/` is the usual login's, as Claude's adapter links it (`share`).
One whose claude conversation was left under another directory, and one whose `left` holds none
of claude's, open a new conversation, as on main.

Black-box: AK_BIN as `ak watch` ticks, the seats staged as
tests/test_key_a_seat_on_another_provider_s_model_restarts_back_between_turns.py stages its seats.
"""

import json
import os
from pathlib import Path
import re
import sys
import time
import unittest
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home, boxable
from fixtures.akseat import Seat

HOUR = 3600     # usage.DRY_FOR
# the harness and directory of the conversation each left, its transcript on disk
SEATS = {"resumes": ("claude", None), "elsewhere": ("claude", "code/another"),
         "none-there": ("opencode", None)}


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class ASeatMovedBackResumesTheConversationItLeft(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.homes, cls.claude, cls.left, cls.beta = {}, {}, {}, {}
        cls.stage(SEATS)
        cls.stage({"second": ("claude", None)}, login="second")

    @classmethod
    def stage(cls, seats, login=None):
        """A Home of those seats, acme-one's provider listing `login` alone where named, after a
        tick."""
        home = Home()
        cls.addClassCleanup(home.close)
        akconfig.write(home, {"acme-one": "claude", "beta-one": "grokbuild"}, workers=["acme-one"],
                       providers={"anthropic": {"accounts": [login]}} if login else None)
        fake = fakeadapter.install(home, claude="pass", grokbuild="pass")["claude"]
        if login:
            (home.path / f".claude-{login}").mkdir()
            (home.path / f".claude-{login}/projects").symlink_to(home.path / ".claude/projects")
        now = time.time()
        for name, (harness, elsewhere) in seats.items():
            cwd = home.path / (elsewhere or f"code/{name}")
            cls.homes[name], cls.claude[name] = home, fake
            cls.left[name], cls.beta[name] = str(uuid.uuid4()), str(uuid.uuid4())
            home.write(f".claude/projects/{re.sub(r'[^A-Za-z0-9]', '-', str(cwd))}/"
                       f"{cls.left[name]}.jsonl", '{"type":"user","message":{"role":"user"}}\n')
            seat = Seat(home, name, model="beta-one", screen="grok-prompt-pane.txt",
                        composer="│ ❯", record={
                            "conversation": cls.beta[name], "back_to": "acme-one",
                            "auto_moved_at": now - HOUR - 60,
                            "continue_with": {"orchestrator": ["beta-one"]},
                            "left": [{"harness": harness, "conversation": cls.left[name],
                                      "cwd": str(cwd), "account": login}]})
            tty = home.tmux("display-message", "-p", "-t", seat.pane, "#{pane_tty}").out.strip()
            os.utime(tty, (now - 600,) * 2)     # its terminal given no key for ten minutes
        meter = {"name": "weekly_all", "window_secs": 604800, "resets_at": now + 3 * 86400}
        read = {provider: {"provider": provider, "resets": 0, "meters": [{**meter, "used": 20}]}
                for provider in ("anthropic", "xai")}
        if login:
            read["anthropic"]["accounts"] = {login: dict(read["anthropic"])}
        home.write(".agentkit/state/usage.json",
                   {"fetched_at": now, "reset_checked_at": now, "providers": read})
        done = home.tick()
        assert done.code == 0, done.out + done.err

    def record(self, name):
        return json.loads((self.homes[name].path / f".agentkit/state/session-{name}.json")
                          .read_text())

    def launched(self, name):
        """The conversation each launch of acme-one for that seat was given, and whether new."""
        return [call["argv"][2:] for call in self.claude[name].calls("interactive")
                if call["env"].get("AGENTKIT_SESSION") == name]

    def test_one_that_left_a_conversation_there_resumes_it_keeping_both_left(self):
        for name in ("resumes", "second"):
            record = self.record(name)
            self.assertEqual(self.launched(name), [[self.left[name]]], name)
            self.assertEqual((record["orchestrator"], record["conversation"]),
                             ("acme-one", self.left[name]), name)
            self.assertEqual([(was["harness"], was["conversation"]) for was in record["left"]],
                             [("claude", self.left[name]), ("grokbuild", self.beta[name])], name)

    def test_one_whose_conversation_there_is_elsewhere_or_none_opens_a_new_one(self):
        for name in ("elsewhere", "none-there"):
            record = self.record(name)
            [(conversation, new)] = self.launched(name)
            self.assertEqual((new, record["orchestrator"], record["conversation"]),
                             ("new", "acme-one", conversation), name)
            self.assertNotEqual(conversation, self.left[name], name)


if __name__ == "__main__":
    unittest.main()
