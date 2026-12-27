"""v5ay: an ending goes back to the orchestrator that launched it, and a run that cannot
succeed says so early.

Offline.  The hand-back half fakes the seat (no tmux: `orch.sessions`/`listing` say what is
there, `watch.live_state` says what its screen shows) and the confirmed send, and drives the
real `run.announce` and the real `ak watch` tick.  The blocked half runs the real loop with
one fake harness per model in the catalogue, answering from a plan the test writes: no
network, no repository, no tmux.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, nullcontext, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch
from urllib.parse import unquote_to_bytes

from fixtures.sandbox import REPO, Sandbox
from fixtures.hand_in import records, scripted, stateful
from fixtures.tick import only_passes
from agentkit import config, deliver, gate, gc, gitcall, handback, host, job as jobs, land, menu, notify, orch, prompts, roundloop, run, status, terminal, transitions, watch, worktrees
from agentkit import harness, record

SEAT = "seat"
TYPE_CHECKED = watch.type_checked   # the real confirmed send, for the tests that drive it

# One fake harness for every model in the catalogue: it answers from a plan the test wrote,
# records the prompts it was given, and never leaves the fixture directory.
ADAPTER = '''import json, os, pathlib, sys
root = pathlib.Path(os.environ["HANDBACK_FIXTURE"])
if sys.argv[1] == "usage":
    print(json.dumps({"meters": [{"name": "weekly", "used": 0}]}))
    sys.exit(0)
if sys.argv[1] == "reset-status":
    print('{"available":0}')
    sys.exit(0)
assert sys.argv[1] == "run", sys.argv
out = pathlib.Path(sys.argv[6])
prompt = pathlib.Path(sys.argv[5]).read_text()
if prompt.startswith("You are the reviewer"):
    role = "reviewer"
elif prompt.startswith("You are the executor, continuing"):
    role = "fixer"
else:
    role = "executor"
with (root / "calls.jsonl").open("a") as fh:
    fh.write(json.dumps({"role": role}) + "\\n")
plan = json.loads((root / "plan.json").read_text())
answers = plan.get(role) or ["## Summary\\nFixture work."]
answer = answers.pop(0) if len(answers) > 1 else answers[0]
plan[role] = answers
(root / "plan.json").write_text(json.dumps(plan))
pathlib.Path(sys.argv[4], "deliverable").write_text("fixture work\\n")
(out / "final.md").write_text(answer)
(out / "session_id").write_text("session-" + role)
'''

FAIL_REVIEW = "VERDICT: FAIL\n\n## Findings\n- file.py:1 - a pattern - why it matters\n"
BLOCKED_TURN = ("## Blocked\n\nThe done-when command checks a file the task never asks for, "
                "so no change can make it pass.\n")


def decided(directory, said):
    return f"run {directory.name} {said} Result: {config.tilde(directory / 'result.md')}"


class Claude:
    """A Claude Code seat as far as a typed line goes, under the real confirmed send.

    Text lands in the composer, and an Enter takes whatever is there: at the prompt it starts a
    turn, mid-turn it is queued, and the seat reads it either way.  What it took is echoed just
    above its composer, inside the bottom lines the send confirms against, and the screen still
    reads as a prompt: what the seat of run 20260923-2146 showed while its turn began.  `takes`
    off leaves every Enter's line in the composer; `fails` makes the next Enter's send fail;
    `dialog` puts the trust dialog over the composer, and an Enter then answers it.  `wrap`
    draws the real screen instead, its composer between its rules wrapped at that many columns,
    and `folds` shows a composer holding more than that many characters as Claude does.
    """

    def __init__(self):
        self.composer, self.read, self.typed, self.chosen = "", [], 0, 0
        self.takes, self.fails, self.dialog, self.wrap, self.folds = True, False, False, None, None

    def keys(self, *args, socket=None, client=False, **_kw):
        if args[0] == "send-keys" and args[-2] == "-l":
            self.composer += args[-1]
            self.typed += 1
        elif args[0] == "send-keys" and self.fails:
            self.fails = False
            return 1, "no server running"
        elif args[0] == "send-keys" and self.dialog:
            self.chosen += 1
        elif args[0] == "send-keys":
            self.enter()
        return 0, ""

    def enter(self):
        if self.composer and self.takes:
            self.read.append(self.composer)
            self.composer = ""

    def pane(self, *_args, **_kwargs):
        if self.dialog:
            return (REPO / "tests/fixtures/claude-dialog-pane.txt").read_text()
        if self.wrap:
            rows = "\n  ".join(textwrap.wrap(self.composer, self.wrap - 4)) or "\u00a0"
            return (REPO / "tests/fixtures/claude-prompt-pane.txt").read_text().replace(
                "\u276f\u00a0\n", f"\u276f {rows}\n")
        shown = ("[Pasted text #1]" if self.folds and len(self.composer) > self.folds
                 else self.composer)
        return "".join(f"> {line}\n\n" for line in self.read) + f"\u276f {shown}\n"


class HandBack(Sandbox):
    """A finished run under a seat that is there, and under one that is gone."""

    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.object(land, "start_line", return_value=True))
        self.stack.enter_context(patch.dict(os.environ, {
            "AK_RUN_ROLE": "orchestrator", "AGENTKIT_DISCORD_WEBHOOK": "",
            "AGENTKIT_DISCORD_USER_ID": ""}))
        self.stack.enter_context(redirect_stdout(io.StringIO()))
        self.stack.enter_context(redirect_stderr(io.StringIO()))
        self.rows = []              # what tmux holds, as the listing and a lookup report it
        self.screen = "at_prompt"   # what the classifier reads off that seat's pane
        self.pane = "\u276f\n"      # a capture for it to read; blank is no evidence at all
        self.rule = "prompt.composer"   # which rule matched it; `none` is nothing saying so
        self.hooked_event = None    # the seat's last hook event, as `live_state` names it
        self.hooked = None          # the state that hook alone says
        self.sent = True            # what the fake confirmed send answers
        self.leaves = False         # the seat starts a turn between the two prompt checks
        self.logs, self.typed, self.cards, self.reopened = [], [], [], []
        self.stack.enter_context(patch.object(orch, "sessions", lambda: list(self.rows)))
        self.stack.enter_context(patch.object(orch, "listing", lambda *a, **k: list(self.rows)))
        self.stack.enter_context(patch.object(
            orch, "tmux_out", side_effect=AssertionError("tmux was called")))
        # no text ak's editor keeps, and no pane named: keys go to the seat's current one
        self.stack.enter_context(patch.object(watch, "_editor_kept", return_value={}))
        self.stack.enter_context(patch.object(watch, "pinned", side_effect=lambda seat: seat))
        self.stack.enter_context(patch.object(orch, "harness_pane", return_value=None))
        self.stack.enter_context(patch.object(watch, "seat_model",
                                              return_value=("claude", "anthropic")))
        self.stack.enter_context(patch.object(
            watch, "live_state",
            side_effect=lambda *a, **k: {"state": self.screen, "rule": self.rule,
                                         "authority": "" if self.rule == "none" else "screen",
                                         "evidence": "", "began": 9000, "since": 9000,
                                         "hooked": self.hooked,
                                         "hooked_event": self.hooked_event}))
        self.stack.enter_context(patch.object(watch, "pane_text",
                                              side_effect=lambda *a, **k: self.pane))
        self.stack.enter_context(patch.object(watch, "type_checked", side_effect=self.send))
        self.stack.enter_context(patch.object(watch, "pane_unread", return_value=False))
        self.stack.enter_context(patch.object(
            watch, "type_into",
            side_effect=lambda session, text, log, **_kw: self.typed.append(
                (session.get("name"), text)) or self.sent))
        self.stack.enter_context(patch.object(
            notify, "shaped",
            side_effect=lambda kind, text, **kw: self.cards.append((kind, text, kw)) or 0))
        self.stack.enter_context(patch.object(watch.time, "sleep", lambda _s: None))
        # reopened, the seat is in tmux again, as the real `ensure` leaves it
        self.stack.enter_context(patch.object(
            orch, "ensure",
            side_effect=lambda cfg, name, log=print, saved=False:
                self.reopened.append((name, saved)) or self.rows.append(self.live())
                or "resumed"))
        config.save_session(self.cfg, SEAT, "fable", ["astra"],
                            {"cwd": str(self.root), "created": 100,
                             "conversation": "thread-seat", "id_source": orch.LAUNCHER})

    def send(self, session, text, log, harness=None, guard=nullcontext,
             veto=lambda _name: False, typed=lambda: None, pending=False, **_kw):
        """The confirmed send, minus tmux: the real lock is taken and the real veto read."""
        with guard() as held:
            if self.leaves:
                self.screen = "working"     # another run's ending got there first
            if veto(held if held is not None else session["name"]):
                return False
        if not pending:
            typed()
            self.typed.append((session["name"], text))
        return self.sent

    def ended_review(self):
        """The successful review `Sandbox.ended` writes, for a record that adds to it."""
        return record.read_state(self.ended(".review-shape"))["review"]

    def live(self):
        return {"name": SEAT, "path": str(self.root), "created": 1, "attached": False,
                "exited": False, "legacy": False, "resumable": False}

    def failed(self, name="run-fail"):
        """A FAIL that spent its whole budget, with two findings still open."""
        return self.ended(name, owner=SEAT, state="fail", verdict="FAIL", rounds=3,
                          round_summaries=[{}, {}, {}], findings=(
                              "VERDICT: FAIL\n\n## Findings\n- a.py:1 - one - why\n"
                              "- b.py:2 - two - why\n"))

    def health_merge(self, name="run-api"):
        self.stack.enter_context(patch.object(watch, "start_live_probe"))
        self.rows = [self.live()]
        directory = self.ended(name, owner=SEAT, repo=str(self.root), merged=True,
                               pr="https://github.com/acme/widget/pull/7", merge_sha="a" * 40,
                               health={"command": "false", "output": "still deploying"}, deployed=None)
        with record.record(directory) as current:
            current["review"].update(head_sha="a" * 40, tree_sha="b" * 40)
        return directory

    def test_a_wait_accepted_after_a_routine_merge_ends_with_one_live_notice(self):
        for kind in ("run", "pr"):
            with self.subTest(kind=kind):
                self.setUp()
                config.plan_path(SEAT).write_text("- [x] previous outcome\n")
                directory = self.health_merge(f"run-{kind}")
                handback.announce(record.read_state(directory), directory, self.logs.append)
                self.assertEqual(record.read_state(directory)["handback_note"], handback.ROUTINE_NOTE)
                config.plan_path(SEAT).write_text("- [ ] verify the api\n")
                state = record.read_state(directory)
                self.stack.enter_context(patch.object(watch, "gh_json", return_value=(
                    {"state": "MERGED", "number": 7, "mergeCommit": {"oid": "a" * 40}}, "")))
                with patch.dict(os.environ, {config.SESSION_ENV: SEAT}):
                    self.assertEqual(watch.wait_main([directory.name if kind == "run" else state["pr"]]), 0)
                with patch.object(watch, "health_command", return_value=(True, "")):
                    watch.after_merge_health(directory, state, "acme/widget", "a" * 40,
                                             state["pr"], 10000, False, self.logs.append, {})
                watch.offer_endings(self.logs.append)
                watch.wait_over(self.cfg, self.logs.append)
                self.assertEqual(self.typed, [(SEAT, handback.live_line(state, directory))])
                self.assertTrue(watch.seat_read(SEAT)["wait"]["told"])

    def test_not_live_settles_the_held_merge_on_a_seat_without_prompt_context(self):
        directory = self.health_merge()
        config.update_session(SEAT, orchestrator="grok")
        config.plan_path(SEAT).write_text("- [ ] verify the api\n")
        handback.announce(record.read_state(directory), directory, self.logs.append)
        with patch.object(watch.time, "time", return_value=9991 + watch.AFTER_MERGE_WINDOW):
            watch.after_merge_checks({}, False, self.logs.append)
            watch.offer_endings(self.logs.append)
        self.assertEqual(len(self.typed), 1, self.typed)
        self.assertIn(" NOT LIVE ", self.typed[0][1])

    def test_a_pending_not_live_notice_outlives_its_collected_run(self):
        self.rows = [self.live()]
        key = "github.com/acme/widget"
        pending = {"source": "health", "sha": "a" * 40, "finished": 9990,
                   "run": "run-gone", "session": SEAT, "check": "health: probe",
                   "target": "main", "typed": None, "line": watch.after_merge_line(
                       "health: probe", "main", "https://github.com/acme/widget/pull/7; still deploying")}
        state = {"after_merge": {key: {"pending": pending}}}
        directory = config.RUNS / pending["run"]
        self.assertFalse(directory.exists())
        watch.after_merge_checks(state, False, self.logs.append,
                                 now=9991 + watch.AFTER_MERGE_WINDOW)
        self.assertEqual(len(self.typed), 1, self.typed)
        self.assertIn(" NOT LIVE ", self.typed[0][1])
        self.assertEqual(state["after_merge"][key]["notified"], pending["sha"])
        self.assertTrue((directory / "result.md").is_file())

    def tick(self):
        """One real `ak watch` of the hand-back's passes, with GitHub unavailable so it stops
        before its PR passes."""
        with only_passes(self.root, "held lines", "old endings", "endings", "job handbacks",
                         "seat revival"), \
                patch.object(watch, "gh_json", return_value=(None, "offline")):
            self.assertEqual(watch.main([]), 0)

    # --- the hand-back ------------------------------------------------------

    def test_handback_is_typed_into_a_seat_that_is_at_its_prompt(self):
        directory = self.ended("run-1", owner=SEAT, no_merge=True)
        self.rows = [self.live()]
        run.announce(record.read_state(directory), directory, self.logs.append)
        self.assertEqual(self.typed, [(SEAT, decided(directory, "NOT MERGED (0 of 0): --no-merge. Next: read the result."))])
        self.assertEqual(self.cards, [])        # the owner is never the fallback
        self.assertEqual(self.reopened, [])     # nothing to reopen: somebody is in it
        state = record.read_state(directory)
        self.assertNotIn("handback_pending", state)
        self.assertTrue(state["reported"])

    def test_direct_run_confirmation(self):
        config.rename_session("old", SEAT)
        config.update_session(SEAT, conversation="main")
        mark = {"harness": "codex", "conversation": "main", "text": "original result",
                "message_id": "offer", "at": 9991}
        directory = self.ended("run-direct", owner="old", handback_pending=True,
                               handback_typed=mark, handback_wait_reason="busy",
                               handback_note="waiting",
                               merged=True, live_at=9991, live_typed=mark)
        pending = record.read_state(directory)
        path = directory / "run.json"
        write_state = record._write_state
        state = dict(pending)
        state.pop("handback_typed")     # the caller read before the offer

        def deliver():
            return handback.hand_back(state, directory, self.logs.append)

        with patch.object(orch, "find") as find, \
                patch.object(watch, "type_at_prompt", return_value=True) as type_line, \
                patch.object(harness.Harness, "queue_result") as queue, \
                patch.object(harness.load("codex"), "result_seen", return_value=None) as seen, \
                patch.object(handback.time, "monotonic", return_value=50), \
                patch.object(worktrees, "_drop_told") as drop, \
                patch.object(record, "_write_state", wraps=write_state) as write:
            self.assertFalse(deliver())
            seen.assert_called_once_with(SEAT, "main", mark["text"], "offer",
                                         deadline=50 + watch.SENT_WAIT, offered_at=9991)
            self.assertEqual(record.read_state(directory), pending)
            write.assert_not_called()
            drop.assert_not_called()
            seen.return_value = True
            self.assertTrue(deliver())
            done = record.read_state(directory)
            self.assertTrue(done["handed_back"] and done["reported"] and done["live_notified"])
            self.assertFalse({"handback_pending", "handback_typed", "handback_note",
                              "handback_wait_reason", "live_typed"} & done.keys())
            self.assertEqual(state, done)
            self.assertTrue(deliver())
            self.assertEqual(seen.call_count, 2)
            write.assert_called_once()
            drop.assert_called_once_with(done, self.logs.append, directory)

            write.reset_mock()
            drop.reset_mock()
            self.logs.clear()
            state = dict(pending)
            path.write_text("{")
            self.assertFalse(deliver())
            path.write_text(json.dumps(pending | {"handback_typed": {"message_id": None}}))
            self.assertFalse(deliver())
            path.write_text(json.dumps(pending))
            with patch.object(config, "resolve_session", side_effect=config.Error("unreadable")):
                self.assertFalse(deliver())
            seen.side_effect = OSError("unreadable")
            self.assertFalse(deliver())
            seen.side_effect = None
            write.assert_not_called()

            # Change the record after confirmation, just as the atomic write starts.
            later = mark | {"message_id": "later"}

            def race(*args, **kw):
                path.write_text(replacement)
                return write_state(*args, **kw)

            write.side_effect = race
            for change in ({"pid": 42, "state": "running"}, {"handback_typed": later},
                           {"handback_typed": None}, None):
                with self.subTest(change=change):
                    path.write_text(json.dumps(pending))
                    replacement = json.dumps(pending | change) if change else "{"
                    self.assertFalse(deliver())
                    self.assertEqual(path.read_text(), replacement)
                    self.assertEqual(state, pending)
            drop.assert_not_called()
            self.assertEqual(self.logs, [])

            path.write_text(json.dumps(pending))
            replacement = json.dumps(pending | {"live_typed": later})
            self.assertTrue(deliver())
            saved = record.read_state(directory)
            self.assertTrue(saved["handed_back"])
            self.assertEqual(saved["live_typed"], later)
            self.assertNotIn("live_notified", saved)
            find.assert_not_called()
            type_line.assert_not_called()
            queue.assert_not_called()

    def test_a_turn_in_flight_leaves_handback_pending_and_the_tick_delivers_it_once(self):
        directory = self.ended("run-2", owner=SEAT, no_merge=True)
        self.rows = [self.live()]
        self.screen = "working"
        run.announce(record.read_state(directory), directory, self.logs.append)
        self.assertEqual((self.typed, self.cards), ([], []))
        self.assertTrue(record.read_state(directory)["handback_pending"])
        # back at its prompt, the next tick types the line and clears the flag
        self.screen = "at_prompt"
        self.tick()
        self.assertEqual(self.typed, [(SEAT, decided(directory, "NOT MERGED (0 of 0): --no-merge. Next: read the result."))])
        self.assertNotIn("handback_pending", record.read_state(directory))
        # once: the tick that follows has nothing left to deliver
        self.tick()
        self.assertEqual(len(self.typed), 1)
        self.assertEqual(self.cards, [])

    def test_a_seat_read_at_its_prompt_that_takes_no_line_says_why_and_keeps_its_screen(self):
        """13 Oct: a seat idle at its prompt took no hand-back for half an hour, its word read
        `waiting for you` and paged the owner, and the log said only `not at its prompt`."""
        directory = self.ended("run-3", owner=SEAT, no_merge=True)
        self.rows = [self.live()]
        # a seat at work explains itself and keeps nothing
        self.screen, self.rule = "working", "UserPromptSubmit"
        run.announce(record.read_state(directory), directory, self.logs.append)
        self.assertIn("it reads working by UserPromptSubmit", "\n".join(self.logs))
        kept = config.seat_file("refused", SEAT)
        self.assertFalse(kept.exists())
        # on a later pass it reads at its prompt yet takes no line: said again, its screen kept
        self.screen, self.rule = "at_prompt", "Stop"
        self.pane = "a screen with no composer on it\n"
        watch.offer_endings(self.logs.append)
        self.assertEqual(self.typed, [])
        self.assertIn("it reads at_prompt by Stop, its composer not found; "
                      f"its screen is kept in {kept}", "\n".join(self.logs))
        self.assertEqual(kept.read_text(), self.pane)

    def test_a_turn_its_hook_runs_under_an_empty_composer_is_said_once_and_keeps_nothing(self):
        """13 Oct 19:30: Claude Code 2.1.292's spinner no longer says `esc to interrupt`, so a
        seat at work drew an empty composer and its screen read at its prompt, while its
        UserPromptSubmit hook said its turn ran.  The line rightly waited, yet the log called
        that seat at its prompt and kept its screen as a contradiction, on every pass."""
        directory = self.ended("run-4", owner=SEAT, no_merge=True)
        self.rows = [self.live()]
        self.hooked, self.hooked_event = "working", "UserPromptSubmit"
        run.announce(record.read_state(directory), directory, self.logs.append)
        watch.offer_endings(self.logs.append)
        self.assertEqual(self.typed, [])
        self.assertTrue(record.read_state(directory)["handback_pending"])
        said = [line for line in self.logs if "not at its prompt" in line]
        self.assertEqual(len(said), 1, self.logs)
        self.assertIn("it reads at_prompt by prompt.composer, its UserPromptSubmit hook says its "
                      "turn runs, its composer", said[0])
        self.assertFalse(config.seat_file("refused", SEAT).exists())

    def test_a_read_of_why_that_fails_leaves_the_ending_waiting(self):
        # unmarked, the history sweep an hour on took it for history, never typed
        directory = self.ended("run-3", owner=SEAT, no_merge=True)
        self.rows = [self.live()]
        self.screen = "working"
        with patch.object(watch, "untyped", side_effect=config.Error("a composer rule broke")):
            watch.offer_endings(self.logs.append)
        self.assertTrue(record.read_state(directory)["handback_pending"])

    def test_a_hand_back_reaches_a_seat_stopped_on_background_work(self):
        """ak-merge-speed, 6 Oct 22:54: a Claude turn that stopped with a background shell
        still running reads working, though its composer is open and a line typed there goes
        in at once; an ak wait line reached it, and a failed run's hand-back waited two hours."""
        directory = self.ended("run-bg", owner=SEAT, no_merge=True)
        self.rows = [self.live()]
        self.screen, self.hooked_event = "working", "Stop/background"
        run.announce(record.read_state(directory), directory, self.logs.append)
        self.assertEqual([seat for seat, _ in self.typed], [SEAT])
        self.assertNotIn("handback_pending", record.read_state(directory))
        # a turn running, by its own hook, still holds the next one
        other = self.ended("run-busy", owner=SEAT, no_merge=True)
        self.hooked_event = "UserPromptSubmit"
        run.announce(record.read_state(other), other, self.logs.append)
        self.assertEqual(len(self.typed), 1)
        self.assertTrue(record.read_state(other)["handback_pending"])

    def test_endings_reuse_unchanged_history_and_reread_a_new_attempt(self):
        old = self.ended("old", state="stopped", reported=True)
        other = self.ended("other", state="fail", verdict="FAIL", reported=True, tree_stopped=[None, None])
        with patch("agentkit.parsed.FRESH", 0):
            before = dict(record.runs_now())  # the previous tick pass
            fresh = {**before[other], "state": "pass", "verdict": "PASS", "reported": False,
                     "finished_at": 10050}
            record.save_state(other, fresh)
            parsed = record._parsed
            opened = []

            def read(text):
                value = parsed(text)
                if value:
                    opened.append(value["run_id"])
                return value

            with patch.object(record, "_parsed", read), patch.object(handback, "announce") as sent:
                watch.offer_endings(self.logs.append)
        self.assertNotIn(old.name, opened)
        sent.assert_called_once()
        self.assertEqual(sent.call_args.args[1], other)
        self.assertEqual(dict(sent.call_args.kwargs["records"])[old], before[old])
        self.assertEqual(before[other]["state"], "fail")

    def test_endings_read_a_swept_and_delivered_run_once_and_still_count_it(self):
        stamp = [901, {"boot": "host", "ticks": 5}]

        def post(name, **changes):
            return self.ended(name, **{"pid": stamp[0], "process_identity": stamp[1],
                                       "tree_stopped": stamp, "reported": True, **changes})

        done = {post(kind, state=kind) for kind in record.ENDED}
        changed = post("changed", process_identity={"boot": "host", "ticks": 6})
        waiting = post("waiting", reported=False, handed_back=9000)
        recovery = post("recovery", state="error", recovery_pending=True)
        question = post("question", pending_inbox={"question": "merge?", "url": "pr", "sha": "abc"})
        with patch.object(record, "read_state", wraps=record.read_state) as read, \
                patch.object(record, "recovery_lock", wraps=record.recovery_lock) as lock, \
                patch.object(record, "process_active", return_value=False), \
                patch.object(handback.turns, "stop_run_tree") as stop, \
                patch.object(handback, "notify_recovery") as recover, \
                patch.object(handback, "announce") as announce, \
                patch.object(watch, "ask_inbox", return_value=1) as ask:
            watch.offer_endings(self.logs.append)
        self.assertCountEqual([c.args[0] for c in read.call_args_list if c.args[0] in done], done)
        self.assertFalse(any(c.args[0] in done for c in lock.call_args_list))
        self.assertEqual(stop.call_args.args[0]["run_id"], changed.name)
        self.assertEqual(record.read_state(changed)["tree_stopped"][1]["ticks"], 6)
        self.assertEqual(recover.call_args.args[0], recovery)
        self.assertEqual(announce.call_args.args[1], waiting)
        self.assertEqual(set(dict(announce.call_args.kwargs["records"])),
                         done | {changed, waiting, recovery, question})
        ask.assert_called_once()

    def test_an_ending_that_needs_a_decision_first_is_handed_back_before_merged_ones(self):
        """A seat takes one line at a quiet prompt: the failed run's ending, the newest here,
        goes first, before two merged runs' endings waiting for the same seat, which owes work
        and so hears them (6 Oct)."""
        config.plan_path(SEAT).write_text("- [ ] the parser parses\n")
        self.rows = [self.live()]
        self.screen = "working"
        endings = [self.ended(name, owner=SEAT, merged=True, pr="https://github.com/o/r/pull/7")
                   for name in ("run-a", "run-b")] + [self.failed("run-z")]
        for directory in endings:
            run.announce(record.read_state(directory), directory, self.logs.append)
        self.assertEqual(self.typed, [])
        self.screen = "at_prompt"
        self.tick()
        self.assertEqual([text.split()[1] for _, text in self.typed], ["run-z", "run-a", "run-b"])

    def claude(self):
        """The real confirmed send into a fake Claude seat, whose screen reads as a prompt."""
        seat = Claude()
        self.stack.enter_context(patch.object(watch, "type_checked", TYPE_CHECKED))
        self.stack.enter_context(patch.object(orch, "tmux_out", side_effect=seat.keys))
        self.stack.enter_context(patch.object(watch, "pane_text", side_effect=seat.pane))
        return seat

    def test_a_line_the_seat_took_is_never_typed_again(self):
        # 2026-09-23, run 20260923-2146: the seat took the line and began its turn, the echo
        # above its composer read as the line still unsent, and the tick typed it again into
        # the turn in flight -- which queued it, and the seat read the ending twice.
        directory = self.ended("run-once", owner=SEAT, no_merge=True)
        self.rows = [self.live()]
        seat = self.claude()
        run.announce(record.read_state(directory), directory, self.logs.append)
        self.tick()
        self.tick()
        self.assertEqual(seat.read, [decided(directory, "NOT MERGED (0 of 0): --no-merge. Next: read the result.")])
        state = record.read_state(directory)
        self.assertTrue(state["handed_back"])
        self.assertNotIn("handback_pending", state)
        self.assertEqual(self.cards, [])

    def test_a_jobs_line_the_seat_took_is_never_typed_again(self):
        job_dir = config.JOBS / "job-once"
        job_dir.mkdir(parents=True)
        line = "job job-once: 1 task(s) need you. Result: x. Decide the next step."
        jobs.save_job(job_dir, {"job_id": "job-once", "seat": SEAT, "tasks": [],
                               "finished_at": 9990, "handback_pending": line})
        self.rows = [self.live()]
        seat = self.claude()
        self.tick()
        self.tick()
        self.assertEqual(seat.read, [line])
        self.assertNotIn("handback_pending", jobs.read_job(job_dir))
        self.assertEqual(self.cards, [])

    def test_a_line_left_in_its_composer_gets_its_enter_and_never_a_second_copy(self):
        directory = self.ended("run-held", owner=SEAT, no_merge=True)
        self.rows = [self.live()]
        seat = self.claude()
        seat.takes = False          # both Enters leave it where it was typed
        run.announce(record.read_state(directory), directory, self.logs.append)
        self.assertEqual(seat.read, [])
        self.assertTrue(record.read_state(directory)["handback_pending"])
        seat.takes = True
        lock = notify.session_lock

        @contextmanager
        def dialog_meanwhile(name):
            seat.dialog = True      # a dialog opens while the send lock is awaited
            with lock(name) as held:
                yield held

        with patch.object(notify, "session_lock", dialog_meanwhile):
            run.announce(record.read_state(directory), directory, self.logs.append)
        self.assertEqual((seat.read, seat.chosen), ([], 0))
        seat.dialog = False
        self.tick()                 # the Enter it is owed, and not the text again
        # another ending is said before a pass reads that this one left its composer
        other = self.ended("run-other", owner=SEAT, no_merge=True)
        run.announce(record.read_state(other), other, self.logs.append)
        self.tick()                 # gone from the composer: the seat has it
        self.tick()
        self.assertEqual(seat.read, [decided(path, "NOT MERGED (0 of 0): --no-merge. Next: read the result.") for path in (directory, other)])
        self.assertEqual((seat.typed, seat.chosen), (2, 0))
        for path in (directory, other):
            state = record.read_state(path)
            self.assertTrue(state["handed_back"])
            self.assertNotIn("handback_pending", state)
            self.assertNotIn("handback_typed", state)

    def test_a_runs_line_whose_enter_failed_stays_as_typed_when_wait_changes(self):
        directory = self.ended("run-enter", owner=SEAT, state="fail", verdict="FAIL")
        say = lambda: run.announce(record.read_state(directory), directory, self.logs.append)
        watch.seat_write(SEAT, wait={"kind": "run", "on": "run-enter", "run": "run-enter",
                                     "at": 9000, "over": "run run-enter ended FAIL" + watch.FRESH_NOTE})
        self.rows = [self.live()]
        seat = self.claude()
        seat.fails = True           # the text goes in and its Enter does not
        say()
        told = seat.composer
        self.assertTrue(told.endswith(watch.FRESH_NOTE), told)
        self.assertEqual(seat.read, [])
        seat.enter()                # delivered, and the seat replaces its wait
        watch.seat_write(SEAT, wait={"kind": "until", "on": "the supplier",
                                     "until": "2099-01-01", "at": 9996})
        say()
        self.assertEqual((seat.read, seat.typed), ([told], 1))
        saved = record.read_state(directory)
        self.assertTrue(saved["handed_back"])
        self.assertNotIn("handback_pending", saved)
        self.assertNotIn("handback_typed", saved)

        # A seat reopened fresh since a failed Enter — in a new session or a respawned pane —
        # gets the fresh note on the new process.
        for label, next_row in (("new-seat", {**self.live(), "created": 2}),
                                ("respawned-pane", {**self.live(), "pid": 22})):
            with self.subTest(label):
                reopen = self.ended(f"run-{label}", owner=SEAT, state="fail", verdict="FAIL")
                watch.seat_write(SEAT, wait=None)
                self.rows = [{**self.live(), "pid": 11}]
                seat = self.claude()
                seat.fails = True
                run.announce(record.read_state(reopen), reopen, self.logs.append)
                self.assertFalse(seat.composer.endswith(watch.FRESH_NOTE))
                self.rows = [next_row]
                seat = self.claude()
                watch.seat_write(SEAT, wait={
                    "kind": "run", "on": reopen.name, "run": reopen.name,
                    "at": 9000, "over": f"run {reopen.name} ended FAIL" + watch.FRESH_NOTE})
                run.announce(record.read_state(reopen), reopen, self.logs.append)
                self.assertEqual(len(seat.read), 1, seat.read)
                self.assertTrue(seat.read[0].endswith(watch.FRESH_NOTE), seat.read[0])

    def test_a_jobs_line_whose_enter_failed_is_never_typed_again(self):
        job_dir = config.JOBS / "job-enter"
        job_dir.mkdir(parents=True)
        line = "job job-enter: 1 task(s) need you. Result: x. Decide the next step."
        jobs.save_job(job_dir, {"job_id": "job-enter", "seat": "old", "tasks": [],
                               "finished_at": 9990, "handback_pending": line})
        config.rename_session("old", SEAT)      # renamed since, and back without its conversation
        watch.seat_write(SEAT, wait={"kind": "job", "on": "job-enter", "over": watch.FRESH_NOTE})
        told = line + watch.FRESH_NOTE
        self.rows = [self.live()]
        seat = self.claude()
        seat.fails = True           # the text goes in and its Enter does not
        self.tick()
        self.assertEqual((seat.read, seat.composer), ([], told))
        self.assertEqual(jobs.read_job(job_dir)["handback_pending"], line)
        seat.enter()                # the owner sends it before the next pass
        watch.seat_write(SEAT, wait=None)
        self.tick()
        self.tick()
        self.assertEqual((seat.read, seat.typed), ([told], 1))
        self.assertNotIn("handback_pending", jobs.read_job(job_dir))
        self.assertEqual(self.cards, [])

    def test_text_the_owner_added_to_a_line_waiting_for_its_enter_is_never_sent(self):
        directory = self.ended("run-edited", owner=SEAT, no_merge=True)
        self.rows = [self.live()]
        seat = self.claude()
        seat.fails = True           # the text goes in and its Enter does not
        run.announce(record.read_state(directory), directory, self.logs.append)
        seat.composer += " and the owner's own words"
        draft = seat.composer
        self.tick()
        self.tick()
        self.assertEqual((seat.read, seat.composer), ([], draft))
        self.assertTrue(record.read_state(directory)["handback_pending"])
        seat.enter()                # the owner sends it, the line with their words
        self.tick()
        self.assertEqual((seat.read, seat.typed), ([draft], 1))
        self.assertTrue(record.read_state(directory)["handed_back"])

    def test_a_line_waiting_for_its_enter_gets_none_its_sender_refuses(self):
        self.rows = [self.live()]
        seat = self.claude()
        line = "The acme tests passed."
        seat.composer = line
        self.assertFalse(watch.type_at_prompt(
            self.live(), line, self.logs.append, cfg=self.cfg,
            typed={"line": line, "seat": self.live()["created"]}, stale=lambda _held: True))
        self.assertEqual((seat.read, seat.composer), ([], line))

    def test_a_line_wrapped_past_the_bottom_rows_gets_its_enter_before_it_counts_as_delivered(self):
        # 2026-10-05: a 712-character told line, seven rows in a 117-column pane, sat unsent in
        # who-builds' composer for 18 hours: eight bottom rows never hold it whole
        self.rows = [self.live()]
        seat = self.claude()
        line = ("From acme-seat: " + "the red check is not a break in main " * 19).strip()
        seat.composer, seat.wrap = line, 117
        mark = {"line": line, "seat": self.live()["created"]}
        self.assertFalse(watch.type_at_prompt(self.live(), line, self.logs.append,
                                              cfg=self.cfg, typed=mark))
        self.assertEqual((seat.read, seat.composer), ([line], ""))
        self.assertTrue(watch.type_at_prompt(self.live(), line, self.logs.append,
                                             cfg=self.cfg, typed=mark))

    def test_a_line_taller_than_the_read_gets_its_enter_and_counts_delivered_once_taken(self):
        """Its top above the rows a composer is read in, its end alone there is the line: it
        gets its Enter, and counts delivered only once its composer reads empty (#590)."""
        self.rows = [self.live()]
        seat = self.claude()
        line = ("Result: " + "acme-result " * 55).strip()
        seat.composer, seat.wrap, seat.takes = line, 40, False
        mark = {"line": line, "seat": self.live()["created"]}
        for _ in range(2):          # its Enter goes, and the harness leaves it where it was
            self.assertFalse(watch.type_at_prompt(self.live(), line, self.logs.append,
                                                  cfg=self.cfg, typed=mark))
        self.assertEqual((seat.read, seat.composer), ([], line))
        seat.takes = True
        self.assertFalse(watch.type_at_prompt(self.live(), line, self.logs.append,
                                              cfg=self.cfg, typed=mark))
        self.assertEqual((seat.read, seat.composer), ([line], ""))
        self.assertTrue(watch.type_at_prompt(self.live(), line, self.logs.append,
                                             cfg=self.cfg, typed=mark))

    def test_an_earlier_message_ending_like_the_line_never_passes_for_the_composer(self):
        """#590 round 3: the composer is read from its own prompt row down, so the same line
        shown higher up, already sent, holds no Enter open for what the owner typed below it."""
        self.rows = [self.live()]
        seat = self.claude()
        line = "run acme finished PASS: merged. Decide the next step."
        seat.read = ["run acme-older finished PASS: merged. Decide the next step."] * 8
        for composer, holds in (("", "empty"), ("and run the docs", "other")):
            with self.subTest(composer=composer):
                seat.composer = composer
                self.assertEqual(watch.composer_holds(SEAT, self.live(), line, self.cfg), holds)

    def test_a_one_row_draft_that_only_ends_the_way_the_line_does_is_the_owners(self):
        """A line whose Enter failed, cleared by the owner, and a short draft of their own that
        happens to end it: no Enter goes onto that."""
        self.rows = [self.live()]
        seat = self.claude()
        line = "run acme finished PASS: merged. Decide the next step."
        seat.composer = "the next step."
        self.assertFalse(watch.type_at_prompt(
            self.live(), line, self.logs.append, cfg=self.cfg,
            typed={"line": line, "seat": self.live()["created"]}))
        self.assertEqual((seat.read, seat.composer), ([], "the next step."))

    def test_what_the_owner_typed_in_the_gap_before_a_hand_backs_enter_is_never_sent(self):
        """Hand-backs, job hand-backs and wait notices pass no check of their own: before its
        first Enter, or its retry, a line goes only while its composer holds it alone (#590,
        run 2129)."""
        self.rows = [self.live()]
        seat = self.claude()
        seat.wrap = 40
        line = "The acme tests passed."
        edits = {"beside it": lambda text: text + " and the owner's own words",
                 "into it": lambda text: text[:-1] + ", and the owner's own words",
                 "past the read": lambda text: text + " and the owner's own words" * 30}
        cases = [("first Enter", 1, edit) for edit in edits] + [("retried Enter", 2, "beside it")]
        for stage, at, edit in cases:
            with self.subTest(stage=stage, edit=edit):
                seat.composer, seat.read, seat.typed, seat.takes = "", [], 0, at == 1
                pauses = []

                def owner_types(_seconds):
                    pauses.append(True)
                    if len(pauses) == at:
                        seat.composer, seat.takes = edits[edit](seat.composer), True

                with patch.object(watch.time, "sleep", side_effect=owner_types):
                    self.assertFalse(watch.type_at_prompt(self.live(), line, self.logs.append,
                                                          cfg=self.cfg))
                self.assertEqual((seat.read, seat.composer, seat.typed),
                                 ([], edits[edit](line), 1))

    def test_a_line_counts_as_sent_only_once_its_composer_reads_empty(self):
        """#590's second case: the owner edits the line while its Enter is confirmed, so it no
        longer reads whole there.  That is no delivery: the edit is theirs to send, and the line
        counts delivered once its composer reads empty."""
        self.rows = [self.live()]
        seat = self.claude()
        line = "The acme tests passed."
        edits = {"into it": lambda text: text[:-1] + ", and the owner's own words",
                 "past the read": lambda text: text + " and the owner's own words" * 30}
        for edit, change in edits.items():
            with self.subTest(edit=edit):
                seat.composer, seat.read, seat.typed, seat.takes, seat.wrap = "", [], 0, False, 40
                pauses, marks = [], []

                def owner_types(_seconds):
                    pauses.append(True)
                    if len(pauses) == 2:    # the wait that confirms the first Enter
                        seat.composer = change(seat.composer)

                with patch.object(watch.time, "sleep", side_effect=owner_types):
                    self.assertFalse(watch.type_at_prompt(self.live(), line, self.logs.append,
                                                          cfg=self.cfg, receipt=marks.append))
                self.assertEqual((seat.read, seat.composer), ([], change(line)))
                seat.takes = True
                seat.enter()                # the owner sends it, the line with their words
                self.assertTrue(watch.type_at_prompt(self.live(), line, self.logs.append,
                                                     cfg=self.cfg, typed=marks[-1]))

    def test_a_hand_back_too_tall_to_show_whole_still_gets_its_enter(self):
        self.rows = [self.live()]
        seat = self.claude()
        end = " Result: /runs/acme/result.md. Decide the next step."
        line = "run acme finished FAIL: " + "acme " * 120 + end
        seat.wrap = 40
        with patch.object(watch.time, "sleep"):
            self.assertTrue(watch.type_at_prompt(self.live(), line, self.logs.append,
                                                 cfg=self.cfg))
        self.assertEqual(seat.read, [line])

    def test_a_folded_line_typed_before_the_bound_still_gets_its_enter(self):
        self.rows = [self.live()]
        seat = self.claude()
        line = "run acme finished FAIL: " + "acme-finding " * 80
        seat.composer, seat.folds, seat.takes = line, watch.screen("claude")["folds_over"], True
        mark = {"line": line, "seat": self.live()["created"]}
        self.assertFalse(watch.type_at_prompt(self.live(), line, self.logs.append,
                                              cfg=self.cfg, typed=mark))
        self.assertEqual((seat.read, seat.composer), ([line], ""))
        self.assertTrue(watch.type_at_prompt(self.live(), line, self.logs.append,
                                             cfg=self.cfg, typed=mark))

    def test_each_harnesss_own_screen_of_a_long_or_tall_line_holds_it_alone_until_the_owner_adds(self):
        """Real captures, 40 columns: Claude 2.1.291 folds a line past its fold into `[Pasted
        text #1]` and scrolls a taller one to its last rows; Grok Build 1.0.46 scrolls in its box
        with a scrollbar inside the edge, the box past the read on a pane 40 or 50 rows tall; Antigravity scrolls under `↑ N more lines`, the whole
        composer in the read on a short pane; Codex and Muse grow it past the read."""
        self.rows = [self.live()]
        made = lambda n: ("run 20261006-1534 finished FAIL: a case. " * 40)[:n]
        for harness, screen, line in (("claude", "claude-folded-line", made(900)),
                                      ("claude", "claude-scrolled-line", made(700)),
                                      ("grokbuild", "grok-tall-line", made(700)),
                                      ("grokbuild", "grok-40-rows-tall-line", made(700)),
                                      ("grokbuild", "grok-50-rows-tall-line", made(700)),
                                      ("antigravity", "antigravity-tall-line", made(700)),
                                      ("antigravity", "antigravity-short-tall-line", made(700)),
                                      ("codex", "codex-tall-line", made(700)),
                                      ("muse", "muse-tall-line", made(700))):
            for shown, holds in ((f"{screen}-pane", "line"),
                                 (f"{screen}-and-owner-words-pane", "other")):
                with self.subTest(screen=shown):
                    pane = (REPO / f"tests/fixtures/{shown}.txt").read_text()
                    with patch.object(watch, "pane_text", return_value=pane), \
                            patch.object(watch, "seat_model", return_value=(harness, "acme")):
                        self.assertEqual(
                            watch.composer_holds(SEAT, self.live(), line, self.cfg), holds)
        # review 20261006-2113: Grok's thumb ends in the block its scroll position needs, `▂`
        # on this screen, which is also what a line ending in those words typed alone shows
        pane = (REPO / "tests/fixtures/grok-tall-line-and-owner-words-pane.txt").read_text()
        self.assertIn("▂", pane)
        with patch.object(watch, "pane_text", return_value=pane), \
                patch.object(watch, "seat_model", return_value=("grokbuild", "acme")):
            alone = made(700) + " and fix the login"
            self.assertEqual(watch.composer_holds(SEAT, self.live(), alone, self.cfg), "line")
        # Antigravity's read heading on an owner's `> ` in an indented row: theirs, not a prompt;
        # on its empty prompt, eleven background commands under it: empty
        pane = (REPO / "tests/fixtures/antigravity-tall-line-pane.txt").read_text()
        tail = watch.pane_tail(pane)
        edited = pane.replace(tail, tail.replace("20261006", "> 20261006", 1))
        pane = (REPO / "tests/fixtures/antigravity-background-pane.txt").read_text()
        row = next(row for row in pane.splitlines() if "[12:08:46]" in row)
        listed = pane.replace(row, "\n".join([row] * 11)).replace("1 task(s)", "11 task(s)")
        self.assertEqual(watch.strip_sgr(watch.pane_tail(listed).splitlines()[0]), ">")
        for pane, line, holds in ((edited, made(700), "other"), (listed, "acme passed.", "empty")):
            with patch.object(watch, "pane_text", return_value=pane), \
                    patch.object(watch, "seat_model", return_value=("antigravity", "acme")):
                self.assertEqual(watch.composer_holds(SEAT, self.live(), line, self.cfg), holds)

    def test_a_fail_at_the_last_round_hands_back_and_sends_no_card(self):
        directory = self.failed()
        self.rows = [self.live()]
        run.announce(record.read_state(directory), directory, self.logs.append)
        self.assertEqual(self.typed, [(SEAT, decided(directory, "FAIL (3 of 3): "
            "a.py:1 - one. Next: split the task."))])
        self.assertEqual(self.cards, [])
        # and no row sends him to it either, while the seat that was told is still there
        found = watch.session_state(SEAT, session=self.live(), cfg=self.cfg)
        self.assertNotIn("run-fail", found["reason"])

    def test_a_fail_says_why_and_only_spent_reviews_say_split(self):
        # every review passed; the final check failed on the account, not on the work: the
        # line names the check's failing line, and no split is asked of a task nobody faulted
        scope = "`bash tests/smoke.sh` — FAIL  4 ak run: no delete_repo scope"
        checked = self.ended("run-40", owner=SEAT, state="fail", verdict="FAIL", rounds=3,
                             round_summaries=[{}, {}, {}],
                             findings="VERDICT: PASS\n\n## Findings\n- none\n",
                             final_check={"outcome": "failed", "sha": "a" * 40, "line": scope})
        line = handback.handback_line(record.read_state(checked), checked)
        self.assertIn(f"FAIL (3 of 3): the final check failed: {' '.join(scope.split())}. Next: rewrite", line)
        # a record from before the line was kept still names the check its gate recorded
        older = self.ended("run-41", owner=SEAT, state="fail", verdict="FAIL", rounds=3,
                           round_summaries=[{}, {}, {}], findings="VERDICT: PASS\n",
                           final_check={"outcome": "failed", "sha": "a" * 40},
                           done_when_failure={"every": [], "once": [
                               ["bash tests/smoke.sh", "acceptance: FAILED"]]})
        self.assertEqual(handback.handback_reason(record.read_state(older)), "after 3 rounds, the final "
                         "check failed: `bash tests/smoke.sh` — acceptance: FAILED")
        # a review FAIL carries its blocking findings, the first 600 characters -- saying so
        # when that cuts them short -- and never the follow-ups listed after them
        finding = "- a.py:1 - " + "x" * 700
        failed = self.ended("run-42", owner=SEAT, state="fail", verdict="FAIL", rounds=3,
                            round_summaries=[{}, {}, {}], findings=(
                                f"VERDICT: FAIL\n\n## Findings\n{finding}\n\n"
                                "## Follow-ups\n- c.py:3 - rename it - clarity\n"))
        state = record.read_state(failed)
        self.assertEqual(handback.handback_reason(state),
                         f"after 3 rounds, 1 open finding, cut short here: {finding[:600]}")
        self.assertIn("Next: split the task.", handback.handback_line(state, failed))

    def test_a_long_review_and_an_overridden_pass_still_say_why(self):
        # The text tail drops the first findings; the receipt keeps the weighed records.
        first = "- a.py:1 - the gate is off by one - wrong outcome"
        whole = (f"VERDICT: FAIL\n\n## Findings\n{first}\n"
                 + "".join(f"- n{i}.py:1 - {'y' * 80}\n" for i in range(150)))
        self.assertGreater(len(whole), 12000)
        answer = self.root / "final.md"
        answer.write_text(whole)
        long = self.ended("run-43", owner=SEAT, state="fail", verdict="FAIL", rounds=3,
                          round_summaries=[{}, {}, {}], findings=whole.strip()[-8000:],
                          review_records=records(whole),
                          findings_file=str(answer))
        state = record.read_state(long)
        said = handback.handback_reason(state)
        self.assertTrue(said.startswith(
            f"after 3 rounds, 151 open findings, cut short here (every one in full: {answer}): "
            f"{first} $ echo 'fixture evidence'; exit 1 [exit 1] fixture evidence - n0.py:1 - "))
        # where it points holds every one of them
        named = answer.read_text()
        self.assertTrue(all(f"- n{i}.py:1 - " in named for i in range(150)) and first in named)
        self.assertIn("Next: split the task.", handback.handback_line(state, long))
        # a PASS the loop failed -- the reviewer exited 1, the checkout moved -- says so
        review = {**self.ended_review(), "verdict": "FAIL", "returncode": 1,
                  "overridden": "the reviewer said PASS but exited 1"}
        exited = self.ended("run-44", owner=SEAT, state="fail", verdict="FAIL", rounds=3,
                            round_summaries=[{}, {}, {}], review=review,
                            findings="VERDICT: PASS\n\n## Findings\n- none\n")
        line = handback.handback_line(record.read_state(exited), exited)
        self.assertIn("FAIL (3 of 3): the reviewer said PASS but exited 1. "
                      "Next: read the result.", line)

    def test_a_gone_seat_is_reopened_to_hear_its_run_end(self):
        directory = self.ended("run-3", owner=SEAT, handback_pending=True)
        self.rows = []                       # nobody is in it and tmux holds nothing
        ridden, ensure, state = [], orch.ensure, record.read_state(directory)
        with ThreadPoolExecutor(1) as other:
            # busy send lock: left to its holder, which may want delivery_lock next
            with notify.session_lock(SEAT):
                other.submit(run.announce, state, directory, self.logs.append).result(timeout=10)
                self.assertEqual(self.reopened, [])
            def reopen(*args, **kw):
                ridden.append(other.submit(handback.riding, SEAT).result(timeout=10))
                return ensure(*args, **kw)
            with patch.object(orch, "ensure", side_effect=reopen):
                run.announce(state, directory, self.logs.append)
        self.assertEqual(ridden, [""])       # first prompt while reopening hears nothing
        self.assertEqual(self.reopened, [(SEAT, True)])
        self.assertEqual(self.typed, [(SEAT, "continue Finished run-3: run run-3 finished "
                                             f"PASS, result at {directory / 'result.md'}")])
        self.assertEqual(self.cards, [])
        state = record.read_state(directory)
        self.assertTrue(state["reported"])
        self.assertNotIn("handback_pending", state)

    def test_an_ending_under_a_gone_seat_is_handed_back_not_rowed(self):
        self.failed("run-5")
        self.rows = [{**self.live(), "exited": True}]
        found = watch.session_state(SEAT, session=self.rows[0], cfg=self.cfg, number=1)
        self.assertEqual(found["word"], "needs you")
        self.assertEqual(found["reason"], "session closed: press 1 to reopen")

    def test_an_ending_already_handed_back_stays_the_orchestrators_when_the_seat_closes(self):
        directory = self.failed("run-8")
        self.rows = [self.live()]
        run.announce(record.read_state(directory), directory, self.logs.append)
        self.assertTrue(record.read_state(directory)["handed_back"])
        # the seat closes afterwards: the ending was said, so no row sends the owner to it
        self.rows = [{**self.live(), "exited": True}]
        found = watch.session_state(SEAT, session=self.rows[0], cfg=self.cfg, number=1)
        self.assertEqual(found["reason"], "session closed: press 1 to reopen")
        # and the tick leaves it alone however it is flagged
        record.save_state(directory, {**record.read_state(directory), "handback_pending": True})
        self.rows = [self.live()]
        self.tick()
        self.assertEqual(len(self.typed), 1)

    def test_an_ending_waits_for_a_seat_that_cannot_be_reopened(self):
        runs = [self.failed("run-9"), self.failed("run-9b")]
        self.rows = []
        with patch.object(orch, "ensure", side_effect=config.Error("no pane")) as ensure:
            watch.offer_endings(self.logs.append)
            watch.offer_endings(self.logs.append)
        self.assertEqual(ensure.call_count, 2)      # tried once per pass across both runs
        self.assertEqual([status.handback_waiting(record.read_state(d)) for d in runs],
                         ["hand-back waiting: it could not be reopened: no pane"] * 2)
        self.assertEqual((self.typed, self.cards), ([], []))
        self.assertEqual([line for line in self.logs if "waits for" in line], [
            f"run {d.name} waits for the {SEAT} seat (it could not be reopened: no pane)"
            for d in runs])
        # a line typed into the composer it died with is heard by nobody
        typed = {**record.read_state(runs[0]), "handback_typed": {"line": "run run-9", "seat": 1}}
        self.assertTrue(watch.unheard([(runs[0], typed)]))
        # the daily sweep past a week keeps a gone seat with waiting endings, never an owner-closed one
        config.update_session(SEAT, seen=9990)
        for name in ("closed", "job-only"):
            config.save_session(self.cfg, name, "fable", ["astra"],
                                {"cwd": str(self.root), "created": 100, "seen": 9990,
                                 "conversation": f"thread-{name}", "id_source": orch.LAUNCHER})
            (config.JOBS / name).mkdir(parents=True)
            jobs.save_job(config.JOBS / name, {"seat": name, "handback_pending": "its line"})
        watch.seat_write("closed", stopped_at=9990, closed_by_owner=True)
        self.ended("run-closed", owner="closed", state="fail", verdict="FAIL", handback_pending=True)
        with patch.object(orch, "sweep_finished"), \
                patch.object(orch, "session_absent", return_value=True), \
                patch.object(watch.time, "time", return_value=9990 + config.SESSION_STALE + 1):
            orch.sweep(self.logs.append)
        self.assertIn(SEAT, config.session_records())
        self.assertIn("job-only", config.session_records())
        self.assertNotIn("closed", config.session_records())
        # it comes back: one hand-back each, and nothing pending for any later tick to repeat
        self.rows = [self.live()]
        self.tick()
        self.tick()
        self.assertEqual(len(self.typed), 2)
        self.assertFalse(any("handback_pending" in record.read_state(d) for d in runs))

    def test_a_resumed_ending_hands_back_instead_of_asking_for_recovery(self):
        # a resume leaves `recovery_pending` on the record; the attempt still ended, so the
        # line is a verdict's and not a recovery notice's, and nothing says it twice
        directory = self.ended("run-10", owner=SEAT, state="fail", verdict="FAIL",
                               recovery_pending=True, rounds=2, round_summaries=[{}, {}],
                               findings="VERDICT: FAIL\n\n## Findings\n- a.py:1 - one - why\n")
        self.rows = [self.live()]
        run.announce(record.read_state(directory), directory, self.logs.append)
        self.assertEqual(self.typed, [(SEAT, decided(directory, "FAIL (2 of 2): "
            "a.py:1 - one. Next: split the task."))])
        self.assertEqual(self.cards, [])
        # reaping it afterwards is not a second chance to say the same thing
        run.reap(directory, record.read_state(directory))
        self.assertEqual(len(self.typed), 1)
        self.assertEqual(self.cards, [])

    def test_a_new_attempt_forgets_what_the_last_ending_said(self):
        directory = self.failed("run-18")
        self.rows = [self.live()]
        run.announce(record.read_state(directory), directory, self.logs.append)
        self.assertTrue(record.read_state(directory)["handed_back"])
        record.save_state(directory, {**record.read_state(directory), "state": "interrupted",
                                   "recovery_pending": True, "finished_at": None,
                                   "scratch": True, "worktree": str(self.root), "rounds": 3})
        (directory / "task.md").write_text(
            "---\nrepo: none\n---\n# T\n\n## Done when\n```bash\ntrue\n```\n")
        with patch.object(run, "drive", return_value=0), patch.object(run, "logger",
                                                                      return_value=print):
            run.cmd_resume([directory.name])
        state = record.read_state(directory)
        self.assertNotIn("handed_back", state)
        self.assertNotIn("handback_pending", state)
        # and a mark that outlived an attempt anyway cannot outlive the next pending ending:
        # this attempt ended long after that line was typed, so nobody has heard this one
        record.save_state(directory, {**record.read_state(directory), "state": "fail",
                                   "verdict": "FAIL", "finished_at": 9995, "handed_back": 1})
        self.screen = "working"
        run.announce(record.read_state(directory), directory, self.logs.append)
        state = record.read_state(directory)
        self.assertTrue(state["handback_pending"])
        self.assertNotIn("handed_back", state)
        self.screen = "at_prompt"
        self.typed.clear()
        self.tick()
        self.assertEqual(len(self.typed), 1)

    def test_an_interrupted_run_hands_back_a_result_that_exists(self):
        directory = self.ended("run-19", owner=SEAT, state="interrupted", verdict=None,
                               finished_at=None, interrupted_at=9990, recovery_pending=True,
                               interruption_reason="Run process exited or its identity changed.",
                               rounds=2, round_summaries=[], findings="")
        (directory / "result.md").unlink(missing_ok=True)
        self.rows = [self.live()]
        handback.notify_recovery(directory, record.read_state(directory))
        self.assertEqual(self.typed, [(SEAT, decided(directory, (
            "FAIL (0 of 2): Run process exited or its identity changed. Next: read the result.")))])
        self.assertTrue((directory / "result.md").is_file())

    def test_recovery_after_report(self):
        report = handback.record_result

        def finish_report(directory, state, log, **kw):
            report(directory, state, log, **kw)
            with handback.delivery_lock(directory):
                if change is None:
                    (directory / "run.json").write_text("{")
                else:
                    record.save_state(directory, {**state, **change})

        changes = ({"pid": 42, "state": "running"}, {"interrupted_at": 9991}, {"state": "running"},
                   {"state": "pass"}, {"recovery_acknowledged_at": 9995},
                   {"handed_back": 9995, "reported": True}, {"recovery_notified": "nobody"},
                   {"handback_pending": True, "handback_typed": {"message_id": "offer"}},
                   {"handback_pending": True, "handback_typed": {"message_id": None}},
                   None, {})
        for seat in ("live", "reopenable", "gone"):
            for i, change in enumerate(changes):
                with self.subTest(seat=seat, change=change):
                    self.rows = [self.live()] if seat == "live" else []
                    self.typed, self.reopened, self.cards = [], [], []
                    watch.pane_text.reset_mock()
                    watch.live_state.reset_mock()
                    directory = self.ended(f"run-{seat}-{i}", owner=SEAT, state="interrupted",
                                           verdict=None, finished_at=None, interrupted_at=9990,
                                           recovery_pending=True)
                    state = record.read_state(directory)
                    expected = None if change is None else {**state, **change}
                    with patch.object(handback, "record_result", finish_report), \
                            patch.object(watch, "seat_gone", return_value=seat == "gone"):
                        handback.notify_recovery(directory, state)
                    saved = record.read_state(directory)
                    if change == {}:
                        self.assertEqual(len(self.typed), int(seat != "gone"))
                        self.assertEqual(len(self.reopened), int(seat == "reopenable"))
                        self.assertEqual(self.cards, [])
                        self.assertEqual(saved["recovery_notified"],
                                         "nobody" if seat == "gone" else "orchestrator")
                        self.assertEqual(state, saved)
                    else:
                        self.assertEqual((self.typed, self.reopened, self.cards), ([], [], []))
                        self.assertEqual(saved, expected)
                        watch.pane_text.assert_not_called()
                        watch.live_state.assert_not_called()

    def test_direct_recovery_confirmation(self):
        config.update_session(SEAT, conversation="main")
        mark = {"harness": "codex", "conversation": "main", "text": "run-direct is unfinished",
                "message_id": "offer", "at": 9991}
        directory = self.ended("run-direct", owner=SEAT, state="interrupted", verdict=None,
                               finished_at=None, interrupted_at=9990, handback_pending=True,
                               handback_typed=mark)
        pending = record.read_state(directory)
        self.rows = [self.live()]
        for seen in None, True:
            with self.subTest(seen=seen), \
                    patch.object(harness.load("codex"), "result_seen", return_value=seen):
                handback.notify_recovery(directory, record.read_state(directory))
                saved = record.read_state(directory)
                self.assertEqual(saved.get("recovery_notified"), "orchestrator" if seen else None)
                self.assertEqual((saved == pending, "handback_typed" in saved), (not seen,) * 2)
                self.assertEqual((self.typed, self.reopened, self.cards), ([], [], []))

    def test_direct_announcement_confirmation(self):
        """A line queued on its seat's conversation is its ending's one line: a seat gone since is
        reopened to look for it there, and a merge since is recorded once it arrived.  Only where
        it never did is it sent again."""
        config.update_session(SEAT, conversation="main")
        queued = {"harness": "codex", "conversation": "main", "text": "run-direct ended",
                  "line": "run-direct ended", "message_id": "offer", "at": 9991, "seat": 1}
        sent = dict(owner=SEAT, handback_pending=True, handback_typed=queued)
        announce = lambda d: run.announce(record.read_state(d), d, self.logs.append)
        seen = lambda val: patch.object(harness.load("codex"), "result_seen", return_value=val)
        def send_end(kind, name):
            if kind == "job":
                (d := config.JOBS / name).mkdir(parents=True)
                jobs.save_job(d, {"job_id": name, "seat": SEAT, "finished_at": 9990,
                                  "handback_pending": "job done", "handback_typed": queued})
                jobs.deliver_job_handbacks(self.logs.append)
                return jobs.read_job(d)
            extra = (dict(state="fail", verdict="FAIL") if kind == "fail"
                     else dict(state="interrupted", verdict=None, finished_at=None, interrupted_at=9990))
            d = self.ended(name, **sent, **extra)
            (announce if kind == "fail" else lambda p: handback.notify_recovery(p, record.read_state(p)))(d)
            return record.read_state(d)

        for kind in ("fail", "interrupted", "job"):
            for arrived in True, False:
                with self.subTest(ending=kind, arrived=arrived), seen(None) as look:
                    self.rows, self.typed, self.reopened = [], [], []
                    saved = send_end(kind, f"end-{kind}-{arrived}")
                    self.tick()
                    self.assertFalse({"handback_pending", "handback_typed"} & saved.keys())
                    self.assertEqual([(l["line"], l["typed"]) for l in watch.seat_read(SEAT)["owed_lines"]],
                                     [("run-direct ended", queued)])
                    self.assertEqual((self.reopened, self.typed), ([(SEAT, True)], []))
                    look.return_value = arrived
                    for _ in range(2):
                        watch.tell_owed(SEAT, self.logs.append)
                    self.assertIsNone(watch.seat_read(SEAT)["owed_lines"])
                    self.assertEqual(self.typed, [] if arrived else [(SEAT, "run-direct ended")])
        self.typed = []     # its seat is open again
        for arrived in None, False, True:
            with self.subTest(merged=arrived), seen(arrived):
                d = self.ended(f"run-merged-{arrived}", merged=True, **sent)
                pending = record.read_state(d)
                announce(d)
                saved = record.read_state(d)
                self.assertEqual((saved == pending, bool(saved.get("handed_back"))), (arrived is None, arrived is not None))
        self.assertEqual((self.typed, self.cards), ([], []))

    def test_recovery_serializes_acknowledgment_with_delivery(self):
        directory = self.ended("run-parked", owner=SEAT, state="interrupted", verdict=None,
                               finished_at=None, interrupted_at=9990)
        self.rows = [self.live()]

        def acknowledge():
            with record.recovery_lock(directory, wait=False):
                transitions.acknowledge(directory)

        def look(name):
            with self.assertRaises(BlockingIOError):
                other.submit(acknowledge).result()
            return True

        # The watcher calls directly, outside reap's recovery lock.
        with ThreadPoolExecutor(1) as other, patch.object(orch, "watching", look):
            handback.notify_recovery(directory, record.read_state(directory))
        self.assertEqual(len(self.typed), 1)

    def test_an_interruption_is_tried_past_the_hour_but_never_first_as_history(self):
        waits, history = (self.ended(name, owner=SEAT, state="interrupted", verdict=None,
                                     finished_at=None, interrupted_at=9990, recovery_pending=True)
                          for name in ("run-waits", "run-history"))
        with patch.object(orch, "ensure", side_effect=config.Error("no pane")):
            handback.notify_recovery(waits, record.read_state(waits))
        with patch.object(watch.time, "time", return_value=9990 + 2 * watch.HANDBACK_MAX_AGE):
            for directory, reopened in ((history, 0), (waits, 1), (history, 1)):
                handback.notify_recovery(directory, record.read_state(directory))
                self.assertEqual(len(self.reopened), reopened)
        self.assertEqual(len(self.typed), 2)        # the second into the seat now back

    def test_recovery_leaves_a_busy_send_lock_to_the_pr_decision(self):
        decision = "Changes requested"
        mark = handback.mark_delivery

        def save(run_dir, state, **marks):
            if marks.get("decision_typed"):
                # The PR sender holds the seat and needs the delivery lock next.
                self.rows = []
                saved = record.read_state(run_dir)
                other.submit(handback.reap, run_dir, saved).result(timeout=10)
                self.assertEqual(record.read_state(run_dir), saved)
                self.assertEqual((self.reopened, self.cards), ([], []))
            return mark(run_dir, state, **marks)

        for number, gone in enumerate((False, True), 1):
            with self.subTest(gone=gone), patch.object(watch, "seat_gone", return_value=gone):
                pr = f"https://github.com/acme/widget/pull/{number}"
                directory = self.ended(f"run-pr-{number}", owner=SEAT, state="interrupted",
                                       verdict=None, finished_at=None, interrupted_at=9990,
                                       tree_stopped=[None, None], pr=pr, merge_note=decision)
                self.rows, self.cards, self.reopened = [self.live()], [], []
                seat = self.claude()
                with ThreadPoolExecutor(1) as other, patch.object(handback, "mark_delivery", save):
                    self.assertTrue(watch.say(False, self.logs.append, decision, pr, SEAT))
                self.assertEqual(len(seat.read), 1)
                state = handback.reap(directory, record.read_state(directory))
                self.assertEqual(state["recovery_notified"], "nobody" if gone else "orchestrator")
                self.assertEqual((len(self.reopened), self.cards), (0 if gone else 1, []))

    def test_a_gone_seat_is_reopened_to_hear_of_an_interruption(self):
        directory = self.ended("run-20", owner=SEAT, state="interrupted", verdict=None,
                               finished_at=None, interrupted_at=9990, recovery_pending=True,
                               rounds=2, round_summaries=[], findings="")
        self.rows = []                      # nobody is in it any more
        handback.notify_recovery(directory, record.read_state(directory))
        self.assertEqual(self.reopened, [(SEAT, True)])
        self.assertEqual(len(self.typed), 1)
        self.assertIn("is unfinished:", self.typed[0][1])
        self.assertEqual(self.cards, [])
        self.assertEqual(record.read_state(directory)["recovery_notified"], "orchestrator")

    def test_a_task_inside_a_job_still_hands_its_own_ending_back(self):
        directory = self.failed("run-22")
        self.rows = [self.live()]
        with jobs.job_muted():
            run.announce(record.read_state(directory), directory, self.logs.append)
        self.assertEqual(len(self.typed), 1)
        self.assertEqual(self.cards, [])
        # under a gone seat, though, it is the job's line to tell
        gone = self.failed("run-23")
        self.rows = []
        with jobs.job_muted():
            run.announce(record.read_state(gone), gone, self.logs.append)
        self.assertEqual((len(self.typed), self.cards), (1, []))

    def test_an_ending_the_orchestrator_has_is_in_no_tally_of_his(self):
        directory = self.failed("run-26")
        states = [record.read_state(directory)]
        # untouched, it is his: one ending needing him on the seat's own bar
        self.assertEqual(handback.seat_tallies(states, now=9995)[SEAT], (0, 1, 0))
        self.assertTrue(menu.v5o_needs_look(states[0], now=9995))
        # waiting for the seat's next quiet prompt, and once it has been told: neither
        for mark in ({"handback_pending": True}, {"handed_back": 9991}):
            with self.subTest(mark=mark):
                record.save_state(directory, {**record.read_state(directory), **mark})
                state = record.read_state(directory)
                self.assertFalse(menu.v5o_needs_look(state, now=9995))
                self.assertEqual(handback.seat_tallies([state], now=9995)[SEAT], (0, 0, 0))
                record.save_state(directory, {k: v for k, v in state.items() if k not in mark})

    def test_the_owner_glancing_at_a_run_is_not_the_orchestrator_hearing_it(self):
        # `r` and `ak run status <id>` mark an ending looked at, which settles it for him --
        # but he is never the fallback, so it cannot be what the seat was owed
        directory = self.failed("run-27")
        self.rows = [self.live()]
        self.screen = "working"
        run.announce(record.read_state(directory), directory, self.logs.append)
        self.assertTrue(record.read_state(directory)["handback_pending"])
        with redirect_stdout(io.StringIO()):
            status.cmd_status([directory.name])
        self.assertTrue(record.read_state(directory)["recovery_acknowledged_at"])
        self.assertTrue(handback.owes_ending(record.read_state(directory)))
        self.screen = "at_prompt"
        self.tick()
        self.assertEqual(len(self.typed), 1)
        self.assertIn("FAIL (3 of 3):", self.typed[0][1])

    def test_a_line_member_counts_as_work_and_has_no_ending_to_hand_back(self):
        directory = self.ended("run-line", owner=SEAT, state="waiting", finished_at=1,
                               recovery_pending=True, waiting_on={"line": deliver.merge_lock_path(
                                   "https://github.com/acme/widget.git", "origin/main").name,
                                   "joined": 100})
        state = record.read_state(directory)
        self.assertEqual(handback.seat_tallies([state], now=200000)[SEAT], (1, 0, 0))
        self.assertFalse(menu.v5o_needs_look(state, now=200000))
        self.assertFalse(run.needs_recovery(state))
        run.announce(state, directory, self.logs.append)
        self.assertEqual((self.typed, self.cards), ([], []))

    def test_two_snapshots_of_one_ending_deliver_it_exactly_once(self):
        # the loop that finished the run and the tick that found it unheard both hold a copy:
        # whoever takes the delivery lock second reads the record, not its own snapshot
        directory = self.failed("run-28")
        self.rows = [self.live()]
        loops, ticks = record.read_state(directory), record.read_state(directory)
        run.announce(loops, directory, self.logs.append)
        self.assertEqual(len(self.typed), 1)
        run.announce(ticks, directory, self.logs.append)
        self.assertEqual(len(self.typed), 1)
        state = record.read_state(directory)
        self.assertTrue(state["handed_back"])       # the stale snapshot did not erase it
        self.assertTrue(state["reported"])
        self.assertNotIn("handback_pending", state)
        # ... and no later quiet prompt gets a second line
        self.tick()
        self.assertEqual(len(self.typed), 1)

    def test_a_job_task_under_a_gone_seat_stays_the_jobs_to_report(self):
        directory = self.failed("run-29")
        self.rows = []
        with jobs.job_muted():
            run.announce(record.read_state(directory), directory, self.logs.append)
        self.assertEqual((self.typed, self.cards, self.reopened), ([], [], []))
        # the tick runs in another process with no mute of its own: the record has to say
        # the ending went somewhere, or every pass would revive the seat
        self.assertFalse(handback.owes_ending(record.read_state(directory)))
        self.tick()
        self.assertEqual((self.typed, self.cards, self.reopened), ([], [], []))

    def test_two_ticks_over_one_pending_job_type_its_line_once(self):
        job_dir = config.JOBS / "job-2"
        job_dir.mkdir(parents=True)
        line = "job job-2: 1 task(s) need you. Result: x. Decide the next step."
        jobs.save_job(job_dir, {"job_id": "job-2", "seat": SEAT, "tasks": [{"name": "a",
                               "state": "failed"}], "finished_at": 9990,
                               "handback_pending": line})
        self.rows = [self.live()]
        # two overlapping passes, each with its own copy of the record
        first, second = jobs.read_job(job_dir), jobs.read_job(job_dir)
        self.assertEqual(jobs.job_hand_back(SEAT, first["handback_pending"],
                                           self.logs.append), "sent")
        jobs.mark_job_delivery(job_dir, first, handback_pending=None,
                              card_sent={"kind": "handback", "at": 9990})
        jobs.deliver_job_handbacks(self.logs.append)
        self.assertEqual(len(self.typed), 1)
        self.assertEqual(self.cards, [])
        saved = jobs.read_job(job_dir)
        self.assertNotIn("handback_pending", saved)
        self.assertEqual(saved["card_sent"]["kind"], "handback")
        # and the stale copy cannot put the job's tasks back as they were
        jobs.mark_job_delivery(job_dir, second, handback_typed=None)
        self.assertEqual(jobs.read_job(job_dir)["card_sent"]["kind"], "handback")

    def test_a_stale_snapshot_cannot_mark_the_attempt_that_replaced_it(self):
        # what a tick or a draw is holding when a resume starts under it: the ending it is
        # about is nobody's business any more, and the attempt running now owes its own
        directory = self.failed("run-33")
        stale = record.read_state(directory)
        record.save_state(directory, {**run.clear_delivery(record.read_state(directory)),
                                   "state": "running", "finished_at": None, "pid": 4242})
        self.assertFalse(handback.same_attempt(stale, record.read_state(directory)))
        running = record.read_state(directory)
        for marks in ({"reported": True}, {"handed_back": 9991},
                      {"handback_pending": True}, {"pending_inbox": None}):
            with self.subTest(marks=marks):
                self.assertFalse(handback.mark_delivery(directory, dict(stale), **marks))
                self.assertEqual(record.read_state(directory), running)
        # the new attempt ends, and its own ending is handed back as any other
        record.save_state(directory, {**record.read_state(directory), "state": "fail",
                                   "verdict": "FAIL", "finished_at": 9995})
        self.rows = [self.live()]
        run.announce(record.read_state(directory), directory, self.logs.append)
        self.assertEqual(len(self.typed), 1)
        self.assertTrue(record.read_state(directory)["handed_back"])

    def test_a_stale_snapshot_never_types_a_replaced_attempts_line(self):
        directory = self.failed("run-34")
        stale = record.read_state(directory)
        record.save_state(directory, {**run.clear_delivery(record.read_state(directory)),
                                   "state": "running", "finished_at": None, "pid": 4242})
        self.rows = [self.live()]
        self.assertFalse(handback.hand_back(stale, directory, self.logs.append))
        self.assertEqual(self.typed, [])
        self.assertNotIn("handback_pending", record.read_state(directory))
        self.assertIn(f"run {directory.name} has moved on since this ending", self.logs[-1])

    def test_a_stale_snapshot_cannot_clear_a_resumed_jobs_pending_line(self):
        job_dir = config.JOBS / "job-3"
        job_dir.mkdir(parents=True)
        line = "job job-3: 1 task(s) need you. Result: x. Decide the next step."
        jobs.save_job(job_dir, {"job_id": "job-3", "seat": SEAT, "tasks": [], "pid": 11,
                               "finished_at": 9990, "handback_pending": line})
        stale = jobs.read_job(job_dir)
        jobs.save_job(job_dir, {**jobs.read_job(job_dir), "pid": 22, "finished_at": 9995})
        self.assertFalse(jobs.mark_job_delivery(job_dir, stale, handback_pending=None))
        self.assertEqual(jobs.read_job(job_dir)["handback_pending"], line)

    def test_missing_job_at_delivery(self):
        # a receipt the mark cannot read is no attempt to mark: the caller's copy in its place
        # would recreate a removed job, or put its attempt back over a newer one
        job_dir = config.JOBS / "job-5"
        job_dir.mkdir(parents=True)
        line = "job job-5: 1 task(s) need you. Result: x. Decide the next step."
        jobs.save_job(job_dir, {"job_id": "job-5", "seat": SEAT, "tasks": [], "pid": 11,
                               "finished_at": 9990, "handback_pending": line})
        caller = jobs.read_job(job_dir)
        held = dict(caller)
        jobs.receipt_path(job_dir).unlink()
        self.assertFalse(jobs.mark_job_delivery(job_dir, caller, handback_pending=None))
        self.assertFalse(jobs.receipt_path(job_dir).exists())
        self.assertEqual(caller, held)
        # its parent recreates the receipt as a newer attempt, and a failed read hides it
        newer = {**held, "pid": 22, "finished_at": 9995}
        jobs.save_job(job_dir, newer)
        with patch.object(jobs, "read_job", return_value=None):
            self.assertFalse(jobs.mark_job_delivery(job_dir, caller, handback_pending=None))
        self.assertEqual((jobs.read_job(job_dir), caller), (newer, held))
        # a save that fails leaves the caller as it was
        caller = jobs.read_job(job_dir)
        with patch.object(jobs, "save_job", side_effect=OSError("disk full")), \
                self.assertRaises(OSError):
            jobs.mark_job_delivery(job_dir, caller, handback_pending=None)
        self.assertEqual(caller, newer)
        # and one that lands keeps what the loop wrote since the caller's copy
        merged = {**newer, "tasks": [{"name": "a", "state": "merged"}]}
        jobs.save_job(job_dir, merged)
        self.assertTrue(jobs.mark_job_delivery(job_dir, caller, handback_pending=None))
        self.assertEqual(jobs.read_job(job_dir), {k: v for k, v in merged.items()
                                                  if k != "handback_pending"})
        self.assertNotIn("handback_pending", caller)

    def test_a_job_removed_while_its_seat_is_reopened_stays_removed(self):
        job_dir = config.JOBS / "job-5"
        job_dir.mkdir(parents=True)
        job = {"job_id": job_dir.name, "seat": SEAT, "tasks": [{"name": "a", "state": "failed"}]}
        path = jobs.receipt_path(job_dir)

        def reopen(*_args, **_kw):
            self.assertIn("handback_pending", jobs.read_job(job_dir))
            path.unlink()
            self.rows = [self.live()]
            return "resumed"

        with patch.object(orch, "ensure", side_effect=reopen), patch.object(orch, "stop_scope"):
            self.assertEqual(jobs.run_job_loop(self.cfg, job_dir, job), 1)
        self.assertEqual(len(self.typed), 1)
        self.assertFalse(path.exists())
        self.assertNotIn("card_sent", job)

    def test_a_background_resume_of_a_job_that_ends_leaves_its_line_the_ticks_to_strike(self):
        job_dir = config.JOBS / "job-4"
        job_dir.mkdir(parents=True)
        running = {"job_id": "job-4", "seat": SEAT, "pid": 11,
                   "tasks": [{"name": "a", "state": "running"}]}
        ended = {**running, "finished_at": 9990, "tasks": [{"name": "a", "state": "merged"}],
                 "handback_pending": "job job-4: all 1 tasks finished"}
        jobs.save_job(job_dir, running)
        # its launcher's last save lands while the resume checks its box, after its read
        with patch("agentkit.box.check", side_effect=lambda: jobs.save_job(job_dir, ended)), \
                patch.object(host, "alive", return_value=False), \
                patch.object(host, "process_identity", return_value=None), \
                patch.object(run, "run_scope_limits", return_value=(512, ())), \
                patch.object(orch, "start_in_slice", return_value=22) as start, \
                redirect_stdout(io.StringIO()):
            self.assertEqual(jobs.cmd_job_resume(["job-4", "--bg"]), 0)
        start.assert_not_called()
        self.assertTrue(jobs.mark_job_delivery(job_dir, dict(ended), handback_pending=None))

    def test_the_inbox_question_going_out_cannot_undo_a_hand_back(self):
        # the tick defers the line because the seat is mid-turn, then posts the run's merge
        # question -- and the run's own loop hands the ending back while that is in flight
        directory = self.failed("run-31")
        record.save_state(directory, {**record.read_state(directory), "pending_inbox": {
            "question": "Merge PR #9?", "url": "https://github.com/o/r/pull/9", "sha": "abc"}})
        self.rows = [self.live()]
        self.screen = "working"

        def deliver(kind, text, **kw):
            """The loop gets there while the question is going out."""
            self.cards.append((kind, text, kw))
            if kind == "needs" and "Merge PR" in text:
                self.screen = "at_prompt"
                run.announce(record.read_state(directory), directory, self.logs.append)
            return 0

        with patch.object(notify, "shaped", side_effect=deliver):
            self.tick()
        state = record.read_state(directory)
        self.assertTrue(state["handed_back"])       # the tick's own copy did not undo it
        self.assertNotIn("handback_pending", state)
        self.assertNotIn("pending_inbox", state)    # ... and the question is still struck off
        self.assertEqual(len(self.typed), 1)
        # no later tick says it a second time
        self.tick()
        self.assertEqual(len(self.typed), 1)

    def test_a_merge_question_the_inbox_did_not_take_is_typed_again_before_the_user_hears(self):
        question, url, sha = "Merge PR #9?", "https://github.com/o/r/pull/9", "abc"
        pending = {"question": question, "url": url, "sha": sha, "asked": False}
        card = ("needs", question, {"session": config.inbox(), "event_id": f"inbox:{url}:{sha}"})
        self.sent = False       # the inbox seat does not take it, so the user is not asked
        self.assertNotEqual(watch.ask_inbox(self.cfg, question, url, sha, self.logs.append), 0)
        self.assertEqual(self.cards, [])
        directory = self.ended("run-33", reported=True, pending_inbox=pending)
        self.sent = True        # the tick types it again, and only then asks the user
        self.tick()
        self.assertEqual([seat for seat, text in self.typed if question in text],
                         [config.inbox()] * 2)
        self.assertEqual(self.cards, [card])
        self.assertNotIn("pending_inbox", record.read_state(directory))
        # typed, but the ping failed: the next tick only pings, and never types it again
        record.save_state(directory, {**record.read_state(directory), "pending_inbox": pending})
        with patch.object(notify, "shaped", return_value=1):
            self.tick()
        self.assertTrue(record.read_state(directory)["pending_inbox"]["asked"])
        self.tick()
        self.assertEqual(len(self.typed), 3)
        self.assertEqual(self.cards, [card] * 2)
        self.assertNotIn("pending_inbox", record.read_state(directory))
        # one kept before `asked` was may already be in the seat: it is only pinged, as then
        legacy = {key: pending[key] for key in ("question", "url", "sha")}
        record.save_state(directory, {**record.read_state(directory), "pending_inbox": legacy})
        self.tick()
        self.assertEqual(len(self.typed), 3)
        self.assertEqual(self.cards, [card] * 3)
        self.assertNotIn("pending_inbox", record.read_state(directory))

    def test_the_runs_list_marking_an_ending_seen_cannot_undo_a_hand_back(self):
        directory = self.failed("run-32")
        stale = record.read_state(directory)            # what a draw minutes ago is holding
        self.rows = [self.live()]
        run.announce(record.read_state(directory), directory, self.logs.append)
        handback.mark_delivery(directory, stale, reported=True)
        self.assertTrue(record.read_state(directory)["handed_back"])
        self.assertFalse(handback.owes_ending(record.read_state(directory)))

    def test_an_ending_no_flag_marks_is_still_offered_by_the_tick(self):
        # a resumed attempt that ended carries no pending flag at all: `reap` leaves an
        # ending to `announce`, and nothing else was going to say it
        directory = self.ended("run-24", owner=SEAT, state="fail", verdict="FAIL",
                               recovery_pending=True, rounds=2, round_summaries=[{}, {}],
                               findings="VERDICT: FAIL\n\n## Findings\n- a.py:1 - one - why\n")
        self.assertTrue(handback.owes_ending(record.read_state(directory)))
        self.rows = [self.live()]
        self.tick()
        self.assertEqual(len(self.typed), 1)
        self.assertIn("FAIL (2 of 2): a.py:1 - one.", self.typed[0][1])
        # said once: the next tick finds it heard
        self.assertFalse(handback.owes_ending(record.read_state(directory)))
        self.tick()
        self.assertEqual(len(self.typed), 1)

    def test_a_resume_forgets_that_an_earlier_attempt_was_notified(self):
        state = {"state": "interrupted", "reported": True, "handed_back": 1,
                 "handback_pending": True, "recovery_notified": "orchestrator"}
        run.clear_delivery(state)
        self.assertEqual(state, {"state": "interrupted", "reported": False})
        # so the next interruption of the same run is handed back rather than kept quiet
        directory = self.ended("run-25", owner=SEAT, state="interrupted", verdict=None,
                               finished_at=None, interrupted_at=9990, recovery_pending=True,
                               recovery_notified="orchestrator", rounds=2, round_summaries=[],
                               findings="")
        self.rows = [self.live()]
        handback.notify_recovery(directory, record.read_state(directory))
        self.assertEqual(self.typed, [])            # the stale mark keeps it quiet
        record.save_state(directory, run.clear_delivery(record.read_state(directory)))
        handback.notify_recovery(directory, record.read_state(directory))
        self.assertEqual(len(self.typed), 1)

    def test_nothing_is_collected_while_it_still_owes_its_seat_a_line(self):
        directory = self.ended("20260101-0101-merged-run", owner=SEAT, merged=True,
                               finished_at=1, started_at=0, worktree=str(self.root / "gone"),
                               repo=str(self.root / "repo"), handback_pending=True)
        plans = [item for item in gc.gc_plan(now=9_000_000) if item.get("run") == str(directory)]
        self.assertEqual(plans, [])
        record.save_state(directory, {k: v for k, v in record.read_state(directory).items()
                                   if k != "handback_pending"})
        job_dir = config.JOBS / "job-gc"
        job_dir.mkdir(parents=True)
        jobs.save_job(job_dir, {"job_id": "job-gc", "seat": SEAT, "finished_at": 1,
                               "tasks": [{"name": "a", "state": "failed"}],
                               "handback_pending": "job job-gc: 1 task(s) need you"})
        self.assertEqual([item for item in gc.gc_plan(now=9_000_000)
                          if item.get("job") == str(job_dir)], [])
        jobs.save_job(job_dir, {k: v for k, v in jobs.read_job(job_dir).items()
                               if k != "handback_pending"})
        self.assertTrue([item for item in gc.gc_plan(now=9_000_000)
                         if item.get("job") == str(job_dir)])

    def test_a_delivery_retry_that_ends_blocked_is_recorded_as_blocked(self):
        # `ak run merge` runs fixer turns of its own; when one of them says the task is
        # wrong, the receipt keeps that word rather than calling it a failed delivery
        directory = self.failed("run-30")
        record.save_state(directory, {**record.read_state(directory), "state": "blocked",
                                   "verdict": "BLOCKED", "error": roundloop.BLOCKED_SAME})
        state = record.read_state(directory)
        task = {"name": "a.md", "state": "running", "run_id": directory.name}
        job = {"job_id": "j", "seat": SEAT, "tasks": [task]}
        job_dir = config.JOBS / "j"
        job_dir.mkdir(parents=True)
        jobs.save_job(job_dir, job)
        import threading
        with patch.object(run, "cmd_merge", return_value=1), \
                patch.object(record, "read_state", return_value=state):
            jobs.job_ladder(self.cfg, job_dir, job, task,
                           directory, {**state, "state": "pass", "merge_failed": True},
                           1, self.logs.append, threading.Lock())
        self.assertEqual(task["state"], "blocked")
        self.assertEqual(task["verdict_line"], f"a.md: BLOCKED: {roundloop.BLOCKED_SAME}")
        self.assertIn("blocked", jobs.JOB_UNDELIVERED)

    def test_a_blocked_task_is_a_terminal_job_state_of_its_own(self):
        self.assertIn("blocked", jobs.JOB_TERMINAL)
        self.assertIn("blocked", jobs.JOB_UNDELIVERED)
        self.assertEqual(jobs.job_classify({"state": "blocked"}, self.cfg), "blocked")
        task = {"name": "a.md", "state": "blocked"}
        self.assertEqual(jobs.job_verdict_line(task, {"error": roundloop.BLOCKED_SAME}),
                         f"a.md: BLOCKED: {roundloop.BLOCKED_SAME}")
        job = {"job_id": "j", "tasks": [task, {"name": "b.md", "state": "merged"}]}
        self.assertEqual(jobs.job_block_line(job), "job j: 1 merged, 1 blocked")

    def test_a_job_task_its_reviews_failed_at_the_budget_goes_back_with_no_more_rounds(self):
        # three rounds is the budget inside a job too: the task's run hands its findings to
        # the seat the way a single run does, and the ladder neither resumes it with more
        # rounds nor reruns it on another model
        directory = self.failed("run-45")
        record.save_state(directory, {**record.read_state(directory), "worktree": str(self.root)})
        state = record.read_state(directory)
        self.assertTrue(run.failed_at_budget(state))
        self.rows = [self.live()]
        with jobs.job_muted():
            run.announce(state, directory, self.logs.append)
        self.assertEqual(len(self.typed), 1)
        self.assertIn("FAIL (3 of 3): a.py:1 - one.", self.typed[0][1])
        self.assertIn("Next: split the task.", self.typed[0][1])
        task = {"name": "a.md", "state": "running", "run_id": directory.name}
        job = {"job_id": "j", "seat": SEAT, "tasks": [task], "opts": {}}
        job_dir = config.JOBS / "j"
        job_dir.mkdir(parents=True)
        jobs.save_job(job_dir, job)
        import threading
        with patch.object(run, "cmd_resume", side_effect=AssertionError("given more rounds")), \
                patch.object(jobs, "job_start_task", side_effect=AssertionError("rerun")):
            jobs.job_ladder(self.cfg, job_dir, job, task, directory, state, 1,
                           self.logs.append, threading.Lock())
        self.assertEqual(task["state"], "failed")
        self.assertEqual(task["verdict_line"], "a.md: FAIL after 3 rounds: needs you")
        self.assertIn("- a.py:1 - one - why", task["findings"])
        self.assertEqual(jobs.read_job(job_dir)["tasks"][0]["state"], "failed")
        # ... and the job's own ending gives the seat those findings, never the owner
        with patch.object(orch, "stop_scope"):
            self.assertEqual(jobs.run_job_loop(self.cfg, job_dir, jobs.read_job(job_dir)), 1)
        self.assertEqual(len(self.typed), 2)
        self.assertIn("- a.py:1 - one - why", self.typed[1][1])
        self.assertTrue(self.typed[1][1].endswith("Decide the next step."))
        self.assertEqual(self.cards, [])
        # a FAIL at the budget its reviews passed -- a check left it behind -- keeps its one
        # rerun on the next executor model, and still no added round
        checked = self.ended("run-46", owner=SEAT, state="fail", verdict="FAIL", rounds=3,
                             round_summaries=[{}, {}, {}], worktree=str(self.root),
                             findings="VERDICT: PASS\n\n## Findings\n- none\n")
        task = {"name": "b.md", "state": "running", "run_id": checked.name}
        # a job of its own: the one above is finished, and a finished receipt stays finished
        job_dir = config.JOBS / "j2"
        job_dir.mkdir()
        with patch.object(run, "cmd_resume", side_effect=AssertionError("given more rounds")), \
                patch.object(jobs, "job_start_task",
                             side_effect=config.Error("fixture stop")) as start:
            jobs.job_ladder(self.cfg, job_dir, {**job, "job_id": "j2", "tasks": [task]}, task, checked,
                           record.read_state(checked), 1, self.logs.append, threading.Lock())
        start.assert_called_once()
        self.assertTrue(task["rerun_attempted"])
        self.assertEqual(task["state"], "failed")

    def test_each_gate_keeps_its_own_failure_history(self):
        class Fake:
            state = None

            def save(self):
                pass

        once = "$ bash tests/smoke.sh\n[exit 1]\nE nope"
        lp = Fake()
        lp.state = {}
        roundloop.same_failure(lp, False, once, gate="once")
        roundloop.same_failure(lp, True, "$ pytest\n[exit 0]\nfine")   # an ordinary round passing
        self.assertEqual(lp.state["done_when_failure"]["once"],   # ... says nothing about it
                         [["bash tests/smoke.sh", "E nope"]])
        with self.assertRaises(run.Blocked):
            roundloop.same_failure(lp, False, once, gate="once")
        # a round resumed from another process records without judging: nothing here knows
        # whether a fixer preceded it, but the round after it has to be able to compare
        lp.state = {}
        roundloop.same_failure(lp, False, once, gate="once", compare=False)
        roundloop.same_failure(lp, False, once, gate="once", compare=False)
        with self.assertRaises(run.Blocked):
            roundloop.same_failure(lp, False, once, gate="once")

    def test_the_merge_pipeline_never_writes_the_rounds_own_failure_history(self):
        """A merge-pipeline gate has nothing to be the same as, and must overwrite nothing.

        The per-round commands passed before the merge began -- that is how the run got
        here -- so the gate after a conflict or final-check fixer has no previous failure of
        its own to compare with, and the rounds' history is the rounds' to write.
        """
        from types import SimpleNamespace
        directory = config.RUNS / "pipeline-probe"
        directory.mkdir(exist_ok=True)
        rounds_said = {"every": [["pytest", "E one != two"]]}
        fixers = []
        lp = SimpleNamespace(
            state={"round_summaries": [], "rounds": 3, "final_check": None,
                   "done_when_failure": dict(rounds_said)},
            rounds=3, rnd=1, once=["bash tests/smoke.sh"], every=["pytest"],
            target="main",
            wt=str(self.root), run_dir=directory, artifacts=set(), done_when_limit=1,
            turn_limit=1, context="ctx", executor="opus", log=self.logs.append,
            save=lambda: None, write=lambda: None)
        with patch.object(gitcall, "git", return_value="a" * 40), \
                patch.object(gitcall, "git_out", return_value=(0, "")), patch.object(gitcall, "commit_identity",
                             return_value={"head_sha": "a" * 40, "tree_sha": "b" * 40}), \
                patch.object(gate, "run_done_when",
                             return_value=(False, "$ bash tests/smoke.sh\n[exit 1]\nE no")), \
                patch.object(roundloop, "target_fails", return_value=False), \
                patch.object(record, "save_state"), patch.object(roundloop, "execute",
                             side_effect=lambda *a, **k: fixers.append(1) or "## Summary\nfix"), \
                patch.object(roundloop, "verify_work", return_value=(True, "$ pytest\n[exit 0]")), \
                patch.object(roundloop, "review", return_value="PASS"), \
                patch.object(roundloop, "integrate", return_value=True):
            with self.assertRaises(run.Blocked):
                run.final_check(lp, "origin/main")
        self.assertEqual(len(fixers), 1)
        # the once-gate was judged, and the rounds' history is exactly as it was left
        self.assertEqual(lp.state["done_when_failure"]["every"], rounds_said["every"])

    def test_a_resumed_final_check_gives_a_fixer_a_turn_before_it_judges(self):
        """`final_check` walks back in on the signature its last attempt left behind.

        Nothing has been asked to fix anything since it was written down, so the first check
        of this attempt only records; the one after the fixer is the one that judges.
        """
        from types import SimpleNamespace
        directory = config.RUNS / "final-check-probe"
        directory.mkdir(exist_ok=True)
        failure = "$ bash tests/smoke.sh\n[exit 1]\nE the suite says no"
        fixers = []
        lp = SimpleNamespace(
            state={"round_summaries": [], "rounds": 3, "final_check": None,
                   "done_when_failure": {"once": [["bash tests/smoke.sh",
                                                  "E the suite says no"]]}},
            rounds=3, rnd=1, once=["bash tests/smoke.sh"], every=["true"],
            target="main",
            wt=str(self.root), run_dir=directory, artifacts=set(), done_when_limit=1,
            turn_limit=1, context="ctx", executor="opus", log=self.logs.append,
            save=lambda: None, write=lambda: None)
        with patch.object(gitcall, "git", return_value="a" * 40), \
                patch.object(gitcall, "git_out", return_value=(0, "")), patch.object(gitcall, "commit_identity",
                             return_value={"head_sha": "a" * 40, "tree_sha": "b" * 40}), \
                patch.object(gate, "run_done_when", return_value=(False, failure)), \
                patch.object(roundloop, "target_fails", return_value=False), \
                patch.object(record, "save_state"), patch.object(roundloop, "execute",
                             side_effect=lambda *a, **k: fixers.append(1) or "## Summary\nfix"), \
                patch.object(roundloop, "verify_work", return_value=(True, "$ true\n[exit 0]")), \
                patch.object(roundloop, "review", return_value="PASS"), \
                patch.object(roundloop, "integrate", return_value=True):
            with self.assertRaises(run.Blocked) as blocked:
                run.final_check(lp, "origin/main")
        self.assertEqual(len(fixers), 1)
        # the BLOCKED line names what kept failing, not only that something did
        self.assertEqual(str(blocked.exception), f"{roundloop.BLOCKED_SAME}; the final check still "
                         "fails on `bash tests/smoke.sh` — E the suite says no")

    def test_a_stop_no_window_will_lift_hands_back_and_a_quota_one_stays_quiet(self):
        self.rows = [self.live()]
        quota = self.ended("run-11", owner=SEAT, state="exhausted", quota_dry=True,
                           finished_at=None, error="every provider is spent")
        handback.notify_recovery(quota, record.read_state(quota))
        self.assertEqual((self.typed, self.cards), ([], []))
        # nothing resumes a stop that is not a window: the seat hears it like any ending
        stuck = self.ended("run-12", owner=SEAT, state="exhausted", finished_at=None,
                           error="the reviewer gave no verdict twice")
        handback.notify_recovery(stuck, record.read_state(stuck))
        self.assertEqual(self.typed, [(SEAT, decided(stuck, (
            "FAIL (0 of 0): the reviewer gave no verdict twice. Next: read the result.")))])
        self.assertEqual(self.cards, [])
        self.assertEqual(record.read_state(stuck)["recovery_notified"], "orchestrator")

    def test_a_seat_with_no_readable_screen_is_never_typed_into(self):
        directory = self.failed("run-13")
        self.rows = [self.live()]
        self.pane = "   \n"                   # a failed capture reads as nothing at all
        run.announce(record.read_state(directory), directory, self.logs.append)
        self.assertEqual((self.typed, self.cards), ([], []))
        self.assertTrue(record.read_state(directory)["handback_pending"])

    def test_a_screen_nothing_recognised_is_not_a_prompt_on_any_harness(self):
        # claude's word is its hooks': with no hook fact and no rule that matched, `classify`
        # offers `at_prompt` because it has nothing to go on, which is not evidence of one
        directory = self.failed("run-17")
        self.rows = [self.live()]
        self.rule = "none"
        self.assertFalse(watch.at_prompt(self.live(), cfg=self.cfg))
        run.announce(record.read_state(directory), directory, self.logs.append)
        self.assertEqual((self.typed, self.cards), ([], []))
        self.assertTrue(record.read_state(directory)["handback_pending"])

    def test_a_seat_that_leaves_its_prompt_under_the_lock_is_not_typed_into(self):
        directory = self.failed("run-14")
        self.rows = [self.live()]
        self.leaves = True                    # another ending got there first
        run.announce(record.read_state(directory), directory, self.logs.append)
        self.assertEqual((self.typed, self.cards), ([], []))
        self.assertTrue(record.read_state(directory)["handback_pending"])

    def test_the_seat_is_typed_into_in_the_world_the_lookup_found_it_in(self):
        # a suite running inside a seat points the lookup at servers of its own: the seat is
        # found only with that redirect lifted, and the send has to happen there too
        seen = []
        self.stack.enter_context(patch.dict(os.environ, {orch.SOCKET_ENV: "suite-socket"}))
        self.stack.enter_context(patch.object(
            orch, "watching", side_effect=lambda _n: orch.SOCKET_ENV not in os.environ))
        self.stack.enter_context(patch.object(
            orch, "find",
            side_effect=lambda _n: seen.append(os.environ.get(orch.SOCKET_ENV)) or self.live()))
        directory = self.failed("run-15")
        run.announce(record.read_state(directory), directory, self.logs.append)
        self.assertEqual(len(self.typed), 1)
        self.assertEqual(seen, [None])        # looked up where it was found, not in the suite
        self.assertEqual(os.environ[orch.SOCKET_ENV], "suite-socket")

    def test_a_failed_job_goes_back_to_its_seat_instead_of_asking_the_owner(self):
        line = "job j1: 1 task(s) need you"
        self.rows = [self.live()]
        self.assertEqual(jobs.job_hand_back(SEAT, line, self.logs.append), "sent")
        self.assertEqual(self.typed, [(SEAT, line)])
        # a seat mid-turn is never a reason to ask the owner: the line waits for the tick
        self.screen = "working"
        self.assertEqual(jobs.job_hand_back(SEAT, line, self.logs.append), "busy")
        self.rows = []
        self.assertEqual(jobs.job_hand_back(SEAT, line, self.logs.append), "gone")
        self.assertEqual(len(self.typed), 1)

    def test_a_job_goes_back_to_its_seat_by_the_name_it_has_now(self):
        config.rename_session(SEAT, "beta")
        self.rows = [{**self.live(), "name": "beta"}]
        self.assertEqual(jobs.job_hand_back(SEAT, "job j1: done", self.logs.append), "sent")
        self.assertEqual(self.typed, [("beta", "job j1: done")])

    def test_a_job_whose_seat_was_busy_is_handed_back_by_the_tick(self):
        job_dir = config.JOBS / "job-1"
        job_dir.mkdir(parents=True)
        line = "job job-1: 1 task(s) need you. Result: x. Decide the next step."
        pending = {"job_id": "job-1", "seat": SEAT, "tasks": [], "finished_at": 9990,
                   "handback_pending": line}
        jobs.save_job(job_dir, dict(pending))
        self.rows = [self.live()]
        self.screen = "working"
        self.tick()
        self.assertEqual((self.typed, self.cards), ([], []))
        self.assertEqual(jobs.read_job(job_dir)["handback_pending"], line)
        self.screen = "at_prompt"
        self.tick()
        self.assertEqual(self.typed, [(SEAT, line)])
        self.assertNotIn("handback_pending", jobs.read_job(job_dir))
        self.tick()
        self.assertEqual(len(self.typed), 1)
        self.assertEqual(self.cards, [])
        # gone by the time the tick gets there: reopened to hear it, and nobody else does
        jobs.save_job(job_dir, dict(pending))
        self.rows = []
        with ThreadPoolExecutor(1) as other, notify.session_lock(SEAT):
            # its holder may want the job's lock next, as a PR decision's sender does a run's
            other.submit(jobs.deliver_job_handbacks, self.logs.append).result(timeout=10)
            self.assertEqual(self.reopened, [])
        self.tick()
        self.assertEqual((self.reopened, self.typed, self.cards),
                         ([(SEAT, True)], [(SEAT, line)] * 2, []))
        self.assertEqual(jobs.read_job(job_dir)["card_sent"]["kind"], "handback")

    def test_a_blocked_merge_fixer_ends_the_delivery_retry_blocked(self):
        directory = self.ended("run-16", owner=SEAT, merge_failed=True, no_merge=False,
                               repo=str(self.root), scratch=False, branch="ak/x",
                               base="main", base_sha="a" * 40, rounds=1,
                               round_summaries=[{"round": 1, "verdict": "PASS",
                                                 "done_when": True, "summary": "did it"}],
                               worktree=str(self.root), findings="",
                               review={**self.ended_review(), "head_sha": "b" * 40,
                                       "tree_sha": "c" * 40})
        (directory / "task.md").write_text(
            "# T\n\n## Done when\n```bash\ntrue\n```\n")
        self.rows = [self.live()]
        section = "## Blocked\n\nthe merge target does not exist\n"
        # `ak run merge` runs fixer turns of its own -- the conflict fixer, the final check --
        # and any of them can say the task is wrong; the delivery retry has to end there
        with patch.object(run, "pr_view", return_value=None), \
                patch.object(run, "require_review_pass",
                             side_effect=run.Blocked("the merge target does not exist", section)):
            run.cmd_merge([directory.name])
        state = record.read_state(directory)
        self.assertEqual((state["state"], state["verdict"]), ("blocked", "BLOCKED"))
        self.assertEqual((directory / "result.md").read_text().splitlines()[0],
                         "# BLOCKED (1 of 1) — Finished run-16")
        self.assertIn("BLOCKED (1 of 1):", self.typed[-1][1])

    # --- a blocked run on the screens and on `ak run resume` ----------------

    def test_ak_run_resume_refuses_a_blocked_run(self):
        directory = self.blocked_record("run-6")
        with self.assertRaisesRegex(
                config.Error, "blocked runs are not resumed; the orchestrator writes a new task"):
            run.cmd_resume([directory.name])
        self.assertFalse(run.needs_recovery(record.read_state(directory)))
        self.assertFalse(transitions.unfinished(record.read_state(directory)))

    def test_blocked_reads_with_its_glyph_and_its_reason_in_status(self):
        directory = self.blocked_record("run-7")
        state = record.read_state(directory)
        self.assertEqual(menu.run_state_word(state), "needs you")
        self.assertEqual(status.blocked_note(state),
                         f"{terminal.state_glyph('needs you')} blocked · the checks are wrong")
        out = io.StringIO()
        with redirect_stdout(out):
            status.cmd_status([directory.name])
        self.assertIn(status.blocked_note(state), terminal.plain(out.getvalue()))

    def test_finish_reaches_its_ending_when_best_effort_steps_fail(self):
        # 2026-09-29, run 20260928-2050: a merge changed two modules together, the bar
        # refresh imported the new menu against the old orch and raised AttributeError,
        # and the run never handed back, never wrote its history line, never settled.
        directory = self.ended("run-ending", owner=SEAT, merged=True,
                               pr="https://github.com/o/r/pull/7")
        self.rows = [self.live()]
        state = record.read_state(directory)
        histories, settles = [], []
        followup_boom = AttributeError("module 'agentkit.orch' has no attribute 'ROLE_HEADS'")
        bar_boom = AttributeError("module 'agentkit.orch' has no attribute 'ROLE_HEADS'")
        with patch.object(run, "start_followups", side_effect=followup_boom), patch.object(run, "redress_seat", side_effect=bar_boom), patch.object(run, "history_finish",
                             side_effect=lambda s, log=None, **_kw: histories.append(s["run_id"])), \
                patch.object(worktrees, "settle_run",
                             side_effect=lambda s, d, log=None: settles.append(s["run_id"])):
            code = run.finish(state, directory, self.logs.append, self.cfg)
        self.assertEqual(code, 0)
        self.assertEqual(self.typed, [])       # the seat owes nothing: recorded, never typed
        self.assertTrue(record.read_state(directory)["handed_back"])
        self.assertEqual(histories, ["run-ending"])
        self.assertEqual(settles, ["run-ending"])
        failures = [line for line in self.logs if "WARN could not" in line]
        self.assertEqual(len(failures), 2)     # one line per failed step, in the run's log
        self.assertTrue(any("follow-up" in line for line in failures), failures)
        self.assertTrue(any("the seat's bar" in line for line in failures), failures)
        for line in failures:
            self.assertNotIn("\n", line)
            self.assertIn("ROLE_HEADS", line)

    def test_finish_treats_a_fix_run_stop_as_a_followup_failure_not_its_own(self):
        # A stop landing on a fix run start_followups is launching is that fix's
        # failure, not this run's: the ending still runs. Only this run's own
        # `stopped` receipt aborts it, as the stop left it.
        directory = self.ended("run-fixstop", owner=SEAT, merged=True,
                               pr="https://github.com/o/r/pull/7")
        self.rows = [self.live()]
        histories, settles = [], []
        with patch.object(run, "start_followups",
                          side_effect=record.StopRequested("fix-child was stopped")), patch.object(run, "redress_seat"), patch.object(run, "history_finish",
                             side_effect=lambda s, log=None, **_kw: histories.append(s["run_id"])), \
                patch.object(worktrees, "settle_run",
                             side_effect=lambda s, d, log=None: settles.append(s["run_id"])):
            code = run.finish(record.read_state(directory), directory,
                              self.logs.append, self.cfg)
        self.assertEqual(code, 0)
        self.assertEqual(self.typed, [])       # the seat owes nothing: recorded, never typed
        self.assertTrue(record.read_state(directory)["handed_back"])
        self.assertEqual(histories, ["run-fixstop"])
        self.assertEqual(settles, ["run-fixstop"])
        failures = [line for line in self.logs if "WARN could not start follow-ups" in line]
        self.assertEqual(len(failures), 1)
        self.assertIn("fix-child was stopped", failures[0])
        # ... and this run's own stop still aborts its ending, as the stop left it
        record.save_state(directory, {**record.read_state(directory), "state": "stopped"})
        with patch.object(run, "start_followups",
                          side_effect=record.StopRequested("run-fixstop was stopped")):
            with self.assertRaises(record.StopRequested):
                run.finish(record.read_state(directory), directory,
                           self.logs.append, self.cfg)

    def blocked_record(self, name):
        # `recovery_pending` is what a resume leaves behind, so this is the blocked ending of
        # a resumed run: final all the same, and never offered for recovery
        return self.ended(name, owner=SEAT, state="blocked", verdict="BLOCKED",
                          error="the checks are wrong", review=None, recovery_pending=True,
                          blocked="## Blocked\n\nthe checks are wrong\n",
                          rounds=3, round_summaries=[{}])


class BlockedRuns(unittest.TestCase):
    """The real loop, with fake harnesses: a turn that says the task is wrong ends the run."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-handback-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for key in ("HOME", "RUNS", "WT", "STATE", "SECRETS", "TMP", "ENV", "WORK", "CODE"):
            self.stack.enter_context(patch.object(config, key, self.root / key.lower()))
        sockets = self.root / "sockets"
        sockets.mkdir(mode=0o700)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        adapters = self.root / "adapters"
        adapters.mkdir()
        self.stack.enter_context(patch.dict(os.environ, {
            "HOME": str(self.root), "PATH": f"{self.bin}:{os.environ['PATH']}",
            "AGENTKIT_SESSION": "", "AGENTKIT_RUN_DIR": "", "AK_RUN_ROLE": "",
            "AGENTKIT_DISCORD_WEBHOOK": "off", "AGENTKIT_TMUX_SOCKET": "agentkit-test",
            "TMUX_TMPDIR": str(sockets), "TMUX": "", "NO_COLOR": "1",
            "PYTHONDONTWRITEBYTECODE": "1", config.ADAPTER_DIR_ENV: str(adapters),
            "HANDBACK_FIXTURE": str(self.root)}))
        # nothing outside the fixture is reachable: no tmux server, harness or GitHub
        self.script(self.bin / "tmux", "import sys\nsys.exit(1)\n")
        for executable in ("gh", "claude", "codex", "muse"):
            self.script(self.bin / executable, 'raise AssertionError("external call")\n')
        self.stack.enter_context(patch.object(gitcall, "gh", side_effect=AssertionError("GitHub")))
        self.stack.enter_context(patch.object(notify, "post", side_effect=AssertionError("post")))
        self.stack.enter_context(patch.object(notify, "shaped", return_value=0))
        self.stack.enter_context(patch.object(host, "host_readings", return_value={
            "free_mb": 4096, "mem_total_mb": 16384, "load": 1, "cpus": 8,
            "unit_memory_current_mb": 100, "unit_memory_high_mb": 1000}))
        self.stack.enter_context(patch.object(gate, "SLOT_POLL", .01))
        config.ensure_dirs()
        self.cfg = config.load()
        for harness in {entry["harness"] for entry in self.cfg["models"].values()}:
            self.script(adapters / f"{harness}.sh", ADAPTER)
        workers = self.cfg["defaults"]["workers"]
        self.executor = workers[0]
        self.reviewer = next(name for name in workers
                             if config.model(self.cfg, name)["provider"] !=
                             config.model(self.cfg, self.executor)["provider"])
        self.stack.enter_context(redirect_stdout(io.StringIO()))

    def script(self, path, body):
        path.write_text(f"#!{sys.executable}\n{scripted(body)}")
        path.chmod(0o755)
        stateful(path, self.root)

    def plan(self, **answers):
        (self.root / "plan.json").write_text(json.dumps(answers))

    def launch(self, check="test -f deliverable", rounds=3):
        """One scratch run: the loop is the only thing under test."""
        task = self.root / "task.md"
        task.write_text(f"---\nrepo: none\nrounds: {rounds}\n---\n# Blocked fixture\n\n"
                        f"## Done when\n```bash\n{check}\n```\n")
        before = set(record.run_dirs())
        code = run.main([str(task), "--exec", self.executor, "--review", self.reviewer])
        directory = (set(record.run_dirs()) - before).pop()
        return code, directory, record.read_state(directory)

    def calls(self, role):
        path = self.root / "calls.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [row for row in rows if row["role"] == role]

    def test_a_blocked_executor_turn_ends_the_run_with_no_reviewer(self):
        self.plan(executor=[BLOCKED_TURN])
        code, directory, state = self.launch()
        self.assertEqual(code, 1)
        self.assertEqual((state["state"], state["verdict"]), ("blocked", "BLOCKED"))
        self.assertEqual(self.calls("reviewer"), [])        # nothing was judged
        self.assertEqual(state["round_summaries"], [])      # and no round was recorded
        self.assertIn("checks a file the task never asks for", state["error"])
        result = (directory / "result.md").read_text()
        self.assertTrue(result.startswith("# BLOCKED (0 of 3) — Blocked fixture"), result[:60])
        self.assertIn(BLOCKED_TURN.strip(), result)

    def test_a_blocked_fixer_turn_ends_the_run_the_same_way(self):
        self.plan(reviewer=[FAIL_REVIEW], fixer=[BLOCKED_TURN])
        code, directory, state = self.launch()
        self.assertEqual(code, 1)
        self.assertEqual((state["state"], state["verdict"]), ("blocked", "BLOCKED"))
        # round 1 was reviewed; the fixer that answered it ended the run before round 2
        self.assertEqual(len(self.calls("reviewer")), 1)
        self.assertEqual(len(state["round_summaries"]), 1)
        self.assertEqual(len(self.calls("fixer")), 1)
        self.assertIn(BLOCKED_TURN.strip(), (directory / "result.md").read_text())

    def test_the_same_checks_failing_the_same_way_end_the_run_blocked(self):
        self.plan(reviewer=[FAIL_REVIEW])
        code, directory, state = self.launch(check="test -f never-written")
        self.assertEqual(code, 1)
        self.assertEqual((state["state"], state["verdict"]), ("blocked", "BLOCKED"))
        self.assertEqual(state["error"], roundloop.BLOCKED_SAME)
        # round 1 recorded its failure and was reviewed; round 2 failed the same way and
        # stopped before the reviewer, so no third attempt was ever spent
        self.assertEqual(len(state["round_summaries"]), 1)
        self.assertEqual(len(self.calls("reviewer")), 1)
        self.assertEqual(state["done_when_failure"],
                         {"every": [["test -f never-written", ""]]})
        result = (directory / "result.md").read_text()
        self.assertIn(roundloop.BLOCKED_SAME, result)
        self.assertIn("`test -f never-written`", result)

    def test_a_failure_that_changes_goes_on_to_the_next_round(self):
        self.plan(reviewer=[FAIL_REVIEW])
        code, directory, state = self.launch(
            check='printf x >>tries; echo "missing after $(wc -c <tries) tries"; false')
        self.assertEqual(code, 1)
        self.assertEqual(state["state"], "fail")           # a FAIL, never a `blocked`
        # the three, then the two extra ones the review's one finding buys
        self.assertEqual(len(state["round_summaries"]), 5)
        self.assertEqual(len(self.calls("reviewer")), 5)
        self.assertEqual(len(state["done_when_failure"]["every"]), 1)

    def test_a_scratch_run_keeps_its_files_links_each_and_names_its_workspace(self):
        self.plan(reviewer=["VERDICT: PASS\n\n## Findings\n- none\n"])
        odd = "notes/a [draft] (2) #1?%20`<x>.md"
        code, directory, state = self.launch(
            check=f"mkdir -p notes && touch {shlex.quote(odd)} \"$(printf 'two\\nlines')\" "
                  "&& test -f deliverable")
        self.assertEqual((code, state["state"]), (0, "pass"))
        work = Path(state["worktree"])
        files = {path for path in work.rglob("*") if path.is_file()}
        self.assertEqual({path.name for path in files},
                         {"deliverable", Path(odd).name, "two\nlines"})
        # the run is over and its files are still where it made them, each linked by result.md
        result = (directory / "result.md").read_text()
        section = result.split("## Deliverables\n", 1)[1].split("\n\n", 1)[0].splitlines()
        linked = {Path(os.fsdecode(unquote_to_bytes(line.rsplit("](", 1)[1][:-1])))
                  for line in section}
        self.assertEqual(linked, files)
        self.assertIn("- [notes/a \\[draft\\] (2) #1?%20\\`\\<x>.md](", result)
        self.assertIn("- [two%0Alines](", result)
        self.assertIn(f"Result: {directory / 'result.md'}. Workspace: {work}. Decide the next step.",
                      handback.handback_line(state, directory))

    def test_a_blank_line_in_a_command_s_output_does_not_hide_what_it_said(self):
        # `run_done_when` separates records with a blank line; a command that prints one of
        # its own must not have its last word cut off, or two failures would look the same
        first = ("Commit: a\nTree: b\n\n$ check\n[exit 1]\nstarting\n\nE one != two\n\n"
                 "$ lint\n[exit 0]\nfine\n\nstill fine")
        second = first.replace("E one != two", "E three != four")
        self.assertEqual(prompts.failing_checks(first), [["check", "E one != two"]])
        self.assertEqual(prompts.failing_checks(second), [["check", "E three != four"]])
        self.assertNotEqual(prompts.failing_checks(first), prompts.failing_checks(second))

    def test_a_summary_that_merely_mentions_being_blocked_is_no_blocked_turn(self):
        self.plan(executor=["## Summary\nI was nearly blocked by ## Blocked in the preamble.\n"],
                  reviewer=["VERDICT: PASS\n\n## Findings\n- none\n"])
        code, _, state = self.launch()
        self.assertEqual((code, state["state"]), (0, "pass"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
