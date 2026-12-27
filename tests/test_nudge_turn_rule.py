"""On a harness with no stop hook a turn ends by the same rule as on a harness with one.

Muse and OpenCode declare `[stop] enforce = "nudge"`, and the tick types the
continue keystroke at a stop hooks/orchestrator-stop.sh would send back.  A run of the seat's
own parked and undecided holds the stop past a run going, an `ak wait` and a finished plan there just
as the hook holds it, and a seat whose `ak wait` names a run that has ended is told so,
with its reason, before any bare `continue`.  Offline: a fake tmux, fake adapters for the two
harnesses, fake run receipts and a throwaway HOME; the hook runs as its harness runs it, JSON on
stdin.  The seat's turn began once, long ago, and never moves: what is decided here is read off
runs, notices, waits and the screen.  So the hook's two blocks a turn are two nudges for the
same parked run, until a different run parks or the seat has a new notice.
"""

from contextlib import closing, redirect_stdout
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import REPO, Sandbox
from fixtures.seats import chat, cursor_read, reads_cursor
from agentkit import (config, history, host, job as jobs, menu, notify, orch, questions, record,
                      run, stop, suite_times, update, watch)

SEAT, OTHER = "acme-api", "fix-api"
HARNESSES = ("muse", "opencode")
# each harness's empty composer row on its prompt screen, and that row holding a typed line
TYPED = {"muse": ("\n\u276f\n", "\n\u276f {}\n"),
         "opencode": ('\u2503  Ask anything\u2026 "What is the tech stack of this project?"',
                      "\u2503  {}")}
SAID = "Here is my recommendation. Let me know if I should continue."
PARKED, THEIRS = "20260101-0800-parked", "20260101-0900-schema"
LATER = "20260101-1000-parked"
TOLD = f"run {THEIRS} ended pass; your wait is over. Decide the next step."


class NudgeTurnRule(Sandbox):
    def setUp(self):
        super().setUp()
        adapters = self.root / "adapters"
        adapters.mkdir()
        for harness in HARNESSES:
            # a model call through any of them fails; the screen rules stay the checkout's own
            script = adapters / f"{harness}.sh"
            script.write_text("#!/bin/sh\nexit 1\n")
            script.chmod(0o755)
        self.stack.enter_context(patch.dict(os.environ, {
            "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "AK_RUN_ROLE": "orchestrator",
            notify.SINK_ENV: "dry-run", "AGENTKIT_DISCORD_WEBHOOK": "",
            config.SESSION_ENV: SEAT, config.ADAPTER_DIR_ENV: str(adapters)}))
        for name in (SEAT, OTHER):
            config.save_session(self.cfg, name, "fable", ["opus"], {"cwd": str(self.root)})
        # Only this seat is open: the other session's word comes off its own runs, as it does
        # for the hook, which finds no tmux server at all.
        self.seat = {"name": SEAT, "created": 1, "attached": False, "exited": False,
                     "legacy": False, "resumable": False}
        listed = lambda *_a, **_k: [dict(self.seat)]
        self.stack.enter_context(patch.object(orch, "sessions", side_effect=listed))
        self.stack.enter_context(patch.object(orch, "listing", side_effect=listed))
        config.plan_path(SEAT).write_text('- [ ] the parser parses · check: `false` · acme · written 2026-10-09 12:00\n')
        self.stack.enter_context(patch.object(
            watch, "seat_model", side_effect=lambda _cfg, name, *_a, **_k:
            (self.harness, "meta") if name == SEAT else ("claude", "anthropic")))
        self.stack.enter_context(patch.object(orch, "tmux_out", side_effect=self.tmux))
        self.stack.enter_context(patch.object(watch.time, "sleep", lambda _s: None))
        self.harness, self.pane, self.sent = HARNESSES[0], "", []
        # the seat's conversation as its harness reads it back, closing on `said`
        self.said = SAID
        self.stack.enter_context(patch.object(notify, "conversation_of", chat(lambda: self.said)))

    def tmux(self, *args, socket=None, client=False, **_kw):
        """tmux for one seat, answering only the target real tmux answers: `={name}:`."""
        target = args[args.index("-t") + 1] if "-t" in args else None
        if args[0] in ("capture-pane", "send-keys") and target != f"={SEAT}:":
            return 1, f"can't find pane: {target}"
        if args[0] == "capture-pane":
            return 0, self.pane
        if reads_cursor(args):
            return 0, cursor_read(self.pane)
        if args[0] == "send-keys" and "-l" in args:
            self.sent.append(args[-1])
            empty, row = TYPED[self.harness]    # the line sits in the composer until its Enter
            self.pane = self.screen("prompt").replace(empty, row.format(args[-1]))
        elif args[0] == "send-keys" and args[-1] == "Enter":
            self.pane = self.screen("working")      # the harness took the line and is at work
        return 0, ""

    def screen(self, kind):
        return (REPO / f"tests/fixtures/{self.harness}-{kind}-pane.txt").read_text()

    def stopped(self):
        """The seat at its prompt on words that ask nothing, stood long past STALL_WAIT."""
        now = time.time()
        self.said = "\n\n".join(questions.pending(SEAT)) or SAID
        self.pane = self.screen("prompt")
        # a stop of its own: whatever was typed at the last one is behind it
        watch.seat_write(SEAT, state="at_prompt", turn_began=now - 7200,
                         stop_said_at=now - 3600, stop_nudged=None)

    def tick(self):
        """The two passes this is about, in `watch.main`'s order -- the health pass's end-of-turn
        rule for the seat, then the wait pass -- and the lines the fake tmux was given."""
        before = len(self.sent)
        watch.stop_nudge(self.seat, self.harness, self.pane, notify.last(SEAT),
                         menu.run_records(), False, lambda line: None)
        watch.wait_over(self.cfg, lambda line: None)
        return self.sent[before:]

    def receipt(self, name, owner, state, **extra):
        directory = config.RUNS / name
        directory.mkdir(parents=True, exist_ok=True)
        record.save_state(directory, {"run_id": name, "title": f"Task {name}", "state": state,
                                   "launched_session": owner, "started_at": time.time() - 86400,
                                   "finished_at": None, **extra})

    def decided(self, name):
        """That parked run decided on: its recovery acknowledged, so `unfinished` lets it go."""
        state = record.read_state(config.RUNS / name)
        record.save_state(config.RUNS / name, {**state, "recovery_acknowledged_at": time.time()})

    def wait(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(watch.wait_main([THEIRS]), 0)

    def hook_holds(self, blocks=0):
        """Does hooks/orchestrator-stop.sh send this same stop back, where a harness runs it,
        after delivering its recorded questions and sending `blocks` of its stops back already?"""
        home, sockets = self.root / "hook-home", self.root / "sockets"
        sockets.mkdir(mode=0o700, exist_ok=True)
        for name, target in (("state", config.STATE), ("runs", config.RUNS),
                             ("history.db", history.path())):
            link = home / ".agentkit" / name
            link.parent.mkdir(parents=True, exist_ok=True)
            if target.exists() and not link.is_symlink():
                link.symlink_to(target)
        (config.STATE / f"stop-{SEAT}.json").write_text(json.dumps(
            {"session": SEAT, "turn": watch.seat_read(SEAT)["turn_began"], "blocks": blocks}) + "\n")
        transcript = self.root / "transcript.jsonl"
        transcript.write_text(json.dumps({"type": "assistant", "message": {
            "role": "assistant", "content": [{"type": "text", "text": self.said}]}}) + "\n")
        done = subprocess.run(
            ["bash", str(REPO / "hooks/orchestrator-stop.sh")], text=True, capture_output=True,
            input=json.dumps({"hook_event_name": "Stop", "session_id": "fake",
                              "transcript_path": str(transcript)}),
            env={"PATH": os.environ["PATH"], "HOME": str(home), "AGENTKIT_SESSION": SEAT,
                 "AK_RUN_ROLE": "orchestrator", "AGENTKIT_TMUX_SOCKET": "agentkit-test",
                 "TMUX_TMPDIR": str(sockets)})   # no tmux server this test did not make
        self.assertEqual(done.returncode, 0, done.stderr)
        return '"block"' in done.stdout

    def judged(self, blocks=0):
        """(the hook holds this stop, what the tick types at it): the two always agree."""
        self.stopped()
        return self.hook_holds(blocks), self.tick()

    def test_a_live_job_holds_the_stop_on_every_harness_unless_a_run_is_parked(self):
        for harness in HARNESSES:
            with self.subTest(harness=harness):
                self.setUp()
                self.harness = harness
                directory = config.JOBS / "one"
                directory.mkdir(parents=True)
                jobs.save_job(directory, {
                    "seat": SEAT, "pid": 42,
                    "process_identity": {"boot": "test-boot", "ticks": 7},
                    "tasks": [{"state": "queued", "run_id": None},
                              {"state": "waiting", "run_id": None}]})
                with patch.object(host, "alive", lambda pid: pid == 42), \
                        patch.object(host, "process_identity",
                                     lambda pid: {"boot": "test-boot", "ticks": 7}):
                    self.stopped()
                    self.assertEqual(self.tick(), [])
                    self.assertEqual(self.tick(), [])
                    self.receipt(PARKED, SEAT, "interrupted", recovery_pending=True,
                                 interruption_reason="The run stopped before recording completion.")
                    self.stopped()
                    self.assertEqual(self.tick(), ["continue"])

    def test_a_parked_run_holds_a_stop_past_a_run_going_a_wait_and_a_finished_plan(self):
        for harness in HARNESSES:
            for label, ends_it in (
                    ("a run going", lambda: self.receipt(THEIRS, SEAT, "running")),
                    ("an ak wait", lambda: (self.receipt(THEIRS, OTHER, "running"), self.wait())),
                    ("a finished plan", lambda: config.plan_path(SEAT).write_text("- [x] the parser parses\n"))):
                with self.subTest(harness=harness, case=label):
                    self.setUp()
                    self.harness = harness
                    ends_it()
                    self.assertEqual(self.judged(), (False, []))
                    self.receipt(PARKED, SEAT, "interrupted", recovery_pending=True,
                                 interruption_reason="The run stopped before recording completion.")
                    self.assertEqual(self.judged(), (True, ["continue"]))
                    self.decided(PARKED)
                    self.assertEqual(self.judged(), (False, []))

    def test_b_a_stalled_run_is_going_and_still_parked(self):
        """`going` counts `stalled`, and nothing resumes one: the hook holds the turn on it."""
        for harness in HARNESSES:
            with self.subTest(harness=harness):
                self.setUp()
                self.harness = harness
                self.receipt(PARKED, SEAT, "stalled", error="no output for 20 minutes")
                self.assertEqual(self.judged(), (True, ["continue"]))
                self.decided(PARKED)
                self.assertEqual(self.judged(), (False, []))

    def test_c_a_seat_whose_wait_has_ended_is_told_why_before_any_continue(self):
        for harness in HARNESSES:
            with self.subTest(harness=harness):
                self.setUp()
                self.harness = harness
                self.receipt(THEIRS, OTHER, "running")
                self.wait()
                self.stopped()
                self.assertEqual(self.tick(), [])       # the other is working: the stop stands
                self.receipt(THEIRS, OTHER, "pass", finished_at=time.time())
                self.assertEqual(self.tick(), [TOLD])   # ... and once it stops, the seat hears why
                self.assertTrue(watch.seat_read(SEAT)["wait"]["told"])
                # the wait is over, and the next stop on nothing is sent back as any other is
                self.stopped()
                self.assertEqual(self.tick(), ["continue"])

    def test_d_the_same_parked_run_is_nudged_twice_and_the_third_stop_stands(self):
        """Each `continue` is a turn, so a seat that never decides was nudged forever."""
        for harness in HARNESSES:
            with self.subTest(harness=harness):
                self.setUp()
                self.harness = harness
                self.receipt(PARKED, SEAT, "interrupted", recovery_pending=True)
                self.assertEqual(self.judged(0), (True, ["continue"]))
                self.assertEqual(self.judged(1), (True, ["continue"]))
                self.assertEqual(self.judged(2), (False, []))
                # it stands: nothing is going back, so the seat reads as the owner's (`goes_back`)
                self.assertIsNotNone(watch.seat_read(SEAT).get("stop_nudged"))
                self.stopped()
                self.assertEqual(self.tick(), [])       # and every stop after it stands too
                # the first is resumed and a different run parks, which is nudged for twice
                self.receipt(PARKED, SEAT, "running")
                self.receipt(LATER, SEAT, "stalled", error="no output for 20 minutes")
                for typed in (["continue"], ["continue"], []):
                    self.stopped()
                    self.assertEqual(self.tick(), typed)
                # the first parks again: it has had its nudges, and swapping them buys no more
                self.receipt(LATER, SEAT, "running")
                self.receipt(PARKED, SEAT, "interrupted", recovery_pending=True)
                self.stopped()
                self.assertEqual(self.tick(), [])
                # the owner is asked and answers: a new notice, and the count starts again
                notify.record(SEAT, "needs", "Resume it?", answered_at=time.time() + 1)
                for typed in (["continue"], ["continue"], []):
                    self.stopped()
                    self.assertEqual(self.tick(), typed)

    def test_e_a_run_a_later_merged_run_replaced_holds_nothing(self):
        """Settled as the seat's state reads it, on both sides of the rule."""
        for harness in HARNESSES:
            with self.subTest(harness=harness):
                self.setUp()
                self.harness = harness
                config.plan_path(SEAT).write_text("- [x] the parser parses\n")
                self.receipt(PARKED, SEAT, "fail", recovery_pending=True, branch="ak/parked",
                             finished_at=time.time() - 3600)
                self.assertEqual(self.judged(), (True, ["continue"]))
                self.receipt(LATER, SEAT, "pass", merged=True, finished_at=time.time() - 60,
                             **{"from": "ak/parked"})
                self.assertEqual(self.judged(), (False, []))


    def test_f_a_run_that_just_finished_remains_a_native_wait_only(self):
        """The prompt hook knows the launch turn; the tick requires work still live."""
        for harness in HARNESSES:
            with self.subTest(harness=harness):
                self.setUp()
                self.harness = harness
                self.receipt(THEIRS, SEAT, "pass", started_at=time.time() - 3600,
                             finished_at=time.time() - 60)
                self.assertEqual(self.judged(), (False, ["continue"]))

    def test_g_a_current_question_stands_past_parked_work(self):
        for harness in HARNESSES:
            with self.subTest(harness=harness):
                self.setUp()
                self.harness = harness
                self.receipt(PARKED, SEAT, "interrupted", recovery_pending=True)
                notify.record(SEAT, "needs", "Which account should I use?")
                self.assertEqual(self.judged(), (False, []))

    def test_g_a_reply_arriving_as_the_stop_reads_the_chat_gets_no_reminder(self):
        notify.record(SEAT, "needs", "Which account should I use?", time=9000)
        self.stopped()
        plugin = notify.conversation_of(SEAT)[0]
        prompts = []

        def said(*_a, **_kw):
            # The reply lands after the check for answers, before the check for delivery.
            prompts.append({"at": 9001, "text": "The shared one."})
            return [{"who": "model", "text": self.said}, {"who": "user", **prompts[-1]}]

        plugin.reads_messages = True
        plugin.user_messages = lambda *_a, **_kw: prompts
        plugin.said = said
        self.assertEqual(self.tick(), [])
        notify.answer_written(SEAT)
        self.assertIsNone(notify.last(SEAT))

    def test_h_a_question_is_kept_back_on_every_harness(self):
        """No hook reports these seats' stops, and the question waits for the turn's end all
        the same: the health pass's own look finds the turn over and asks it
        (tests/test_question_waits_for_the_stop.py), so its end-of-turn rule reads a seat that
        stopped on one and types nothing."""
        question = "Which account should I use?"
        for harness in HARNESSES:
            with self.subTest(harness=harness):
                self.setUp()
                self.harness = harness
                self.pane = self.screen("working")
                self.assertEqual(notify.main(["needs", question]), 0)
                self.assertIsNone(notify.last(SEAT))        # kept back: its turn is running
                answer = watch.announce_state(dict(self.seat), cfg=self.cfg, look=True,
                                              auth_out={}, gh_out={}, token_out={})
                self.assertEqual(answer["word"], "working")
                self.stopped()
                with patch.object(notify, "progress", return_value=None):
                    watch.health(self.cfg, {"stalls": {}}, False, lambda line: None)
                self.assertEqual(notify.last(SEAT)["text"], question)
                self.assertEqual(self.sent, [])

    def test_h_the_turn_a_ticks_reminder_opens_is_no_time_to_upgrade(self):
        for harness in HARNESSES:
            with self.subTest(harness=harness):
                self.setUp()
                self.harness = harness
                self.pane = self.screen("working")
                self.assertEqual(notify.main(["needs", "Which account should I use?"]), 0)
                self.stopped()
                self.said = "Built."
                with patch.object(notify, "progress", return_value=None):
                    watch.health(self.cfg, {"stalls": {}}, False, lambda line: None)
                self.assertEqual(len(self.sent), 1)
                self.assertEqual(watch.seat_read(SEAT)["word"], "needs you")
                self.assertEqual(update.working_sessions(self.cfg), [SEAT])

    def test_i_a_line_typed_where_the_turn_ended_asks_the_question_first(self):
        """A run ending at the quiet prompt types its hand-back before any tick looks: a kept
        question is asked by the typer first, so the turn the line opens leaves it standing."""
        question = "Which account should I use?"
        for harness in HARNESSES:
            with self.subTest(harness=harness):
                self.setUp()
                self.harness = harness
                self.pane = self.screen("working")
                self.assertEqual(notify.main(["needs", question]), 0)
                self.pane = self.screen("prompt")       # its turn ends, on the question
                self.said = question
                self.assertTrue(watch.type_at_prompt(
                    self.seat, "run acme-parser finished PASS merged.", lambda line: None,
                    cfg=self.cfg))
                self.assertEqual(notify.last(self.seat["name"])["text"], question)
                self.assertFalse(notify.resolved(notify.last(self.seat["name"])))

    def test_j_a_done_plan_whose_project_reports_no_tests_goes_back_at_every_stop(self):
        for harness in HARNESSES:
            with self.subTest(harness=harness):
                self.setUp()
                self.harness = harness
                checkout = self.root / "code" / "silent app"
                # a repository of its own: a plain folder here would be read as agentkit's
                subprocess.run(["git", "init", "-q", str(checkout)], check=True)
                (checkout / "AGENTS.md").write_text(
                    "---\ntests: bash tests/all.sh\nhealth: none\nusers: none\n---\n")
                with closing(sqlite3.connect(history.path())) as db, db:
                    db.execute("CREATE TABLE IF NOT EXISTS runs (run_id TEXT PRIMARY KEY, "
                               "repo TEXT, kind TEXT, finished_at REAL)")
                    db.execute("CREATE TABLE IF NOT EXISTS checks (run_id TEXT, round INTEGER, "
                               "kind TEXT, tree TEXT, command TEXT, exit INTEGER, finished_at REAL)")
                    db.execute("INSERT OR REPLACE INTO runs VALUES ('a', 'silent app', 'task', 1)")
                    db.execute("INSERT INTO checks VALUES ('a', NULL, 'landing', 'cedar', "
                               "'bash tests/all.sh', 0, 2)")
                config.update_session(SEAT, repo=str(checkout))
                config.plan_path(SEAT).write_text("- [x] the parser parses\n")
                want = stop.UNTESTED_LINE.format(checkout=checkout, runner=suite_times.RUNNER)
                self.assertEqual(self.judged(0), (True, [want]))
                self.assertEqual(self.judged(2), (True, [want]))
                config.update_session(SEAT, repo=None)
                self.assertEqual(self.judged(0), (False, []))

if __name__ == "__main__":
    unittest.main()
