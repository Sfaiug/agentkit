"""a dead orchestrator seat is reopened and told to continue, by the run and by the tick.

Offline: no tmux (`orch.sessions`/`orch.listing` say what the seat is), a fake `ensure` and a
fake notify; the line owed to the seat is read off its record, and a fake send at its prompt
leaves it there.  The one test of the real `ensure(saved=True)` and
`resume(hand_over=False)` fakes the launch itself and forbids an attach.
"""

from contextlib import contextmanager, redirect_stderr, redirect_stdout
import io
import os
import re
import unittest
from unittest.mock import patch

from fixtures.sandbox import REPO, Sandbox, parses
from agentkit import config, handback, harness, job as jobs, notify, orch, parsed, run, watch
from agentkit import record as run_record

SEAT = "seat"
REAL_ENSURE = orch.ensure
REAL_SHAPED = notify.shaped


class V5s(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {
            "AK_RUN_ROLE": "orchestrator", "AGENTKIT_DISCORD_WEBHOOK": "",
            "AGENTKIT_DISCORD_USER_ID": ""}))
        self.stack.enter_context(redirect_stdout(io.StringIO()))
        self.stack.enter_context(redirect_stderr(io.StringIO()))
        self.rows = []       # what tmux holds, as the listing and a lookup report it
        self.stack.enter_context(patch.object(orch, "sessions", lambda: list(self.rows)))
        self.stack.enter_context(patch.object(orch, "listing", lambda *_a, **_k: list(self.rows)))
        self.stack.enter_context(patch.object(
            orch, "tmux_out", side_effect=AssertionError("tmux was called")))
        self.stack.enter_context(patch.object(handback, "launcher_watched", return_value=False))
        self.logs, self.cards, self.slept, self.reopened = [], [], [], []
        self.back = "resumed"    # what the fake `ensure` answers, or the error it raises

        def ensure(cfg, name, log=print, saved=False, **_kw):
            self.reopened.append((name, saved))
            if isinstance(self.back, Exception):
                raise self.back
            return self.back
        self.stack.enter_context(patch.object(orch, "ensure", side_effect=ensure))
        self.stack.enter_context(patch.object(
            notify, "shaped",
            side_effect=lambda kind, text, **kw: self.cards.append((kind, text, kw)) or 0))
        self.stack.enter_context(patch.object(watch, "type_at_prompt", return_value=False))
        self.stack.enter_context(patch.object(watch.time, "sleep", self.slept.append))
        self.record()

    @property
    def owed(self):
        """Each line the seat is owed, oldest first."""
        return [owed["line"] for owed in watch.seat_read(SEAT).get("owed_lines") or []]

    def record(self):
        config.save_session(self.cfg, SEAT, "fable", ["astra"],
                            {"cwd": str(self.root), "created": 100,
                             "conversation": "thread-seat", "id_source": orch.LAUNCHER})

    def going(self, name="run-2", state="running"):
        directory = config.RUNS / name
        directory.mkdir()
        run_record.save_state(directory, {"run_id": name, "title": "Going", "state": state,
                                   "launched_session": SEAT, "pid": os.getpid(),
                                   "started_at": 1, "reported": False})
        return directory

    def exited(self, **extra):
        return {"name": SEAT, "path": str(self.root), "created": 1, "attached": False,
                "exited": True, "legacy": False, "resumable": False, **extra}

    def live(self):
        return self.exited(exited=False)

    def word(self):
        found = watch.session_state(SEAT, session=self.rows[0])
        return found["word"], found["reason"]

    # (a) a finished run with its seat gone reopens the seat and owes it the continue line

    def test_v5s_a_finished_run_reopens_its_gone_seat_and_owes_it_the_continue_line(self):
        directory = self.ended("run-1", owner=SEAT)
        run.announce(run_record.read_state(directory), directory, self.logs.append)
        self.assertEqual(self.reopened, [(SEAT, True)])
        self.assertEqual(self.slept, [watch.INBOX_WARMUP])
        self.assertEqual(self.owed, ["continue Finished run-1: run run-1 finished PASS, "
                                      f"result at {directory / 'result.md'}"])
        self.assertEqual(self.cards, [])
        self.assertTrue(run_record.read_state(directory)["reported"])

    def test_v5s_a_seat_that_came_back_fresh_is_told_so_and_a_live_one_is_not_warmed_up(self):
        directory = self.ended("run-1", owner=SEAT)
        self.back = "fresh"
        run.announce(run_record.read_state(directory), directory, self.logs.append)
        self.assertTrue(self.owed[-1].endswith(f"result at {directory / 'result.md'}"
                                                + watch.FRESH_NOTE), self.owed)
        self.assertIn("could not be resumed", watch.FRESH_NOTE)
        # a seat somebody brought back between the look and the reopen: owed after the first
        self.back = False
        self.slept.clear()
        failed = self.ended("run-3", owner=SEAT, state="fail",       # a review's end is told alike
                            review_pr="https://github.com/acme/api/pull/7")
        run.announce(run_record.read_state(failed), failed, self.logs.append)
        self.assertEqual(self.slept, [])
        self.assertEqual(len(self.owed), 2)
        self.assertEqual(self.owed[-1], "continue Finished run-3: run run-3 finished FAIL, "
                                         f"result at {failed / 'result.md'}")
        self.assertEqual(self.cards, [])

    # (b) when `ensure` fails, the ending waits and the seat reads what its owner can do

    def test_v5s_an_ending_waits_for_a_seat_that_cannot_be_started(self):
        directory, job_dir = self.ended("run-1", owner=SEAT), config.JOBS / "job-1"
        job_dir.mkdir(parents=True)
        jobs.save_job(job_dir, {"seat": SEAT, "finished_at": 9990, "handback_pending": "its line"})
        self.back = config.Error(f"tmux could not start the session {SEAT} in /gone: no server")
        for tries in (1, 2):            # each pass tries again, and each ending says why once
            run.announce(run_record.read_state(directory), directory, self.logs.append)
            jobs.deliver_job_handbacks(self.logs.append)
            self.assertEqual(self.reopened, [(SEAT, True)] * 2 * tries)
            self.assertEqual(sum("no server" in line for line in self.logs), 2)
        self.assertEqual((self.owed, self.cards), ([], []))
        self.assertTrue(run_record.read_state(directory)["handback_pending"])
        self.assertEqual(jobs.read_job(job_dir)["handback_pending"], "its line")
        found = watch.session_state(SEAT, session=self.exited(), cfg=self.cfg, number=1)
        self.assertEqual((found["word"], found["reason"]),
                         ("needs you", "session closed: press 1 to reopen · 2 hand-backs waiting"))

    # (c) a seat that died mid-run is reopened by the tick once, with the marker

    def test_v5s_the_tick_reopens_a_seat_that_died_mid_run_once_per_death(self):
        self.going("run-2")
        self.ended("run-1", owner=SEAT)          # an ending is announce's, never the tick's
        self.rows = [self.exited()]
        watch.revive_seats(self.cfg, self.logs.append)
        self.assertEqual(self.reopened, [(SEAT, True)])
        self.assertEqual(self.slept, [watch.INBOX_WARMUP])
        self.assertEqual(self.owed, ["continue: your run run-2 (Going) is still going; "
                                      "pick up where you left off"])
        self.assertEqual(self.cards, [])
        self.assertTrue(watch.seat_read(SEAT)["reopened_at"])
        # the next tick finds the same death and leaves it alone
        watch.revive_seats(self.cfg, self.logs.append)
        self.assertEqual(len(self.reopened), 1)
        # seen live: the marker goes, and the next death is a new one
        self.rows = [self.live()]
        watch.revive_seats(self.cfg, self.logs.append)
        self.assertFalse(watch.seat_read(SEAT).get("reopened_at"))
        self.assertEqual(len(self.reopened), 1)
        self.rows = [self.exited(restart="starts fresh")]
        self.back = "fresh"
        watch.revive_seats(self.cfg, self.logs.append)
        self.assertEqual(len(self.reopened), 2)
        self.assertTrue(self.owed[-1].endswith("pick up where you left off" + watch.FRESH_NOTE))
        # a seat with nothing going is not reopened at all
        self.rows = [self.exited(name="other")]
        watch.revive_seats(self.cfg, self.logs.append)
        self.assertEqual(len(self.reopened), 2)
        self.assertEqual(self.cards, [])

    @patch.object(parsed, "FRESH", 0)
    def test_revival_reuses_unchanged_runs_and_rechecks_who_is_going(self):
        project = config.CODE / "acme"
        (project / ".git").mkdir(parents=True)
        self.ended("run-1", owner=SEAT, project=str(project))
        going = self.going("run-2")
        self.rows = [self.exited()]
        before = dict(run_record.runs_now())

        run_record.save_state(going, {**before[going], "state": "pass"})
        with parses() as opened:
            watch.revive_seats(self.cfg, self.logs.append)
        self.assertEqual(opened, ["run-2"])
        self.assertEqual(self.reopened, [])
        self.assertEqual(config.session_record(SEAT)["repo"], str(project))

        self.going("run-3")
        with parses() as opened:
            watch.revive_seats(self.cfg, self.logs.append)
        self.assertEqual(opened, ["run-3"])
        self.assertEqual(self.reopened, [(SEAT, True)])
        self.assertIn("run-3", self.owed[0])

    def test_v5s_the_tick_asks_tmux_only_with_a_run_going_or_a_marker_to_clear(self):
        asked = []
        self.stack.enter_context(patch.object(
            orch, "listing", side_effect=lambda *_a, **_k: asked.append(1) or list(self.rows)))
        self.ended("run-1", owner=SEAT)          # an ending, and nothing going: tmux is left alone
        watch.revive_seats(self.cfg, self.logs.append)
        self.assertEqual(asked, [])
        # a marker left by a death whose run has since finished still has to be cleared
        watch.seat_write(SEAT, reopened_at=5)
        self.rows = [self.live()]
        watch.revive_seats(self.cfg, self.logs.append)
        self.assertEqual(len(asked), 1)
        self.assertFalse(watch.seat_read(SEAT).get("reopened_at"))
        watch.revive_seats(self.cfg, self.logs.append)
        self.assertEqual((len(asked), self.reopened, self.cards), (1, [], []))

    def test_v5s_the_tick_tells_the_owner_only_when_the_reopen_fails(self):
        self.going("run-2", state="queued")
        self.rows = [self.exited()]
        self.back = config.Error("no session 'seat' to reopen and no record of one")
        paged = self.stack.enter_context(patch.object(notify, "transition"))
        watch.revive_seats(self.cfg, self.logs.append)
        self.assertEqual(self.reopened, [(SEAT, True)])
        self.assertEqual((self.owed, self.cards), ([], []))
        needs = ("needs you", (
            f"Its orchestrator session {SEAT} is gone while run run-2 (Going) is still going. "
            "agentkit tried to reopen the seat and could not: no session 'seat' to reopen and "
            "no record of one. Press its number in the menu, then say: continue Going."))
        self.assertEqual(self.word(), needs)
        # said with a question of its own standing too, and never beside it as one
        notify.record(SEAT, "needs", "Ship the beta?", source=None, watcher=False)
        self.assertEqual(self.word(), needs)
        # once: the marker stands until the seat is seen live
        watch.revive_seats(self.cfg, self.logs.append)
        self.assertEqual((len(self.reopened), self.word(), paged.call_count), (1, needs, 1))
        self.assertEqual(notify.last(SEAT)["text"], "Ship the beta?")
        # over as the seat is seen live, or as the run it was about has ended
        config.notify_path(SEAT).unlink()
        run_dir = config.RUNS / "run-2"
        for rows, state in ([self.live()], "queued"), ([self.exited()], "fail"):
            self.rows = rows
            run_record.save_state(run_dir, {**run_record.read_state(run_dir), "state": state})
            watch.seat_write(SEAT, reopened_at=[1],
                             unopened={"text": "could not", "at": 1, "run": True})
            watch.revive_seats(self.cfg, self.logs.append)
            self.assertIsNone(watch.seat_read(SEAT).get("unopened"))

    def test_v5s_a_seat_that_died_holding_work_is_read_once_and_the_owner_told_what_it_held(self):
        # its harness, asked what still runs, answers once: a second ask finds the work gone
        answers = iter([["shell"]])
        plugin = orch.harness_plugin("fable")
        self.stack.enter_context(patch.object(type(plugin), "holds",
                                              lambda _self, _record: next(answers, [])))
        watch.seat_write(SEAT, holds=["shell"])
        self.rows = [self.exited()]
        self.back = config.Error("no session 'seat' to reopen and no record of one")
        self.stack.enter_context(patch.object(notify, "transition"))
        watch.revive_seats(self.cfg, self.logs.append)
        self.assertEqual(self.reopened, [(SEAT, True)])
        needs = ("needs you", (
            f"Its orchestrator session {SEAT} is gone while it held background work. agentkit "
            "tried to reopen the seat and could not: no session 'seat' to reopen and no record "
            "of one. Press its number in the menu, then say: continue."))
        self.assertEqual(self.word(), needs)
        # its work gone by the next tick, which nobody was told: it stands until the seat is back
        watch.revive_seats(self.cfg, self.logs.append)
        self.assertEqual(self.word(), needs)
        self.rows = [self.live()]
        watch.revive_seats(self.cfg, self.logs.append)
        self.assertIsNone(watch.seat_read(SEAT).get("unopened"))

    def test_v5s_a_seat_that_could_not_be_reopened_pages_the_owner_while_its_run_goes_on(self):
        # its run going would read `working`, but ak reopens once per death: only the owner
        # brings the seat back now, so it needs them, and its card goes out after a minute
        posts = []

        def post(payload, files, message, receipt):
            posts.append(payload["content"])
            receipt.update(status="disabled", message_id="1", webhook="sink")
            return 0

        self.stack.enter_context(patch.object(notify, "shaped", new=REAL_SHAPED))
        self.stack.enter_context(patch.object(orch, "tmux_out", return_value=(0, "")))
        self.stack.enter_context(patch.object(notify, "post", side_effect=post))
        self.stack.enter_context(patch.object(notify, "terminal_notice"))
        self.going("run-2", state="queued")
        self.rows = [self.exited()]
        self.back = config.Error("no saved conversation to reopen")
        watch.revive_seats(self.cfg, self.logs.append)
        found = watch.session_state(SEAT, session=self.rows[0])
        self.assertEqual(found["word"], "needs you")
        self.assertIn("could not: no saved conversation to reopen", found["reason"])
        notify.transition(SEAT, now=10061, seat=self.rows[0])
        self.assertEqual(posts, [f"🙋 Needs you · {SEAT}"])
        # a seat the owner closed since is their choice, no failure: its run going speaks again
        orch.mark_owner_closed(SEAT)
        self.assertEqual(watch.session_state(SEAT, session=self.rows[0])["word"], "working")

    # the line owed keeps the seat working, gives way when overtaken, and follows a rename

    def test_v5s_a_line_owed_is_news_told_once_under_the_name_the_seat_goes_by(self):
        directory = self.ended("run-1", owner=SEAT)
        run.announce(run_record.read_state(directory), directory, self.logs.append)
        # news on a screen nobody reads yet too: the harness is still drawing its prompt
        self.assertEqual(watch.news_owed(SEAT, [], read=False),
                         "telling it what it missed while it was gone")
        self.rows = [self.live()]
        watch.tell_owed(SEAT, self.logs.append)
        overtaken = watch.type_at_prompt.call_args.kwargs["stale"]
        self.assertFalse(overtaken(SEAT))
        # renamed while its line went in, and told by another teller: this one types no more
        told, = watch.seat_read(SEAT)["owed_lines"]
        config.rename_session(SEAT, "renamed")
        watch.owe_line(SEAT, told)
        self.assertEqual(watch.seat_read("renamed").get("owed_lines"), None)
        self.assertTrue(overtaken("renamed"))
        self.assertIsNone(watch.news_owed("renamed", [], read=False))

    # (d) a seat stopped on purpose is not reopened by either path

    def test_v5s_a_seat_stopped_on_purpose_is_not_reopened_by_either_path(self):
        orch.cmd_stop([SEAT])
        self.assertTrue(watch.seat_read(SEAT)["stopped_at"])
        self.assertTrue(watch.seat_read(SEAT)["closed_by_owner"])
        self.record()             # the marker alone has to carry the decision
        directory = self.ended("run-1", owner=SEAT)
        run.announce(run_record.read_state(directory), directory, self.logs.append)
        self.assertEqual(self.reopened, [])
        # a seat the owner closed keeps its ending waiting, never a revival nor a card
        self.assertEqual((self.owed, self.cards), ([], []))
        state = run_record.read_state(directory)
        self.assertFalse(state["handed_back"])
        self.assertTrue(state["handback_pending"])
        self.assertEqual(state["handback_wait_reason"], "session closed by the owner")
        # an older ak wrote the stop alone: still rests and is not reopened
        watch.seat_write(SEAT, closed_by_owner=None)
        run.announce(state, directory, self.logs.append)
        self.assertEqual(self.reopened, [])
        self.assertEqual(watch.session_state(SEAT, session=self.exited(), cfg=self.cfg)["word"], "idle")
        self.going("run-2")
        self.rows = [self.exited()]
        watch.revive_seats(self.cfg, self.logs.append)
        self.assertEqual((self.reopened, self.owed, len(self.cards)), ([], [], 0))
        # a seat launched under the name again is not the stopped one
        with patch.object(orch, "start"):
            orch.launch(SEAT, "fable", self.root, ["fable"], "thread-seat")
        self.assertFalse(watch.seat_read(SEAT).get("stopped_at"))
        self.assertFalse(watch.seat_read(SEAT).get("closed_by_owner"))
        self.rows = []
        run.announce(run_record.read_state(directory), directory, self.logs.append)
        self.assertEqual(self.reopened, [(SEAT, True)])

    def test_v5s_nothing_to_reopen_tells_nobody(self):
        # a record ak cannot read proves nothing about its seat: the ending waits
        config.session_path(SEAT).write_text("null\n")
        waits = self.ended("run-0", owner=SEAT)
        with patch.object(orch, "ensure", new=REAL_ENSURE):
            run.announce(run_record.read_state(waits), waits, self.logs.append)
        self.assertTrue(handback.waits(run_record.read_state(waits)))
        self.logs.clear()
        # neither a pane nor a record: forgotten, or never agentkit's to open
        config.session_path(SEAT).unlink()
        directory = self.ended("run-1", owner=SEAT)
        run.announce(run_record.read_state(directory), directory, self.logs.append)
        self.assertEqual((self.reopened, self.owed, self.cards), ([], [], []))
        self.assertEqual(self.logs, [f"the orchestrator session {SEAT} this run was launched from is "
                                     "gone with nothing left to reopen: run-1 is told to nobody"])
        self.assertFalse(handback.owes_ending(run_record.read_state(directory)))

    # (e) a gone seat whose `ak wait` names its own run is handed that run's end, once

    @contextmanager
    def _reopen_harness(self):
        ensure, heard = orch.ensure, []

        def brought(*args, **kw):
            back = ensure(*args, **kw)
            self.rows = [self.live()]
            return back

        def typed(_seat, line, *_args, **_kw):
            if self.rows:
                heard.append(line)
            return bool(self.rows)

        with patch.object(orch, "ensure", side_effect=brought), \
                patch.object(watch, "type_at_prompt", side_effect=typed):
            yield heard

    def _tick(self, *answers):
        for self.back in answers or (self.back,):
            watch.offer_endings(self.logs.append)
            watch.wait_over(self.cfg, self.logs.append)

    def test_v5s_a_gone_seat_waiting_on_its_run_is_handed_its_end_once(self):
        # long gone when the run ended or just dead, refused at first, its conversation lost
        for name, died, *answers in (("run-1", 5000, "resumed"),
                                     ("run-2", 9950, config.Error("no server"), "resumed"),
                                     ("run-3", 9950, "fresh")):
            with self.subTest(name), self._reopen_harness() as heard:
                self.rows = []
                config.update_session(SEAT, exited_since=died)
                watch.seat_write(SEAT, wait={"kind": "run", "on": name, "at": 9100})
                self.ended(name, owner=SEAT, state="fail", verdict="FAIL")
                self._tick(*answers, "resumed", "resumed")
                line, = heard
                self.assertTrue(line.startswith(f"run {name} FAIL"), line)
                self.assertEqual(line.endswith(watch.FRESH_NOTE), "fresh" in answers)
                self.assertEqual((self.owed, self.cards), ([], []))
                self.assertTrue(watch.seat_read(SEAT)["wait"]["told"])

    def test_v5s_a_gone_seat_waiting_on_a_pr_or_review_is_held_and_handed_once(self):
        pr = "https://github.com/acme/api/pull/7"
        with self._reopen_harness() as heard, patch.object(
                watch, "gh_json", return_value=({"state": "OPEN", "number": 7,
                                                 "mergeCommit": None}, "")):
            # a wait on a PR holds the seat's own ending while another run on that PR is going
            config.update_session(SEAT, exited_since=9950)
            watch.seat_write(SEAT, wait={"kind": "pr", "on": pr, "at": 9100})
            self.ended("run-pr", owner=SEAT, state="fail", verdict="FAIL", pr=pr + "/")
            other = self.going("run-other", state="waiting")
            run_record.save_state(other, {**run_record.read_state(other), "pid": None,
                                          "waiting_on": {"line": "acme/api"},
                                          "launched_session": "other", "review_pr": pr})
            self._tick("fresh")
            self.assertEqual((self.reopened, heard, self.cards), ([], [], []))
            self.assertTrue(run_record.read_state(config.RUNS / "run-pr")["handback_pending"])
            run_record.save_state(other, {**run_record.read_state(other), "state": "fail",
                                          "verdict": "FAIL", "finished_at": 9980})
            self._tick("fresh", "resumed")
            line, = heard
            self.assertTrue(line.startswith("run run-pr FAIL"), line)
            self.assertTrue(line.endswith(watch.FRESH_NOTE), line)
            self.assertEqual((self.owed, self.cards), ([], []))
            self.assertTrue(watch.seat_read(SEAT)["wait"]["told"])

            # a review run of its own: kept pending past an hour, reopened once, handed back once
            self.rows = []
            heard.clear()
            watch.seat_write(SEAT, wait={"kind": "run", "on": "run-rev", "at": 9100})
            self.ended("run-rev", owner=SEAT, state="pass", verdict="PASS", review_pr=pr)
            self._tick(config.Error("no server"))
            watch.sweep_preexisting(self.logs.append, now=15000)
            self.assertIsNone(run_record.read_state(config.RUNS / "run-rev").get("handback_note"))
            self._tick("resumed", "resumed")
            line, = heard
            self.assertTrue(line.startswith("run run-rev NOT MERGED"), line)
            self.assertEqual((self.owed, self.cards), ([], []))
            self.assertTrue(watch.seat_read(SEAT)["wait"]["told"])

    def test_v5s_a_gone_seat_waiting_on_its_run_keeps_its_wait_until_heard_and_respects_rules(self):
        with self._reopen_harness() as heard:
            # dies again before hearing its hand-back, even with a finished plan: backoff, then
            # reopened again and still told it started fresh; nothing marked told until heard
            config.plan_path(SEAT).write_text("- [x] done\n")
            watch.seat_write(SEAT, wait={"kind": "run", "on": "run-die", "at": 9100})
            self.ended("run-die", owner=SEAT, state="fail", verdict="FAIL")
            self._tick("fresh")
            self.assertFalse(watch.seat_read(SEAT)["wait"].get("told"))
            self.rows = []      # died again before the next tick
            self._tick("resumed")
            self.assertEqual((len(self.reopened), heard, self.cards), (1, [], []))
            wait = watch.seat_read(SEAT)["wait"]
            watch.wait_mark(SEAT, wait, reopened=[at - watch.DEAD_BACKOFF for at in wait["reopened"]])
            self._tick("resumed", "resumed")
            line, = heard
            self.assertTrue(line.startswith("run run-die FAIL"), line)
            self.assertTrue(line.endswith(watch.FRESH_NOTE), line)
            self.assertTrue(watch.seat_read(SEAT)["wait"]["told"])

            # usage out: left closed until usage returns, no owner card
            self.rows = []
            self.reopened.clear()
            watch.seat_write(SEAT, usage_wait={"reason": "out", "until": 20000},
                             wait={"kind": "run", "on": "run-usage", "at": 9100})
            self.ended("run-usage", owner=SEAT, state="fail", verdict="FAIL")
            self._tick("resumed")
            self.assertEqual((self.reopened, self.cards), ([], []))
            self.assertTrue(run_record.read_state(config.RUNS / "run-usage")["handback_pending"])

            # a prompt starting before the next tick carries the ending with FRESH_NOTE
            handback.mark_delivery(config.RUNS / "run-usage",
                                   run_record.read_state(config.RUNS / "run-usage"),
                                   handed_back=10000, handback_pending=None)
            heard.clear()
            watch.seat_write(SEAT, usage_wait=None,
                             wait={"kind": "run", "on": "run-ride", "at": 9100})
            self.ended("run-ride", owner=SEAT, state="fail", verdict="FAIL")
            self._tick("fresh")
            ridden = handback.riding(SEAT)
            self.assertIn("run run-ride FAIL", ridden)
            self.assertTrue(ridden.endswith(watch.FRESH_NOTE), ridden)
            self._tick("resumed")
            self.assertEqual(heard, [])
            self.assertTrue(watch.seat_read(SEAT)["wait"]["told"])

    def test_v5s_a_direct_offer_on_a_lost_conversation_is_handed_to_the_fresh_one(self):
        ensure = orch.ensure
        for label, back, conversation, told in (("fresh-empty", "fresh", None, 1),
                                                ("fresh-new", "fresh", "new-thread", 1),
                                                ("resumed", "resumed", "thread-seat", 0)):
            with self.subTest(label):
                heard, queued = [], {"harness": "codex", "conversation": "thread-seat",
                                     "message_id": "m1", "source": "ak", "at": 9991}
                name = f"run-{label}"

                def send(_seat, line, *_a, receipt=None, **_k):
                    if not queued.get("text"):
                        queued["text"] = line
                        receipt(dict(queued))
                        return False
                    heard.append(line)
                    return True

                def brought(*a, **k):
                    got = ensure(*a, **k)
                    self.rows = [self.live()]
                    config.update_session(SEAT, conversation=conversation)
                    return got

                self.rows, self.reopened = [self.live()], []
                config.update_session(SEAT, conversation="thread-seat")
                watch.seat_write(SEAT, wait={"kind": "run", "on": name, "at": 9100})
                self.ended(name, owner=SEAT, state="fail", verdict="FAIL")
                with patch.object(orch, "ensure", side_effect=brought), \
                        patch.object(watch, "type_at_prompt", side_effect=send), \
                        patch.object(watch, "untyped", return_value=("queued", False)), \
                        patch.object(harness.Harness, "result_seen", return_value=None):
                    self._tick(back)            # live seat queues the direct offer
                    self.assertEqual((heard, queued["text"][:len(f"run {name} ")]),
                                     ([], f"run {name} "))
                    self.rows = []              # seat dies before a turn takes it
                    config.update_session(SEAT, exited_since=9995)
                    self._tick(back, back, back)
                self.assertEqual(self.reopened, [(SEAT, True)])
                self.assertEqual((len(heard), self.cards), (told, []))
                if told:
                    self.assertTrue(heard[0].startswith(f"run {name} FAIL"), heard)
                    self.assertTrue(heard[0].endswith(watch.FRESH_NOTE), heard)
                    self.assertTrue(watch.seat_read(SEAT)["wait"]["told"])
                else:
                    self.assertFalse(watch.seat_read(SEAT)["wait"].get("told"))
                    with patch.object(harness.Harness, "result_seen", return_value=True):
                        self._tick(back)
                    self.assertTrue(watch.seat_read(SEAT)["wait"]["told"])

    # (f) the log lines read as specified

    def test_v5s_the_log_lines_read_as_specified(self):
        directory = self.ended("run-1", owner=SEAT)
        run.announce(run_record.read_state(directory), directory, self.logs.append)
        self.assertEqual(self.logs, [
            f"the orchestrator session {SEAT} this run was launched from is gone; reopening it",
            f"reopened {SEAT} and asked it to continue run-1"])
        self.logs.clear()
        self.going("run-2")
        self.rows = [self.exited()]
        watch.revive_seats(self.cfg, self.logs.append)
        self.assertEqual(self.logs, [f"reopened {SEAT} and asked it to continue run-2"])
        self.logs.clear()
        self.back = config.Error("cannot resume the session seat: no pane")
        failed = self.ended("run-3", owner=SEAT)
        run.announce(run_record.read_state(failed), failed, self.logs.append)
        self.assertEqual(self.logs, [
            f"the orchestrator session {SEAT} this run was launched from is gone; reopening it",
            f"run run-3 waits for the {SEAT} seat (it could not be reopened: cannot resume the "
            "session seat: no pane)"])

    # the real `ensure(saved=True)`: the seat's own conversation, in its own pane, no attach

    def test_v5s_ensure_saved_brings_back_the_seats_own_conversation_and_never_attaches(self):
        launched = []
        self.stack.enter_context(patch.object(orch, "attach",
                                              side_effect=AssertionError("attached")))
        self.stack.enter_context(patch.object(orch, "launch",
                                              side_effect=lambda *args, **_kw: launched.append(args)))
        self.stack.enter_context(patch.object(
            orch, "command", side_effect=lambda cfg, model, conversation=None, fresh=False,
            account=None, **_kw: [
                model, "--session-id" if fresh else "--resume", conversation]))
        # tmux lost the seat: the record brings it back, fresh until its harness has opened
        # the conversation it was given, and then on that conversation
        self.assertEqual(REAL_ENSURE(self.cfg, SEAT, self.logs.append, saved=True), "fresh")
        self.assertEqual(launched[-1][:2], (SEAT, "fable"))
        self.assertEqual(launched[-1][3], ["fable", "--session-id", "thread-seat"])
        self.assertIsNone(launched[-1][5])
        slug = re.sub(r"[^A-Za-z0-9]", "-", str(self.root))
        transcript = self.root / ".claude" / "projects" / slug / "thread-seat.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text("{}\n")
        self.assertEqual(REAL_ENSURE(self.cfg, SEAT, self.logs.append, saved=True), "resumed")
        self.assertEqual(launched[-1][3], ["fable", "--resume", "thread-seat"])
        self.assertIn(f"orch: resuming {SEAT} on fable in {self.root} (conversation thread-seat)",
                      self.logs)
        # tmux still holds the exited pane: respawned in it
        self.rows = [self.exited()]
        self.assertEqual(REAL_ENSURE(self.cfg, SEAT, self.logs.append, saved=True), "resumed")
        self.assertEqual(launched[-1][5], self.rows[0])
        # live: nothing to bring back
        self.rows = [self.live()]
        self.assertFalse(REAL_ENSURE(self.cfg, SEAT, self.logs.append, saved=True))
        self.assertEqual(len(launched), 3)
        # neither a pane nor a record: an error, never a fresh seat by that name
        self.rows = []
        config.session_path(SEAT).unlink()
        with self.assertRaises(config.Error):
            REAL_ENSURE(self.cfg, SEAT, self.logs.append, saved=True)
        self.assertEqual(len(launched), 3)


if __name__ == "__main__":
    unittest.main()
