"""A seat keeps its conversation when its provider's next subscription takes over; offline."""

from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))
from agentkit import config, looker, notify, orch, statusbar, usage, watch
from fixtures import pane
from test_seat_error_record import ENDED, SUBSCRIPTION_REFUSAL, answer, api_error, prompt
from agentkit.harness import claude, codex, muse, opencode
from agentkit.usage import replenish
from agentkit.worker import auth_ok

NAME = "fix-api"
CONVERSATION = "d6fae368-678c-444e-8032-9c5c5338c84e"
READ = watch.recorded_error
# Refusals over the empty input field their harness keeps drawn: a move waits for one empty.
LIMIT = "Usage limit reached\n❯"
CODEX_LIMIT = "You've hit your usage limit\n›"
QUIET = "Error: unable to continue; the connection was lost"


class SeatAccount(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-seat-account-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        home = self.root / ".agentkit"
        for key in ("RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK"):
            self.stack.enter_context(patch.object(config, key, home / key.lower()))
        self.stack.enter_context(patch.object(config, "HOME", home))
        self.stack.enter_context(patch.object(config, "CODE", self.root / "code"))
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AK_", "AGENTKIT_"))
               and k not in ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "CODEX_HOME")}
        env.update(HOME=str(self.root), AK_RUN_DEPTH="0", AK_MAX_RUNS="0",
                   AK_RUN_ROLE="orchestrator", AGENTKIT_DISCORD_WEBHOOK="off",
                   AGENTKIT_TMUX_SOCKET="agentkit-test", AK_NOTIFY_SINK=str(self.root / "notices"))
        self.stack.enter_context(patch.dict(os.environ, env, clear=True))
        # every harness installed here, whatever PATH holds: a pick passes over one that is not
        self.stack.enter_context(patch.object(config, "harness_present", return_value=True))
        config.ensure_dirs()
        config_text = (REPO / "config.default.toml").read_text().replace(
            "[providers.anthropic]", '[providers.anthropic]\naccounts = ["default", "second"]')
        (config.HOME / "config.toml").write_text(config_text)
        self.cfg = config.load()
        self.now = 1_800_000_000
        self.stack.enter_context(patch.object(time, "time", side_effect=lambda: self.now))
        self.stack.enter_context(patch.object(watch.time, "sleep"))
        self.stack.enter_context(patch.object(watch, "boot_id", return_value="test-boot"))
        self.stack.enter_context(patch.object(watch, "poll_worker_token"))
        self.auth = self.stack.enter_context(patch.object(watch.worker, "auth_ok",
                                                         return_value=(True, "fake seat login")))
        self.replenish = self.stack.enter_context(patch.object(usage, "replenish",
                                                              return_value=(False, 0)))
        self.stack.enter_context(patch.object(usage, "_probe",
            side_effect=AssertionError("no real usage probes")))
        self.seat = {"name": NAME, "path": str(self.root), "created": self.now - 60,
                     "attached": False, "exited": False, "legacy": False}
        self.stack.enter_context(patch.object(orch, "sessions", return_value=[self.seat]))
        self.stack.enter_context(patch.object(orch, "listing", return_value=[self.seat]))
        self.stack.enter_context(patch.object(orch, "tmux_out", side_effect=self.tmux))
        self.stack.enter_context(patch.object(statusbar, "dress"))
        self.stack.enter_context(patch.object(watch, "pane_text", side_effect=lambda _: self.pane))
        # By default the pane holds the refusal and the transcript only makes it resumable.
        self.stack.enter_context(patch.object(watch, "recorded_error", return_value=None))
        self.pane = "❯"
        self.tty = self.root / "tty"    # the seat's terminal, last given keys an hour ago
        self.tty.write_text("")
        os.utime(self.tty, (self.now - 3600, self.now - 3600))
        self.stack.enter_context(patch.object(watch, "type_into", side_effect=self.type_into))
        self.commands, self.typed, self.logs = [], [], []
        config.save_session(self.cfg, NAME, "opus", ["opus", "astra"], {
            "cwd": str(self.root), "repo": str(self.root), "created": self.now - 60,
            "conversation": CONVERSATION, "id_source": orch.LAUNCHER, "account": "default",
            "session_title": NAME})
        transcript = claude.transcript_path({"cwd": str(self.root)}, CONVERSATION)
        transcript.parent.mkdir(parents=True)
        transcript.write_text('{"message":"unfinished task"}\n')
        config.plan_path(NAME).write_text("- [ ] Finish the endpoint\n")
        config.card_path(NAME).write_text('{"word":"working","episode":"keep-me"}\n')
        self.meters(100, 20)

    def meters(self, first, second, single=False):
        def reading(used, reset):
            return {"provider": "anthropic", "resets": 0, "meters": [usage._normalized({
                "name": "weekly_all", "used": used, "resets_at": reset,
                "window_secs": 604800}, self.now)]}
        first = reading(first, self.now + 86400)
        second = reading(second, self.now + 3600)
        anthropic = first if single else {**first, "accounts": {"default": first, "second": second}}
        providers = {"anthropic": anthropic, "openai": {"resets": 0, "meters": []}}
        (config.STATE / "usage.json").write_text(json.dumps({
            "fetched_at": self.now, "reset_checked_at": self.now, "providers": providers}))

    def tmux(self, *args, **kwargs):
        if "respawn-pane" in args:
            self.commands.append(shlex.split(pane.resolved(args)[-1]))
            self.pane = "❯"
        if args[0] == "display-message" and args[-1] == "#{pane_tty}":
            return 0, str(self.tty)
        if args[0] == "display-message" and args[-1] == "#{pane_id}":
            return 0, "%7"
        return 0, ""

    def type_into(self, session, text, log, stale=lambda _: False, **_kw):
        if stale(session["name"]):
            return False
        self.typed.append(text)
        return True

    def tick(self, dry=False):
        state = watch.load_state()
        watch.health(self.cfg, state, dry, self.logs.append)
        if not dry:
            watch.save_state(state)

    def refusal_tick(self):
        # a spent window is acted on when first seen (test_seat_spent_mid_turn); a stall's wait
        # later is what a bare rate limit needs
        self.tick()
        self.now += watch.STALL_WAIT
        self.tick()

    def cached(self, change):
        path = config.STATE / "usage.json"
        data = json.loads(path.read_text())
        change(data["providers"])
        path.write_text(json.dumps(data))

    def answer(self):
        return watch.session_state(NAME, session=self.seat, cfg=self.cfg, records=[])

    def test_a_followed_model_s_refusal_marks_its_current_provider_only(self):
        for provider in ("acme-old", "acme-new"):
            self.cfg["models"][provider] = dict(harness="opencode", provider=provider,
                                                model=f"{provider}/model", effort="high")
            self.cfg["providers"][provider] = {"mode": "payg"}
        config.save_session(self.cfg, NAME, "acme-old", ["acme-old"], {"launched": 1})
        watch.seat_write(NAME, state="at_prompt")
        self.pane = "answer\n> "
        providers = {provider: {"meters": []} for provider in ("acme-old", "acme-new")}
        with patch.object(opencode, "running", return_value=("acme-new/model", "high", 2)), \
                patch.object(watch, "live_state", return_value={"state": "at_prompt"}), \
                patch.object(watch, "follow_title", return_value=None), \
                patch.object(watch, "sync_title"), \
                patch.object(watch, "auth_expired_on", return_value=None), \
                patch.object(notify, "progress", return_value=False), \
                patch.object(watch, "done_unprompted", return_value=False), \
                patch.object(watch, "recorded_error", return_value=(
                    "Error: provider.free-limit 429 quota exhausted "
                    "try again at 2100-01-01T00:00:00+00:00")), \
                patch.object(usage, "collect", return_value=providers), \
                patch.object(orch, "resumable", return_value=False), \
                patch.object(orch, "find", return_value=self.seat), \
                patch.object(watch, "announce_state"):
            self.tick()
        cached = json.loads((config.STATE / "usage.json").read_text())["providers"]
        self.assertEqual(watch.seat_model(self.cfg, NAME), ("opencode", "acme-new"))
        self.assertEqual({provider for provider, reading in cached.items()
                          if reading.get("exhausted_until")}, {"acme-new"})
        self.assertTrue(watch.seat_read(NAME)["usage_wait"]["reason"].startswith(
            "acme-new out of usage until "))

    def test_spent_account_reopens_same_conversation_and_keeps_everything_owned(self):
        self.pane = LIMIT
        before = config.session_records()[NAME]
        plan = config.plan_path(NAME).read_bytes()
        card = config.card_path(NAME).read_bytes()
        self.tick()
        after = config.session_records()[NAME]
        self.assertEqual(after["account"], "second")
        for key in ("conversation", "orchestrator", "workers", "cwd", "repo", "created"):
            self.assertEqual(after[key], before[key])
        self.assertEqual(config.plan_path(NAME).read_bytes(), plan)
        self.assertEqual(config.card_path(NAME).read_bytes(), card)
        cmd = self.commands[0]
        self.assertIn("AGENTKIT_ACCOUNT=second", cmd)
        self.assertIn(str(REPO / "agentkit/harness/claude.py"), cmd)
        self.assertEqual(cmd[cmd.index("--resume") + 1], CONVERSATION)
        self.assertEqual((self.root / ".claude-second/projects").resolve(),
                         self.root / ".claude/projects")
        watch.continue_turns(self.cfg, self.logs.append, accounts=True)
        watch.continue_turns(self.cfg, self.logs.append, accounts=True)
        # it opened on the line, Claude Code taking a first prompt: nothing is typed
        self.assertEqual((self.typed, cmd[-1]), ([], watch.ACCOUNT_LINE))
        self.tick()
        self.assertEqual(len(self.commands), 1)

    def test_unusable_claude_subscription_moves_the_same_conversation_once(self):
        self.stack.enter_context(patch.object(watch, "recorded_error", READ))
        self.meters(20, 20)
        config.update_session(NAME, account="second", home_account="second")
        (self.root / ".claude-second").mkdir()
        (self.root / ".claude-second/projects").symlink_to(self.root / ".claude/projects")
        transcript = claude.transcript_path(config.session_record(NAME), CONVERSATION)
        entries = [prompt("Fix the API."), api_error(*ENDED)]
        transcript.write_text("".join(json.dumps(entry) + "\n" for entry in entries))

        for delay in (0, watch.STALL_WAIT):
            self.now += delay
            self.tick()
            watch.continue_turns(self.cfg, self.logs.append, accounts=True)
            self.assertEqual(self.typed, [])
            self.assertEqual(len(self.commands), 1)
        cmd = self.commands[0]
        self.assertIn("AGENTKIT_ACCOUNT=", cmd)
        self.assertEqual(cmd[cmd.index("--resume") + 1], CONVERSATION)
        self.assertEqual(cmd[-1], watch.ACCOUNT_LINE)
        record = config.session_record(NAME)
        self.assertEqual((record["account"], record["conversation"]), ("default", CONVERSATION))
        accounts = usage.collect(self.cfg)["anthropic"]["accounts"]
        self.assertTrue(accounts["second"]["exhausted"])
        self.assertEqual(accounts["second"]["meters"], [])      # the 80% it read as having left
        self.assertFalse(accounts["default"]["exhausted"])

    def test_a_second_login_that_ended_reads_as_spent_until_it_is_signed_in_again(self):
        config.update_session(NAME, account="second", home_account="second")
        (self.root / ".claude-second").mkdir()
        (self.root / ".claude-second/projects").symlink_to(self.root / ".claude/projects")
        ended, unanswered = {"second"}, set()
        self.auth.side_effect = lambda _harness, account=None, **_kw: (
            None if (account or "default") in unanswered else (account or "default") not in ended,
            "fake seat login")
        account = lambda: config.session_records()[NAME]["account"]
        self.pane = words = "● Login expired · Please run /login\n❯"
        for _ in range(2):      # the usual one is used up: a wait for it, no word to the ended one
            self.meters(100, 20)
            self.tick()
            self.now += watch.STALL_WAIT
        self.assertEqual((account(), self.commands, self.typed), ("second", [], []), self.logs)
        self.assertEqual(self.answer()["word"], "out of usage")
        for self.pane, silent in ((words, "default"), (words, "second"), ("❯", "second"), ("❯", None)):
            unanswered = {silent}       # a login that gives no answer, a screen cleared: it still waits
            for _ in range(2):
                self.meters(100, 20)
                self.tick()
                self.now += watch.STALL_WAIT
            self.assertEqual((account(), self.commands, self.typed), ("second", [], []), self.logs)
        for until in ({"guessed": True}, {"until": self.now - 1}):      # nor does a line go into it
            watch.seat_write(NAME, usage_wait={**watch.seat_read(NAME)["usage_wait"], **until})
            self.assertTrue(watch.usage_out(NAME))
        ended.clear()           # signed in again: it goes on there
        self.meters(100, 20)
        self.tick()
        self.assertEqual((account(), len(self.commands)), ("second", 1), self.logs)
        watch.seat_write(NAME, midturn=None)    # that turn began, and its login ended once more
        ended.add("second")
        self.pane = words
        self.meters(20, 20)
        watch.settle_account(self.cfg, self.seat, self.logs.append)     # at once, on the one with room
        self.assertEqual((account(), len(self.commands)), ("default", 2), self.logs)
        config.update_session(NAME, account="second")       # its screen cleared while it waited: the same
        watch.seat_write(NAME, midturn=None, usage_wait={
            "since": self.now, "continue": True, "signed_out": True, "reason": "", "until": self.now + 60})
        self.tick()
        self.assertEqual((account(), len(self.commands)), ("default", 3), self.logs)
        config.update_session(NAME, account="second")       # none could take it when it ended: it waits too
        watch.seat_write(NAME, midturn=None)
        self.pane, unanswered = words, {"default"}
        self.tick()
        self.assertTrue(watch.usage_out(NAME))
        self.assertEqual((account(), len(self.commands), self.typed), ("second", 3, []), self.logs)
        self.pane, unanswered = "❯", set()
        self.tick()
        self.assertEqual((account(), len(self.commands)), ("default", 4), self.logs)
        self.assertTrue(all(CONVERSATION in cmd for cmd in self.commands))

    def test_a_login_that_ended_holds_its_own_sessions_alone_until_another_takes_them(self):
        (self.root / ".claude-second").mkdir()
        (self.root / ".claude-second/projects").symlink_to(self.root / ".claude/projects")
        ended, silent = {"default"}, set()
        self.auth.side_effect = lambda _harness, account=None, **_kw: (
            None if (account or "default") in silent else (account or "default") not in ended, "fake seat login")
        at = lambda: (config.session_records()[NAME]["account"], len(self.commands), self.typed)
        self.meters(20, 20)
        self.pane = words = "● Login expired · Please run /login\n❯"
        watch.settle_account(self.cfg, self.seat, self.logs.append)     # the usual one is left as any other
        self.assertEqual(at(), ("second", 1, []), self.logs)
        # what the harness says of the usual one holds no seat on another
        watch.save_state({**watch.load_state(), "auth_out": {"claude": {"ok": False, "why": "", "at": self.now}}})
        watch.seat_write(NAME, midturn=None)
        self.tick()
        self.assertNotIn("login", self.answer()["reason"] + str(watch.load_state()["stalls"]))
        ended.add("second")
        self.pane = words
        for silent in (set(), {"second"}):      # none can take it: its owner is asked, till a yes
            self.tick()
            self.assertEqual(self.answer(), {"word": "needs you", "since": self.now,
                                             "reason": "claude login expired: open it and run /login"})
        ended, silent = set(), set()
        self.tick()
        self.assertEqual(at(), ("second", 2, []), self.logs)

    def test_a_sign_in_dialog_its_harness_draws_is_a_login_that_ended_and_no_question(self):
        os.environ["XDG_DATA_HOME"] = str(self.root / ".local/share")
        self.cfg["models"]["opus"]["harness"] = "muse"
        config.save(self.cfg)
        config.update_session(NAME, id_source=muse.SOURCE)
        folder = muse.sessions() / "2026/12/08" / CONVERSATION
        folder.mkdir(parents=True)
        (folder / "session.jsonl").touch()
        ended = {"default", "second"}
        self.auth.side_effect = lambda _harness, account=None, **_kw: (
            (account or "default") not in ended, "fake seat login")
        self.stack.enter_context(patch.object(orch, "command", side_effect=lambda *_a, **_kw: ["muse", "resume"]))
        self.stack.enter_context(patch.object(orch, "find", return_value=self.seat))
        self.stack.enter_context(patch.object(watch, "pane_unread", return_value=False))
        self.meters(20, 20)
        dialog = (REPO / "tests/fixtures/muse-auth-pane.txt").read_text()
        at = lambda: (config.session_records()[NAME]["account"], len(self.commands), self.typed)
        self.pane = dialog
        for _ in range(2):      # none is signed in: its owner is asked for that, not to pick a row
            self.tick()
            self.assertEqual(self.answer(), {"word": "needs you", "since": self.now,
                                             "reason": watch.login_reason("muse")})
        self.assertEqual(at(), ("default", 0, []), self.logs)
        ended.clear()           # signed in again, the dialog still drawn: it goes on
        self.tick()
        self.assertEqual(at(), ("default", 1, []), self.logs)
        watch.seat_write(NAME, midturn=None)
        ended.add("default")    # ended once more, with another signed in: it goes on there
        self.pane = dialog
        self.tick()
        self.assertEqual(at(), ("second", 2, []), self.logs)

    def test_a_quoted_subscription_refusal_never_moves_or_continues_the_seat(self):
        self.stack.enter_context(patch.object(watch, "recorded_error", READ))
        config.plan_path(NAME).unlink()    # open work would itself ask for a continuation
        self.meters(20, 20)
        transcript = claude.transcript_path(config.session_record(NAME), CONVERSATION)
        transcript.write_text(json.dumps(answer(SUBSCRIPTION_REFUSAL)) + "\n")
        self.pane = f"● The message reads\n  \x1b[38;5;153m{SUBSCRIPTION_REFUSAL}\x1b[39m\n❯"
        self.refusal_tick()
        transcript.unlink()
        self.meters(20, 20)
        self.assertIsNone(watch.recorded_error("claude", NAME))
        self.refusal_tick()
        self.assertEqual((self.commands, self.typed), ([], []))

    def test_all_accounts_spent_reads_out_of_usage_with_reset_pages_nothing_and_keeps_provider(
            self):
        # ak resumes it when the usage comes back: no question for him (owner, 14 Oct), and out of
        # usage, as nothing moves until then (owner, 20 Oct)
        self.meters(100, 100)
        self.tick()
        answer = self.answer()
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(self.now + 3600))
        self.assertEqual((answer["word"], answer["reason"]),
                         ("out of usage", f"anthropic out of usage until {when}"))
        with patch.object(notify, "terminal_notice"):
            notify.transition(NAME, seat=self.seat, answer=answer)
            self.now += notify.CARD_WAIT + 1
            notify.transition(NAME, seat=self.seat, answer=answer)
            notify.transition(NAME, seat=self.seat, answer=answer)
        self.assertEqual(len(list(notify.outbox().glob("*.json"))), 0)
        self.tick()
        self.assertEqual(self.answer(), answer)
        self.assertEqual(len([line for line in self.logs if "out of usage" in line]), 1)
        self.assertEqual(self.commands, [])
        self.assertEqual(config.session_records()[NAME]["orchestrator"], "opus")
        # Looking and new screen output cannot end the wait.
        self.pane = "❯"
        watch.live_state(self.seat, "claude", pane=self.pane, cfg=self.cfg)
        self.assertEqual(self.answer()["reason"], answer["reason"])
        self.meters(100, 0)
        self.tick()
        self.assertEqual(config.session_records()[NAME]["account"], "second")
        self.assertIsNone(watch.seat_read(NAME)["usage_wait"])

    def test_claude_account_launch_keeps_trust_hooks_and_the_selected_login(self):
        subprocess.run([str(REPO / "adapters/claude.sh"), "hooks"], check=True,
                       capture_output=True, env=os.environ)
        second = self.root / ".claude-second"
        second.mkdir()
        (second / ".claude.json").write_text('{"oauthAccount":{"accountUuid":"second"}}')
        (second / "settings.json").write_text('{"custom":"keep"}')
        settings = self.root / ".claude/settings.json"
        shared = json.loads(settings.read_text())
        shared.update(permissions={"allow": ["Read"]}, env={"ACME_MODE": "test"},
                      statusLine={"type": "command", "command": "acme-status"})
        settings.write_text(json.dumps(shared))
        for name in ("CLAUDE.md", "agents", "skills", "commands", "plugins"):
            source = self.root / ".claude" / name
            if name == "CLAUDE.md":
                source.write_text("Use the project conventions.\n")
            else:
                source.mkdir()
        fake = self.root / "fake-claude"
        fake.write_text('''#!/usr/bin/env python3
import json, os
from pathlib import Path
home = Path.home()
directory = os.environ.get("CLAUDE_CONFIG_DIR")
global_config = Path(directory) / ".claude.json" if directory else home / ".claude.json"
settings = Path(directory) if directory else home / ".claude"
print(json.dumps({"account": os.environ.get("AGENTKIT_ACCOUNT"), "directory": directory,
    "token": os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"),
    "global": json.loads(global_config.read_text()),
    "settings": json.loads((settings / "settings.json").read_text())}))
''')
        fake.chmod(0o755)
        for account in ("second", "default", None):
            cmd, *_ = orch.resume_command(self.cfg, "opus", CONVERSATION, self.root,
                                          seat=NAME, account=account)
            # Run all real trust/account preparation; replace only the compactor and TUI.
            at = cmd.index(str(REPO / "tools/idle-compact.py")) - 1
            proc = subprocess.run(cmd[:at] + [str(fake)], check=True, cwd=self.root,
                                  capture_output=True, text=True, env={**os.environ,
                                  "CLAUDE_CONFIG_DIR": "/wrong-account",
                                  "CLAUDE_CODE_OAUTH_TOKEN": "wrong-token"})
            result = json.loads(proc.stdout)
            self.assertEqual(result["directory"], str(second) if account == "second" else None)
            self.assertIsNone(result["token"])
            self.assertTrue(result["global"]["hasCompletedOnboarding"])
            self.assertTrue(result["global"]["projects"][str(self.root)]["hasTrustDialogAccepted"])
            hooks = result["settings"]["hooks"]
            for event in ("UserPromptSubmit", "Stop", "Notification"):
                self.assertIn("seat-state.sh", json.dumps(hooks[event]))
            self.assertIn("orchestrator-stop.sh", json.dumps(hooks["Stop"]))
            for key in ("env", "statusLine"):
                self.assertEqual(result["settings"][key], shared[key])
            self.assertEqual(result["settings"]["permissions"]["allow"], ["Read"])
            self.assertIs(result["global"]["hasSeenAutoDefaultNudge"], True)
            if account == "second":
                self.assertEqual(os.readlink(second / "settings.json"), str(settings))
                self.assertEqual(result["global"]["oauthAccount"]["accountUuid"], "second")
                for name in ("CLAUDE.md", "agents", "skills", "commands", "plugins"):
                    self.assertEqual((second / name).resolve(), self.root / ".claude" / name)
        shared["hooks"] = {"Stop": [{"hooks": [{"type": "command", "command": "new-hook"}]}]}
        settings.write_text(json.dumps(shared))
        with patch.dict(os.environ, {"AGENTKIT_ACCOUNT": "second"}):
            from agentkit.harness.claude import account_config
            account_config()
        self.assertEqual(json.loads((second / "settings.json").read_text())["hooks"], shared["hooks"])

    def test_invalid_claude_settings_leave_the_existing_pane_running(self):
        (self.root / ".claude/settings.json").write_text("not json")
        self.tick()
        self.assertEqual(self.commands, [])
        self.assertEqual(config.session_records()[NAME]["account"], "default")
        self.assertIn("account reopen failed", self.answer()["reason"])

    def test_failed_reopen_keeps_the_account_and_retries_with_the_conversation(self):
        with patch.object(orch, "tmux_out", return_value=(1, "fake launch failure")):
            self.tick()
        self.assertEqual(config.session_records()[NAME]["account"], "default")
        self.assertEqual(self.answer()["word"], "needs you")
        self.tick()
        self.assertEqual(config.session_records()[NAME]["account"], "second")
        self.assertIn(CONVERSATION, self.commands[0])

    def test_account_with_room_is_left_alone_even_when_another_has_more(self):
        self.meters(40, 0)
        before = config.session_records()[NAME]
        self.tick()
        self.assertEqual(self.commands, [])
        self.assertEqual(self.typed, [])
        self.assertEqual(config.session_records()[NAME], before)

    def test_worker_token_alone_never_receives_a_seat_and_login_allows_recovery(self):
        (config.SECRETS / "claude_oauth_token.second").write_text("fake-worker-token")
        self.assertTrue(auth_ok("claude", account="second")[0])
        self.assertFalse(auth_ok("claude", seat=True, account="second")[0])
        self.auth.side_effect = auth_ok
        self.tick()
        self.tick()
        self.assertEqual(self.commands, [])
        self.assertEqual(config.session_records()[NAME]["account"], "default")
        self.assertEqual(self.answer()["word"], "out of usage")
        self.assertEqual(len([line for line in self.logs if "out of usage" in line]), 1)
        credentials = self.root / ".claude-second/.credentials.json"
        credentials.parent.mkdir()
        credentials.write_text(json.dumps({"claudeAiOauth": {
            "accessToken": "fake-seat-token", "expiresAt": 4_102_444_800_000}}))
        self.tick()
        self.assertEqual(config.session_records()[NAME]["account"], "second")
        self.assertIn(CONVERSATION, self.commands[0])
        self.assertIsNone(watch.seat_read(NAME)["usage_wait"])

    def test_unanswered_seat_login_is_skipped_for_another_of_the_same_provider(self):
        self.cfg["providers"]["anthropic"]["accounts"].append("third")
        config.save(self.cfg)
        self.cached(lambda p: p["anthropic"]["accounts"].update(
            third=p["anthropic"]["accounts"]["second"]))
        self.auth.side_effect = lambda harness, seat=False, account=None, provider=None: (
            None if account == "second" else True, "fake seat login")
        self.tick()
        self.auth.assert_any_call("claude", seat=True, account="second", provider="anthropic")
        self.auth.assert_any_call("claude", seat=True, account="third", provider="anthropic")
        self.assertEqual(config.session_records()[NAME]["account"], "third")
        self.assertIn(CONVERSATION, self.commands[0])

    def test_owner_typing_during_seat_login_check_prevents_reopening(self):
        def login(*args, **kwargs):
            self.pane = "❯ the owner is typing"
            return True, "fake seat login"
        self.auth.side_effect = login
        self.tick()
        self.assertEqual(self.commands, [])
        self.assertFalse(watch.seat_read(NAME).get("usage_wait"))

    def test_screen_refusal_marks_only_its_account_despite_meters_with_room(self):
        self.meters(20, 40)
        self.pane = LIMIT
        self.refusal_tick()
        providers = usage.collect(self.cfg)
        self.assertTrue(providers["anthropic"]["accounts"]["default"]["exhausted"])
        self.assertFalse(providers["anthropic"]["accounts"]["second"]["exhausted"])
        self.assertEqual(config.session_records()[NAME]["account"], "second")

    def test_single_subscription_waits_and_reopens_itself_when_usage_returns(self):
        self.cfg["providers"]["anthropic"].pop("accounts")
        config.save(self.cfg)
        self.meters(100, 0, single=True)
        self.tick()
        self.assertEqual(self.answer()["word"], "out of usage")
        self.meters(0, 0, single=True)
        self.tick()
        self.assertEqual(config.session_records()[NAME]["account"], "default")
        self.assertEqual(len(self.commands), 1)

    def test_refilled_current_login_needs_no_auth_answer_or_other_account_probe(self):
        for owned in (True, False):
            with self.subTest(owned=owned):
                self.auth.reset_mock()
                self.auth.return_value = (None, "adapter unavailable")
                config.save_session(self.cfg, NAME, "opus", ["astra"], {
                    "cwd": str(self.root), "account": "default",
                    "conversation": CONVERSATION if owned else None,
                    "id_source": orch.LAUNCHER if owned else None})
                self.meters(100, 0)
                if not owned:
                    self.tick()
                    self.auth.assert_not_called()
                self.meters(0, 0)
                watch.seat_write(NAME, usage_wait={"reason": "waiting", "since": self.now,
                                                  "until": self.now + 3600, "continue": True})
                self.tick()
                self.auth.assert_not_called()
                self.assertIsNone(watch.seat_read(NAME)["usage_wait"])
                watch.seat_write(NAME, midturn=None)
        self.assertEqual(len(self.commands), 1)
        self.assertEqual(self.typed, ["continue"])

    def test_preview_and_owner_closed_seats_never_reopen(self):
        before = config.session_records()[NAME]
        self.tick(dry=True)
        self.assertEqual(config.session_records()[NAME], before)
        self.assertFalse(watch.seat_read(NAME).get("usage_wait"))
        watch.seat_write(NAME, closed_by_owner=self.now)
        self.tick()
        self.assertEqual(self.commands, [])

    def test_owner_stopping_during_meter_io_wins_over_automatic_reopen(self):
        collect = usage.collect
        def stopped(cfg):
            readings = collect(cfg)
            orch.mark_owner_closed(NAME)
            return readings
        with patch.object(usage, "collect", side_effect=stopped):
            self.tick()
        self.assertEqual(self.commands, [])
        self.assertFalse(watch.seat_read(NAME).get("usage_wait"))

    def test_codex_refusal_waits_for_its_deadline_and_resumes_the_owned_thread(self):
        config.save_session(self.cfg, NAME, "astra", ["opus"], {"cwd": str(self.root)})
        transcript = self.root / "rollout.jsonl"
        transcript.write_text(json.dumps({"type": "session_meta", "payload": {
            "cwd": str(self.root), "id": CONVERSATION}}) + "\n")
        receipt = codex.prepare(NAME, self.root, None)
        codex.capture(receipt, {"hook_event_name": "SessionStart", "source": "startup",
            "session_id": CONVERSATION, "transcript_path": str(transcript), "cwd": str(self.root)})
        until = self.now + 240
        self.pane = ("You've hit your usage limit. Try again at " +
                     time.strftime("%Y-%m-%d %H:%M", time.localtime(until)) + "\n›")
        self.refusal_tick()
        self.assertEqual(usage.collect(self.cfg)["openai"]["exhausted_until"], until)
        self.assertIn("openai out of usage until", self.answer()["reason"])
        self.assertEqual(self.commands, [])
        self.now = until + 1
        # The old refusal remains on screen: it must not park the reset window again.
        self.tick()
        self.assertEqual(len(self.commands), 1)
        cmd = self.commands[0]
        self.assertEqual(cmd[cmd.index("resume") + 1], CONVERSATION)
        self.assertEqual(orch.seat_conversation(config.session_records()[NAME]), CONVERSATION)

    def test_new_seat_records_its_selected_account_and_manual_resume_keeps_it(self):
        with patch.object(orch, "start"):
            orch.create(self.cfg, "new-api", self.root,
                        selection=(usage.collect(self.cfg), ("opus", "chosen", ["astra"])))
        self.assertEqual(config.session_records()["new-api"]["account"], "second")
        self.tick()
        self.seat["exited"] = True
        orch.resume(self.cfg, NAME, hand_over=False, log=self.logs.append)
        self.assertIn("AGENTKIT_ACCOUNT=second", self.commands[-1])

    def test_new_seat_skips_worker_only_account_and_refuses_when_no_login_answers(self):
        (config.SECRETS / "claude_oauth_token.second").write_text("fake-worker-token")
        self.auth.side_effect = lambda harness, seat=False, account=None, provider=None: (
            auth_ok(harness, seat=seat, account=account, provider=provider) if account == "second"
            else (True, "fake default login"))
        self.meters(30, 0)
        with patch.object(orch, "start") as start:
            orch.create(self.cfg, "new-api", self.root,
                        selection=(usage.collect(self.cfg), ("opus", "chosen", ["astra"])))
            self.assertEqual(config.session_records()["new-api"]["account"], "default")
            self.assertNotIn("AGENTKIT_ACCOUNT=second", start.call_args.args[2])
            for answer in (False, None):
                self.auth.side_effect = None
                self.auth.return_value = (answer, "no seat login")
                with self.assertRaisesRegex(config.Error, "no account has a working seat login"):
                    orch.create(self.cfg, "no-login", self.root, prompting=False,
                        selection=(usage.collect(self.cfg), ("opus", "chosen", ["astra"])))
                self.assertNotIn("no-login", config.session_records())
            self.assertEqual(start.call_count, 1)

    def test_manual_new_seat_can_open_the_usual_login_to_sign_in(self):
        with patch.object(orch, "start") as start:
            for answer in (False, None):
                self.auth.return_value = (answer, "login expired or check unavailable")
                orch.create(self.cfg, "sign-in", self.root,
                    selection=(usage.collect(self.cfg), ("opus", "chosen", ["astra"])))
                self.assertEqual(config.session_records()["sign-in"]["account"], "default")
                self.assertIn("AGENTKIT_ACCOUNT=", start.call_args.args[2])
            self.cfg["providers"]["anthropic"]["accounts"] = ["second"]
            with self.assertRaisesRegex(config.Error, "no account has a working seat login"):
                orch.create(self.cfg, "no-login", self.root,
                    selection=({}, ("opus", "chosen", ["astra"])))
            self.assertEqual(start.call_count, 2)

    def codex_seat(self, account="default"):
        config.save_session(self.cfg, NAME, "astra", ["opus"], {
            "cwd": str(self.root), "account": account})
        transcript = self.root / "rollout.jsonl"
        transcript.write_text(json.dumps({"type": "session_meta", "payload": {
            "cwd": str(self.root), "id": CONVERSATION}}) + "\n")
        receipt = codex.prepare(NAME, self.root, None)
        codex.capture(receipt, {"hook_event_name": "SessionStart", "source": "startup",
            "session_id": CONVERSATION, "transcript_path": str(transcript), "cwd": str(self.root)})

    def test_codex_named_login_is_checked_for_creation_rollover_and_explicit_resume(self):
        self.codex_seat()
        self.cfg["providers"]["openai"]["accounts"] = ["default", "second", "third"]
        config.save(self.cfg)
        login = self.root / ".codex/auth.json"
        login.parent.mkdir()
        login.write_text('{"tokens":{"access_token":"fake-default"}}')
        self.auth.side_effect = auth_ok
        def readings(providers):
            providers["openai"] = {"resets": 0, "accounts": {
                "default": {"resets": 0, "meters": [], "exhausted_until": self.now + 3600},
                "second": {"resets": 0, "meters": []},
                "third": {"resets": 0, "meters": []}}}
        self.cached(readings)
        for blob in (None, "not json", "[]", "{}", '{"tokens":{"access_token":""}}',
                     '{"tokens":{"access_token":"fake","expires_at":1}}'):
            with self.subTest(blob=blob):
                second = self.root / ".codex-second/auth.json"
                if blob is not None:
                    second.parent.mkdir(exist_ok=True)
                    second.write_text(blob)
                self.assertFalse(orch.harness_plugin("codex").seat_auth("second")[0])
                self.tick()
                self.assertEqual(self.commands, [])
                with self.assertRaisesRegex(config.Error, "cannot open a seat"):
                    orch.resume(self.cfg, NAME, hand_over=False, account="second")
                with patch.object(orch, "start"):
                    orch.create(self.cfg, "new-api", self.root,
                        selection=(usage.collect(self.cfg), ("astra", "chosen", ["opus"])))
                self.assertEqual(config.session_records()["new-api"]["account"], "default")
        third = self.root / ".codex-third/auth.json"
        third.parent.mkdir()
        third.write_text('{"tokens":{"access_token":"fake-third","expires_at":4102444800000}}')
        login.unlink()     # the named login must not depend on the usual account's file
        self.tick()
        self.assertEqual(config.session_records()[NAME]["account"], "third")
        self.assertIn(CONVERSATION, self.commands[0])
        with patch.object(orch, "start"):
            orch.create(self.cfg, "new-api", self.root,
                selection=(usage.collect(self.cfg), ("astra", "chosen", ["opus"])))
        self.assertEqual(config.session_records()["new-api"]["account"], "third")

    def test_a_codex_seat_holding_resets_waits_for_its_window_and_spends_none(self):
        self.codex_seat()
        self.pane = "You've hit your usage limit"
        reading = {"provider": "openai", "harness": "codex", "resets": 2,
                   "meters": [usage._normalized({"name": "primary_window", "used": 95,
                       "resets_at": self.now + 86400, "window_secs": 604800}, self.now)]}
        self.cached(lambda p: p.update(openai=reading))
        with patch.object(usage, "_adapter_json") as adapter:
            self.refusal_tick()
        adapter.assert_not_called()
        self.replenish.assert_not_called()
        # exactly as with none held: parked on its own subscription, waiting for the window
        self.assertEqual(self.commands, [])
        self.assertTrue(watch.seat_read(NAME).get("usage_wait"))
        cached = json.loads((config.STATE / "usage.json").read_text())["providers"]["openai"]
        self.assertGreater(cached["exhausted_until"], self.now)

    def refused_on(self, account):
        """A seat refused on `account`, spent with resets in hand, beside another subscription
        at 95%: it moves there, exactly as with none held, and spends nothing."""
        self.codex_seat(account)
        self.cfg["providers"]["openai"]["accounts"] = ["default", "second"]
        config.save(self.cfg)
        def reading(used):
            return {"provider": "openai", "harness": "codex", "resets": 2,
                    "meters": [usage._normalized({"name": "primary_window", "used": used,
                        "resets_at": self.now + 86400, "window_secs": 604800}, self.now)]}
        readings = {"default": reading(95), "second": reading(95), account: reading(100)}
        self.cached(lambda p: p.update(openai={**readings["default"], "accounts": readings}))
        self.pane = CODEX_LIMIT
        with patch.object(usage, "_probe", side_effect=lambda _cfg, _provider, _now, account=None:
                          json.loads(json.dumps(readings[account]))), \
                patch.object(usage, "_adapter_json") as adapter:
            self.tick()
        adapter.assert_not_called()
        self.replenish.assert_not_called()
        other = "second" if account == "default" else "default"
        self.assertEqual(config.session_records()[NAME]["account"], other)

    def test_a_refused_subscription_moves_to_the_next_with_its_resets_unspent(self):
        self.refused_on("default")

    def test_a_refused_named_subscription_moves_with_its_resets_unspent(self):
        self.refused_on("second")

    def test_another_subscription_s_reset_never_resumes_the_refused_one(self):
        """Only second is refilled, by the owner between the refusal and its recovery:
        default spends nothing and is parked, and the conversation goes on on second."""
        self.codex_seat()
        self.cfg["providers"]["openai"]["accounts"] = ["default", "second"]
        config.save(self.cfg)
        def reading(used, resets):
            return {"provider": "openai", "harness": "codex", "resets": resets,
                    "meters": [usage._normalized({"name": "primary_window", "used": used,
                        "resets_at": self.now + 86400, "window_secs": 604800}, self.now)]}
        readings = {"default": reading(95, 0), "second": reading(100, 2)}
        self.cached(lambda p: p.update(openai={**readings["default"], "accounts": readings}))
        self.pane = CODEX_LIMIT
        with patch.object(usage, "_probe", side_effect=lambda _cfg, _provider, _now, account=None:
                          json.loads(json.dumps(readings[account]))), \
                patch.object(usage, "_adapter_json", return_value={
                    "code": "reset", "available": 1, "weekly_used": 5,
                    "resets_at": self.now + 604800}) as adapter:
            self.tick()
            self.assertTrue(replenish(self.cfg, "openai", account="second")[0])
            self.now += watch.STALL_WAIT
            self.tick()
        adapter.assert_called_once_with("codex", "reset", 60, "second", words=[])
        self.replenish.assert_not_called()
        cached = json.loads((config.STATE / "usage.json").read_text())["providers"]["openai"]
        self.assertGreater(cached["accounts"]["default"]["exhausted_until"], self.now)
        # the credit refilled second, so that is where the conversation goes on
        self.assertEqual(config.session_records()[NAME]["account"], "second")
        self.assertEqual(len(self.commands), 1)

    def test_the_fallback_deadline_is_the_refused_subscription_s_own(self):
        self.meters(100, 95)
        self.assertEqual(watch.window_ends(self.cfg, "anthropic", NAME), self.now + 86400)

    def scoped_meters(self):
        def add(providers):
            for reading in providers["anthropic"]["accounts"].values():
                reading["meters"].append(usage._normalized({"name": "weekly_scoped", "used": 100,
                    "resets_at": self.now + 604800, "window_secs": 604800}, self.now))
        self.cached(add)

    def test_other_models_scoped_meter_never_spends_this_seat_or_its_next_account(self):
        self.meters(50, 50)
        self.scoped_meters()
        self.tick()
        self.assertEqual(self.commands, [])
        self.assertFalse(watch.seat_read(NAME).get("usage_wait"))
        self.meters(100, 50)
        self.scoped_meters()
        self.tick()
        self.assertEqual(config.session_records()[NAME]["account"], "second")

    def test_a_legacy_held_key_on_another_models_cap_neither_moves_nor_skips_the_login(self):
        for usual, spare, holding, credits, want in (
                (60, 0, "default", None, "default"),
                (100, 60, "second", 12, "second")):
            self.meters(usual, spare)

            def add(providers):
                logins = providers["anthropic"]["accounts"]
                logins[holding]["meters"].append({**usage._normalized({
                    "name": "weekly_scoped", "used": 20, "window_secs": 604800,
                    "resets_at": self.now + 86400}, self.now), "scope": "Fable", "held": 40})
                logins["default"]["credits"] = credits
            self.cached(add)
            providers = usage.collect(self.cfg)
            self.assertEqual((orch.listed_login(self.cfg, "opus", providers)[0],
                              orch.opening_account(self.cfg, "opus", providers, False)),
                             (want, want), (usual, credits))
        self.meters(60, 0)
        self.cached(lambda p: p["anthropic"]["accounts"]["default"]["meters"].append({
            **usage._normalized({"name": "weekly_scoped", "used": 20, "window_secs": 604800,
                                 "resets_at": self.now + 86400}, self.now),
            "scope": "Fable", "held": 40}))
        self.tick()
        self.assertEqual(self.commands, [])
        self.assertEqual(config.session_records()[NAME]["account"], "default")
        self.assertFalse(watch.seat_read(NAME).get("usage_wait"))

    def test_reset_deadline_ignores_other_models_scoped_meter(self):
        self.meters(100, 100)
        self.scoped_meters()
        self.tick()
        self.assertEqual(watch.seat_read(NAME)["usage_wait"]["until"], self.now + 3600)

    def test_reset_deadline_reads_only_refusals_parking_this_model_including_earlier_ones(self):
        for label, earlier_opus, fable_offset, expected in (
                ("other model refusal only", False, 86400, 1800),
                ("other model refusal after an earlier refusal of this model", True, 3600, 7200)):
            with self.subTest(label=label):
                watch.seat_write(NAME, usage_wait=None, usage_refusal=None)
                self.meters(60, 100)
                reset, fable_reset = self.now + 1800, self.now + fable_offset

                def readings(providers):
                    logins = providers["anthropic"]["accounts"]
                    logins["second"]["meters"][0]["resets_at"] = self.now + 172800
                    logins["default"]["meters"].extend([
                        usage._normalized({"name": "session", "used": 100,
                                           "window_secs": usage.SESSION_SECS, "resets_at": reset},
                                          self.now),
                        {**usage._normalized({"name": "weekly_scoped", "used": 100,
                                              "window_secs": 604800, "resets_at": fable_reset},
                                             self.now),
                         "scope": "Fable"}])
                self.cached(readings)
                if earlier_opus:
                    usage.mark_exhausted(self.cfg, "anthropic", until=self.now + 7200,
                                         account="default", model="opus")
                usage.mark_exhausted(self.cfg, "anthropic", until=fable_reset,
                                     account="default", model="fable")
                self.tick()
                self.assertEqual(watch.seat_read(NAME)["usage_wait"]["until"],
                                 self.now + expected)

    def test_live_refusal_beside_another_models_longer_refusal_advertises_its_own_deadline(self):
        self.meters(60, 100)
        reset, fable_reset = self.now + 1800, self.now + 86400

        def readings(providers):
            logins = providers["anthropic"]["accounts"]
            logins["second"]["meters"][0]["resets_at"] = self.now + 172800
            logins["default"]["meters"].append({**usage._normalized({
                "name": "weekly_scoped", "used": 100, "window_secs": 604800,
                "resets_at": fable_reset}, self.now), "scope": "Fable"})
        self.cached(readings)
        usage.mark_exhausted(self.cfg, "anthropic", until=fable_reset,
                             account="default", model="fable")
        self.pane = LIMIT
        with patch.object(watch.turns, "try_again_at", return_value=reset):
            self.tick()
        self.assertEqual(watch.seat_read(NAME)["usage_wait"]["until"], reset)

    def test_new_seat_also_selects_accounts_using_its_own_model_meters(self):
        self.meters(30, 80)
        self.scoped_meters()
        self.cached(lambda p: p["anthropic"]["accounts"]["second"]["meters"][-1].update(used=0))
        self.cached(lambda p: p["anthropic"]["accounts"]["second"]["meters"][0].update(
            resets_at=self.now + 86400))
        providers = usage.collect(self.cfg)
        self.assertEqual(providers["anthropic"]["account"], "second")
        with patch.object(orch, "start"):
            orch.create(self.cfg, "new-api", self.root,
                        selection=(providers, ("opus", "chosen", ["astra"])))
        self.assertEqual(config.session_records()["new-api"]["account"], "default")

    def test_unowned_conversations_continue_in_place_after_their_account_refills(self):
        for model, provider in (("astra", "openai"), ("spark", "meta"), ("gemini", "google")):
            with self.subTest(model=model):
                self.pane = "RESOURCE_EXHAUSTED" if model == "gemini" else "Usage limit reached"
                config.save_session(self.cfg, NAME, model, ["opus"], {"cwd": str(self.root)})
                self.cached(lambda p: p.update({provider: {
                    "resets": 0, "meters": [], "exhausted_until": self.now + 60}}))
                self.tick()
                self.assertIn(f"{provider} out of usage until", self.answer()["reason"])
                self.now += 61
                harness = config.model(self.cfg, model)["harness"]
                self.pane = (REPO / f"tests/fixtures/{harness}-prompt-pane.txt").read_text()
                self.tick()
                self.assertIsNone(watch.seat_read(NAME)["usage_wait"])
        self.assertEqual(self.commands, [])
        self.assertEqual(self.typed, ["continue"] * 3)
        self.assertFalse(any("WARN" in line for line in self.logs))

    def test_transient_rate_limit_never_parks_an_account(self):
        self.meters(30, 20)
        self.pane = "API Error: 429 rate limit"
        self.tick()
        self.assertEqual(self.typed, [])
        self.now += watch.STALL_WAIT
        self.tick()
        self.assertEqual(self.typed, ["continue"])
        self.assertFalse(usage.collect(self.cfg)["anthropic"]["accounts"]["default"]["exhausted"])
        self.assertEqual(self.commands, [])
        self.now += watch.GIVE_UP
        self.meters(30, 20)
        with patch.object(notify, "shaped", return_value=0) as shaped:
            self.tick()
            self.tick()
        self.assertEqual(shaped.call_count, 1)
        self.assertEqual(self.typed, ["continue"])
        self.assertFalse(usage.collect(self.cfg)["anthropic"]["accounts"]["default"]["exhausted"])

    def test_errors_its_owner_types_past_after_ak_gave_up_are_retried_and_told_anew(self):
        config.card_path(NAME).unlink()
        for errors, tries in (("500", "429 rate limit"), 2), (("429 rate limit", "500", "429 rate limit"), 5):
            for self.pane in [f"API Error: {error}" for error in errors]:
                for self.now in self.now + 1, self.now + 2 * watch.GIVE_UP:
                    self.meters(30, 20)
                    self.refusal_tick()
                self.assertEqual(self.answer()["word"], "needs you")
            self.assertEqual(self.typed, ["continue"] * tries)
            stalls = watch.load_state()["stalls"]
            self.owner_types()
            self.assertEqual(watch.session_state(NAME, session=self.seat, cfg=self.cfg, records=[],
                                                 stalls=stalls)["word"], "working")
            self.assertEqual(self.answer()["word"], "working")
        config.record_hook_fact(NAME, {"session": NAME, "event": "Stop", "at": self.now + 2})
        watch.live_state(self.seat, "claude", pane=(REPO / "tests/fixtures/claude-prompt-pane.txt").read_text(), cfg=self.cfg)
        self.assertEqual(self.answer()["reason"], "going back to its open work: Finish the endpoint")

    def gives_up(self, *errors):
        """An hour of each in turn, and the alert of one stands."""
        config.card_path(NAME).unlink(missing_ok=True)
        for self.pane in errors:
            for self.now in self.now + 1, self.now + 1 + watch.GIVE_UP:
                self.meters(20, 20)
                self.tick()
        self.assertTrue(notify.last(NAME)["source"].startswith("stall:"))

    def owner_types(self):
        """They answer the alert that stands, and it is over at once."""
        self.now += 1
        with patch.object(notify, "owner_messages", return_value=[{"at": self.now, "text": "continue"}]):
            notify.answer_written(NAME)
        self.assertIsNone(notify.last(NAME))

    def test_the_next_turn_ends_the_alert_of_an_error_whoever_began_it_and_however_it_goes(self):
        """A run's result or another seat's message is no word of its owner's.  What fails in its turn has an hour of its own."""
        post = self.stack.enter_context(patch.object(
            notify, "post", side_effect=lambda *sent: sent[-1].update(status="delivered") or 0))
        self.stack.enter_context(patch.object(notify, "installed_at", return_value=0))
        config.plan_path(NAME).unlink()

        def looks(*waits):
            for wait in waits:
                self.now += wait
                self.meters(20, 20)
                self.tick()
                notify.answer_typed(self.logs.append)
                notify.tick_cards(log=self.logs.append)
            return self.answer()["word"], post.call_count

        self.gives_up(error := "API Error: 500")
        for event, self.pane, *after in ("StopFailure", error, ("working", 1), ("needs you", 2)), ("Stop", "Done.\n❯", *[("idle", 2)] * 2):
            self.assertEqual(looks(99, 99)[0], "needs you")
            looker.prompted(NAME, None, "", "", "", "{}", lambda _: None, records=[])
            self.assertEqual(looks(1)[0], "working")
            config.record_hook_fact(NAME, {"session": NAME, "event": event, "at": self.now})
            self.assertEqual([looks(1, watch.STALL_WAIT), looks(watch.GIVE_UP, 99)], after)
        self.assertEqual(self.typed, ["continue"])

    def types_at(self, read):
        """They type during either capture, or just as the tick takes the notice lock to alert."""
        reads, lock = [], notify.name_lock

        def pane_text(_):
            reads.append(1)
            if len(reads) == read:
                self.owner_types()
            return self.pane

        def name_lock(*args, **kw):
            if read == "lock" and len(reads) == 2:
                reads.clear()
                self.owner_types()
            return lock(*args, **kw)

        with patch.object(watch, "pane_text", side_effect=pane_text), patch.object(notify, "name_lock", name_lock):
            self.tick()

    def test_an_error_typed_past_leaves_a_refusal_already_acted_on_consumed(self):
        watch.seat_write(NAME, usage_refusal={"line": "Usage limit reached", "at": self.now, "handled": True})
        self.gives_up("API Error: 500")
        self.owner_types()
        self.pane = LIMIT       # redrawn in the turn they began
        self.tick()
        self.assertEqual((self.commands, config.session_records()[NAME]["account"]), ([], "default"))

    def test_a_tick_under_way_as_its_owner_types_alerts_of_no_older_error(self):
        for error in "API Error: 500", QUIET:
            for read in 1, 2, "lock":
                with self.subTest(error=error, read=read):
                    self.setUp()
                    if error == QUIET:    # only a seat in a turn alerts on no progress
                        config.record_hook_fact(NAME, {"session": NAME, "event": "UserPromptSubmit", "at": self.now})
                    self.meters(20, 20)
                    self.pane = error
                    self.tick()
                    self.gives_up("API Error: 429 rate limit")
                    self.pane = error
                    self.types_at(read)
                    self.assertIsNone(notify.last(NAME))

    def test_a_refusal_an_hour_old_as_its_owner_types_past_an_older_error_is_retried_anew(self):
        for read in 1, 2, "lock":
            self.setUp()
            self.gives_up("API Error: 500")
            self.pane = "API Error: 429 rate limit"
            self.tick()
            self.now += watch.GIVE_UP
            self.meters(20, 20)
            self.types_at(read)
            self.assertIsNone(notify.last(NAME), read)
            self.refusal_tick()
            self.assertEqual((notify.last(NAME), self.typed), (None, ["continue"]), read)

    def test_a_quiet_stall_from_before_its_owner_typed_hides_no_retry(self):
        limit = "API Error: 429 rate limit"
        for errors in (QUIET, limit), (limit, QUIET):
            self.setUp()
            self.gives_up(*errors)
            self.owner_types()
            self.pane = limit
            self.tick()
            self.assertEqual(self.answer()["reason"], "retrying: rate limit", errors)

    def test_a_screen_that_moves_on_as_its_pane_is_confirmed_raises_no_alert(self):
        self.meters(20, 20)
        self.pane = "API Error: 500"
        self.tick()
        self.now += watch.GIVE_UP
        self.meters(20, 20)

        def moves_on(_):
            self.pane = "Reading the next file"
            return True
        with patch.object(watch, "_same_pane", side_effect=moves_on):
            self.tick()
        self.assertIsNone(notify.last(NAME))

    def test_a_passing_error_is_typed_past_though_its_turn_had_a_question_open(self):
        """No hook of Codex says a turn failed: its seat's last word stays that prompt's."""
        for error in ("API Error: 429 rate limit", "API Error: 500"):
            self.setUp()
            self.meters(30, 20)
            config.record_hook_fact(NAME, {"session": NAME, "event": "UserPromptSubmit", "at": 20})
            notify.record(NAME, "needs", "Which schema should acme use?")
            self.pane = error
            self.refusal_tick()
            self.assertEqual(self.typed, ["continue"], error)

    def test_a_rate_limit_that_disappears_before_stall_wait_spends_nothing(self):
        self.meters(30, 20)
        self.pane = "API Error: 429 rate limit"     # a spent window is acted on at once
        self.tick()
        self.pane = "Reading the next file"
        self.now += watch.STALL_WAIT
        self.tick()
        self.assertEqual(self.commands, [])
        self.assertFalse(watch.seat_read(NAME).get("usage_refusal"))
        self.assertFalse(usage.collect(self.cfg)["anthropic"]["accounts"]["default"]["exhausted"])

    def test_pending_continue_does_not_spend_the_new_account_on_old_transcript_text(self):
        self.pane = LIMIT
        self.tick()
        self.pane = LIMIT
        with patch.object(watch, "type_into", return_value=False):
            watch.continue_turns(self.cfg, self.logs.append, accounts=True)
        self.now += watch.STALL_WAIT
        self.tick()
        self.assertFalse(usage.collect(self.cfg)["anthropic"]["accounts"]["second"]["exhausted"])
        self.assertEqual(len(self.commands), 1)
        self.assertFalse(watch.seat_read(NAME).get("usage_wait"))

    def test_a_refusal_in_the_same_words_is_new_once_a_later_prompt_s_turn_is_over(self):
        """A provider refuses every turn of a spent model in the same words.  On 12 Nov 2026 a
        seat prompted an hour after its refusal was refused again and stood for six hours."""
        self.meters(20, 20)         # room on every meter: only the refusal says it is spent
        self.pane = LIMIT
        watch.seat_write(NAME, usage_refusal={"line": "Usage limit reached", "at": self.now - 3600,
                                              "handled": True})

        def spent(event, at, kind=""):
            config.record_hook_fact(NAME, {"session": NAME, "event": event, "kind": kind,
                                           "text": "", "at": at})
            self.tick()
            return usage.collect(self.cfg)["anthropic"]["accounts"]["default"]["exhausted"]
        self.assertFalse(spent("Stop", self.now - 1800))        # no prompt since: the one acted on
        config.stop_path(NAME).write_text(json.dumps({"turn": self.now - 60}))
        self.assertFalse(spent("UserPromptSubmit", self.now - 60))      # its turn still runs
        for event, kind, at in (("PreCompact", "manual", 50), ("PostToolUse", "", 45),
                                ("Stop", "held", 40)):
            # heard while it still runs, the old refusal still last on the pane
            self.assertFalse(spent(event, self.now - at, kind), event)
        self.assertEqual(self.commands, [])
        self.assertEqual(config.session_records()[NAME]["account"], "default")
        self.assertTrue(spent("StopFailure", self.now - 30))    # and has ended on them again

    def test_refusal_deadline_comes_only_from_the_current_output_line(self):
        config.save_session(self.cfg, NAME, "astra", ["opus"], {"cwd": str(self.root)})
        until = self.now + 240
        self.pane = ("You've hit your usage limit. Try again at " +
                     time.strftime("%Y-%m-%d %H:%M", time.localtime(self.now + 86400)) +
                     "\nOld message ended\nYou've hit your usage limit. Try again at " +
                     time.strftime("%Y-%m-%d %H:%M", time.localtime(until)))
        self.refusal_tick()
        self.assertEqual(usage.collect(self.cfg)["openai"]["exhausted_until"], until)

    def test_usage_failure_does_not_abort_health_for_the_next_seat(self):
        later = {**self.seat, "name": "next-api"}
        config.save_session(self.cfg, later["name"], "opus", ["astra"], {
            "cwd": str(self.root), "conversation": CONVERSATION, "id_source": orch.LAUNCHER})
        collect = usage.collect
        calls = []
        def readings(cfg):
            calls.append(cfg)
            if len(calls) == 1:
                raise config.Error("fake meter failure")
            return collect(cfg)
        with patch.object(orch, "sessions", return_value=[self.seat, later]), \
                patch.object(usage, "collect", side_effect=readings):
            self.tick()
        self.assertEqual(config.session_records()[later["name"]]["account"], "second")
        self.assertEqual(config.session_records()[NAME]["account"], "default")

    def test_opening_to_look_preserves_recovery_and_a_draft_holds_the_seat_until_sent(self):
        self.meters(100, 100)
        self.tick()
        watch.opened_now(NAME)
        self.assertIsNotNone(watch.seat_read(NAME)["usage_wait"])
        watch.opened_now(NAME)
        self.meters(100, 0)
        self.pane = "❯ the owner is typing"
        self.tick()
        self.assertEqual(self.commands, [])     # a respawn would end the text
        self.assertIsNotNone(watch.seat_read(NAME)["usage_wait"])
        self.pane = "❯"
        self.tick()
        self.assertEqual(len(self.commands), 1)
        self.assertEqual(self.typed, [])
        self.assertEqual(config.session_records()[NAME]["account"], "second")
        self.assertFalse(watch.seat_read(NAME).get("midturn"))

    def test_refusal_on_a_refilled_account_is_consumed_even_after_owner_opens(self):
        for deadline in (None, self.now - 21600):
            with self.subTest(deadline=deadline):
                self.meters(100, 100)
                self.pane = "Usage limit reached"
                if deadline:
                    self.pane += " Try again at " + time.strftime(
                        "%Y-%m-%d %H:%M", time.localtime(deadline))
                self.pane += "\n❯"
                old = self.pane
                self.tick()
                watch.opened_now(NAME)
                self.meters(0, 100)
                self.tick()
                watch.continue_turns(self.cfg, self.logs.append, accounts=True)
                self.pane = old
                for _ in range(3):
                    self.now += watch.STALL_WAIT
                    # Keep the fake meter probe current without overwriting a park.
                    path = config.STATE / "usage.json"
                    data = json.loads(path.read_text())
                    data["fetched_at"] = self.now
                    path.write_text(json.dumps(data))
                    self.tick()
                    self.assertFalse(usage.collect(self.cfg)["anthropic"]["accounts"]["default"]["exhausted"])
                    self.assertFalse(watch.seat_read(NAME).get("usage_wait"))

    def test_past_codex_deadline_never_parks_usage_or_respawns_the_seat(self):
        config.save_session(self.cfg, NAME, "astra", ["opus"], {"cwd": str(self.root)})
        self.pane = "You've hit your usage limit. Try again at " + time.strftime(
            "%Y-%m-%d %H:%M", time.localtime(self.now - 21600))
        self.refusal_tick()
        self.tick()
        self.assertEqual(self.commands, [])
        self.assertEqual(self.typed, ["continue"])
        self.assertFalse(usage.collect(self.cfg)["openai"]["exhausted"])
        self.assertFalse(watch.seat_read(NAME).get("usage_wait"))

    def test_exited_seats_never_reopen_on_quota(self):
        self.seat["exited"] = True
        self.tick()
        self.assertEqual(self.commands, [])
        self.assertFalse(watch.seat_read(NAME).get("usage_wait"))

    def test_owner_quitting_typing_or_taking_a_suggestion_during_meter_io_wins(self):
        collect = usage.collect
        suggested = "❯ \x1b[2mFix the acme endpoint\x1b[0m"
        for start, action in (("❯", lambda: self.seat.update(exited=True)),
                              ("❯", lambda: setattr(self, "pane", "❯ the owner is typing")),
                              # the same words, now the owner's draft
                              (suggested, lambda: setattr(self, "pane",
                                                          suggested.replace("\x1b[2m", "")))):
            self.seat["exited"] = False
            self.pane = start
            def readings(cfg):
                result = collect(cfg)
                action()
                return result
            with patch.object(usage, "collect", side_effect=readings):
                self.tick()
        self.assertEqual(self.commands, [])

    def test_account_continue_waits_for_a_draft_and_never_claims_a_fresh_resume(self):
        # a harness that takes no first prompt has its line typed
        self.stack.enter_context(patch.object(orch, "takes_line", return_value=False))
        self.pane = LIMIT
        with patch.object(orch, "resume", return_value="fresh"):
            self.tick()
        self.assertFalse(watch.seat_read(NAME).get("midturn"))
        self.tick()
        self.pane = "❯ the owner is typing"
        watch.continue_turns(self.cfg, self.logs.append, accounts=True)
        self.assertEqual(self.typed, [])
        self.assertTrue(watch.seat_read(NAME).get("midturn"))
        self.pane = "❯"
        watch.continue_turns(self.cfg, self.logs.append, accounts=True)
        self.assertEqual(self.typed, [watch.ACCOUNT_LINE])

    def test_meter_recovery_at_an_idle_prompt_does_not_start_a_turn(self):
        self.tick()
        watch.continue_turns(self.cfg, self.logs.append, accounts=True)
        self.assertEqual(len(self.commands), 1)
        self.assertEqual(self.typed, [])
        config.save_session(self.cfg, NAME, "astra", ["opus"], {"cwd": str(self.root)})
        self.cached(lambda p: p["openai"].update(exhausted_until=self.now + 60))
        self.tick()
        self.now += 61
        self.tick()
        self.assertFalse(watch.seat_read(NAME).get("usage_wait"))
        self.assertEqual(self.typed, [])

    def test_unknown_reset_never_reuses_a_past_deadline(self):
        self.meters(100, 100)
        self.cached(lambda p: [a["meters"][0].update(resets_at=None)
                              for a in p["anthropic"]["accounts"].values()])
        watch.seat_write(NAME, usage_wait={"reason": "old wait", "since": self.now - 3600,
                                          "until": self.now - 60})
        self.tick()
        self.assertGreater(watch.seat_read(NAME)["usage_wait"]["until"], self.now)

    def test_manual_resume_and_owner_close_end_the_usage_wait(self):
        self.meters(100, 100)
        self.tick()
        self.seat["exited"] = True
        self.assertNotIn("out of usage", self.answer()["reason"])
        orch.resume(self.cfg, NAME, hand_over=False, log=self.logs.append)
        self.assertIsNone(watch.seat_read(NAME)["usage_wait"])
        self.seat["exited"] = False
        self.tick()
        orch.mark_owner_closed(NAME)
        self.seat["exited"] = True
        self.assertIsNone(watch.seat_read(NAME)["usage_wait"])
        self.assertNotIn("out of usage", self.answer()["reason"])

    def test_codex_command_uses_a_separate_file_login_and_shared_conversations(self):
        fake = self.root / "fake-codex"
        fake.write_text('''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
home = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
print(json.dumps({"login": json.loads((home / "auth.json").read_text()), "args": sys.argv,
    "key": os.environ.get("OPENAI_API_KEY"), "exec_key": os.environ.get("CODEX_API_KEY")}))
''')
        fake.chmod(0o755)
        base = self.root / ".codex"
        base.mkdir()
        (base / "config.toml").write_text('model = "test-model"\n')
        custom = self.root / "custom-codex"
        custom.mkdir()
        (custom / "auth.json").write_text('{"account":"default"}')
        for account in ("default", None, "second"):
            login = account or "default"
            folder = self.root / (".codex" if login == "default" else ".codex-second")
            folder.mkdir(exist_ok=True)
            (folder / "auth.json").write_text(json.dumps({"account": login}))
            cmd = orch.command(self.cfg, "astra", CONVERSATION, account=account)
            at = cmd.index(str(REPO / "tools/idle-compact.py")) - 1
            wrapper = cmd.index(str(REPO / "tools/codex-seat.py")) - 1
            cmd = cmd[:at] + cmd[wrapper:]
            harness = cmd.index("--", cmd.index(str(REPO / "tools/codex-seat.py"))) + 1
            cmd[harness] = str(fake)
            proc = subprocess.run(cmd, check=True, cwd=self.root, capture_output=True, text=True,
                env={**os.environ, "CODEX_HOME": str(custom), "OPENAI_API_KEY": "test-key",
                     "CODEX_API_KEY": "test-exec-key"})
            result = json.loads(proc.stdout)
            self.assertEqual(result["login"]["account"], login)
            self.assertIn(CONVERSATION, result["args"])
            self.assertEqual(result["key"], None if account == "second" else "test-key")
            self.assertEqual(result["exec_key"], None if account == "second" else "test-exec-key")
            if account == "second":
                self.assertIn('cli_auth_credentials_store="file"', result["args"])
                self.assertIn(f'projects."{self.root}".trust_level="trusted"', result["args"])
                self.assertEqual((folder / "sessions").resolve(), self.root / ".codex/sessions")
                self.assertEqual((folder / "config.toml").resolve(), base / "config.toml")


    def test_done_seat_stays_done_when_opened_on_spent_account_until_owner_prompts(self):
        os.utime(config.plan_path(NAME), (self.now - 120, self.now - 120)) if config.plan_path(NAME).write_text("- [x] done\n") else None
        with patch.object(watch, "holding", return_value=[watch.WATCH]):
            self.assertEqual(watch.cut_off(self.cfg, NAME), (None, None))
        self.meters(100, 100)
        self.pane = "API Error: 500 server error"
        self.refusal_tick()
        self.assertEqual((self.typed, self.answer()["word"]), ([], "done"))
        config.stop_path(NAME).write_text(json.dumps({"turn": self.now - 10}))
        self.pane = "Usage limit reached"
        self.tick()
        self.assertEqual(self.answer()["word"], "out of usage")

    def plan_finished_mid_turn(self):
        # the prompt predates its turn's final plan write, and that turn has no Stop yet
        config.plan_path(NAME).write_text("- [x] the endpoint is live\n")
        os.utime(config.plan_path(NAME), (self.now - 10, self.now - 10))
        config.stop_path(NAME).write_text(json.dumps({"turn": self.now - 60}))
        config.hook_facts_path(NAME).write_text(json.dumps(
            {"session": NAME, "event": "UserPromptSubmit", "at": self.now - 60}))

    def test_a_plan_finished_mid_turn_is_parked_when_that_turn_hits_the_usage_limit(self):
        self.plan_finished_mid_turn()
        self.meters(100, 100)
        self.pane = "Usage limit reached"
        self.refusal_tick()
        self.assertEqual(self.answer()["word"], "out of usage")
        self.assertTrue(watch.seat_read(NAME).get("usage_wait"))

    def test_a_plan_finished_mid_turn_is_retried_when_that_turn_hits_a_500(self):
        self.plan_finished_mid_turn()
        self.meters(20, 20)
        self.pane = "API Error: 500 server error"
        self.refusal_tick()
        self.assertEqual((self.typed, self.answer()["word"]), (["continue"], "working"))

    def test_done_seat_at_rest_still_returns_to_its_home_account(self):
        self.meters(20, 20)
        (self.root / ".claude-second").mkdir()
        (self.root / ".claude-second/projects").symlink_to(self.root / ".claude/projects")
        config.update_session(NAME, account="second")
        plan = config.plan_path(NAME)
        plan.write_text("- [x] the endpoint is live\n")
        os.utime(plan, (self.now - 10, self.now - 10))
        self.tick()
        self.assertEqual(config.session_records()[NAME]["account"], "default")
        self.assertEqual((len(self.commands), self.typed), (1, []))
        self.assertFalse(watch.seat_read(NAME).get("usage_wait"))

    def test_a_codex_seat_at_rest_returns_to_its_home_account_once_no_side_chat_shows(self):
        self.codex_seat("second"), config.update_session(NAME, home_account="default")
        self.cfg["providers"]["openai"]["accounts"] = ["default", "second"]
        config.save(self.cfg)
        self.cached(lambda providers: providers.update(openai={"resets": 0, "accounts": {
            account: {"resets": 0, "meters": []} for account in ("default", "second")}}))
        config.record_hook_fact(NAME, {"event": "Stop", "at": self.now - 500})
        works, alone = ((REPO / f"tests/fixtures/codex-{name}-pane.txt").read_text() for name in ("covered", "prompt"))
        self.auth.side_effect = lambda *_a, **_kw: setattr(self, "pane", then) or (True, "")
        for self.pane, then, moves in (works, alone, 0), (alone, works.split("\n")[0] + "\n" + alone, 0), (alone, alone, 1):
            self.tick()
            self.assertEqual(len(self.commands), moves)

    def test_a_login_move_keeps_the_muse_session_claimed_while_preparing_to_resume(self):
        os.environ["XDG_DATA_HOME"] = str(self.root / ".local/share")
        self.cfg["models"]["opus"]["harness"] = "muse"
        config.save(self.cfg)
        config.update_session(NAME, account="second", home_account="default", id_source=muse.SOURCE)
        self.meters(10, 10)
        self.pane = (REPO / "tests/fixtures/muse-prompt-pane.txt").read_text()
        for sid in (CONVERSATION, "after-new"):
            folder = muse.sessions() / "2026/12/08" / sid
            folder.mkdir(parents=True)
            (folder / "session.jsonl").touch()

        def resume(cfg, model, conversation=None, **_kw):
            self.assertEqual(conversation, CONVERSATION)
            muse.follow(NAME, {"hook_event_name": "Stop", "session_id": "after-new"}, 7)
            return ["muse", "resume", conversation]

        with (patch.object(orch, "command", side_effect=resume),
              patch.object(orch, "find", return_value=self.seat),
              patch.object(orch, "owns_hook", return_value=True),
              patch.object(watch, "pane_unread", return_value=False)):
            self.tick()
        self.assertEqual(self.commands, [])
        self.assertEqual(muse.conversation(config.session_records()[NAME]), "after-new")

    def test_a_done_seat_stays_done_when_a_recorded_interrupt_has_no_hook_yet(self):
        # Muse records a card's Interrupt in its log before its async Interrupt hook updates
        # the raw fact: the effective fact ended the turn, the raw one still asks its question.
        os.environ["XDG_DATA_HOME"] = str(self.root / ".local/share")
        config.update_session(NAME, orchestrator="spark", muse_launch="a" * 32)
        receipt = config.STATE / ("muse-launch-" + "a" * 32)
        receipt.mkdir()
        (receipt / "session").write_text(CONVERSATION)
        config.plan_path(NAME).write_text("- [x] the endpoint is live\n")
        os.utime(config.plan_path(NAME), (self.now - 240, self.now - 240))
        config.hook_facts_path(NAME).write_text(json.dumps(
            {"session": NAME, "event": "Notification", "kind": "question_prompt",
             "text": "Which shape?", "at": self.now - 180}))
        log = self.root / ".local/share/muse/sessions/2026/10/26" / CONVERSATION / "session.jsonl"
        log.parent.mkdir(parents=True)
        events = [("requested", self.now - 180, {"questions": [{"question": "Which shape?"}]}),
                  ("settled", self.now - 1, {"outcome": "interrupted"})]
        log.write_text("".join(json.dumps(
            {"record_type": "event", "recorded_at": int(at * 1000000),
             "payload": {"kind": "run", "run_id": "acme-run", "event": {
                 "kind": "user_input_prompt_" + kind, "prompt_id": "acme-prompt",
                 "tool_call_id": "acme-call", **extra}}}) + "\n"
            for kind, at, extra in events))
        self.cached(lambda providers: providers.update(meta={
            **providers["anthropic"]["accounts"]["default"], "provider": "meta"}))
        self.pane = (REPO / "tests/fixtures/muse-prompt-pane.txt").read_text()
        live = watch.live_state(self.seat, "muse", pane=self.pane, cfg=self.cfg)
        self.assertEqual((live["state"], live["hooked_event"]), ("at_prompt", "Interrupt"))
        watch.seat_account(self.cfg, self.seat, "muse", "meta", self.pane, False,
                           self.logs.append)
        self.assertEqual(self.answer()["word"], "done")
        self.assertFalse(watch.seat_read(NAME).get("usage_wait"))

    def test_pick_order_excludes_a_model_whose_only_unspent_spare_failed_auth(self):
        os.environ[config.SESSION_ENV] = NAME
        self.meters(100, 40)
        self.auth.side_effect = lambda harness, **kw: (
            kw.get("account") != "second", "fixture login")
        self.assertEqual(usage.account(self.cfg, "anthropic", model="opus"), ("default", False))
        providers = usage.collect(self.cfg)
        self.assertTrue(usage.model_exhausted(self.cfg, "opus", providers)[0])
        self.assertEqual(usage.pick_order(self.cfg, providers, ["opus"], quiet=True), [])
        # Another spare that does authenticate still leaves the model eligible.
        self.cfg["providers"]["anthropic"]["accounts"].append("third")
        config.save(self.cfg)
        self.cached(lambda p: p["anthropic"]["accounts"].update(
            third=p["anthropic"]["accounts"]["second"]))
        self.assertEqual(usage.account(self.cfg, "anthropic", model="opus"), ("third", True))
        self.assertEqual(usage.pick_order(self.cfg, usage.collect(self.cfg), ["opus"], quiet=True),
                         ["opus"])

    def test_seat_choice_and_config_screen_skip_worker_auth_probes(self):
        from agentkit import menu
        os.environ[config.SESSION_ENV] = NAME
        # Seat login spent, spare at 20% authenticates interactively but not as a worker.
        self.auth.side_effect = lambda harness, **kw: (
            kw.get("seat") is True or kw.get("account") != "second", "fixture login")
        providers = usage.collect(self.cfg)
        self.assertEqual(orch.opening_account(self.cfg, "opus", providers, prompting=False),
                         "second")
        self.assertEqual(orch.choose(self.cfg, providers)[0], "opus")
        self.assertIsNone(usage.spent_meter(self.cfg, "opus", providers))
        # Drawing the config screen from held meters runs no auth probe on the display thread.
        self.meters(30, 40)
        held = usage.held(self.cfg)
        probes = []
        self.auth.side_effect = lambda *a, **kw: (probes.append(kw) is None, "valid")
        menu.config_body(self.cfg, selected=config.active_session(self.cfg), providers=held, rows=())
        self.assertEqual(probes, [])

    def test_new_seat_and_staffing_capacity_agree_with_their_selected_login(self):
        from agentkit import staffing
        os.environ[config.SESSION_ENV] = NAME
        # Signed-out spare with a spent Fable cap must not hide default's spent/credits state from orch.choose.
        self.cached(lambda p: p["anthropic"]["accounts"]["second"]["meters"].append(
            dict(p["anthropic"]["accounts"]["second"]["meters"][0],
                 name="weekly_scoped", scope="Fable", used=100)))
        self.cached(lambda p: p["openai"].update(
            meters=[dict(p["anthropic"]["accounts"]["second"]["meters"][0], name="weekly")]))
        self.auth.side_effect = lambda harness, **kw: (
            kw.get("account") != "second", "fixture login")
        for credits in (0, 12):
            self.cached(lambda p: p["anthropic"]["accounts"]["default"].update(credits=credits))
            model, why = orch.choose(self.cfg, usage.collect(self.cfg))
            self.assertEqual((model, why.startswith("WARN")), ("opus", credits == 0))
            if credits:
                self.assertIn("12 credits left", why)
            with patch.object(orch, "fresh_command", return_value=(["true"], None)) as launch:
                orch.create(self.cfg, "next-seat", self.root, prompting=False, dry_run=True)
            self.assertEqual(launch.call_args.args[1], "opus")
        # Staffing capacity reads model_budget off the worker's selected login.
        available = [("opus", "anthropic")]
        for spare_ok, used, want_login, want_models in (
                (False, 40, "default", available),
                (True, 99, "second", [])):
            self.meters(30, used)
            self.cached(lambda p: p["anthropic"]["accounts"]["second"]["meters"][0].update(
                name="session", window_secs=usage.SESSION_SECS))
            if spare_ok:
                self.cached(lambda p: p["anthropic"]["accounts"]["default"]["meters"].append(
                    dict(p["anthropic"]["accounts"]["default"]["meters"][0],
                         name="weekly_scoped", scope="Fable", used=100)))
            self.auth.side_effect = lambda harness, **kw: (
                kw.get("account") != "second" or spare_ok, "fixture login")
            providers = usage.collect(self.cfg)
            self.assertEqual(usage.account(self.cfg, "anthropic", "opus"), (want_login, True))
            self.assertEqual(staffing.executable_models(self.cfg, providers, ["opus"], self.now),
                             want_models)
            self.assertEqual(staffing.reviewable_models(self.cfg, providers, ["opus"], self.now),
                             want_models)
        # Capacity checks exhaustion and budget on the same login: expiring spare auth cannot
        # split exhaustion onto the spare and weekly budget onto the exhausted seat login.
        self.meters(30, 40)
        self.cached(lambda p: (
            p["anthropic"]["accounts"]["default"]["meters"].append(dict(
                p["anthropic"]["accounts"]["default"]["meters"][0],
                name="session", window_secs=usage.SESSION_SECS, used=100)),
            p["anthropic"]["accounts"]["second"]["meters"][0].update(
                name="session", window_secs=usage.SESSION_SECS)))
        providers = usage.collect(self.cfg)
        for capacity in (staffing.executable_models, staffing.reviewable_models):
            replies = iter((True,))
            self.auth.side_effect = lambda harness, **kw: (
                kw.get("account") != "second" or next(replies, False), "fixture login")
            self.assertEqual(capacity(self.cfg, providers, ["opus"], self.now), [])

    def test_failed_turn_fact_is_read_once_per_pass(self):
        config.save_session(self.cfg, NAME, "spark", ["spark"], {"cwd": str(self.root)})
        working, lock = "◇ Thinking (0s · esc to interrupt)", watch.state_lock
        stall = (REPO / "tests/fixtures/muse-stall-pane.txt").read_text()
        for at, words, recheck in ((self.now - 5, "API error 429: usage limit", working),
                                   (self.now + 2, "API error 503: server error", stall)):
            config.hook_facts_path(NAME).unlink(missing_ok=True)
            watch.seat_write(NAME, state="working", began=self.now, usage_wait={
                "since": self.now - 10, "until": self.now - 2, "reason": "meta out of usage"})
            config.record_hook_fact(NAME, {"session": NAME, "event": "StopFailure", "kind": "",
                                           "at": at, "text": words})
            config.write_latch(config.stop_path(NAME), {"turn": self.now})

            @contextmanager
            def arrive():
                config.record_hook_fact(NAME, {
                    "session": NAME, "event": "StopFailure", "kind": "", "at": self.now + 5,
                    "text": "API error 429: You've hit your usage limit. (rate_limit_error)"})
                with lock():
                    yield
            with (patch.object(usage, "collect", return_value={"meta": {"meters": []}}),
                  patch.object(orch, "resumable", return_value=False),
                  patch.object(watch, "state_lock", arrive),
                  patch.object(orch, "find", return_value=self.seat),
                  patch.object(watch, "pane_text", return_value=recheck)):
                watch.seat_account(self.cfg, self.seat, "muse", "meta", working, False,
                                   self.logs.append, records=[])
            self.assertIsNone(watch.seat_read(NAME).get("usage_wait"))

    def test_a_prompt_after_the_failed_turn_read_finishes_the_moved_pass(self):
        self.cfg["providers"]["meta"]["accounts"] = ["default", "second"]
        config.save_session(self.cfg, NAME, "spark", ["spark"], {
            "cwd": str(self.root), "account": "second"})
        self.pane = (REPO / "tests/fixtures/muse-prompt-pane.txt").read_text()
        refusal = "API error 429: You've hit your usage limit. (rate_limit_error)"
        lock, read_cue = watch.state_lock, watch.error_said
        readings = {"meta": {"accounts": {"default": {"meters": []}, "second": {"meters": []}}}}
        for stage in ("collect", "cue", "lock"):
            watch.seat_write(NAME, state="at_prompt", hooked_at=self.now - 1, usage_wait=None,
                             midturn={"account": True, "at": self.now - 3},
                             usage_refusal={"line": refusal, "at": self.now - 4, "handled": True})
            config.write_latch(config.stop_path(NAME), {"turn": self.now - 2})
            config.record_hook_fact(NAME, {"session": NAME, "event": "StopFailure", "kind": "",
                                           "at": self.now - 1, "text": refusal})
            stamp = lambda: config.write_latch(config.stop_path(NAME), {"turn": self.now})
            collect = lambda _cfg, at=stage: (stamp() if at == "collect" else None, readings)[1]
            take_cue = lambda *a, at=stage: (stamp() if at == "cue" else None, read_cue(*a))[1]

            @contextmanager
            def take_lock(at=stage):
                if at == "lock":
                    stamp()
                with lock():
                    yield
            with (patch.object(usage, "collect", side_effect=collect),
                  patch.object(orch, "resumable", return_value=False),
                  patch.object(orch, "find", return_value=self.seat),
                  patch.object(watch, "state_lock", take_lock),
                  patch.object(watch, "error_said", take_cue),
                  patch.object(usage, "mark_exhausted", wraps=usage.mark_exhausted) as park):
                watch.seat_account(self.cfg, self.seat, "muse", "meta", self.pane, False,
                                   self.logs.append, records=[])
            self.assertEqual((park.call_count, bool(watch.seat_read(NAME).get("usage_wait"))),
                             (1, True), stage)

    def test_a_spinner_on_screen_does_not_hide_a_fresh_failed_turn_refusal(self):
        self.cfg["providers"]["meta"]["accounts"] = ["default", "second"]
        config.save_session(self.cfg, NAME, "spark", ["spark"], {
            "cwd": str(self.root), "account": "second"})
        refusal = "API error 429: You've hit your usage limit. (rate_limit_error)"
        working = (REPO / "tests/fixtures/muse-working-pane.txt").read_text()
        stale_pane = working.replace("\n────────────────", f"\n{refusal}\n\n────────────────", 1)
        readings = {"meta": {"accounts": {"default": {"meters": []}, "second": {"meters": []}}}}
        for label, pane, event, text, fact_at, midturn, want in (
                ("unmoved StopFailure with spinner", working, "StopFailure", refusal,
                 self.now - 1, None, (1, True)),
                ("moved StopFailure with spinner", working, "StopFailure", refusal,
                 self.now - 1, {"account": True, "at": self.now - 3}, (1, True)),
                ("old StopFailure before prompt", stale_pane, "StopFailure", refusal,
                 self.now - 5, None, (0, False)),
                ("wordless StopFailure with spinner and stale refusal on pane", stale_pane,
                 "StopFailure", "", self.now - 1, None, (0, False)),
                ("non-failed Stop with spinner and stale refusal on pane", stale_pane,
                 "Stop", "", self.now - 1, None, (0, False))):
            with self.subTest(label):
                self.pane = pane
                config.hook_facts_path(NAME).unlink(missing_ok=True)
                config.write_latch(config.stop_path(NAME), {"turn": self.now - 2})
                config.record_hook_fact(NAME, {"session": NAME, "event": event, "kind": "",
                                               "at": fact_at, "text": text})
                watch.look_at(self.seat, cfg=self.cfg, pane=self.pane, now=self.now)
                watch.seat_write(NAME, usage_wait=None, midturn=midturn,
                                 usage_refusal={"line": refusal, "handled": True,
                                                "at": self.now - 4})
                with (patch.object(usage, "collect", return_value=readings),
                      patch.object(orch, "resumable", return_value=False),
                      patch.object(orch, "find", return_value=self.seat),
                      patch.object(usage, "mark_exhausted", wraps=usage.mark_exhausted) as park):
                    watch.seat_account(self.cfg, self.seat, "muse", "meta", self.pane, False,
                                       self.logs.append, records=[])
                self.assertEqual((park.call_count, bool(watch.seat_read(NAME).get("usage_wait"))),
                                 want)

    def test_a_recorded_harness_spinner_only_rearms_matching_failed_turn_words(self):
        prior = "Claude AI usage limit reached|1800003600"
        self.pane = "✻ Moonwalking… (10s · ↓ 207 tokens)\n\n❯"
        for label, kind, text, want in (
                ("other failure words with older quota error in record",
                 "", "API Error: 529 Overloaded", (0, False)),
                ("matching quota failure words with spinner still drawn",
                 "", prior, (1, True)),
                ("matching quota failure words with running subagent and spinner still drawn",
                 "background", prior, (1, True))):
            with self.subTest(label):
                self.meters(20, 20)
                config.hook_facts_path(NAME).unlink(missing_ok=True)
                config.write_latch(config.stop_path(NAME), {"turn": self.now - 2})
                config.record_hook_fact(NAME, {"session": NAME, "event": "StopFailure",
                                               "kind": kind, "at": self.now - 1, "text": text})
                watch.look_at(self.seat, cfg=self.cfg, pane=self.pane, now=self.now)
                watch.seat_write(NAME, usage_wait=None,
                                 usage_refusal={"line": prior, "handled": True,
                                                "at": self.now - 4})
                with (patch.object(watch, "recorded_error", return_value=prior),
                      patch.object(orch, "resumable", return_value=False),
                      patch.object(orch, "find", return_value=self.seat),
                      patch.object(usage, "mark_exhausted", wraps=usage.mark_exhausted) as park):
                    watch.seat_account(self.cfg, self.seat, "claude", "anthropic", self.pane,
                                       False, self.logs.append, records=[])
                self.assertEqual((park.call_count, bool(watch.seat_read(NAME).get("usage_wait"))),
                                 want)

    def test_opencode_seat_move_and_switch_ask_only_about_its_own_provider(self):
        for name, prov in (("alpha", "acme"), ("gamma", "beta")):
            self.cfg["models"][name] = dict(harness="opencode", provider=prov, model=f"{prov}/{name}", effort="high")
        self.cfg["providers"].update(acme={"mode": "subscription", "accounts": ["default", "second"]},
                                     beta={"mode": "subscription"})
        config.save(self.cfg)
        config.save_session(self.cfg, NAME, "alpha", ["alpha"], {"cwd": str(self.root), "conversation": "ses_acme1", "account": "default"})
        self.pane = (REPO / "tests/fixtures/opencode-prompt-pane.txt").read_text()
        self.cached(lambda p: p.update(acme={"accounts": {
            "default": {"provider": "acme", "meters": [], "exhausted_until": self.now + 3600},
            "second": {"provider": "acme", "meters": []}}}, beta={"provider": "beta", "meters": []}))
        asked = []
        self.auth.side_effect = lambda h, seat=False, account=None, provider=None: (
            asked.append((h, seat, account, provider)) is None and account == "second" and provider == "acme", "fake")
        with patch.object(orch, "command", return_value=["true"]):
            self.tick()
            self.assertEqual(config.session_records()[NAME]["account"], "second")
            self.assertEqual(orch._switch_plan(self.cfg, NAME, "alpha", {}), ("", "second"))
        self.assertEqual(asked, [("opencode", True, "second", "acme")] * 2)

    def test_settlement_aborts_when_the_tracked_pane_leaves_the_seat_during_usage_read(self):
        self.meters(10, 20)
        for owned in (True, False):
            with self.subTest(owned=owned):
                self.commands.clear()
                self.typed.clear()
                self.pane = "❯"
                watch.seat_write(NAME, state="at_prompt", usage_wait={
                    "reason": "anthropic out of usage", "continue": True, "since": self.now - 60})
                active = ["%7"]
                real_collect = usage.collect

                def moved_during_read(cfg):
                    active[0] = "%9"
                    return real_collect(cfg)

                with patch.object(orch, "harness_pane", side_effect=lambda *_a: active[0]), \
                        patch.object(orch, "resumable", return_value=owned), \
                        patch.object(usage, "collect", side_effect=moved_during_read):
                    watch.settle_account(self.cfg, self.seat, self.logs.append, records=[])
                self.assertEqual((self.commands, self.typed), ([], []))
                self.assertIsNotNone(watch.seat_read(NAME)["usage_wait"])

    def test_settlement_aborts_if_a_same_named_legacy_seat_replaces_the_managed_one(self):
        self.meters(10, 20)
        self.pane = "❯"
        watch.seat_write(NAME, state="at_prompt", usage_wait={
            "reason": "anthropic out of usage", "continue": True, "since": self.now - 60})
        legacy = dict(self.seat, legacy=True)
        found = [self.seat]
        real_collect = usage.collect

        def replaced_during_read(cfg):
            found[0] = legacy
            return real_collect(cfg)

        with patch.object(orch, "find", side_effect=lambda _n: found[0]), \
                patch.object(orch, "harness_pane", return_value="%7"), \
                patch.object(orch, "resumable", return_value=False), \
                patch.object(usage, "collect", side_effect=replaced_during_read):
            watch.settle_account(self.cfg, self.seat, self.logs.append, records=[])
        self.assertEqual((self.commands, self.typed), ([], []))
        self.assertIsNotNone(watch.seat_read(NAME)["usage_wait"])

    def test_a_fresh_refusal_books_before_reopening_on_a_continue_with_model(self):
        self.meters(20, 100)
        self.cfg["models"]["acme-any"] = {**self.cfg["models"]["opus"], "model": config.DEFAULT_MODEL}
        self.cfg["models"]["acme-two"] = {**self.cfg["models"]["opus"], "model": "acme-two"}
        config.save(self.cfg)
        config.update_session(NAME, continue_with={"orchestrator": ["acme-any"]})
        self.pane = "❯"
        refusal = "Claude AI usage limit reached|1800003600"
        with patch.object(watch, "recorded_error", return_value=refusal), \
                patch.object(orch, "resume_command", return_value=(["true"], None, True)):
            outcome = watch.seat_account(self.cfg, self.seat, "claude", "anthropic", self.pane,
                                         False, self.logs.append, records=[])
        record = config.session_records()[NAME]
        reading = usage.collect(self.cfg)["anthropic"]["accounts"]["default"]
        self.assertEqual((outcome, record["orchestrator"], record["account"], self.commands),
                         ("spent", "opus", "default", []))
        self.assertTrue(watch.spent_on(self.cfg, "acme-any", "anthropic", reading))
        # Where another login has room for the fallback, a fresh refusal reopens there at once
        # when the field is empty, and holds the move while booking the refusal over a draft.
        draft = ((REPO / "tests/fixtures/claude-draft-pane.txt").read_text()
                 .replace(r"\u001b", "\x1b").replace(r"\n", "\n"))
        self.assertTrue(watch.composer_draft("claude", draft))
        for pane_before in ("❯", draft):
            with self.subTest(draft=pane_before != "❯"):
                self.commands.clear()
                self.meters(20, 20)
                self.cached(lambda p: [
                    p["anthropic"]["accounts"][login]["meters"].append(
                        dict(p["anthropic"]["accounts"][login]["meters"][0],
                             name="weekly_scoped", scope=scope, used=100))
                    for login, scope in (("default", "Two"), ("second", "Opus"))])
                watch.seat_write(NAME, usage_wait=None, usage_refusal=None, midturn=None)
                config.update_session(NAME, orchestrator="opus", account="default", back_to=None,
                                      auto_moved_at=None, continue_with={"orchestrator": ["acme-two"]})
                with patch.object(watch, "recorded_error", return_value=refusal), \
                        patch.object(orch, "resume_command", return_value=(["true"], None, True)):
                    self.pane = pane_before
                    outcome = watch.seat_account(self.cfg, self.seat, "claude", "anthropic",
                                                 self.pane, False, self.logs.append, records=[])
                    if pane_before != "❯":
                        self.assertEqual((config.session_records()[NAME]["orchestrator"],
                                          self.commands,
                                          bool(watch.seat_read(NAME).get("usage_wait")),
                                          list(usage.pick_order(self.cfg, usage.collect(self.cfg),
                                                                ["opus"], quiet=True))),
                                         ("opus", [], True, []))
                        self.pane = "❯"
                        outcome = watch.seat_account(self.cfg, self.seat, "claude", "anthropic",
                                                     self.pane, False, self.logs.append, records=[])
                record = config.session_records()[NAME]
                self.assertEqual((outcome, record["orchestrator"], record["account"],
                                  record.get("back_to"), len(self.commands)),
                                 ("relaunched", "acme-two", "second", "opus", 1))


if __name__ == "__main__":
    unittest.main()
