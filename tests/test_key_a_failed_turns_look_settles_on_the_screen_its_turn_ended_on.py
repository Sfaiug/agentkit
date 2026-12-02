"""A failed turn's look waits for the screen to leave `working` before settling its account.

A harness whose manifest marks a `failed` event may fire it before it draws the turn's end.
Without waiting for the pane to leave `working`, `settle_account` reads a working pane,
`seat_account` finds the drawn screen changed under its lock ("nor typing") and records nothing,
and the refusal waits for a tick.  Black-box: the program `AK_BIN` names, through
tests/fixtures/akbin.py, beside a seat of tests/fixtures/akseat.py whose hooks are fired as
Claude fires them (tests/fixtures/hookdrive.py), its record already holding the refusal and the
refusal drawn at the prompt only once the hook's fact is in place, on fake harnesses of
fakeadapter.py and the usage readings the test writes.
"""

import json
import re
import shlex
import socket
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import PANE, Seat
from fixtures.hookdrive import Hooks

PROXIES = ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
CONVERSATION = "8c2f1a4d-9b3e-4f7a-b5c1-2d8e4a6f9c3b"
LIMIT = "You've hit your session limit · resets 3:20pm (Europe/Berlin)"
REFUSED = {"type": "assistant", "isApiErrorMessage": True, "apiError": "usage_limit_reached",
           "message": {"role": "assistant", "content": [{"type": "text", "text": LIMIT}]}}


@unittest.skipUnless(REAL_TMUX, "no tmux here")
class FailedTurnsLookSettlesOnTheScreenItsTurnEndedOn(unittest.TestCase):
    def setUp(self):
        self.home = home = Home()
        self.addCleanup(home.close)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            home.env.update(dict.fromkeys(PROXIES, f"http://127.0.0.1:{probe.getsockname()[1]}"))
        akconfig.write(home, ["opus"], providers={"anthropic": {"accounts": ["default", "second"]}})
        self.claude = fakeadapter.install(home, claude="pass")["claude"]
        self.seat = Seat(home, "acme", screen="claude-working-pane.txt",
                         record={"conversation": CONVERSATION, "account": "default"})
        self.claude.answer("interactive", shlex.join(
            [sys.executable, str(PANE), str(self.seat.screen_file), str(self.seat.typed_file)]))
        folder = re.sub(r"[^A-Za-z0-9]", "-", str(self.seat.cwd))
        self.conversation = home.path / f".claude/projects/{folder}/{CONVERSATION}.jsonl"
        self.conversation.parent.mkdir(parents=True)
        (home.path / ".claude-second").mkdir()
        (home.path / ".claude-second/projects").symlink_to(home.path / ".claude/projects")
        self.hooks = Hooks(home)
        now = time.time()

        def reading(used):
            return {"provider": "anthropic", "resets": 0, "meters": [
                {"name": "session", "used": used, "window_secs": 18000, "resets_at": now + 10800},
                {"name": "weekly_all", "used": 30, "window_secs": 604800,
                 "resets_at": now + 3 * 86400}]}
        home.write(".agentkit/state/usage.json", {
            "fetched_at": now, "reset_checked_at": now, "providers": {"anthropic": {
                **reading(20), "accounts": {"default": reading(20), "second": reading(10)}}}})

    def fire(self, event, payload):
        return self.hooks.fire(event, payload, seat="acme", pane=self.seat, finished=True).code

    def record_refused_turn(self):
        """A turn started on the prompt whose refusal is already on record while the pane still
        shows the turn running."""
        self.conversation.write_text(json.dumps(
            {"type": "user", "message": {"role": "user", "content": "go"}}) + "\n")
        self.assertEqual(self.fire("UserPromptSubmit", {"prompt": "go"}), 0)
        with self.conversation.open("a") as conversation:
            conversation.write(json.dumps(REFUSED) + "\n")

    def usage(self, account):
        done = self.home.ak("usage", "--json")
        self.assertEqual(done.code, 0, done.out + done.err)
        return json.loads(done.out)["providers"]["anthropic"]["accounts"][account]["exhausted"]

    def test_refusal_drawn_once_the_fact_is_in_place_parks_and_reopens_on_the_second_login(self):
        self.record_refused_turn()
        codes = []
        hook = threading.Thread(target=lambda: codes.append(self.fire(
            "StopFailure", {"error": "rate_limit", "last_assistant_message": LIMIT})))
        hook.start()
        fact = self.home.path / ".agentkit/state/hook-acme.json"
        deadline = time.monotonic() + 120
        while json.loads(fact.read_text()).get("event") != "StopFailure":
            self.assertLess(time.monotonic(), deadline, "the hook never wrote its fact")
            time.sleep(0.01)
        self.seat.show("claude-session-limit-pane.txt")
        hook.join()
        self.assertEqual(codes, [0])
        self.assertTrue(self.usage("default"), "the first login unparked")
        self.assertFalse(self.usage("second"), "the second login parked")
        record = json.loads((self.home.path / ".agentkit/state/session-acme.json").read_text())
        self.assertEqual(record.get("account"), "second")
        [opened] = self.claude.calls("interactive")
        self.assertEqual(opened["env"].get("AGENTKIT_ACCOUNT"), "second")
        self.assertIn("Continue that turn", opened["env"].get("AGENTKIT_FIRST_PROMPT") or "")

    def test_screen_showing_the_turn_running_throughout_still_exits_zero(self):
        self.record_refused_turn()
        self.assertEqual(
            self.fire("StopFailure", {"error": "rate_limit", "last_assistant_message": LIMIT}), 0)


if __name__ == "__main__":
    unittest.main()
