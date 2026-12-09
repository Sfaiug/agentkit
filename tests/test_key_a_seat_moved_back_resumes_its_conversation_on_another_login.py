"""A seat moved back onto its main resumes what it left there, whatever login the main runs on.

acme-one's provider lists `default` and `second`, `second` spent and `default` with usage; both
seats left a claude conversation on `second`.  One whose transcript is in the shared `projects/`
resumes that id on `default`; one whose transcript sits only in `second`'s own `projects/` (no
link, as before the adapter linked them) opens a new conversation on `default`.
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


@unittest.skipUnless(REAL_TMUX and boxable(), "no tmux, or no bwrap able to box a tick here")
class ASeatMovedBackResumesItsConversationOnAnotherLogin(unittest.TestCase):
    def test_shared_resumes_on_default_and_unlinked_opens_a_new_conversation(self):
        home = Home()
        self.addCleanup(home.close)
        akconfig.write(home, {"acme-one": "claude", "beta-one": "grokbuild"}, workers=["acme-one"],
                       providers={"anthropic": {"accounts": ["default", "second"]}})
        claude = fakeadapter.install(home, claude="pass", grokbuild="pass")["claude"]
        now, left = time.time(), {}
        for name, directory in (("shared", ".claude"), ("unlinked", ".claude-second")):
            cwd, left[name] = home.path / f"code/{name}", str(uuid.uuid4())
            home.write(f"{directory}/projects/{re.sub(r'[^A-Za-z0-9]', '-', str(cwd))}/"
                       f"{left[name]}.jsonl", '{"type":"user","message":{"role":"user"}}\n')
            seat = Seat(home, name, model="beta-one", screen="grok-prompt-pane.txt",
                        composer="│ ❯", record={
                            "conversation": str(uuid.uuid4()), "back_to": "acme-one",
                            "auto_moved_at": now - 3660,
                            "continue_with": {"orchestrator": ["beta-one"]},
                            "left": [{"harness": "claude", "conversation": left[name],
                                      "cwd": str(cwd), "account": "second"}]})
            tty = home.tmux("display-message", "-p", "-t", seat.pane, "#{pane_tty}").out.strip()
            os.utime(tty, (now - 600,) * 2)     # its terminal given no key for ten minutes
        meter = {"name": "weekly_all", "window_secs": 604800, "resets_at": now + 3 * 86400}
        read = {u: {"provider": "anthropic", "resets": 0, "meters": [{**meter, "used": u}]}
                for u in (20, 100)}
        home.write(".agentkit/state/usage.json", {
            "fetched_at": now, "reset_checked_at": now,
            "providers": {
                "anthropic": {**read[20], "accounts": {"default": read[20], "second": read[100]}},
                "xai": {**read[20], "provider": "xai"}}})
        done = home.tick()
        assert done.code == 0, done.out + done.err
        calls = {name: [call for call in claude.calls("interactive")
                        if call["env"].get("AGENTKIT_SESSION") == name]
                 for name in left}
        records = {name: json.loads((home.path / f".agentkit/state/session-{name}.json")
                                    .read_text()) for name in left}
        [call], record = calls["shared"], records["shared"]
        self.assertEqual((call["env"].get("AGENTKIT_ACCOUNT"), call["argv"][2:],
                          record["orchestrator"], record["account"], record["conversation"]),
                         ("", [left["shared"]], "acme-one", "default", left["shared"]))
        [call], record = calls["unlinked"], records["unlinked"]
        conversation, new = call["argv"][2:]
        self.assertEqual((call["env"].get("AGENTKIT_ACCOUNT"), new, record["orchestrator"],
                          record["account"], record["conversation"]),
                         ("", "new", "acme-one", "default", conversation))


if __name__ == "__main__":
    unittest.main()
