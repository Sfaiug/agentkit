"""A seat that ended its turn on `ak wait <pull request or run>` is working until that is over.

The wait is the seat's own word, replaced only by its next one: `ak wait` writes it, a newer
`ak notify` or `ak wait` replaces it, and the ladder, the stop hook and the tick's end-of-turn
rule all ask `watch.waiting_on` whether it holds.  The tick's wait pass (`watch.wait_over`) is
the one reader of the fact: it marks the wait over the moment the run ends or the pull request
merges or closes, and types one line into the seat at its next quiet prompt, naming that fact
and nothing else.  A wait never names a session.  Offline: fake seats, fake tmux, fake
captures, fake run receipts, a faked `gh` and a throwaway HOME; the hook runs as its harness
runs it, JSON on stdin.
"""

from contextlib import redirect_stderr, redirect_stdout
import fcntl
import io
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import call, patch

from fixtures.sandbox import REPO, Sandbox
from agentkit import config, harness, menu, notify, orch, run, watch, worker
from agentkit import record
from agentkit.harness import codex

NOW = 1_800_000_000
SEAT, OTHER = "acme-api", "fix-api"
THEIRS = "20260101-0900-schema"
PR = "https://github.com/acme/api/pull/12"
RECOMMENDATION = "Here is my recommendation. Let me know if I should continue."
PROMPT = (REPO / "tests/fixtures/claude-prompt-pane.txt").read_text()
ENDED = f"run {THEIRS} ended PASS, merged; your wait is over. Decide the next step."


class Wait(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {
            "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "AK_RUN_ROLE": "orchestrator",
            notify.SINK_ENV: "dry-run", "AGENTKIT_DISCORD_WEBHOOK": "",
            config.SESSION_ENV: SEAT}))
        (config.CODE / "acme" / ".git").mkdir(parents=True)
        self.repo = str(config.CODE / "acme")
        self.seats = {}
        for name in (SEAT, OTHER):
            self.seats[name] = {"name": name, "repo": self.repo, "path": self.repo,
                                "created": NOW - 86400, "attached": False, "exited": False,
                                "legacy": False, "resumable": False}
            config.save_session(self.cfg, name, "fable", ["opus"],
                                {"repo": self.repo, "cwd": self.repo})
        listed = lambda *_a, **_k: list(self.seats.values())
        self.stack.enter_context(patch.object(orch, "sessions", side_effect=listed))
        self.stack.enter_context(patch.object(orch, "listing", side_effect=listed))
        self.stack.enter_context(patch.object(orch, "tmux_out", return_value=(0, "")))
        self.stack.enter_context(patch.object(watch, "seat_model",
                                              return_value=("claude", "anthropic")))
        self.stack.enter_context(patch.object(watch, "pane_text", return_value="$ "))
        self.stack.enter_context(patch.object(worker, "auth_ok",
                                              side_effect=lambda h, seat=False: (True, h)))
        # GitHub, faked: what `gh pr view` answers about the one pull request; None is no answer
        self.gh = {"state": "OPEN", "number": 12, "mergeCommit": None}
        # ... and a review of it going, launched outside any seat: an open one is waited on
        self.receipt("20260101-0800-review-pr-api-12", None, review_pr=PR)
        self.stack.enter_context(patch.object(watch, "gh_json", side_effect=lambda *_a, **_k: (
            (self.gh, "") if self.gh is not None else (None, "gh: no route to GitHub"))))
        # Discord, faked: the title of every card it took, which `ak wait` never sends
        self.posts = []

        def post(payload, files, message, receipt):
            self.posts.append(payload["content"])
            receipt.update(status="delivered", message_id=str(len(self.posts)), webhook="sink")
        self.stack.enter_context(patch.object(notify, "post", side_effect=post))
        # the seat owes work, so a stop with nothing recorded is sent back
        config.plan_path(SEAT).write_text('- [ ] the parser parses · check: `false` · acme · written 2026-10-09 12:00\n')

    def turn(self, name, event):
        """What that seat's own lifecycle hook writes, then a screen looking at it."""
        config.hook_facts_path(name).write_text(json.dumps(
            {"session": name, "event": event, "kind": "", "text": "", "at": NOW - 60}))
        watch.look_at(self.seats[name], cfg=self.cfg)

    def receipt(self, name, owner, **extra):
        directory = config.RUNS / name
        directory.mkdir(parents=True, exist_ok=True)
        record.save_state(directory, {"run_id": name, "title": f"Task {name}", "state": "running",
                                   "launched_session": owner, "repo": self.repo,
                                   "started_at": NOW - 600, "finished_at": None, **extra})

    def ended(self, name=THEIRS):
        record.save_state(config.RUNS / name, {
            **record.read_state(config.RUNS / name), "state": "pass", "verdict": "PASS",
            "merged": True, "finished_at": NOW - 30})

    def wait(self, on, seat=SEAT):
        """`ak wait <on>` in that seat: (exit code, stdout, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, {config.SESSION_ENV: seat}), \
                redirect_stdout(out), redirect_stderr(err):
            code = watch.wait_main([on])
        return code, out.getvalue(), err.getvalue()

    def decide(self, name=SEAT):
        harness, live = watch.look_at(self.seats[name], cfg=self.cfg)
        found = watch.session_state(name, NOW, session=self.seats[name], cfg=self.cfg,
                                    live=live, harness=harness)
        return found["word"], found["reason"]

    def tick(self):
        """The tick's wait pass, every seat's screen showing the Claude prompt, a typed line in
        its composer until its Enter: the lines the fake tmux was given, in order."""
        sent, screen, self.logs = [], [PROMPT], []

        def tmux(*args, socket=None, client=False, **_kw):
            if args[0] == "send-keys" and "-l" in args:
                sent.append(args[-1])
                screen[0] = PROMPT.replace("❯ \n", f"❯ {args[-1]}\n")
            elif args[0] == "send-keys":
                screen[0] = PROMPT
            return 0, ""
        with patch.object(orch, "tmux_out", side_effect=tmux), \
                patch.object(watch, "pane_text", side_effect=lambda *_a: screen[0]), \
                patch.object(watch.time, "sleep", lambda _s: None):
            watch.wait_over(self.cfg, self.logs.append)
        return sent

    def revived(self):
        """The lines the tick's wait pass told the gone seats it reopened (`orch.ensure`, faked)."""
        def ensure(_cfg, name, *_a, **_k):
            self.seats[name] = {**self.seats[OTHER], "name": name}
        with patch.object(orch, "ensure", side_effect=ensure) as reopened:
            lines = self.tick()
        self.assertEqual(reopened.call_count, len(lines))
        return lines

    # A seat waits only on a pull request or a run (`ak wait`). [4 Oct, 9 Oct]
    def test_a_refuses_a_session_a_missing_run_and_no_seat_and_records_nothing(self):
        for on in (OTHER, "no-such-run", "../runs", SEAT):
            with self.subTest(on=on):
                code, out, err = self.wait(on)
                self.assertEqual((code, out), (1, ""))
                self.assertEqual(err.count("\n"), 1, err)
                self.assertIn("never on a session", err)
        self.assertNotIn("wait", watch.seat_read(SEAT))
        with patch.dict(os.environ):
            os.environ.pop(config.SESSION_ENV)
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(watch.wait_main([PR]), 1)
        self.assertEqual((out.getvalue(), err.getvalue().count("\n")), ("", 1))
        # ... and the ones it takes print one line, write the seat's own field and send
        # no card and no notice: a run of anybody's, or a pull request
        self.receipt(THEIRS, OTHER)
        code, out, err = self.wait(THEIRS)
        self.assertEqual((code, out.count("\n"), err), (0, 1, ""))
        self.assertEqual(watch.seat_read(SEAT)["wait"]["on"], THEIRS)
        self.assertEqual(watch.seat_read(SEAT)["wait"]["kind"], "run")
        code, out, err = self.wait(PR)
        self.assertEqual((code, out.count("\n"), err), (0, 1, ""))
        self.assertEqual(watch.seat_read(SEAT)["wait"], {**watch.seat_read(SEAT)["wait"],
                                                         "on": PR, "kind": "pr"})
        self.assertIsNone(notify.last(SEAT, include_seen=True))
        self.assertEqual(self.posts, [])

    def test_b_working_while_the_run_it_names_is_not_over(self):
        self.receipt(THEIRS, OTHER)
        self.wait(THEIRS)
        self.assertEqual(self.decide(), ("working", f"waiting on {THEIRS}"))
        # whoever launched it: a run is a run
        self.receipt(THEIRS, "someone-else")
        self.assertEqual(self.decide(), ("working", f"waiting on {THEIRS}"))
        # ... and one parked on a login is not over either: the tick leaves the wait alone
        self.receipt(THEIRS, OTHER, state="waiting_login", waiting_for="claude",
                     finished_at=NOW - 300)
        self.assertEqual(self.tick(), [])
        self.assertEqual(self.decide(), ("working", f"waiting on {THEIRS}"))
        self.assertEqual(watch.waiting_on(SEAT)["on"], THEIRS)

    def test_a_merge_with_health_holds_run_and_pr_waits_until_live_or_the_window_passes(self):
        self.receipt(THEIRS, OTHER, pr=PR, state="pass", verdict="PASS", merged=True,
                     finished_at=NOW - 30, health={"command": "false"})
        self.gh = {"state": "MERGED", "number": 12, "mergeCommit": {"oid": "abc123"}}
        for kind, on in (("run", THEIRS), ("pr", PR)):
            with self.subTest(kind=kind), patch.object(watch.time, "time", return_value=NOW):
                wait = {"kind": kind, "on": on}
                self.assertEqual(watch.wait_fact(wait), (False, "", None))
                with patch.object(watch.time, "time", return_value=NOW + watch.AFTER_MERGE_WINDOW):
                    self.assertTrue(watch.wait_fact(wait)[0])
                with record.record(config.RUNS / THEIRS) as current:
                    current["live_at"] = NOW
                self.assertTrue(watch.wait_fact(wait)[0])
                with record.record(config.RUNS / THEIRS) as current:
                    current.pop("live_at")

    # ak ends the wait when that merges, closes or ends. [4 Oct, 9 Oct]
    def test_c_over_once_the_run_ends_and_the_line_is_typed_once(self):
        self.receipt(THEIRS, OTHER)
        self.wait(THEIRS)
        self.assertEqual(self.tick(), [])       # going: nothing to tell yet
        self.ended()
        self.assertEqual(self.tick(), [ENDED])
        wait = watch.seat_read(SEAT)["wait"]
        self.assertEqual((wait["on"], wait["over"]), (THEIRS, f"run {THEIRS} ended PASS, merged"))
        self.assertTrue(wait["told"])
        self.assertEqual(self.tick(), [])       # once
        self.assertIsNone(watch.waiting_on(SEAT))
        self.assertEqual(self.decide(), ("needs you", "stopped with work open: the parser parses"))
        self.assertIsNone(notify.last(SEAT, include_seen=True))   # told, not notified
        # a run that is gone altogether is over too
        self.receipt("20260101-0800-gone", OTHER)
        self.wait("20260101-0800-gone")
        for path in sorted((config.RUNS / "20260101-0800-gone").rglob("*"), reverse=True):
            path.unlink()
        (config.RUNS / "20260101-0800-gone").rmdir()
        self.assertEqual(self.tick(), ["run 20260101-0800-gone is gone; your wait is over. "
                                       "Decide the next step."])

    # ak ends the wait when that merges, closes or ends. [4 Oct, 9 Oct]
    def test_d_a_pull_request_holds_while_open_and_ends_merged_or_closed(self):
        self.wait(PR)
        self.assertEqual(self.decide(), ("working", f"waiting on {PR}"))
        self.assertEqual(self.tick(), [])
        self.gh = {"state": "MERGED", "number": 12, "mergeCommit": {"oid": "abcdef1234567890"}}
        self.assertEqual(self.tick(), ["PR #12 merged as abcdef123456; your wait is over. "
                                       "Decide the next step."])
        self.assertEqual(self.tick(), [])
        self.assertEqual(self.decide(), ("needs you", "stopped with work open: the parser parses"))
        self.gh = {"state": "OPEN", "number": 12, "mergeCommit": None}
        self.wait(PR)
        self.gh = {"state": "CLOSED", "number": 12, "mergeCommit": None}
        self.assertEqual(self.tick(), ["PR #12 closed without merging; your wait is over. "
                                       "Decide the next step."])
        # GitHub not answering leaves the wait as it is, and says so in the log
        self.gh = {"state": "OPEN", "number": 12, "mergeCommit": None}
        self.wait(PR)
        self.gh = None
        self.assertEqual(self.tick(), [])
        self.assertEqual(self.decide(), ("working", f"waiting on {PR}"))
        self.assertTrue(any(line.startswith(f"WARN {SEAT}: its wait on {PR} cannot be read")
                            for line in self.logs), self.logs)

    def hook(self, said=RECOMMENDATION):
        """hooks/orchestrator-stop.sh on this seat's Stop, as Claude Code runs it."""
        home, sockets = self.root / "hook-home", self.root / "sockets"
        sockets.mkdir(mode=0o700, exist_ok=True)
        for name, target in (("state", config.STATE), ("runs", config.RUNS)):
            link = home / ".agentkit" / name
            link.parent.mkdir(parents=True, exist_ok=True)
            if not link.is_symlink():
                link.symlink_to(target)
        (config.STATE / f"stop-{SEAT}.json").write_text(json.dumps(
            {"session": SEAT, "turn": NOW - 60, "blocks": 0}) + "\n")
        transcript = self.root / "transcript.jsonl"
        transcript.write_text(json.dumps({"type": "assistant", "isSidechain": False, "message": {
            "role": "assistant", "content": [{"type": "text", "text": said}]}}) + "\n")
        done = subprocess.run(
            ["bash", str(REPO / "hooks/orchestrator-stop.sh")], text=True, capture_output=True,
            input=json.dumps({"hook_event_name": "Stop", "session_id": "fake",
                              "transcript_path": str(transcript)}),
            env={"PATH": os.environ["PATH"], "HOME": str(home), "AGENTKIT_SESSION": SEAT,
                 "AK_RUN_ROLE": "orchestrator", "AGENTKIT_TMUX_SOCKET": "agentkit-test",
                 "TMUX_TMPDIR": str(sockets)})   # no tmux server this test did not make
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def test_f_the_stop_hook_lets_a_turn_ended_on_a_wait_stand_until_the_tick_ends_it(self):
        # a recommendation with nothing to wait on is sent back
        self.assertIn('"block"', self.hook())
        self.receipt(THEIRS, OTHER)
        self.wait(THEIRS)
        self.assertEqual(self.hook(), "")
        self.ended()
        self.assertEqual(self.hook(), "")       # the hook reads the tick's mark, never the fact
        self.assertEqual(self.tick(), [ENDED])
        self.assertIn('"block"', self.hook())
        # ... and so for a pull request
        self.wait(PR)
        self.assertEqual(self.hook(), "")
        self.gh = {"state": "MERGED", "number": 12, "mergeCommit": None}
        self.assertEqual(self.tick(), ["PR #12 merged; your wait is over. Decide the next step."])
        self.assertIn('"block"', self.hook())

    def test_g_the_tick_leaves_a_turn_ended_on_a_wait_alone_while_it_holds(self):
        # A harness with no blocking hook: the tick holds the same rule off its screen,
        # a prompt that has stood past STALL_WAIT on words that are no question
        pane, now, logs = f"{RECOMMENDATION}\n\n⟩", watch.time.time(), []
        watch.seat_write(SEAT, state="at_prompt", turn_began=now - 900, stop_said_at=now - 3600)
        self.receipt(THEIRS, OTHER)
        self.wait(THEIRS)
        with patch.object(watch, "type_into", return_value=True) as typed, \
                patch.object(watch, "pane_text", return_value=pane):
            watch.stop_nudge(self.seats[SEAT], "muse", pane, None, menu.run_records(), False,
                             logs.append)
            typed.assert_not_called()
            # ... nor once the run is over: the wait pass tells it that, and why, first
            self.ended()
            watch.stop_nudge(self.seats[SEAT], "muse", pane, None, menu.run_records(), False,
                             logs.append)
            typed.assert_not_called()
            # ... and once it has been told, it is told to get on with it
            watch.wait_mark(SEAT, watch.seat_read(SEAT)["wait"], over="run ended", told=now)
            watch.stop_nudge(self.seats[SEAT], "muse", pane, None, menu.run_records(), False,
                             logs.append)
            self.assertEqual(typed.call_count, 1, logs)

    def test_h_nothing_is_typed_mid_turn_and_the_line_comes_at_the_next_quiet_prompt(self):
        self.receipt(THEIRS, OTHER)
        self.wait(THEIRS)
        self.ended()
        self.turn(SEAT, "UserPromptSubmit")     # the waiting seat is in a turn of its own
        self.assertEqual(self.tick(), [])
        wait = watch.seat_read(SEAT)["wait"]
        self.assertTrue(wait["over"])           # the fact is written the moment it is seen
        self.assertNotIn("told", wait)          # ... the line waits for the quiet prompt
        self.assertIsNone(watch.waiting_on(SEAT))
        self.assertEqual(self.tick(), [])
        self.turn(SEAT, "Stop")
        self.assertEqual(self.tick(), [ENDED])
        self.assertTrue(watch.seat_read(SEAT)["wait"]["told"])

    def test_direct_wait_confirmation(self):
        """Only the offered line's own turn counts while the seat holds that conversation, even
        with no input receipt and the seat gone. A reply is for the mark that was read before
        asking. A seat gone since is reopened, as its harness still holds the line, and offered no
        other."""
        for name in (SEAT, OTHER):
            config.update_session(name, conversation="main")
        self.seats.pop(SEAT)
        mark = {"harness": "codex", "conversation": "main", "message_id": "message-1",
                "text": "the original line", "at": NOW - 10}
        wait = {"kind": "until", "on": "approval", "at": NOW - 60, "until": "2026-01-01",
                "over": "the date came", "typed": mark}
        later = wait | {"typed": mark | {"message_id": "message-2"}}
        recovered = wait.copy()
        del recovered["kind"]     # losing the kind cannot turn an offer into a legacy wait
        first = call(SEAT, "main", mark["text"], "message-1", deadline=50 + watch.SENT_WAIT,
                     offered_at=mark["at"])
        second = call(OTHER, "main", mark["text"], "message-2", deadline=50 + watch.SENT_WAIT,
                      offered_at=mark["at"])
        adapter = codex.read_result_seen
        with patch.object(watch.time, "monotonic", return_value=50), \
                patch.object(codex, "read_result_seen") as seen, \
                patch.object(watch, "type_at_prompt", return_value=True) as typed, \
                patch.object(orch, "ensure", return_value="resumed") as ensure, \
                patch.object(harness.Harness, "queue_result") as offer:
            for pending in (wait, recovered):
                with self.subTest(kind=pending.get("kind")):
                    watch.seat_write(SEAT, wait=pending)
                    watch.seat_write(OTHER, wait=later)
                    seen.reset_mock()
                    seen.side_effect = [None, None, OSError(), True, True]
                    self.tick()
                    self.assertEqual(seen.call_args_list, [first, second])
                    pending = dict(watch.seat_read(SEAT)["wait"])
                    self.assertEqual(pending["typed"], mark)
                    self.assertEqual(watch.seat_read(OTHER)["wait"], later)
                    self.tick()     # a failed lookup leaves the next seat its turn
                    self.assertEqual(watch.seat_read(SEAT)["wait"], pending)
                    self.assertTrue(watch.seat_read(OTHER)["wait"]["told"])
                    self.tick()
                    self.assertTrue(watch.seat_read(SEAT)["wait"]["told"])
                    self.tick()
                    self.assertEqual(seen.call_args_list, [first, second, first, second, first])
            # one with a kind ak knows, once: tried again only DEAD_BACKOFF later
            self.assertEqual([c.args[1] for c in ensure.call_args_list], [SEAT])
            ensure.reset_mock()
            wait["reopened"] = [watch.time.time()]

            def replace(*_args, **_kw):
                watch.seat_write(SEAT, wait=newer)
                return True

            seen.side_effect = replace
            for newer in (wait | {"at": NOW}, later, wait | {"told": NOW - 1}):
                with self.subTest(newer=newer):
                    watch.seat_write(SEAT, wait=wait)
                    self.tick()
                    self.assertEqual(watch.seat_read(SEAT)["wait"], newer)

            seen.side_effect = adapter      # which says nothing of a mark it cannot read
            for damage in ({"message_id": None}, {"harness": "codex" * 60}, {"at": "torn"}):
                damaged = wait | {"typed": mark | damage}
                watch.seat_write(SEAT, wait=damaged)
                self.tick()
                self.assertEqual(watch.seat_read(SEAT)["wait"], damaged)
            typed.assert_not_called()
            ensure.assert_not_called()
            offer.assert_not_called()
            self.assertEqual(self.posts, [])

    def test_direct_wait_reservation(self):
        """A direct offer claims a completed wait once, only while no dialog may be open and no
        other writer is busy, and only its own mark takes it back."""
        wait = {"kind": "until", "on": "approval", "at": NOW - 60, "until": "2026-01-01",
                "over": "the date came"}
        mark = {"harness": "codex", "conversation": "main", "message_id": "message-1",
                "text": "the line", "at": NOW}
        keyed = {"text": "the line", "at": NOW}
        hook, notice = config.hook_facts_path(SEAT), config.notify_path(SEAT)
        asking = {"event": "PermissionRequest", "kind": "Bash", "at": NOW - 50}
        stopped = {"event": "Stop", "kind": "", "at": NOW - 50}
        huge = 10 ** 400

        def fresh(**fields):
            for path in (hook, notice):
                path.unlink(missing_ok=True)
            for name in (SEAT, OTHER):
                watch.seat_write(name, wait=wait, unasked=None, closed_by_owner=None)
            watch.seat_write(SEAT, **fields)

        def offer(name=SEAT, **marks):
            with notify.session_lock(name):
                return watch.wait_mark(name, wait, **{"typed": mark, **marks})

        def refused(why):
            """That seat keeps its record as it was, and the next seat is offered its line."""
            before = watch.seat_read(SEAT)
            with self.subTest(refused=why):
                self.assertFalse(offer())
                self.assertEqual(watch.seat_read(SEAT), before)
                self.assertTrue(offer(OTHER))
                self.assertEqual(watch.seat_read(OTHER)["wait"], wait | {"typed": mark})

        def write(path, held):
            path.write_text(held if isinstance(held, str) else json.dumps(held))

        for fields in ({"closed_by_owner": True},
                       {"unasked": watch._kept([{"text": "Which schema?", "id": None}])},
                       {"wait": wait | {"over": None}}, {"wait": wait | {"told": NOW}},
                       {"wait": wait | {"typed": keyed}},
                       {"wait": wait | {"typed": mark | {"message_id": "message-2"}}},
                       {"wait": wait | {"at": NOW}}, {"wait": None}):
            fresh(**fields)
            refused(fields)
        for held in (asking, {"event": "PreToolUse", "at": NOW}, {"event": "Later", "at": NOW},
                     stopped | {"at": huge}, stopped | {"at": None}, stopped | {"kind": ["x"]},
                     "{", "null", "[]", "{}", '"needs"'):
            fresh()
            write(hook, held)
            refused(held)
        fresh()
        hook.unlink(missing_ok=True)
        hook.mkdir()            # there, and unreadable
        refused("directory")
        hook.rmdir()

        # the question the seat put to its owner with `ak notify` holds back no line
        for path, held in ((hook, stopped), (hook, {"event": "UserPromptSubmit", "at": NOW}),
                           (notice, {"session": SEAT, "kind": "needs", "text": "Which schema?",
                                     "time": NOW - 50})):
            fresh()
            write(path, held)
            with self.subTest(allowed=held):
                self.assertTrue(offer())
                self.assertFalse(offer())       # once

        # a busy writer of either file defers its own seat alone, and nothing waits for it
        flock, blocking = fcntl.flock, []

        def nonblocking(fd, operation):
            if operation & fcntl.LOCK_EX and not operation & fcntl.LOCK_NB:
                blocking.append(operation)
                operation |= fcntl.LOCK_NB
            return flock(fd, operation)
        for busy in (lambda: watch.seat_lock(SEAT), lambda: config._record_lock(hook)):
            fresh()
            with notify.session_lock(SEAT), notify.session_lock(OTHER), busy(), \
                    patch.object(fcntl, "flock", nonblocking):
                self.assertFalse(watch.wait_mark(SEAT, wait, typed=mark))
                self.assertTrue(watch.wait_mark(OTHER, wait, typed=mark))
            self.assertEqual(blocking, [])
            self.assertEqual(watch.seat_read(SEAT)["wait"], wait)
            self.assertTrue(offer())            # the next pass, once the writer is done

        # the hook's fact stands from its read until the mark is written
        fresh()
        write(hook, stopped)
        put = watch._seat_put

        def guarded(*args):
            with self.assertRaises(config.RecordBusy), config._record_lock(hook, wait=False):
                pass
            return put(*args)
        with patch.object(watch, "_seat_put", side_effect=guarded) as written:
            self.assertTrue(offer())
        written.assert_called_once()

        # a question after the offer leaves it standing; only its own mark takes it back, once
        config.record_hook_fact(SEAT, asking | {"at": NOW})
        for marks in ({"typed": None}, {"typed": keyed},
                      {"typed": None, "expected_typed": mark | {"message_id": "message-2"}}):
            self.assertFalse(offer(**marks))
            self.assertEqual(watch.seat_read(SEAT)["wait"], wait | {"typed": mark})
        self.assertTrue(offer(typed=None, expected_typed=mark))
        self.assertEqual(watch.seat_read(SEAT)["wait"], wait | {"typed": None})
        self.assertFalse(offer(typed=None, expected_typed=mark))
        refused("the question still stands")
        self.assertTrue(offer(typed=keyed))     # a keyboard mark is written as ever
        fresh()
        self.assertTrue(offer())
        self.assertTrue(offer(typed=None, expected_typed=mark))
        self.assertTrue(offer())                # an offer taken back leaves the wait to offer

        # a wait replaced or told since the offer is no longer that offer's to change
        for newer in (wait | {"at": NOW}, wait | {"at": NOW, "typed": mark},
                      wait | {"typed": mark, "told": NOW}):
            watch.seat_write(SEAT, wait=newer)
            self.assertFalse(offer(typed=None, expected_typed=mark))
            self.assertEqual(watch.seat_read(SEAT)["wait"], newer)

    def test_i_once_told_only_a_new_wait_is_a_new_wait(self):
        self.receipt(THEIRS, OTHER)
        self.wait(THEIRS)
        self.ended()
        self.assertEqual(self.tick(), [ENDED])
        self.receipt(THEIRS, OTHER)             # the same run going again changes nothing
        self.assertIsNone(watch.waiting_on(SEAT))
        self.assertEqual(self.decide(), ("needs you", "stopped with work open: the parser parses"))
        self.assertEqual(self.tick(), [])
        self.wait(THEIRS)                        # a new wait, told in its turn
        self.assertEqual(self.decide(), ("working", f"waiting on {THEIRS}"))
        self.assertEqual(self.tick(), [])
        self.ended()
        self.assertEqual(self.tick(), [ENDED])
        self.assertEqual(self.tick(), [])

    def test_j_a_wait_from_before_waits_named_a_pull_request_or_run_is_over_at_once(self):
        # the record `ak wait <session>` left behind: no fact can end it, so it is over, and
        # nothing is typed, told or not
        for old in ({"on": OTHER, "at": NOW - 300}, {"on": OTHER, "at": NOW - 100, "told": NOW - 50}):
            with self.subTest(old=old):
                watch.seat_write(SEAT, wait=old)
                self.assertIsNone(watch.waiting_on(SEAT))
                self.assertEqual(self.decide(), ("needs you", "stopped with work open: the parser parses"))
                self.assertIn('"block"', self.hook())
                self.assertEqual(self.tick(), [])
                self.assertEqual(self.tick(), [])
                self.assertIsNone(watch.waiting_on(SEAT))
        self.assertTrue(watch.seat_read(SEAT)["wait"]["told"])

    def test_l_a_closed_seats_wait_ends_on_its_fact_and_a_stalled_run_ends_one(self):
        self.receipt(THEIRS, OTHER)
        self.wait(THEIRS)
        self.seats[SEAT]["exited"] = True        # nobody in the seat: it is reopened to hear it
        self.ended()
        self.assertEqual(self.revived(), [ENDED])
        self.assertIsNone(watch.waiting_on(SEAT))
        self.assertEqual(self.revived(), [])       # once
        self.receipt("20260101-1100-stalled", OTHER)
        self.wait("20260101-1100-stalled")
        self.receipt("20260101-1100-stalled", OTHER, state="stalled")
        self.assertEqual(self.tick(), ["run 20260101-1100-stalled stalled: resume it with ak run "
                                       "resume 20260101-1100-stalled; your wait is over. Decide the next step."])

    def test_m_a_seat_tmux_no_longer_lists_has_its_wait_ended_on_its_fact(self):
        # its resume failed after a reboot, the server died, or a pause ended it: only the
        # record is left, and the wait still ends so the ladder never reads working forever
        self.receipt(THEIRS, OTHER)
        self.wait(THEIRS)
        self.ended()
        self.seats.pop(SEAT)
        self.assertEqual(self.revived(), [ENDED])
        self.assertIsNone(watch.waiting_on(SEAT))

    def test_n_a_wait_gh_cannot_read_is_the_owners_login_or_ends_said_after_three_ticks(self):
        self.wait(PR)
        down = (None, "error connecting to api.github.com\ncheck your internet connection or "
                      "https://githubstatus.com")
        with patch.object(watch, "gh_json", return_value=down):
            for _ in range(watch.UNREAD_TICKS - 1):
                self.assertEqual(self.tick(), [])
        self.assertEqual(self.tick(), [])              # read again, and open: the misses were blips
        with patch.object(watch, "gh_json", return_value=down):
            for _ in range(watch.UNREAD_TICKS - 1):
                self.assertEqual(self.tick(), [])
                self.assertEqual(self.decide(), ("working", f"waiting on {PR}"))
            # ... UNREAD_TICKS ticks running end it, said in one line whatever gh said over two
            self.assertEqual(self.tick(), [f"your wait on {PR} cannot be read (error connecting to "
                                           "api.github.com check your internet connection or "
                                           "https://githubstatus.com); your wait is over. Decide the next step."])
        self.assertEqual(self.decide(), ("needs you", "stopped with work open: the parser parses"))
        # a logged-out gh is the owner's to fix, which every seat says (rung 1b): the wait
        # holds, however many ticks it takes
        self.gh = {"state": "OPEN", "number": 12, "mergeCommit": None}
        self.wait(PR)
        with patch.object(watch, "gh_json", return_value=(None, "HTTP 401: Bad credentials")):
            for _ in range(watch.UNREAD_TICKS + 1):
                self.assertEqual(self.tick(), [])
        self.assertEqual(self.decide(), ("working", f"waiting on {PR}"))

    def test_o_an_empty_argument_names_no_run(self):
        for on in ("", " "):
            code, out, err = self.wait(on)
            self.assertEqual((code, out), (1, ""))
            self.assertIn("neither a pull request URL nor a run id", err)
            self.assertNotIn("wait", watch.seat_read(SEAT))

    def test_k_a_pull_request_gh_cannot_view_is_refused(self):
        self.gh = None
        code, out, err = self.wait(PR)
        self.assertEqual((code, out), (1, ""))
        self.assertIn(f"gh cannot view {PR}", err)
        self.assertNotIn("wait", watch.seat_read(SEAT))


if __name__ == "__main__":
    unittest.main(verbosity=2)
