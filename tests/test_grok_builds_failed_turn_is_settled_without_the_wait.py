"""A Grok Build seat's failed turn is settled without waiting out `RECORD_WAIT`.

Grok Build 1.0.92 hands its `StopFailure` hook `Turn failed: ` before the API error in
`last_assistant_message`, while its `updates.jsonl` holds the API error alone (`agent_result` /
`error.data`).  `grokbuild.error_words` returns what its hook says of that error, so
`watch.hook_look`'s equality check agrees at once when the record holds that turn's error, and
still waits out `RECORD_WAIT` when the record holds another error.

The fixture is `test_seat_account`'s: temporary HOME, fake tmux and usage readings, injected
clock (`fixtures/clock.py`), offline.
"""

import json
import os
from pathlib import Path
import select
import subprocess
import sys
import unittest
from unittest.mock import patch
from urllib.parse import quote

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

import test_key_grok_builds_refused_turn_is_read_from_its_record as grok_record
import test_seat_account as seats
from agentkit import config, orch, watch
from fixtures.clock import Clock

NAME = seats.NAME
SESSION = grok_record.SESSION
REFUSAL = grok_record.REFUSAL_402
OTHER = ("API error (status 402 Payment Required): usage_limit_reached: "
         "You have run out of credits for this week. Usage resets at 2026-11-20T00:00:00Z.")
STOP_FAILURE = {
    "hook_event_name": "StopFailure",
    "error": "rate_limit",
    "error_details": REFUSAL,
    "last_assistant_message": f"Turn failed: {REFUSAL}",
}
READ = watch.recorded_error     # the harness's own record, which SeatAccount stands in for


class WaitClock(Clock):
    """`time` as watch.py sees it: `monotonic` moves only on `watch`'s own `sleep`s."""

    def __init__(self):
        self.elapsed = 0.0
        super().__init__(self._sleep)

    def monotonic(self):
        return self.elapsed

    def _sleep(self, seconds):
        self.elapsed += seconds


class GrokBuildsFailedTurnIsSettledWithoutTheWait(unittest.TestCase):
    meters, type_into = seats.SeatAccount.meters, seats.SeatAccount.type_into

    def setUp(self):
        seats.SeatAccount.setUp(self)
        os.environ.pop("GROK_HOME", None)
        config_text = (REPO / "config.default.toml").read_text().replace(
            "[providers.xai]", '[providers.xai]\naccounts = ["default", "second"]')
        (config.HOME / "config.toml").write_text(config_text)
        self.cfg = config.load()
        reading = {"provider": "xai", "meters": [], "none": True, "none_reason": "no meter",
                   "resets": 0}
        (config.STATE / "usage.json").write_text(json.dumps({
            "fetched_at": self.now, "reset_checked_at": self.now,
            "providers": {"xai": {**reading,
                                  "accounts": {"default": dict(reading),
                                               "second": dict(reading)}}}}))
        config.save_session(self.cfg, NAME, "grok", ["grok"], {
            "cwd": str(self.root), "repo": str(self.root), "created": self.now - 60,
            "conversation": SESSION, "id_source": orch.LAUNCHER, "account": "default",
            "session_title": NAME})
        self.pane = (REPO / "tests/fixtures/grok-prompt-pane.txt").read_text(encoding="utf-8")
        self.stack.enter_context(patch.object(watch, "recorded_error", READ))

    def tmux(self, *args, **kwargs):
        if args[0] == "display-message" and args[-1].startswith("#{socket_path}"):
            return 0, f"/tmp/acme-socket\t{NAME}"     # the hook runs in the seat's own pane
        return seats.SeatAccount.tmux(self, *args, **kwargs)

    def write_updates(self, rows):
        path = (self.root / ".grok/sessions" / quote(str(self.root), safe="")
                / SESSION / "updates.jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def hear(self, *payloads):
        """Run `hooks/seat-state.sh` on each payload as Grok Build hands it, waiting for any
        forked look process to exit before returning."""
        env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}
        env["AGENTKIT_SESSION"] = NAME
        for payload in payloads:
            end, held = os.pipe()
            try:
                proc = subprocess.run(
                    ["bash", str(REPO / "hooks/seat-state.sh")],
                    input=json.dumps(payload), capture_output=True, text=True,
                    env=env, pass_fds=(held,))
            finally:
                os.close(held)
            with os.fdopen(end, "rb", buffering=0) as pipe:
                while select.select([pipe], [], [], 30)[0] and pipe.read(4096):
                    pass
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def run_look(self, rows, payload=STOP_FAILURE):
        """Write `rows` to the seat's `updates.jsonl`, hear the prompt and `payload`
        through `hooks/seat-state.sh`, then run `watch.hook_look` under an injected clock."""
        self.write_updates(rows)
        self.hear({"hook_event_name": "UserPromptSubmit", "prompt": "say hi"}, payload)
        fact = watch.hook_facts(NAME)
        self.assertEqual(fact.get("event"), "StopFailure")
        self.assertTrue(fact.get("text"))
        os.environ.update(TMUX="/tmp/acme-socket,1,0", TMUX_PANE="%1")
        clock = WaitClock()
        with patch.object(watch, "time", clock):
            watch.hook_look(NAME, records=[])
        return clock

    def test_matching_record_settles_at_once_without_moving_the_wait_clock(self):
        clock = self.run_look(grok_record.refused_rows(REFUSAL))
        self.assertEqual(clock.elapsed, 0.0)
        self.assertEqual(config.session_records()[NAME]["account"], "second")
        self.assertEqual(len(self.commands), 1)
        self.assertIn("AGENTKIT_ACCOUNT=second", self.commands[0])
        accounts = json.loads((config.STATE / "usage.json").read_text())["providers"]["xai"][
            "accounts"]
        self.assertGreater(accounts["default"].get("exhausted_until", 0), self.now, accounts)
        self.assertFalse(accounts["second"].get("exhausted_until"), accounts)

    def test_matching_record_with_running_subagent_settles_at_once(self):
        payload = {**STOP_FAILURE, "backgroundTasks": [
            {"id": "job", "type": "subagent", "status": "running"}]}
        clock = self.run_look(grok_record.refused_rows(REFUSAL), payload)
        self.assertEqual(clock.elapsed, 0.0)
        self.assertEqual(config.session_records()[NAME]["account"], "second")
        self.assertEqual(len(self.commands), 1)
        self.assertIn("AGENTKIT_ACCOUNT=second", self.commands[0])

    def test_record_ending_on_another_error_waits_out_record_wait(self):
        clock = self.run_look(grok_record.refused_rows(OTHER))
        self.assertGreaterEqual(clock.elapsed, watch.RECORD_WAIT)


if __name__ == "__main__":
    unittest.main()
