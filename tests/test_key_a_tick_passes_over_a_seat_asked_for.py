"""A running tick passes over a seat a look asked for, between its other passes.

A look that puts a limit dialog away settles nothing itself: it asks for its seat, and the
running tick takes the askings before each pass after seat health and passes over the seats
asked for.  Black-box: the program `AK_BIN` names runs from outside through
tests/fixtures/akbin.py, a Claude Code seat built as
tests/test_key_a_later_look_dismisses_the_limit_menu.py builds its seat beside a real `ak watch`
held at `gh api user` by a fake `gh` waiting for a file.  The whole file runs in one box
(`rerun_boxed`), so any detached tick a look starts sweeps only this box's /tmp and reaches no
host browser.
"""

import json
from pathlib import Path
import re
import shlex
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import BOXED, REAL_TMUX, rerun_boxed
from test_key_a_later_look_dismisses_the_limit_menu import ENDED
from test_key_a_limit_menu_is_dismissed import CONVERSATION, FINE, MENU, REFUSED, LimitSeat


@unittest.skipUnless(BOXED and REAL_TMUX, "no tmux, or no bwrap able to box the test here")
class ATickPassesOverASeatAskedFor(LimitSeat, unittest.TestCase):
    def held_tick(self):
        """Seat acme on `default`, both logins with room, beside a live tick held at `gh api user`."""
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
        waiting, release = self.home.root / "gh.waiting", self.home.root / "gh.release"
        self.home.fake("gh", (
            "#!/bin/sh\n"
            'if [ "$1" = "api" ] && [ "$2" = "user" ]; then\n'
            f"  : > {shlex.quote(str(waiting))}\n"
            f"  while [ ! -e {shlex.quote(str(release))} ]; do sleep 0.05; done\n"
            '  printf \'{"login": "acme"}\\n\'\n'
            "else\n"
            '  printf \'{"items": []}\\n\'\n'
            "fi\n"))
        proc = self.home.spawn("watch", env={"AK_HOST_READINGS": json.dumps(FINE)})
        deadline = time.monotonic() + 60
        while not waiting.exists():
            if proc.poll() is not None:
                self.fail(f"watch exited {proc.returncode} before gh api user:\n{self.tick_logs()}")
            self.assertLess(time.monotonic(), deadline,
                            f"watch never reached gh api user:\n{self.tick_logs()}")
            time.sleep(0.05)
        return seat, transcript, proc, release

    def tick_logs(self):
        return "\n".join(self.home.log(f"spawn-1.{s}").read_text() for s in ("out", "err")
                         if self.home.log(f"spawn-1.{s}").exists())

    def finish(self, proc, release):
        release.touch()
        self.assertEqual(proc.wait(timeout=60), 0, self.tick_logs())

    def parked(self):
        done = self.home.ak("usage", "--json")
        self.assertEqual(done.code, 0, done.err)
        accounts = json.loads(done.out)["providers"]["anthropic"]["accounts"]
        return {login: bool(entry.get("exhausted")) for login, entry in accounts.items()}

    def account(self):
        return json.loads((self.home.path / ".agentkit/state/session-acme.json").read_text()).get(
            "account")

    def test_a_look_that_dismisses_the_menu_has_the_running_tick_settle_the_seat(self):
        seat, transcript, proc, release = self.held_tick()
        with transcript.open("a") as out:
            out.write(json.dumps(REFUSED) + "\n")
        seat.show(MENU)
        self.fire("PostToolUse", ENDED, pane=seat)
        self.assertEqual(seat.typed(), "\x1b")
        self.assertEqual(self.parked(), {"default": False, "second": False})
        self.finish(proc, release)
        self.assertEqual(self.parked(), {"default": True, "second": False})
        self.assertEqual(self.account(), "second")

    def test_a_look_over_no_menu_sends_no_key_and_leaves_both_logins_unparked(self):
        seat, transcript, proc, release = self.held_tick()
        with transcript.open("a") as out:
            out.write(json.dumps(REFUSED) + "\n")
        self.fire("PostToolUse", ENDED, pane=seat)
        self.assertEqual(seat.typed(), "")
        self.finish(proc, release)
        self.assertEqual(self.parked(), {"default": False, "second": False})
        self.assertEqual(self.account(), "default")


if __name__ == "__main__":
    rerun_boxed()
    unittest.main()
