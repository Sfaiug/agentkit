"""An asking made while no tick runs starts a tick so the seat is settled without waiting for cron.

Black-box (`AK_BIN`, tests/fixtures/akbin.py): a Claude Code seat built as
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
import test_key_a_tick_passes_over_a_seat_asked_for as passes


@unittest.skipUnless(BOXED and REAL_TMUX, "no tmux, or no bwrap able to box the test here")
class AnAskingStartsATickWhenNoneRuns(LimitSeat, unittest.TestCase):
    parked = passes.ATickPassesOverASeatAskedFor.parked
    account = passes.ATickPassesOverASeatAskedFor.account

    def ready_seat(self):
        seat = self.seat("claude-prompt-pane.txt", second=True)
        folder = re.sub(r"[^A-Za-z0-9]", "-", str(seat.cwd))
        transcript = self.home.write(
            f".claude/projects/{folder}/{CONVERSATION}.jsonl",
            json.dumps({"type": "user", "message": {"role": "user", "content": "go"}}) + "\n")
        now = time.time()
        reading = {"provider": "anthropic", "resets": 0, "meters": [
            {"name": "weekly_all", "used": 10, "window_secs": 604800, "resets_at": now + 3 * 86400}]}
        self.home.write(".agentkit/state/usage.json", {
            "fetched_at": now, "reset_checked_at": now, "providers": {"anthropic": {
                **reading, "accounts": {"default": reading, "second": reading}}}})
        self.fake.answer("usage", json.dumps(reading))
        self.home.env["AK_HOST_READINGS"] = json.dumps(FINE)
        with transcript.open("a") as out:
            out.write(json.dumps(REFUSED) + "\n")
        return seat

    def test_a_look_that_dismisses_the_menu_starts_a_tick_that_settles_the_seat(self):
        seat = self.ready_seat()
        seat.show(MENU)
        self.fire("PostToolUse", ENDED, pane=seat)
        self.assertEqual(seat.typed(), "\x1b")
        log, deadline = self.home.path / ".agentkit/tmp/watch.log", time.monotonic() + 60
        while self.account() != "second" or self.parked() != {"default": True, "second": False}:
            self.assertLess(time.monotonic(), deadline,
                            log.read_text(errors="replace") if log.exists() else "no watch.log")
            time.sleep(0.1)

    def test_a_look_over_no_menu_sends_no_key_and_starts_no_tick(self):
        seat = self.ready_seat()
        lock = self.home.path / ".agentkit/state/watch.tick.lock"
        self.assertFalse(lock.exists())
        self.fire("PostToolUse", ENDED, pane=seat)
        self.assertEqual((seat.typed(), lock.exists()), ("", False))
        self.assertEqual((self.parked(), self.account()), ({"default": False, "second": False}, "default"))


if __name__ == "__main__":
    rerun_boxed()
    unittest.main()
