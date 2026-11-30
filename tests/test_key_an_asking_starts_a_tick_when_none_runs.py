"""An asking made while no tick runs starts a tick so the seat is settled without waiting for cron.

A look that puts a limit dialog away asks for its seat (`seat_pass.ask`) and starts a tick
(`ak watch`) detached: if one is already running, the new one finds the lock held and ends at once;
if none runs, it runs and settles the seat.  Black-box: the program `AK_BIN` names runs from
outside through tests/fixtures/akbin.py, a Claude Code seat built as
tests/test_key_a_tick_passes_over_a_seat_asked_for.py builds its seat; the test starts no tick.
The whole file runs in one box (`rerun_boxed`), so the tick it starts sweeps only this box's /tmp
and reaches no host browser.
"""

import json
from pathlib import Path
import re
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import BOXED, REAL_TMUX, rerun_boxed
from test_key_a_later_look_dismisses_the_limit_menu import ENDED
from test_key_a_limit_menu_is_dismissed import CONVERSATION, FINE, MENU, REFUSED, LimitSeat


@unittest.skipUnless(BOXED and REAL_TMUX, "no tmux, or no bwrap able to box the test here")
class AnAskingStartsATickWhenNoneRuns(LimitSeat, unittest.TestCase):
    def ready_seat(self):
        """Seat acme on `default`, both logins with room, with no tick started."""
        seat = self.seat("claude-prompt-pane.txt", second=True)
        folder = re.sub(r"[^A-Za-z0-9]", "-", str(seat.cwd))
        transcript = self.home.write(
            f".claude/projects/{folder}/{CONVERSATION}.jsonl",
            json.dumps({"type": "user", "message": {"role": "user", "content": "go"}}) + "\n")
        now = time.time()
        reading = {"provider": "anthropic", "resets": 0, "meters": [
            {"name": "weekly_all", "used": 10, "window_secs": 604800,
             "resets_at": now + 3 * 86400}]}
        self.home.write(".agentkit/state/usage.json", {
            "fetched_at": now, "reset_checked_at": now, "providers": {"anthropic": {
                **reading, "accounts": {"default": reading, "second": reading}}}})
        self.fake.answer("usage", json.dumps(reading))
        self.home.env["AK_HOST_READINGS"] = json.dumps(FINE)
        return seat, transcript

    def watch_log(self):
        path = self.home.path / ".agentkit/tmp/watch.log"
        return path.read_text(errors="replace") if path.exists() else ""

    def parked(self):
        done = self.home.ak("usage", "--json")
        self.assertEqual(done.code, 0, done.err)
        accounts = json.loads(done.out)["providers"]["anthropic"]["accounts"]
        return {login: bool(entry.get("exhausted")) for login, entry in accounts.items()}

    def account(self):
        return json.loads((self.home.path / ".agentkit/state/session-acme.json").read_text()).get(
            "account")

    def test_a_look_that_dismisses_the_menu_starts_a_tick_that_settles_the_seat(self):
        seat, transcript = self.ready_seat()
        with transcript.open("a") as out:
            out.write(json.dumps(REFUSED) + "\n")
        seat.show(MENU)
        self.fire("PostToolUse", ENDED, pane=seat)
        self.assertEqual(seat.typed(), "\x1b")
        deadline = time.monotonic() + 60
        while True:
            if self.account() == "second" and self.parked() == {"default": True, "second": False}:
                break
            self.assertLess(time.monotonic(), deadline,
                            f"started tick never settled acme:\n{self.watch_log()}")
            time.sleep(0.1)
        self.assertEqual(self.parked(), {"default": True, "second": False})
        self.assertEqual(self.account(), "second")

    def test_a_look_over_no_menu_sends_no_key_and_starts_no_tick(self):
        seat, transcript = self.ready_seat()
        lock = self.home.path / ".agentkit/state/watch.tick.lock"
        self.assertFalse(lock.exists())
        with transcript.open("a") as out:
            out.write(json.dumps(REFUSED) + "\n")
        self.fire("PostToolUse", ENDED, pane=seat)
        self.assertEqual(seat.typed(), "")
        self.assertFalse(lock.exists())
        self.assertEqual(self.parked(), {"default": False, "second": False})
        self.assertEqual(self.account(), "default")


if __name__ == "__main__":
    rerun_boxed()
    unittest.main()
