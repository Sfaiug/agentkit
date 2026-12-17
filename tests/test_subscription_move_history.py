"""A live automatic move off a removed login never turns a conversation into a fresh launch."""

import os
import shutil
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_seat_account as base
from agentkit import config, orch, watch
from agentkit.guard import commands
from agentkit.harness import claude, grokbuild

NAME, CONVERSATION = base.NAME, base.CONVERSATION
WAIT = {"reason": "waiting", "since": 1_799_999_900, "continue": True}
HARNESSES = (("claude", "opus", "anthropic"), ("grokbuild", "grok", "xai"))


class RemovedLoginMoveHistory(unittest.TestCase):
    type_into, meters = base.SeatAccount.type_into, base.SeatAccount.meters

    def setUp(self):
        base.SeatAccount.setUp(self)
        os.environ.pop("GROK_HOME", None)
        self.keys_off = self.frozen = self.fail_freeze = self.fail_respawn = False

    def tmux(self, *args, **kwargs):
        for cmd in commands(args):
            if cmd[:2] == ["select-pane", "-d"]:
                if self.fail_freeze:
                    return 1, "freeze failed"
                self.keys_off = self.frozen = True
            elif cmd[:2] == ["select-pane", "-e"]:
                self.keys_off = False
            elif cmd[:2] == ["set-option", "-pu"] and cmd[-1] == orch.FROZEN_OPTION:
                self.frozen = False
            elif cmd[:2] == ["show-options", "-pv"] and not self.frozen:
                return 1, f"invalid option: {orch.FROZEN_OPTION}"
            elif cmd[:1] == ["respawn-pane"] and self.fail_respawn:
                return 1, "respawn failed"
        return base.SeatAccount.tmux(self, *args, **kwargs)

    def _entry(self, harness, login, cwd=None):
        where = self.root if cwd is None else cwd
        return (claude.transcript_path({"cwd": str(where), "account": login}, CONVERSATION)
                if harness == "claude" else grokbuild.session_dir(where, CONVERSATION, login))

    def _put(self, harness, login, present=True, cwd=None):
        path = self._entry(harness, login, cwd)
        if not present:
            path.unlink(missing_ok=True) if harness == "claude" else shutil.rmtree(path, ignore_errors=True)
        elif harness == "claude":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('{"message":"kept"}\n')
        else:
            path.mkdir(parents=True, exist_ok=True)
            (path / "events.jsonl").write_text('{"type":"turn_started"}\n')

    def prepare(self, harness, model, provider, *, source="pro", listed=("second",),
                separate=False, history=(), exited=False, cwd=None):
        for d in (".claude", ".claude-pro", ".claude-second", ".grok", ".grok-pro", ".grok-second"):
            shutil.rmtree(self.root / d, ignore_errors=True)
        self.commands.clear()
        self.keys_off = self.frozen = self.fail_freeze = self.fail_respawn = False
        self.seat["exited"] = exited
        prov = self.cfg["providers"].setdefault(provider, {"mode": "subscription"})
        prov.pop("accounts", None) if listed is None else prov.update(accounts=list(listed))
        config.save(self.cfg)
        where = self.root if cwd is None else cwd
        config.save_session(self.cfg, NAME, model, [model], {
            "cwd": str(where), "repo": str(self.root), "created": self.now - 60,
            "conversation": CONVERSATION, "id_source": orch.LAUNCHER,
            "account": source, "home_account": source, "session_title": NAME})
        watch.seat_write(NAME, usage_wait=dict(WAIT))
        if separate:
            prefix, sub = (".claude", "projects") if harness == "claude" else (".grok", "sessions")
            for login in (source, "second", "default"):
                (self.root / (prefix if login == "default" else f"{prefix}-{login}") / sub).mkdir(
                    parents=True, exist_ok=True)
        for login in history:
            self._put(harness, login, True, cwd=where)

    def _move(self, target="second", still=lambda _pane: True, model=None, continuing=False):
        return orch.resume(self.cfg, NAME, log=self.logs.append, hand_over=False,
                           account=target, model=model, still=still, continuing=continuing)

    def _in_rulebook(self, hook):
        real_write = orch.write_rulebook
        return patch.object(orch, "write_rulebook",
                            side_effect=lambda *a, **kw: (hook(), real_write(*a, **kw))[1])

    def _assert_kept(self, source="pro"):
        self.assertEqual((self.commands, self.keys_off), ([], False))
        self.assertEqual(config.session_records()[NAME]["account"], source)
        self.assertEqual(watch.seat_read(NAME)["usage_wait"], WAIT)

    def _assert_launch(self, flag, target="second"):
        self.assertEqual(len(self.commands), 1)
        cmd = self.commands[0]
        self.assertEqual(cmd[cmd.index(flag) + 1], CONVERSATION)
        self.assertEqual(config.session_records()[NAME]["account"], target)
        self.assertIsNone(watch.seat_read(NAME)["usage_wait"])

    def test_shared_store_resumes_and_removal_at_either_timing_keeps_seat(self):
        for harness, model, provider in HARNESSES:
            with self.subTest(harness=harness, case="shared-resumes"):
                self.prepare(harness, model, provider, history=("default",))
                self.assertEqual(self._move(), "resumed")
                self._assert_launch("--resume")
            with self.subTest(harness=harness, case="removed-in-write-rulebook"):
                self.prepare(harness, model, provider, history=("default",))
                with self._in_rulebook(lambda: self._put(harness, "default", False)):
                    with self.assertRaises(orch.Kept):
                        self._move()
                self._assert_kept()
            with self.subTest(harness=harness, case="removed-in-still"):
                self.prepare(harness, model, provider, history=("default",))
                with self.assertRaises(orch.Kept):
                    self._move(still=lambda _p: (self._put(harness, "default", False), True)[1])
                self._assert_kept()

    def test_untouched_seat_opens_fresh_unless_history_appears(self):
        for harness, model, provider in HARNESSES:
            with self.subTest(harness=harness, case="untouched-fresh"):
                self.prepare(harness, model, provider)
                self.assertEqual(self._move(), "fresh")
                self._assert_launch("--session-id")
            with self.subTest(harness=harness, case="continuing-without-history-kept"):
                self.prepare(harness, model, provider)
                with self.assertRaises(orch.Kept):
                    self._move(continuing=True)
                self._assert_kept()
            with self.subTest(harness=harness, case="source-appears-during-prep"):
                self.prepare(harness, model, provider, separate=True)
                with self._in_rulebook(lambda: self._put(harness, "pro", True)):
                    with self.assertRaises(orch.Kept):
                        self._move()
                self._assert_kept()
            with self.subTest(harness=harness, case="dest-appears-in-still"):
                self.prepare(harness, model, provider, separate=True)
                with self.assertRaises(orch.Kept):
                    self._move(still=lambda _p: (self._put(harness, "second", True), True)[1])
                self._assert_kept()

    def test_separate_stores_require_destination_history(self):
        for harness, model, provider in HARNESSES:
            with self.subTest(harness=harness, case="source-only-rejected"):
                self.prepare(harness, model, provider, separate=True, history=("pro",))
                with self.assertRaises(orch.Kept):
                    self._move()
                self._assert_kept()
            with self.subTest(harness=harness, case="destination-only-resumes"):
                self.prepare(harness, model, provider, separate=True, history=("second",))
                self.assertEqual(self._move(), "resumed")
                self._assert_launch("--resume")
            with self.subTest(harness=harness, case="destination-only-removed-in-still"):
                self.prepare(harness, model, provider, separate=True, history=("second",))
                with self.assertRaises(orch.Kept):
                    self._move(still=lambda _p: (self._put(harness, "second", False), True)[1])
                self._assert_kept()

    def test_absent_accounts_and_deleted_recorded_cwd_are_guarded(self):
        self.prepare("claude", "opus", "anthropic", listed=None, separate=True, history=("pro",))
        with self.assertRaises(orch.Kept):
            self._move(target="default")
        self._assert_kept()

        gone = self.root / "gone-worktree"
        self.prepare("claude", "opus", "anthropic", separate=True, history=("pro",), cwd=gone)
        with self.assertRaises(orch.Kept):
            self._move()
        self._assert_kept()

    def test_opened_errors_inconsistent_answers_and_false_still_keep_seat(self):
        for fail_at in (1, 2, 3, 4):
            with self.subTest(opened_error_at=fail_at):
                self.prepare("claude", "opus", "anthropic", history=("default",))
                real_opened, calls = orch.opened, [0]

                def flaky(*args, **kwargs):
                    calls[0] += 1
                    if calls[0] == fail_at:
                        raise OSError("store unreadable")
                    return real_opened(*args, **kwargs)

                with patch.object(orch, "opened", side_effect=flaky):
                    with self.assertRaises(orch.Kept):
                        self._move()
                self._assert_kept()

        self.prepare("claude", "opus", "anthropic")
        with patch.object(orch, "resume_command", return_value=(["true"], None, True)):
            with self.assertRaises(orch.Kept):
                self._move()
        self._assert_kept()

        self.prepare("claude", "opus", "anthropic", history=("default",))
        seen, real_opened = [], orch.opened
        with patch.object(orch, "opened",
                          side_effect=lambda *a, **kw: (seen.append(a[-1]), real_opened(*a, **kw))[1]):
            with self.assertRaises(orch.Kept):
                self._move(still=lambda _p: False)
        self.assertEqual(seen, ["pro", "second", "second"])
        self._assert_kept()

    def test_unrelated_failures_and_unguarded_moves_are_preserved(self):
        for label, fault in (
            ("freeze", lambda: setattr(self, "fail_freeze", True)),
            ("respawn", lambda: setattr(self, "fail_respawn", True)),
            ("settings", lambda: (self.root / ".claude/settings.json").write_text("not json")),
        ):
            with self.subTest(failure=label):
                self.prepare("claude", "opus", "anthropic", history=("default",))
                fault()
                with self.assertRaises(config.Error) as ctx:
                    self._move()
                self.assertNotIsInstance(ctx.exception, orch.Kept)

        self.cfg["providers"]["brine"] = {"mode": "subscription", "accounts": ["second"]}
        self.cfg["models"]["anvil"] = {**self.cfg["models"]["opus"], "provider": "brine"}
        self.cfg["models"]["alt"] = {**self.cfg["models"]["grok"], "provider": "anthropic"}
        for label, listed, exited, still, model in (
            ("ordinary", ("second",), False, None, None),
            ("exited", ("second",), True, lambda _p: True, None),
            ("still-listed", ("pro", "second"), False, lambda _p: True, None),
            ("different-provider", ("second",), False, lambda _p: True, "anvil"),
            ("different-harness", ("second",), False, lambda _p: True, "alt"),
        ):
            with self.subTest(preserved=label):
                self.prepare("claude", "opus", "anthropic", listed=listed,
                             separate=True, history=("pro",), exited=exited)
                self.assertEqual(self._move(still=still, model=model, continuing=True), "fresh")
                self._assert_launch("--session-id")


if __name__ == "__main__":
    unittest.main()
