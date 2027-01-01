"""A seat moved by its look on a harness taking no first prompt is told to go on without waiting.

Black-box (`AK_BIN`, tests/fixtures/akbin.py): a Muse seat on a two-login `meta` provider
launched and fired as tests/test_key_a_muse_refusal_on_the_login_moved_to_is_settled_at_its_failed_turn.py
does, and a Claude Code seat (`first_prompt = true`) moved by its look the same way; the test
runs no tick itself.  The whole file runs in one box (`rerun_boxed`), as
tests/test_key_an_asking_starts_a_tick_when_none_runs.py does.
"""

import json
from pathlib import Path
import shlex
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import BOXED, REAL_TMUX, Home, rerun_boxed
from fixtures.akseat import PANE
from fixtures.akterm import Terminal
from test_key_a_limit_menu_is_dismissed import FINE, REFUSED, LimitSeat
from test_key_a_muse_refusal_on_the_login_moved_to_is_settled_at_its_failed_turn import ready
import test_key_an_asking_starts_a_tick_when_none_runs as asking
from test_key_muse_hooks import FIXTURES
from test_key_muse_tells_ak_of_a_failed_turn import WITH_FAILURE, fire, refusal

ACCOUNT_LINE = ("Your turn was cut off when its usage ran out or its login ended, and it can go on now. "
                "Continue that turn and finish it; do not start over.")
LIMIT = REFUSED["message"]["content"][0]["text"]
LOGGED_MUSE = """#!/bin/sh
if [ "$1 $2 $3" = "schema generate-json-schema --out" ]; then
  exec cp {root}/schema.json "$4/muse.schema.json"
fi
[ -t 0 ] || exit 1
{python} -c 'import json, os, sys
json.dump(sys.argv[2:], open(sys.argv[1], "w"))
open(sys.argv[1] + ".launches", "a").write(json.dumps({{
    "account": os.environ.get("AGENTKIT_ACCOUNT", ""),
    "xdg": os.environ.get("XDG_CONFIG_HOME", "")}}) + "\\n")' \\
  {root}/argv-"$AGENTKIT_SESSION".json "$@"
exec {python} {pane} {root}/question.txt {root}/"$AGENTKIT_SESSION".typed
"""


@unittest.skipUnless(BOXED and REAL_TMUX, "no tmux, or no bwrap able to box the test here")
class ASeatItsLookMovedIsToldToGoOn(LimitSeat, unittest.TestCase):
    ready_seat = asking.AnAskingStartsATickWhenNoneRuns.ready_seat
    parked = asking.AnAskingStartsATickWhenNoneRuns.parked
    account = asking.AnAskingStartsATickWhenNoneRuns.account

    def test_a_muse_seat_moved_by_its_look_is_relaunched_once_and_typed_its_line_once(self):
        with Home() as home:
            home.env["AK_HOST_READINGS"] = json.dumps(FINE)
            akconfig.write(home, ["spark"], providers={"meta": {
                "mode": "subscription", "usage_model": "spark", "usage_effort": "minimal",
                "accounts": ["default", "second"]}})
            home.fake("muse", LOGGED_MUSE.format(
                root=shlex.quote(str(home.root)), python=shlex.quote(sys.executable),
                pane=shlex.quote(str(PANE))))
            (home.root / "schema.json").write_text(WITH_FAILURE)
            (home.root / "question.txt").write_text((FIXTURES / "muse-prompt-pane.txt").read_text())
            for path, key in ((".config/muse/auth.json", "acme-key"),
                              (".muse-second/muse/auth.json", "second-key")):
                home.write(path, {"providers": {"meta": {"api_key": key}}})
            now = time.time()
            reading = {"provider": "meta", "error": None, "fetched_at": now, "meters": [
                {"name": "window", "used": 10, "window_secs": 18000, "resets_at": now + 10800},
                {"name": "weekly", "used": 20, "window_secs": 604800, "resets_at": now + 3 * 86400}]}
            for cache in ("usage-meta-probe.json", "usage-meta.second-probe.json"):
                home.write(f".agentkit/state/{cache}", reading)
            home.write(".agentkit/state/usage.json", {
                "fetched_at": now, "reset_checked_at": now,
                "providers": {"meta": {**reading, "accounts": {"default": reading, "second": reading}}}})
            home.write(".agentkit/state/gc.json", {"started_at": now})
            argv = home.root / "argv-acme.json"
            term = Terminal(home, "orch", "acme", "--model", "spark", "--workers", "spark", size=(120, 40))
            hooks = ready(home, argv, term)
            payload = refusal(now + 3600)
            fire(home, hooks, {"hook_event_name": "SessionStart", "session_id": payload["session_id"]})
            argv.unlink()
            fire(home, hooks, {**payload, "hook_event_name": "UserPromptSubmit", "prompt": "go"})
            fire(home, hooks, payload)
            ready(home, argv, term)
            lines_file = home.root / "acme.typed.lines"
            watch_state = home.path / ".agentkit/state/watch.json"
            log, deadline = home.path / ".agentkit/tmp/watch.log", time.monotonic() + 60
            while True:
                lines = [json.loads(r) for r in lines_file.read_text().splitlines() if r] if lines_file.exists() else []
                try:
                    tick = json.loads(watch_state.read_text()).get("tick") or {}
                except (OSError, ValueError):
                    tick = {}
                if lines and tick.get("ended_at"):
                    break
                self.assertLess(time.monotonic(), deadline,
                                log.read_text(errors="replace") if log.exists() else "no watch.log")
                time.sleep(0.1)
            launches = [json.loads(r) for r in (home.root / "argv-acme.json.launches").read_text().splitlines()]
            self.assertEqual(len(launches), 2, launches)
            self.assertEqual(launches[1], {"account": "second", "xdg": str(home.path / ".muse-second")})
            self.assertEqual(json.loads((home.path / ".agentkit/state/session-acme.json").read_text()).get("account"),
                             "second")
            done = home.ak("usage", "--json")
            self.assertEqual(done.code, 0, done.out + done.err)
            accounts = json.loads(done.out)["providers"]["meta"]["accounts"]
            self.assertEqual({k: bool(v.get("exhausted")) for k, v in accounts.items()},
                             {"default": True, "second": False})
            self.assertEqual(lines, [ACCOUNT_LINE])

    def test_a_first_prompt_harness_moved_by_its_look_asks_nothing_and_starts_no_tick(self):
        seat = self.ready_seat()
        (self.home.path / ".claude-second").mkdir()
        (self.home.path / ".claude-second/projects").symlink_to(self.home.path / ".claude/projects")
        lock = self.home.path / ".agentkit/state/watch.tick.lock"
        watch_state = self.home.path / ".agentkit/state/watch.json"
        asks = self.home.path / ".agentkit/state/seat-pass"
        self.assertEqual((lock.exists(), watch_state.exists()), (False, False))
        self.fire("StopFailure", {"error": "rate_limit", "last_assistant_message": LIMIT}, pane=seat)
        launches = self.fake.calls("interactive")
        self.assertEqual(len(launches), 1, launches)
        self.assertEqual((launches[0]["env"].get("AGENTKIT_ACCOUNT"),
                          launches[0]["env"].get("AGENTKIT_FIRST_PROMPT")),
                         ("second", ACCOUNT_LINE))
        self.assertEqual((self.account(), self.parked(), seat.typed()),
                         ("second", {"default": True, "second": False}, ""))
        self.assertEqual(list(asks.iterdir()) if asks.exists() else [], [])
        self.assertEqual((lock.exists(), watch_state.exists()), (False, False))


if __name__ == "__main__":
    rerun_boxed()
    unittest.main()
