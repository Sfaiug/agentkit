"""An interrupted turn waiting to leave a removed login never falls back to a fresh launch."""

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_seat_account as seats
import test_subscription_removed_quiet as quiet
from agentkit import config, orch, watch
from agentkit.harness import claude

NAME, CONVERSATION = seats.NAME, seats.CONVERSATION


class RemovedLoginMoveRetry(unittest.TestCase):
    def _removed_seat(self, *, wait=None, history=False):
        case = quiet.RemovedSubscription("test_only_listed_login_is_spent")
        self.addCleanup(case.doCleanups)
        case.setUp()
        seat = case.seat
        case.default_used(30)
        seat.pane = "❯"
        if wait is not None:
            watch.seat_write(NAME, usage_wait=dict(wait))
        transcript = claude.transcript_path({"cwd": str(seat.root)}, CONVERSATION)
        if not history:
            transcript.unlink()
            self.assertFalse(orch.opened("claude", seat.root, CONVERSATION, "second"))
            self.assertFalse(orch.opened("claude", seat.root, CONVERSATION, "default"))
        return seat, transcript

    def test_interrupted_turn_waits_for_history_and_resumes_once_restored(self):
        for takes_line in (True, False):
            with self.subTest(takes_line=takes_line):
                wait = {"reason": "anthropic out of usage until 2026-12-18 00:00",
                        "since": 1_799_999_940, "continue": True}
                seat, transcript = self._removed_seat(wait=wait)
                before, pane = config.session_record(NAME), seat.pane
                with patch.object(orch, "takes_line", return_value=takes_line):
                    for _ in range(2):
                        seat.tick()
                        self.assertEqual((seat.commands, seat.typed, seat.pane), ([], [], pane))
                        self.assertEqual(config.session_record(NAME), before)
                        self.assertEqual(watch.seat_read(NAME)["usage_wait"], wait)
                        self.assertIsNone(watch.seat_read(NAME).get("midturn"))

                    transcript.write_text('{"message":"unfinished task"}\n')
                    seat.tick()
                    seat.tick()
                    self.assertEqual(len(seat.commands), 1)
                    cmd = seat.commands[0]
                    self.assertEqual(cmd[cmd.index("--resume") + 1], CONVERSATION)
                    self.assertNotIn("--session-id", cmd)
                    self.assertEqual(config.session_record(NAME)["account"], "default")
                    self.assertEqual(config.session_record(NAME)["home_account"], "default")
                    self.assertIsNone(watch.seat_read(NAME)["usage_wait"])
                    midturn = watch.seat_read(NAME)["midturn"]
                    self.assertEqual(midturn["line"], watch.ACCOUNT_LINE)
                    if takes_line:
                        self.assertEqual((cmd[-1], seat.typed), (watch.ACCOUNT_LINE, []))
                        self.assertTrue(midturn.get("launched"))
                    else:
                        self.assertNotIn(watch.ACCOUNT_LINE, cmd)
                        self.assertFalse(midturn.get("launched"))
                        watch.continue_turns(seat.cfg, seat.logs.append, accounts=True)
                        seat.tick()
                        self.assertEqual(len(seat.commands), 1)
                        self.assertEqual(seat.typed, [watch.ACCOUNT_LINE])
                        self.assertIsNone(watch.seat_read(NAME).get("midturn"))

    def test_unused_seat_without_interrupted_turn_still_opens_fresh_off_removed_login(self):
        for label, wait in (
            ("between-turns", None),
            ("idle-wait", {"reason": "waiting", "since": 1_799_999_940, "continue": False}),
        ):
            with self.subTest(case=label):
                seat, _ = self._removed_seat(wait=wait)
                seat.tick()
                self.assertEqual(len(seat.commands), 1)
                cmd = seat.commands[0]
                self.assertEqual(cmd[cmd.index("--session-id") + 1], CONVERSATION)
                self.assertEqual(config.session_record(NAME)["account"], "default")
                self.assertIsNone(watch.seat_read(NAME).get("usage_wait"))

    def test_still_listed_and_manual_moves_preserve_existing_choice(self):
        wait = {"reason": "waiting", "since": 1_799_999_940, "continue": True}
        seat, _ = self._removed_seat(wait=wait)
        seat.cfg["providers"]["anthropic"]["accounts"] = ["default", "second"]
        config.save(seat.cfg)
        seat.meters(30, 100)
        seat.tick()
        self.assertEqual(len(seat.commands), 1)
        self.assertEqual(seat.commands[0][seat.commands[0].index("--session-id") + 1], CONVERSATION)
        self.assertEqual(config.session_record(NAME)["account"], "default")
        self.assertIsNone(watch.seat_read(NAME)["usage_wait"])

        seat, _ = self._removed_seat(wait=wait)
        self.assertEqual(
            orch.resume(seat.cfg, NAME, log=seat.logs.append, hand_over=False,
                        account="default", continuing=True),
            "fresh")
        self.assertEqual(len(seat.commands), 1)
        self.assertEqual(seat.commands[0][seat.commands[0].index("--session-id") + 1], CONVERSATION)
        self.assertEqual(config.session_record(NAME)["account"], "default")

    def test_pre_still_reopen_errors_preserve_removed_login_wait_and_resume_once_cleared(self):
        for exc in (config.Error("store unavailable"), OSError("disk full")):
            with self.subTest(error=type(exc).__name__):
                wait = {"since": 1_799_999_980, "reason": "usage", "continue": True,
                        "until": 1_800_000_120}
                seat, _ = self._removed_seat(wait=wait, history=True)
                watch.seat_write(NAME, state="at_prompt", usage_wait=dict(wait))
                with patch.object(orch, "command", side_effect=exc):
                    seat.tick()
                self.assertEqual(watch.seat_read(NAME)["usage_wait"], wait)
                self.assertEqual(seat.commands, [])
                self.assertEqual(config.session_record(NAME)["account"], "second")
                self.assertTrue(any(f"anthropic account reopen failed: {exc}" in line
                                    for line in seat.logs))

                seat.tick()
                seat.tick()
                self.assertEqual(len(seat.commands), 1)
                cmd = seat.commands[0]
                self.assertEqual(cmd[cmd.index("--resume") + 1], CONVERSATION)
                self.assertEqual(config.session_record(NAME)["account"], "default")
                self.assertEqual(config.session_record(NAME)["home_account"], "default")
                self.assertIsNone(watch.seat_read(NAME).get("usage_wait"))

    def test_pre_still_reopen_error_keeps_newer_wait_written_during_preparation(self):
        wait = {"since": 1_799_999_980, "reason": "usage", "continue": True,
                "until": 1_800_000_120}
        newer = {"since": 1_799_999_995, "reason": "newer usage wait", "continue": True,
                 "until": 1_800_000_300}
        seat, _ = self._removed_seat(wait=wait, history=True)
        watch.seat_write(NAME, state="at_prompt", usage_wait=dict(wait))

        def fail(*_args, **_kwargs):
            watch.seat_write(NAME, usage_wait=dict(newer))
            raise config.Error("store unavailable")

        with patch.object(orch, "command", side_effect=fail):
            seat.tick()
        self.assertEqual(watch.seat_read(NAME)["usage_wait"], newer)
        self.assertEqual(seat.commands, [])
        self.assertTrue(any("anthropic account reopen failed: store unavailable" in line
                            for line in seat.logs))

        seat.tick()
        seat.tick()
        self.assertEqual(len(seat.commands), 1)
        self.assertEqual(seat.commands[0][seat.commands[0].index("--resume") + 1], CONVERSATION)
        self.assertEqual(config.session_record(NAME)["account"], "default")
        self.assertIsNone(watch.seat_read(NAME).get("usage_wait"))

    def test_refused_respawn_after_still_records_ordinary_reopen_error(self):
        wait = {"since": 1_799_999_980, "reason": "usage", "continue": True,
                "until": 1_800_000_120}
        seat, _ = self._removed_seat(wait=wait, history=True)
        watch.seat_write(NAME, state="at_prompt", usage_wait=dict(wait))

        def refused_tmux(*args, **kwargs):
            if "respawn-pane" in args:
                return 1, "respawn refused"
            return seat.tmux(*args, **kwargs)

        with patch.object(orch, "tmux_out", side_effect=refused_tmux), \
                patch.object(watch, "nothing_to_lose", wraps=watch.nothing_to_lose) as checked:
            seat.tick()
        self.assertTrue(checked.called)
        self.assertEqual(seat.commands, [])
        expected = f"anthropic account reopen failed: cannot resume the session {NAME}: respawn refused"
        self.assertEqual(watch.seat_read(NAME)["usage_wait"],
                         {"since": wait["since"], "continue": True, "reason": expected})
        self.assertTrue(any(expected in line for line in seat.logs))

    def test_listed_login_reopen_error_before_still_keeps_ordinary_error_wait(self):
        wait = {"since": 1_799_999_980, "reason": "usage", "continue": True,
                "until": 1_800_000_120}
        seat, _ = self._removed_seat(wait=wait, history=True)
        watch.seat_write(NAME, state="at_prompt", usage_wait=dict(wait))
        seat.cfg["providers"]["anthropic"]["accounts"] = ["default", "second"]
        config.save(seat.cfg)
        seat.meters(30, 100)
        with patch.object(orch, "command", side_effect=config.Error("store unavailable")):
            seat.tick()
        expected = "anthropic account reopen failed: store unavailable"
        self.assertEqual(watch.seat_read(NAME)["usage_wait"],
                         {"since": wait["since"], "continue": True, "reason": expected})
        self.assertEqual(seat.commands, [])
        self.assertTrue(any(expected in line for line in seat.logs))


if __name__ == "__main__":
    unittest.main()
