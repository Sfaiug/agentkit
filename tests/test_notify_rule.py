"""v5d: Discord hears only an orchestrator needing the owner, and a job that is done.

Offline: every send is a patched urlopen, every seat state is a fake, every pane write is a
patched tmux call.  Nothing here touches a real webhook, a real tmux server or the network.
"""

from contextlib import ExitStack, nullcontext, redirect_stderr, redirect_stdout
import io
import itertools
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from fixtures.sandbox import REPO, SHM
from agentkit import config, handback, notify, orch, run, watch
from agentkit import record

PR = "https://github.com/other/theirs/pull/7"
SHA = "b" * 40
# a line of a seat's plan it owes: a seat that went on its own is the owner's only while it
# owes work
OWED = "- [ ] the parser reads both schemas · check: `false` · acme · written 2026-10-14 09:00\n"
WEBHOOK = "https://discord.invalid/api/webhooks/owner/secret?thread_id=42"
SINK = "https://sink.invalid/api/webhooks/suite/token"
TASK = """---
repo: /nowhere
base: main
---
# Fix the parser

## Goal
Nothing: this run is a fixture.

## Done when
```bash
true
```
"""


class Rule(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-v5d-", dir=SHM)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        home = self.root / ".agentkit"
        for name in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK"):
            self.stack.enter_context(patch.object(config, name,
                                                  home if name == "HOME" else home / name.lower()))
        self.stack.enter_context(patch.object(config, "CODE", self.root / "code"))
        config.ensure_dirs()
        self.diversions = self.root / "notify-diversions.log"
        # CLAUDE_CONFIG_DIR emptied: the host's own Claude login would answer the seat's `auth`
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "CLAUDE_CONFIG_DIR": "", "AGENTKIT_DISCORD_WEBHOOK": WEBHOOK,
            "AGENTKIT_DISCORD_USER_ID": "42", "AK_RUN_ROLE": "", "AK_RUN_LOG": "",
            notify.SINK_ENV: "", config.RUN_DIR_ENV: "", config.SESSION_ENV: "seat",
            notify.SINK_LOG_ENV: str(self.diversions),
            "AGENTKIT_TMUX_SOCKET": "agentkit-test", "TMUX_TMPDIR": str(self.root / "sockets")}))
        (self.root / "sockets").mkdir(mode=0o700)
        self.requests = []          # (url, payload) of every HTTP request that was attempted
        self.tmux = []              # every tmux command the watcher ran
        self.log = []
        self.stack.enter_context(patch("urllib.request.urlopen",
                                       side_effect=self.urlopen))
        self.stack.enter_context(patch.object(orch, "tmux_out", side_effect=self.tmux_out))
        self.stack.enter_context(patch.object(orch, "sessions", return_value=[]))
        self.out = self.stack.enter_context(redirect_stdout(io.StringIO()))
        self.err = self.stack.enter_context(redirect_stderr(io.StringIO()))

    # --- the fixtures the rule is measured against --------------------------

    def urlopen(self, req, **kwargs):
        self.requests.append((req.full_url, json.loads(req.data) if req.data else None))
        return io.BytesIO(b'{"id":"1234"}')

    def tmux_out(self, *args, **kwargs):
        self.tmux.append(list(args))
        return 0, ""

    @property
    def posts(self):
        """Every Discord card that was actually sent, whatever webhook it went to."""
        return [payload for url, payload in self.requests if payload and "username" in payload]

    def typed(self):
        """The literal lines the watcher typed into a seat."""
        return [args[-1] for args in self.tmux if args[:2] == ["send-keys", "-t"] and "-l" in args]

    def seat(self, name="seat"):
        return {"name": name, "legacy": False}

    def stall_tick(self, word, pane="API Error: 500", auth=None, dry_run=False):
        """One watch tick over a seat that has been showing the same error for an hour."""
        now = time.time()
        state = watch.load_state()
        state["stalls"]["seat"] = {"since": now - watch.GIVE_UP - 1, "pane": pane,
                                   "changed_at": now - watch.GIVE_UP - 1, "stall_line": pane,
                                   "stall_at": now - watch.GIVE_UP - 1}
        with patch.object(orch, "sessions", return_value=[self.seat()]), \
                patch.object(watch, "seat_model", return_value=("claude", "anthropic")), \
                patch.object(watch, "pane_text", return_value=pane), \
                patch.object(watch, "live_state", return_value={"state": word}), \
                patch.object(watch, "seat_read", return_value={"state": word}), \
                patch.object(watch, "auth_expired_on", return_value=auth), \
                patch.object(watch, "type_into", side_effect=AssertionError("typed into a seat")):
            watch.health(config.load(), state, dry_run, self.log.append)
        return state

    def decision(self, pr_state, decision=None, session="seat", seat=None):
        """One watch tick over one of our own PRs the maintainer has decided about."""
        state = {"reviewed": {}, "own": {}}
        view = {"state": pr_state, "reviewDecision": decision, "title": "Fix the parser",
                "number": 7}
        with patch.object(watch, "own_prs", return_value={PR: session}), \
                patch.object(watch, "gh_json", return_value=(view, "")), \
                patch.object(orch, "find", return_value=seat), \
                patch.object(watch, "at_prompt", return_value=True), \
                patch.object(watch, "pane_unread", return_value=False), \
                patch.object(watch, "composer_holds", return_value="empty"), \
                patch.object(watch, "type_checked", side_effect=self.type_checked):
            watch.outgoing(state, "me", False, self.log.append)
        return state

    def type_checked(self, session, text, log, *_args, **_kw):
        """The confirmed send into a seat at its quiet prompt, minus tmux: the keys it would send."""
        self.tmux.append(["send-keys", "-t", session["name"], "-l", text])
        return True

    def finished_run(self, name="20260915-0001-fix-the-parser", worktree=True):
        """A run that opened a PR from a fork and is waiting for the maintainer."""
        run_dir = config.RUNS / name
        run_dir.mkdir(parents=True)
        (run_dir / "task.md").write_text(TASK)
        wt = self.root / "wt" / name
        if worktree:
            wt.mkdir(parents=True)
        state = {"run_id": run_dir.name, "title": "Fix the parser", "state": "pass",
                 "verdict": "PASS", "rounds": 1, "round_summaries": [], "findings": "",
                 "branch": "ak/fix-the-parser", "base_sha": "a" * 40, "pr": PR, "foreign": True,
                 "merged": False, "merge_note": "waiting for the maintainer",
                 "worktree": str(wt), "executor": "opus", "reviewer": "astra",
                 "launched_session": "seat"}
        record.save_state(run_dir, state)
        run.write_result(run_dir, state, ["true"])
        return run_dir

    # --- (a) our own PRs ----------------------------------------------------

    def test_v5d_pr_lifecycle_never_reaches_discord_and_lands_in_a_live_seat(self):
        for pr_state, decision, expected in (
                ("MERGED", None, "merged by the maintainer"),
                ("CLOSED", None, "closed by the maintainer without a merge"),
                ("OPEN", "CHANGES_REQUESTED", "the maintainer requested changes")):
            with self.subTest(pr_state=pr_state):
                self.tmux.clear()
                state = self.decision(pr_state, decision, seat=self.seat())
                lines = self.typed()
                # a merge is routine: on the run, typed into no seat (`handback.routine_ending`)
                self.assertEqual(len(lines), 0 if pr_state == "MERGED" else 1, lines)
                for line in lines:
                    self.assertIn(expected, line)
                    self.assertIn(PR, line)
                    self.assertIn("PR #7 Fix the parser", line)
                own = state["own"][PR]
                self.assertEqual(own["done"] if pr_state != "OPEN" else own["decision"],
                                 True if pr_state != "OPEN" else "CHANGES_REQUESTED")
        self.assertEqual(self.requests, [])
        self.assertFalse(list(notify.outbox().glob("*.json")) if notify.outbox().exists() else [])
        self.assertIsNone(notify.last("seat"))

    def test_v5d_pr_lifecycle_without_a_live_seat_lands_on_the_run(self):
        for pr_state, expected, worktree in (
                ("MERGED", "merged by the maintainer", True),
                ("CLOSED", "closed by the maintainer without a merge", False)):
            with self.subTest(pr_state=pr_state):
                for stale in config.RUNS.glob("*"):
                    shutil.rmtree(stale)
                run_dir = self.finished_run(f"20260915-0001-{pr_state.lower()}", worktree)
                state = self.decision(pr_state, seat=None)
                saved = record.read_state(run_dir)
                self.assertEqual(saved["merge_note"], f"PR #7 Fix the parser: {expected}")
                self.assertEqual(saved["merged"], pr_state == "MERGED")
                result = (run_dir / "result.md").read_text()
                self.assertIn(expected, result)
                # a run whose worktree is gone keeps the result it had and adds to it
                self.assertIn("## Diff stat", result)
                self.assertEqual("## The maintainer decided" in result, not worktree)
                self.assertTrue(state["own"][PR]["done"])
        self.assertEqual((self.requests, self.typed()), ([], []))

    def test_v5d_pr_lifecycle_with_live_seat_records_on_run_and_tells_seat_once(self):
        for pr_state, decision, expected, worktree in (
                ("MERGED", None, "merged by the maintainer", True),
                ("CLOSED", None, "closed by the maintainer without a merge", False),
                ("OPEN", "CHANGES_REQUESTED", "the maintainer requested changes", True)):
            with self.subTest(pr_state=pr_state):
                for stale in config.RUNS.glob("*"):
                    shutil.rmtree(stale)
                self.tmux.clear()
                run_dir = self.finished_run(f"20260915-0001-{pr_state.lower()}", worktree)
                with patch.object(handback, "start_followups") as starts:
                    state = self.decision(pr_state, decision, seat=self.seat())
                lines = self.typed()
                self.assertEqual(len(lines), 0 if pr_state == "MERGED" else 1, lines)
                for line in lines:
                    self.assertIn(expected, line)
                saved = record.read_state(run_dir)
                self.assertEqual(saved["merge_note"], f"PR #7 Fix the parser: {expected}")
                self.assertEqual(saved["merged"], pr_state == "MERGED")
                self.assertIn(expected, (run_dir / "result.md").read_text())
                own = state["own"][PR]
                if pr_state == "OPEN":
                    self.assertEqual(own["decision"], "CHANGES_REQUESTED")
                else:
                    self.assertTrue(own["done"])
                self.assertEqual(starts.call_count, 1 if pr_state == "MERGED" else 0)
        self.assertEqual(self.requests, [])

    def test_v5d_pr_retry_after_failed_typing_records_and_starts_once(self):
        text = "PR #7 Fix the parser: merged by the maintainer"
        run_dir = self.finished_run("20260915-0001-merged")
        with patch.object(watch, "type_at_prompt") as typ, \
                patch.object(orch, "find", return_value=self.seat()), \
                patch.object(handback, "start_followups") as starts:
            # a merge is routine: the run learns it, and no seat is owed a line
            self.assertTrue(watch.say(False, self.log.append, text, PR, "seat", merged=True))
            self.assertTrue(watch.say(False, self.log.append, text, PR, "seat", merged=True))
            self.assertEqual((typ.call_count, starts.call_count), (0, 1))
        saved = record.read_state(run_dir)
        self.assertEqual((saved["merge_note"], saved["merged"]), (text, True))
        self.assertEqual(len([line for line in self.log
                              if line.startswith("recorded on run")]), 1, self.log)
        # a decision that starts no fix runs still records only once
        for stale in config.RUNS.glob("*"):
            shutil.rmtree(stale)
        self.log.clear()
        run_dir = self.finished_run("20260915-0001-changes")
        changes = "PR #7 Fix the parser: the maintainer requested changes"
        real_record = handback.record_decision
        records = []

        def counting(*args, **kwargs):
            records.append(1)
            return real_record(*args, **kwargs)

        with patch.object(watch, "type_at_prompt", side_effect=[False, True]) as typ, \
                patch.object(orch, "find", return_value=self.seat()), \
                patch.object(handback, "record_decision", side_effect=counting):
            self.assertFalse(watch.say(False, self.log.append, changes, PR, "seat"))
            self.assertEqual(record.read_state(run_dir)["merge_note"], changes)
            self.assertTrue(watch.say(False, self.log.append, changes, PR, "seat"))
            self.assertEqual((typ.call_count, len(records)), (2, 1))

    # --- (b, c) the hourly alerts ------------------------------------------

    def test_v5d_an_hour_of_stall_at_its_prompt_asks_once(self):
        # an error that ends a turn leaves the seat at its prompt: no sign anyone opened it
        state = self.stall_tick("at_prompt")
        self.assertEqual(len(self.posts), 1, self.posts)
        self.assertEqual(self.posts[0]["content"], "🙋 Needs you · seat <@42>")
        self.assertEqual(notify.last("seat")["kind"], "needs")
        self.assertTrue(state["stalls"]["seat"]["told"])   # and the nudging stops
        self.stall_tick("at_prompt")
        self.assertEqual(len(self.posts), 1, self.posts)

    def test_a_stall_s_alert_goes_out_once_whatever_its_seat_does_meanwhile(self):
        """Each row: what a look finds, how long after the last one, and the alerts and terminal notices so far."""
        quiet, turn = ({"state": word, "hooked": word, "usage_wait": None} for word in ("at_prompt", "working"))
        asks = {**quiet, "state": "asking", "authority": "hook", "evidence": "Make a.txt?"}
        spent, moved = ({**quiet, "usage_wait": {"reason": "out of usage", "since": 9, **end}} for end in ({"until": 9e9}, {}))
        clock, shown, *_ = [self.stack.enter_context(patch.object(where, name, return_value=what)) for where, name, what in (
            (time, "time", time.time()), (notify, "terminal_notice", True), (notify, "installed_at", time.time() + 1),
            (watch, "seat_model", ("claude", "anthropic")))]
        with patch("urllib.request.urlopen", side_effect=OSError):      # Discord takes none yet, and then comes an update
            self.stall_tick("at_prompt")
        for found, after, sent, told in (
                (turn, 9, 0, 1), (asks, 9, 0, 1), (quiet, 9, 0, 1), (quiet, 99, 1, 1), (turn, 9, 1, 1), (quiet, 9, 1, 1), (quiet, 99, 1, 1), (spent, 9, 1, 1),
                (quiet, 99, 1, 1), (asks, 9, 1, 1), (asks, 55, 1, 1), (quiet, 9, 1, 1), (asks, 50, 1, 1), (asks, 99, 2, 2), (quiet, 99, 2, 2),
                (asks, 99, 2, 2), (turn, 9, 2, 2), (quiet, 9, 2, 2), (moved, 9, 2, 2), (moved, 99, 3, 3), (turn, 9, 3, 3), (quiet, 99, 3, 3)):
            clock.return_value += after
            watch.seat_write("seat", **found)
            notify.transition("seat", seat=self.seat())
            self.assertEqual((len(self.posts), shown.call_count), (sent, told), (found, self.log))
        notify.shaped("needs", "It is refused again.", session="seat", event_id="stall:seat:9")     # while that one stands
        self.assertEqual(len(self.posts), 3)

    def test_a_stall_s_alert_goes_out_once_past_a_dialog_s_card_a_full_disk_and_an_update(self):
        clock, shown, _ = [self.stack.enter_context(patch.object(where, name, return_value=what)) for where, name, what in (
            (time, "time", time.time()), (notify, "terminal_notice", True), (watch, "seat_model", ("claude", "anthropic")))]

        def look(word, after):
            clock.return_value += after
            watch.seat_write("seat", state=word, hooked="at_prompt", authority="hook",
                             evidence="Make a.txt?" if word == "asking" else "")
            notify.transition("seat", seat=self.seat())
            notify.retry_pending()

        def stall(number):
            return notify.shaped("needs", f"Stalled, {number}", session="seat", event_id=f"stall:seat:{number}")

        with patch.object(notify, "_write_event", side_effect=OSError("disk full")):
            self.assertEqual(stall(1), 1)
        self.assertEqual(shown.call_count, 0)
        with patch("urllib.request.urlopen", side_effect=OSError):
            stall(1)
            look("asking", 5)
        look("asking", 90)
        self.assertEqual(len(self.posts), 1, self.posts)       # the dialog's own card
        look("at_prompt", 30)
        look("at_prompt", 3600)
        self.assertEqual((len(self.posts), shown.call_count), (2, 2), self.posts)
        # due first behind a dialog's card, which Discord has not taken when the dialog closes
        look("working", 9)
        stall(2)
        with patch("urllib.request.urlopen", side_effect=OSError):
            look("asking", 9)
            look("asking", 90)
        for after in (300, 3600, 3600):
            look("at_prompt", after)
        self.assertEqual(len(self.posts), 3, self.posts)
        self.assertEqual(notify._read_event(notify._page_id("stall:seat:2", stall=True))["status"], "delivered")
        # queued under a test's marker, it never reaches the owner
        look("working", 9)
        with patch.dict(os.environ, {notify.SINK_ENV: SINK}), patch("urllib.request.urlopen", side_effect=TimeoutError):
            stall(3)
            look("at_prompt", 90)
            look("at_prompt", 90)
        for word in ("at_prompt", "working", "at_prompt", "at_prompt"):
            look(word, 3600)
        self.assertEqual(len(self.posts), 3, self.posts)

    def test_a_stall_s_alert_the_version_before_sent_as_a_card_goes_out_once(self):
        """Whether Discord took the card, its seat took a turn since, or it was marked sent."""
        clock, shown, _ = [self.stack.enter_context(patch.object(where, name, return_value=what)) for where, name, what in (
            (time, "time", time.time()), (notify, "terminal_notice", True), (watch, "seat_model", ("claude", "anthropic")))]
        for number, (down, turn, marked) in enumerate(itertools.product((False, True), repeat=3), 1):
            with self.subTest(down=down, turn=turn, marked=marked):
                clock.return_value += 90
                text = f"Stalled, {number}"
                with notify.session_lock("seat"):
                    notify.record("seat", "needs", text, source=f"stall:seat:{number}", watcher=True)
                    card = {"word": "needs you", "since": clock.return_value, "episode": f"old{number}", "sent": False}
                    with patch("urllib.request.urlopen", side_effect=OSError) if down else nullcontext():
                        notify._send_card("seat", "needs", card, {"reason": text})
                    notify._card_write("seat", {**card, "sent": marked})
                old = notify.outbox() / f"{notify._card_key(card['episode'])}.json"
                read = Path.read_text

                def unreadable(path, *args, **kwargs):
                    if path == old:
                        raise OSError("I/O error")
                    return read(path, *args, **kwargs)

                with patch.object(notify, "installed_at", return_value=clock.return_value + 1):
                    for word in ("working" if turn else "at_prompt", "at_prompt", "at_prompt", "at_prompt"):
                        clock.return_value += 90
                        watch.seat_write("seat", state=word, hooked=word)
                        with patch.object(Path, "read_text", unreadable):
                            notify.transition("seat", seat=self.seat())
                        notify.transition("seat", seat=self.seat())
                        notify.retry_pending()
                self.assertEqual((len(self.posts), shown.call_count), (number, number), self.log)

    def test_v5d_an_hour_of_stall_on_a_working_seat_asks_once(self):
        state = self.stall_tick("working")
        # the seat is mid-turn, so the word is working: the question is asked and
        # latched, but no card is queued until the word turns
        self.assertEqual(self.posts, [])
        # the stuck words still reach the record and the log, never Discord
        self.assertIn("API Error", notify.last("seat")["text"])
        self.assertIn("press this session's number", notify.last("seat")["text"])
        self.assertEqual(notify.last("seat")["kind"], "needs")
        self.assertTrue(state["stalls"]["seat"]["told"])
        self.stall_tick("working")            # a second tick latches nothing new
        self.assertEqual(self.posts, [])
        self.assertEqual(notify.last("seat")["kind"], "needs")

    def test_v5d_an_hour_of_no_progress_at_all_obeys_the_same_gate(self):
        pane = "Error: unable to continue; the connection was lost"
        for word, expected in (("at_prompt", 0), ("asking", 1)):
            with self.subTest(word=word):
                self.requests.clear()
                config.notify_path("seat").unlink(missing_ok=True)
                watch.save_state({"reviewed": {}, "own": {}, "stalls": {}, "seen_at": {}})
                self.stall_tick(word, pane=pane)
                self.assertEqual(len(self.posts), expected, self.posts)
        self.assertIn("is stuck with no progress for an hour", notify.last("seat")["text"])

    # --- (d, e) the needs-you the rule keeps -------------------------------

    def test_v5d_auth_expiry_asks_the_owner_even_on_an_idle_seat(self):
        state = self.stall_tick("at_prompt", pane="Please run /login",
                                auth="Please run /login")
        self.assertEqual(len(self.posts), 1, self.posts)
        self.assertEqual(self.posts[0]["content"], "🙋 Needs you · seat <@42>")
        self.assertIn("needs login", notify.last("seat")["text"])
        self.assertEqual(state["stalls"]["seat"]["kind"], "auth")

    def test_v5d_the_inbox_merge_question_asks_the_owner(self):
        question = "Merge PR #9 by bob? yes/no"
        composer = [""]

        def tmux_out(*args, **kwargs):
            """The inbox seat draws what is typed into its composer until its Enter takes it."""
            if args[0] == "send-keys":
                composer[0] = args[-1] if "-l" in args else ""
            self.tmux_out(*args, **kwargs)
            return 0, f"❯ {composer[0]}" if args[0] == "capture-pane" else ""

        with patch.object(orch, "ensure", return_value=False), \
                patch.object(orch, "find", return_value=self.seat("inbox")), \
                patch.object(orch, "tmux_out", side_effect=tmux_out), \
                patch.object(watch, "seat_model", return_value=("claude", "anthropic")), \
                patch.object(config, "resolve_session", side_effect=lambda name: name):
            self.assertEqual(watch.ask_inbox(config.load(), question, PR, SHA, self.log.append), 0)
        self.assertEqual(len(self.posts), 1, self.posts)
        self.assertEqual(self.posts[0]["content"], "🙋 Needs you · inbox <@42>")
        self.assertIn(question, self.typed()[0])

    # --- (g) nothing that stood before the install, nor a seat he closed ----

    def test_v5d_the_first_tick_after_an_upgrade_cards_nothing_that_stood_before_it(self):
        # 2026-09-22 12:03: nine cards in seven seconds from the first tick after an install:
        # seats closed days before -- some of them by the owner -- and a done already sent.
        now = time.time()
        (config.STATE / "installed-at").write_text(f"{now - 60}\n")
        cfg = config.load()
        seats = []
        # each owes work, so only when it went, and who closed it, decides its card
        for name in ("closed-1", "closed-2", "paused"):
            config.save_session(cfg, name, "fable", ["opus"], {"exited_since": now - 3 * 86400})
            config.plan_path(name).write_text(OWED)
            seats.append({"name": name, "exited": True, "legacy": False})
        orch.mark_owner_closed("paused")
        config.plan_path("test").write_text("- [x] Shipped\n")
        watch.seat_write("test", word="done", reason="Shipped", word_since=now - 86400)
        seats.append({"name": "test", "legacy": False})
        with patch.object(orch, "listing", return_value=seats):
            for at in (now, now + notify.CARD_WAIT):
                with patch.object(notify.time, "time", return_value=at):
                    notify.tick_cards(log=self.log.append)
        self.assertEqual(self.posts, [])
        # A seat that goes after the install is news, and is carded after its minute --
        # unless the owner closed it himself.
        for name, closed in (("crashed", False), ("stopped", True)):
            config.save_session(cfg, name, "fable", ["opus"], {"exited_since": now})
            config.plan_path(name).write_text(OWED)
            seats.append({"name": name, "exited": True, "legacy": False})
            if closed:
                orch.mark_owner_closed(name)
        with patch.object(orch, "listing", return_value=seats):
            for at in (now + 2 * notify.CARD_WAIT, now + 3 * notify.CARD_WAIT):
                with patch.object(notify.time, "time", return_value=at):
                    notify.tick_cards(log=self.log.append)
        self.assertEqual([post["content"] for post in self.posts],
                         ["🙋 Needs you · crashed <@42>"])

    # --- (f) workers stay silent -------------------------------------------

    def test_v5d_a_worker_posts_nothing_at_all(self):
        with patch.dict(os.environ, {"AK_RUN_ROLE": "worker"}):
            self.assertEqual(notify.shaped("needs", "May I?", session="seat"), 0)
            self.stall_tick("working")
            self.stall_tick("working", pane="Please run /login", auth="Please run /login")
        self.assertEqual(self.requests, [])
        self.assertIsNone(notify.last("seat"))

    def test_v5d_a_queued_test_notification_never_reaches_the_owner_later(self):
        with patch.dict(os.environ, {notify.SINK_ENV: SINK}), \
                patch("urllib.request.urlopen",
                      side_effect=TimeoutError("the sink is down")):
            self.assertEqual(notify.shaped("needs", "May I merge?", session="seat"), 0)
        event = json.loads(next(notify.outbox().glob("*.json")).read_text())
        self.assertEqual((event["status"], event["sink"]), ("pending", True))
        with patch.object(notify.time, "time", return_value=time.time() + 3600):
            notify.retry_pending()                     # the suite is over and the marker is gone
        self.assertEqual(self.requests, [])
        self.assertEqual(json.loads((notify.outbox() / f"{event['id']}.json").read_text())["status"],
                         "disabled")
        self.assertIn(f"queued under {notify.SINK_ENV}", self.err.getvalue())

    def test_v5d_a_notification_queued_before_any_marker_is_the_owners(self):
        with patch("urllib.request.urlopen", side_effect=TimeoutError("down")):
            self.assertEqual(notify.shaped("needs", "May I merge?", session="seat"), 0)
        path = next(notify.outbox().glob("*.json"))
        event = json.loads(path.read_text())
        del event["sink"]                  # an event from before this rule existed
        path.write_text(json.dumps(event))
        with patch.dict(os.environ, {notify.SINK_ENV: "dry-run"}), \
                patch.object(notify.time, "time", return_value=time.time() + 3600):
            notify.retry_pending()
        self.assertEqual(json.loads(path.read_text())["status"], "pending")   # not disabled
        self.assertEqual(self.requests, [])
        with patch.object(notify.time, "time", return_value=time.time() + 3600):
            notify.retry_pending()         # and the owner still gets it
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(json.loads(path.read_text())["status"], "delivered")

    def test_v5d_a_queued_notification_of_the_owners_is_not_drained_into_a_sink(self):
        with patch("urllib.request.urlopen", side_effect=TimeoutError("down")):
            self.assertEqual(notify.shaped("needs", "May I merge?", session="seat"), 0)
        event = json.loads(next(notify.outbox().glob("*.json")).read_text())
        self.assertEqual((event["status"], event["sink"]), ("pending", False))
        with patch.dict(os.environ, {notify.SINK_ENV: SINK}), \
                patch.object(notify.time, "time", return_value=time.time() + 3600):
            notify.retry_pending()
        self.assertEqual(self.requests, [])            # not to the sink, and not dropped either
        self.assertEqual(json.loads((notify.outbox() / f"{event['id']}.json").read_text())["status"],
                         "pending")
        with patch.object(notify.time, "time", return_value=time.time() + 3600):
            notify.retry_pending()                     # and it is delivered once the suite ends
        self.assertEqual(len(self.requests), 1)
        self.assertTrue(self.requests[0][0].startswith(WEBHOOK.split("?")[0]), self.requests[0][0])

    # --- (h) a test never reaches the owner --------------------------------

    def test_v5d_the_suites_sink_wins_over_the_owners_webhook(self):
        with patch.dict(os.environ, {notify.SINK_ENV: "dry-run"}):
            self.assertEqual(notify.shaped("needs", "May I merge?", session="seat"), 0)
        self.assertEqual(self.requests, [])
        self.assertIn(f"{notify.SINK_ENV} is set", self.err.getvalue())
        self.assertIn("went to the test sink", self.err.getvalue())
        # and the suite is told where to fail on it, not only on stderr
        self.assertIn("went to the test sink", self.diversions.read_text())
        # one card per episode, so the sink half of the check gets its own seat
        with patch.dict(os.environ, {notify.SINK_ENV: SINK}):
            self.assertEqual(notify.shaped("needs", "Which branch?", session="other"), 0)
        self.assertEqual(len(self.requests), 1)
        self.assertTrue(self.requests[0][0].startswith(SINK), self.requests[0][0])
        self.assertNotIn(WEBHOOK, [url for url, _ in self.requests])

    # --- (i) the card names its seat ---------------------------------------

    def test_v5d_the_footer_and_sender_name_the_seat_not_the_host(self):
        self.assertEqual(notify.shaped("needs", "Which branch?", session="seat"), 0)
        payload = self.posts[0]
        self.assertEqual(payload["username"], "agentkit")
        self.assertNotIn(socket.gethostname(), json.dumps(payload))
        self.assertNotIn("gethostname", (REPO / "agentkit/notify.py").read_text())
        self.assertEqual(notify.title("done", None), "✅ Done · agentkit")

    # --- and the watcher's own vocabulary ----------------------------------

    def test_v5d_the_watcher_never_sends_a_done(self):
        source = (REPO / "agentkit/watch.py").read_text()
        self.assertEqual(re.findall(r"""shaped\(\s*["']done""", source), [])
        with patch.object(notify, "shaped", side_effect=AssertionError("posted")) as shaped:
            for pr_state, decision in (("MERGED", None), ("CLOSED", None),
                                       ("OPEN", "CHANGES_REQUESTED")):
                self.decision(pr_state, decision, seat=self.seat())
            shaped.assert_not_called()

    # --- (rule 10) a card is two words and the seat, nothing it said ---------

    def test_v5d_a_needs_card_carries_no_question(self):
        long_text = "Which branch should this land on,\nand who owns the numbers below?"
        self.assertEqual(notify.main(["needs", long_text]), 0)
        self.assertEqual(len(self.posts), 1, self.posts)
        payload = self.posts[0]
        self.assertEqual(payload["content"], "🙋 Needs you · seat <@42>")
        self.assertEqual(payload["username"], "agentkit")
        self.assertNotIn("branch", json.dumps(payload))
        self.assertEqual(notify.last("seat")["text"], long_text)   # the words stay on the record

    def test_v5d_a_needs_card_never_carries_what_the_owner_left_unsent(self):
        config.save_session(config.load(), "seat", "fable", ["opus"], {})
        question = "Which branch?\n- staging\n- production"
        notify.record("seat", "needs", question, time=100)
        watch.seat_write("seat", state="draft", evidence="Use staging", began=100)
        seat = {"name": "seat", "attached": False}
        with patch.object(orch, "listing", return_value=[seat]):
            self.assertEqual(notify.transition("seat", now=160, seat=seat), 0)
        self.assertEqual(len(self.posts), 1, self.posts)
        self.assertEqual(self.posts[0]["content"], "🙋 Needs you · seat <@42>")
        self.assertNotIn("Use staging", json.dumps(self.posts[0]))

    # --- (rule 8) a run keeps its test origin --------------------------------

    def test_v5d_a_run_keeps_its_test_origin(self):
        for name, sink in (("sink", "dry-run"), ("owner", "")):
            run_dir = config.RUNS / f"20260915-0001-{name}"
            run_dir.mkdir(parents=True, exist_ok=True)
            with patch.dict(os.environ, {notify.SINK_ENV: sink}):
                run.capture_launch(run_dir, {})
            self.assertEqual(record.read_state(run_dir).get("notify_sink"), sink or None)

    def test_v5d_a_run_whose_loop_and_seat_are_gone_pages_nobody(self):
        run_dir = config.RUNS / "20260915-0001-owner"
        run_dir.mkdir(parents=True, exist_ok=True)
        run.capture_launch(run_dir, {})
        # the loop died mid-run, long after any launch grace
        state = record.read_state(run_dir)
        state.update(state="running", pid=2 ** 30, started_at=time.time() - 7200)
        state.pop("process_identity", None)
        state.pop("launch_pending", None)
        record.save_state(run_dir, state)
        with patch.object(orch, "find", return_value=None):
            state = run.reap(run_dir, record.read_state(run_dir))
        self.assertEqual(state["state"], "interrupted")
        self.assertEqual(self.requests, [])
        self.assertEqual(record.read_state(run_dir)["recovery_notified"], "nobody")

    def _loopback_script(self, responses):
        """A loopback TCP server answering each connection with the next scripted bytes."""
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        port = srv.getsockname()[1]

        def serve():
            try:
                for reply in responses:
                    conn, _ = srv.accept()
                    with conn:
                        buf = b""
                        while b"\r\n\r\n" not in buf:
                            chunk = conn.recv(4096)
                            if not chunk:
                                break
                            buf += chunk
                        head, _, body = buf.partition(b"\r\n\r\n")
                        length = 0
                        for line in head.splitlines():
                            if line.lower().startswith(b"content-length:"):
                                length = int(line.split(b":", 1)[1].strip())
                        while len(body) < length:
                            chunk = conn.recv(4096)
                            if not chunk:
                                break
                            body += chunk
                        conn.sendall(reply)
            except OSError:
                pass

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(srv.close)
        # A fresh interpreter may still be starting. Its subprocess timeout bounds the wait.
        self.addCleanup(srv.shutdown, socket.SHUT_RDWR)
        return f"http://127.0.0.1:{port}/hook"

    def _fresh_python(self, code):
        # Drop proxy and Python env vars and pass -E -S so host proxies or PYTHONOPTIMIZE
        # cannot divert loopback fakes or strip checks in the child.
        env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
        env.update(HOME=str(self.root), AK_NOTIFY_SINK="", AGENTKIT_DISCORD_WEBHOOK="",
                   no_proxy="*", NO_PROXY="*")
        prelude = (f"import sys\nsys.path.insert(0, {str(REPO)!r})\n"
                   "def must(ok, msg=''):\n    if not ok:\n        raise RuntimeError(msg)\n")
        proc = subprocess.run([sys.executable, "-E", "-S", "-c", prelude + code],
                              cwd=REPO, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return proc

    def test_v5d_commands_and_inactive_notify_defer_http_client(self):
        post_url = self._loopback_script([
            b'HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 13\r\n\r\n{"id":"1234"}',
            (b'HTTP/1.1 429 Too Many Requests\r\nConnection: close\r\n'
             b'Retry-After: Wed, 21 Oct 2015 07:28:00 GMT\r\nContent-Length: 20\r\n\r\n'
             b'{"retry_after": 120}'),
            b'NOT-HTTP\r\n\r\n',
        ])
        check_url = self._loopback_script([
            b'HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 2\r\n\r\n{}',
            b'HTTP/1.1 404 Not Found\r\nConnection: close\r\nContent-Length: 0\r\n\r\n',
            b'NOT-HTTP\r\n\r\n',
        ])
        # 1. Loading commands plus disabled/invalid-URL notify paths never loads the HTTP client,
        #    and the first real post + errors/timeouts work in that same fresh interpreter.
        self._fresh_python(f"""
from contextlib import redirect_stderr
import io, os, urllib.error
from agentkit import browser, channels, config, notify, orch, run, usage, watch
HEAVY = ("urllib.request", "http.client", "ssl")
must(not any(m in sys.modules for m in HEAVY), [m for m in HEAVY if m in sys.modules])
def post(receipt):
    return notify.post({{"content": "hi"}}, notify.webhook(), "hi", receipt)
os.environ["AK_NOTIFY_SINK"] = "off"
receipt = {{}}
must(post(receipt) == 0 and receipt["status"] == "disabled")
os.environ["AK_NOTIFY_SINK"] = ""
os.environ["AGENTKIT_DISCORD_WEBHOOK"] = "ftp://acme.invalid/hook"
receipt = {{}}
must(post(receipt) == 1 and receipt["status"] == "blocked")
must(channels.check() == 1)
for bad in ("http:///hook", "http://127.0.0.1:acme-secret-port/hook", "http://[::1/hook"):
    os.environ["AGENTKIT_DISCORD_WEBHOOK"] = bad
    receipt = {{}}
    err = io.StringIO()
    with redirect_stderr(err):
        must(post(receipt) == 1
             and receipt == {{"status": "blocked", "error": "ValueError"}}, (bad, receipt))
        must(channels.check() == 1, bad)
    must("acme-secret-port" not in err.getvalue(), err.getvalue())
os.environ["AGENTKIT_DISCORD_WEBHOOK"] = ""
try:
    channels.check()
    raise RuntimeError("expected config.Error")
except config.Error:
    pass
must(not any(m in sys.modules for m in HEAVY), [m for m in HEAVY if m in sys.modules])
os.environ["AGENTKIT_DISCORD_WEBHOOK"] = {post_url!r}
receipt = {{}}
must(post(receipt) == 0)
must(receipt["status"] == "delivered" and receipt["message_id"] == "1234")
must("urllib.request" in sys.modules)
receipt = {{}}
must(post(receipt) == 1)
must(receipt["status"] == "pending" and receipt["error"] == "HTTP 429")
must(receipt["retry_after"] == 120)
receipt = {{}}
must(post(receipt) == 1)
must(receipt["status"] == "pending" and receipt["error"] == "BadStatusLine")
from unittest.mock import patch
for exc in (TimeoutError("slow"), urllib.error.URLError("down")):
    with patch("urllib.request.urlopen", side_effect=exc):
        receipt = {{}}
        must(post(receipt) == 1)
        must(receipt["status"] == "pending")
""")
        # 2. A fresh interpreter's first HTTP call can be channels.check(), including errors/timeouts.
        self._fresh_python(f"""
from contextlib import redirect_stderr
import io, os, urllib.error
from agentkit import channels
HEAVY = ("urllib.request", "http.client", "ssl")
must(not any(m in sys.modules for m in HEAVY), [m for m in HEAVY if m in sys.modules])
os.environ["AGENTKIT_DISCORD_WEBHOOK"] = {check_url!r}
must(channels.check() == 0)
must(channels.check() == 1)
err = io.StringIO()
with redirect_stderr(err):
    must(channels.check() == 1)
must(err.getvalue().splitlines() == ["notify: fail (no response: BadStatusLine)"], err.getvalue())
os.environ["AGENTKIT_DISCORD_WEBHOOK"] = "http://127.0.0.1:1/api/webhooks/7/acme-secret token"
err = io.StringIO()
with redirect_stderr(err):
    must(channels.check() == 1)
must("acme-secret" not in err.getvalue(), err.getvalue())
must(err.getvalue().splitlines() == ["notify: fail (no response: InvalidURL)"], err.getvalue())
os.environ["AGENTKIT_DISCORD_WEBHOOK"] = {check_url!r}
from http.client import IncompleteRead
from unittest.mock import patch
for exc in (TimeoutError("slow"), urllib.error.URLError("down"), IncompleteRead(b"x", 10)):
    with patch("urllib.request.urlopen", side_effect=exc):
        must(channels.check() == 1)
""")
        # 3. retry_after() works standalone in a fresh interpreter before any HTTP call.
        self._fresh_python("""
from agentkit import channels, notify
must("http.client" not in sys.modules and "email" not in sys.modules)
class Fake429:
    headers = {"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}
    def read(self):
        raise OSError("closed")
must(channels.retry_after(Fake429()) == notify.RETRY_BACKOFF[0])
""")


if __name__ == "__main__":
    unittest.main()
