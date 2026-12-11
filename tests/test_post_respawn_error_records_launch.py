"""A tmux error after `respawn-pane` in the same command list still records the new harness.

`_start_harness` sends `respawn-pane` and its post-respawn option resets in one tmux command list
so a failed respawn keeps the old `@ak_input_tty` and a succeeded respawn clears it before a new
wrapper publishes.  If `respawn-pane` succeeds and a later command in that list fails, the pane is
already running the new harness: `_start_harness` must still thaw the pane, mark seats moved, keep
the launch file for the pane's shell, and notify `started` before raising.
"""

import json
import re
import sys
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.hookdrive import conversation
from fixtures.sandbox import Sandbox
from agentkit import config, live_sync, orch
from agentkit.guard import commands


class PostRespawnCommandError(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(orch, "user_manager", return_value=False))
        self.calls = []
        self.frozen = False
        self.thawed = False
        self.fail_at = None

    def tmux(self, *args, **_kw):
        self.calls.append(args)
        out = []
        for cmd in commands(args):
            if cmd[:2] == ["set-option", "-p"] and orch.FROZEN_OPTION in cmd:
                self.frozen = True
            elif cmd[:2] == ["select-pane", "-e"]:
                self.thawed = True
            elif cmd[:2] == ["show-options", "-pv"] and cmd[-1] == orch.FROZEN_OPTION:
                if self.fail_at == "show-options":
                    return 1, f"invalid option: {orch.FROZEN_OPTION}"
                out.append("1")
            elif cmd[0] == "respawn-pane":
                if self.fail_at == "respawn-pane":
                    return 1, "can't find pane: %7"
            elif cmd[0] == "display-message" and "-p" in cmd:
                out.append(cmd[-1])
            elif cmd[:2] == ["set-option", "-pu"] and cmd[-1] == orch.INPUT_TTY_OPTION:
                if self.fail_at == "set-option":
                    out.append("no such pane: %999999")
                    return 1, "\n".join(out)
        return 0, "\n".join(out)

    def run_start(self, fail_at):
        self.calls, self.frozen, self.thawed, self.fail_at = [], False, False, fail_at
        started, moved, launch_paths = [], [], []
        real_seat_command = orch.seat_command

        def capture_command(*args, **kwargs):
            command, launch = real_seat_command(*args, **kwargs)
            launch_paths.append(launch)
            return command, launch

        with patch.object(orch, "tmux_out", side_effect=self.tmux), \
                patch.object(orch, "seat_command", side_effect=capture_command), \
                patch.object(live_sync, "touch_seats_moved", side_effect=lambda: moved.append(True)):
            with self.assertRaises(config.Error) as raised:
                orch._start_harness(
                    "acme", "opus", self.root, ["true"],
                    {"name": "acme", "pane": "%7", "legacy": False},
                    started=lambda: started.append(True),
                    still=lambda _pane: True,
                )
        return raised.exception, started, moved, launch_paths[0]

    def test_post_respawn_error_notifies_started_marks_moved_thaws_and_keeps_launch(self):
        exc, started, moved, launch = self.run_start("set-option")
        self.assertEqual(started, [True])
        self.assertEqual(moved, [True])
        self.assertTrue(self.thawed)
        self.assertTrue(launch.exists())
        self.assertIn("no such pane: %999999", str(exc))
        self.assertIsNone(re.search(r"ak-respawned-[0-9a-f]{32}", str(exc)))

    def test_pre_respawn_or_respawn_error_keeps_old_pane_and_unlinks_launch(self):
        for fail_at in ("show-options", "respawn-pane"):
            with self.subTest(fail_at=fail_at):
                _exc, started, moved, launch = self.run_start(fail_at)
                self.assertEqual(started, [])
                self.assertEqual(moved, [])
                self.assertTrue(self.thawed)
                self.assertFalse(launch.exists())


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class RealTmuxPostRespawnError(unittest.TestCase):
    def test_account_move_records_new_account_when_post_respawn_command_fails(self):
        now = time.time()
        with Home() as home:
            akconfig.write(home, {"acme-one": "claude"},
                           providers={"anthropic": {"accounts": ["default", "second"]}})
            claude = fakeadapter.install(home, claude="pass")["claude"]
            (home.path / ".claude/projects").mkdir(parents=True)
            second = home.path / ".claude-second"
            second.mkdir()
            (second / "projects").symlink_to(home.path / ".claude/projects")
            cid = str(uuid.uuid4())
            seat = Seat(home, "acme", model="acme-one", record={
                "conversation": cid, "account": "default", "home_account": "default"})
            path = conversation(home, seat)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('{"type":"user","message":{"role":"user","content":"go"}}\n')
            home.write(".agentkit/state/seat-acme.json", {"session": "acme", "usage_wait": {
                "reason": "anthropic out of usage", "since": now - 600,
                "until": now + 3 * 86400, "continue": True}})

            def reading(used):
                return {"provider": "anthropic", "resets": 0, "meters": [
                    {"window_secs": 604800, "resets_at": now + 3 * 86400,
                     "name": "weekly_all", "used": used}]}

            accounts = {"default": reading(100), "second": reading(20)}
            home.write(".agentkit/state/usage.json", {
                "fetched_at": now, "reset_checked_at": now,
                "providers": {"anthropic": {**accounts["default"], "accounts": accounts}}})

            pane_var = lambda fmt: home.tmux("display-message", "-p", "-t", seat.pane, fmt).out.strip()
            before = pane_var("#{pane_pid}")
            tmux = home.bin / "tmux"
            head, tail = tmux.read_text().rsplit("\nexec ", 1)
            inject = '''
case " $* " in
    *" respawn-pane "*)
        original=$#
        phase=
        for arg; do
            if [ "$phase" = replace ]; then
                arg=%999999
                phase=done
            elif [ "$phase" = target ] && [ "$arg" = -t ]; then
                phase=replace
            elif [ "$phase" = respawn ] && [ "$arg" = set-option ]; then
                phase=target
            elif [ "$arg" = respawn-pane ]; then
                phase=respawn
            fi
            set -- "$@" "$arg"
        done
        shift "$original"
        ;;
esac
'''
            tmux.write_text(head + "\n" + inject + "exec " + tail)
            done = home.tick()
            self.assertEqual(done.code, 0, done.out + done.err)
            after = pane_var("#{pane_pid}")
            self.assertTrue(before.isdigit() and after.isdigit(), (before, after, done.out))
            self.assertNotEqual(before, after, done.out)
            self.assertEqual(claude.calls("interactive")[0]["env"].get("AGENTKIT_ACCOUNT"), "second")
            record = json.loads((home.path / ".agentkit/state/session-acme.json").read_text())
            self.assertEqual(record["account"], "second", done.out)
            self.assertEqual(pane_var("#{pane_input_off}"), "0")
            self.assertIsNone(re.search(r"ak-respawned-[0-9a-f]{32}", done.out))


if __name__ == "__main__":
    unittest.main(verbosity=2)
