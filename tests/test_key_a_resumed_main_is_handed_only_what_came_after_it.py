"""A seat the tick moves back onto its main, resuming the conversation it left there, is handed
the words its owner said after it left that one alone: the one it resumes holds the rest.

Seats on beta-one (grokbuild) between turns, their main acme-one (claude), moved off it over an
hour ago, acme-one with usage; the owner wrote to each in the claude conversation it left and in
its grokbuild one.  The one whose claude conversation was left under its own directory resumes
it; the one whose was left under another directory, and the one whose transcript Claude deleted,
its words in ak's copy alone, open a new conversation, and are handed both, as on main.

Black-box: AK_BIN as `ak watch` ticks, the seats staged as
tests/test_key_a_seat_moved_back_resumes_the_conversation_it_left.py stages its seats.
"""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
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
# where each left its claude conversation, and whether Claude keeps it there (else ak's copy alone)
SEATS = {"resumes": ("code/resumes", True), "elsewhere": ("code/another", True),
         "lost": ("code/lost", False)}
LEFT, FALLBACK = "Add a retry button to the upload page.", "Also email me a receipt."
OWNER = "\n## What your owner said\n\n"     # a line of its own
WHEN = re.compile(r"^### \d{4}-\d\d-\d\d \d\d:\d\d\n", re.M)


def stamp(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat(timespec="milliseconds")


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class AResumedMainIsHandedOnlyWhatCameAfterIt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        akconfig.write(home, {"acme-one": "claude", "beta-one": "grokbuild"}, workers=["acme-one"])
        fakeadapter.install(home, claude="pass", grokbuild="pass")
        now = time.time()
        for name, (there, kept) in SEATS.items():
            cwd, left, beta = home.path / there, str(uuid.uuid4()), str(uuid.uuid4())
            home.write(f".claude/projects/{re.sub(r'[^A-Za-z0-9]', '-', str(cwd))}/{left}.jsonl"
                       if kept else f".agentkit/state/conversations/claude-{left}.jsonl",
                       json.dumps({"type": "user", "timestamp": stamp(now - 2 * HOUR),
                                   "message": {"role": "user", "content": LEFT}}) + "\n")
            seat = Seat(home, name, model="beta-one", screen="grok-prompt-pane.txt",
                        composer="│ ❯", record={
                            "conversation": beta, "back_to": "acme-one",
                            "auto_moved_at": now - HOUR - 60,
                            "continue_with": {"orchestrator": ["beta-one"]},
                            "left": [{"harness": "claude", "conversation": left,
                                      "cwd": str(cwd), "account": None}]})
            home.write(f".grok/sessions/{quote(str(seat.cwd), safe='')}/{beta}/updates.jsonl",
                       json.dumps({"method": "session/update", "timestamp": stamp(now - HOUR),
                                   "params": {"sessionId": beta, "update": {
                                       "sessionUpdate": "user_message_chunk",
                                       "_meta": {"promptIndex": 0},
                                       "content": {"type": "text", "text": FALLBACK}}}}) + "\n")
            tty = home.tmux("display-message", "-p", "-t", seat.pane, "#{pane_tty}").out.strip()
            os.utime(tty, (now - 600,) * 2)     # its terminal given no key for ten minutes
        meter = {"name": "weekly_all", "window_secs": 604800, "resets_at": now + 3 * 86400}
        home.write(".agentkit/state/usage.json", {
            "fetched_at": now, "reset_checked_at": now, "providers": {
                provider: {"provider": provider, "resets": 0, "meters": [{**meter, "used": 20}]}
                for provider in ("anthropic", "xai")}})
        done = home.tick()
        assert done.code == 0, done.out + done.err

    def handed(self, name):
        """The owner's words after the seat's handover file's last `## What your owner said`."""
        handover = self.home.path / f".agentkit/state/handover-{name}.md"
        return WHEN.split(handover.read_text().rpartition(OWNER)[2])

    def test_the_one_resuming_is_handed_only_what_was_said_on_the_fallback(self):
        self.assertEqual(self.handed("resumes"), ["", f"{FALLBACK}\n\n"])

    def test_the_ones_opening_a_new_conversation_are_handed_both(self):
        for name in ("elsewhere", "lost"):
            self.assertEqual(self.handed(name), ["", f"{LEFT}\n\n", f"{FALLBACK}\n\n"], name)


if __name__ == "__main__":
    unittest.main()
