"""A failed turn's look is not undone by a tick stamping when it last saw the seat.

`orch.stamp` writes only `seen` and `exited_since` into a live seat's record; `seat_account`
reads neither.  A stamp landing between `seat_account`'s read and its lock must not undo the
look, while another write such as `launched` still does.  Black-box (`AK_BIN`,
tests/fixtures/akbin.py): a Claude seat (akseat.py, hookdrive.py) whose fake adapter's `usage`
(fakeadapter.py) rewrites the seat's record mid-decision.
"""

import json
import re
import shlex
import socket
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import PANE, Seat
from fixtures.hookdrive import Hooks

PROXIES = ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
CONVERSATION = "5b9d2e7a-4c1f-48a3-b6e0-1d7f3a9c5e2b"
LIMIT = "You've hit your session limit · resets 6:59pm"
REFUSED = {"type": "assistant", "isApiErrorMessage": True, "apiError": "usage_limit_reached",
           "message": {"role": "assistant", "content": [{"type": "text", "text": LIMIT}]}}
REWRITE = (
    "import json, pathlib, sys; p, r = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])\n"
    "if p.exists():\n"
    " d = json.loads(r.read_text())\n"
    " for k, v in json.loads(p.read_text()).items():\n"
    "  d.pop(k, None) if v is None else d.__setitem__(k, v)\n"
    " t = r.with_suffix('.tmp'); t.write_text(json.dumps(d)); t.replace(r); p.unlink()\n"
)


@unittest.skipUnless(REAL_TMUX, "no tmux here")
class LookIsNotUndoneByTickStamp(unittest.TestCase):
    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        with socket.socket() as probe:     # a port nobody listens on: nothing leaves localhost
            probe.bind(("127.0.0.1", 0))
            home.env.update(dict.fromkeys(PROXIES, f"http://127.0.0.1:{probe.getsockname()[1]}"))
        akconfig.write(home, ["opus"], providers={"anthropic": {"accounts": ["default", "second"]}})
        self.claude = fakeadapter.install(home, claude="pass")["claude"]
        self.now = int(time.time())
        self.seat = Seat(home, "acme", record={
            "conversation": CONVERSATION, "account": "default",
            "seen": self.now - 600, "exited_since": self.now - 60, "launched": self.now - 120})
        self.record_path = home.path / ".agentkit/state/session-acme.json"
        self.patch = home.root / "record-patch.json"
        self.claude.answer("interactive", shlex.join(
            [sys.executable, str(PANE), str(self.seat.screen_file), str(self.seat.typed_file)]))
        self.claude.answer("usage", json.dumps(self.reading(20)))
        self.claude.answer("usage", json.dumps(self.reading(10)), account="second")
        hook = shlex.join([sys.executable, "-c", REWRITE, str(self.patch), str(self.record_path)])
        self.claude.script.write_text(self.claude.script.read_text().replace(
            "#!/bin/sh\n", f'#!/bin/sh\n[ "$1" = usage ] && {hook}\n', 1))
        folder = re.sub(r"[^A-Za-z0-9]", "-", str(self.seat.cwd))
        self.conversation = home.path / f".claude/projects/{folder}/{CONVERSATION}.jsonl"
        self.conversation.parent.mkdir(parents=True)
        # every login reads the usual one's conversations, as Claude's adapter links them
        (home.path / ".claude-second").mkdir()
        (home.path / ".claude-second/projects").symlink_to(home.path / ".claude/projects")
        self.hooks = Hooks(home)

    def reading(self, used):
        return {"error": None, "meters": [
            {"name": "session", "used": used, "window_secs": 18000, "resets_at": self.now + 10800},
            {"name": "weekly_all", "used": 30, "window_secs": 604800,
             "resets_at": self.now + 3 * 86400}]}

    def fire(self, event, payload):
        return self.hooks.fire(event, payload, seat="acme", pane=self.seat, finished=True).code

    def fail_turn_while_rewriting(self, changes):
        self.conversation.write_text(json.dumps(
            {"type": "user", "message": {"role": "user", "content": "go"}}) + "\n")
        self.assertEqual(self.fire("UserPromptSubmit", {"prompt": "go"}), 0)
        with self.conversation.open("a") as conversation:
            conversation.write(json.dumps(REFUSED) + "\n")
        self.patch.write_text(json.dumps(changes))
        self.assertEqual(self.fire(
            "StopFailure", {"error": "rate_limit", "last_assistant_message": LIMIT}), 0)
        self.assertFalse(self.patch.exists(), "usage never rewrote the seat record")
        self.assertTrue(self.claude.calls("usage"))

    def usage(self, account):
        done = self.home.ak("usage", "--json")
        self.assertEqual(done.code, 0, done.out + done.err)
        return json.loads(done.out)["providers"]["anthropic"]["accounts"][account]["exhausted"]

    def test_a_stamp_inside_the_decision_parks_and_reopens_on_the_second_login(self):
        self.fail_turn_while_rewriting({"seen": self.now, "exited_since": None})
        self.assertEqual((self.usage("default"), self.usage("second")), (True, False))
        record = json.loads(self.record_path.read_text())
        self.assertEqual((record.get("account"), record.get("seen")), ("second", self.now))
        self.assertNotIn("exited_since", record)
        [opened] = self.claude.calls("interactive")
        self.assertEqual(opened["env"].get("AGENTKIT_ACCOUNT"), "second")
        self.assertIn("Continue that turn", opened["env"].get("AGENTKIT_FIRST_PROMPT") or "")

    def test_another_launch_inside_the_decision_moves_nothing(self):
        self.fail_turn_while_rewriting({"launched": self.now})
        self.assertEqual((self.usage("default"), self.usage("second")), (False, False))
        record = json.loads(self.record_path.read_text())
        self.assertEqual((record.get("account"), record.get("launched")), ("default", self.now))
        self.assertEqual(self.claude.calls("interactive"), [])


if __name__ == "__main__":
    unittest.main()
