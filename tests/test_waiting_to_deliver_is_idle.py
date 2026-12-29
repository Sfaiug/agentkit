"""A queued result waiting for delivery at a quiet prompt leaves an idle seat idle.

When the main turn has stopped and no work is running, a wait, run or job result waiting to be
typed into a quiet prompt is neither `working` nor `needs you`: it reuses `idle` with a reason
naming what waits for `ak orch why` and a short wording on its own bar, keeping the Oct 19 safeguard
against paging the owner while leaving real work, active revives, retries, live waits and
unanswered questions unchanged.
Offline: temporary HOME, real records and Codex fixtures, faked tmux.
"""

import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.sandbox import REPO, Sandbox  # noqa: E402
from agentkit import config, job, menu, notify, orch, plan, record, statusbar, watch, worker  # noqa: E402

def fixture(name):
    return (REPO / f"tests/fixtures/codex-{name}-pane.txt").read_text()


NOW = 1_800_000_000
SEAT, OTHER, THEIRS, OURS = "acme-api", "fix-api", "20260101-0900-schema", "20260101-0915-parser"
OWED = "- [ ] the parser reads both schemas · check: `false` · acme · written 2026-10-14 09:00\n"
QUIET, DRAFT, ASKING, STALL = map(fixture, ("suggestion", "draft", "question-up", "stall"))
ENDED = f"run {THEIRS} ended PASS, merged; your wait is over. Decide the next step."
OVER = f"run {THEIRS} ended PASS, merged"
OVER_SAID, RESULT_SAID = ("its wait is over: it hears so once the chat is free",
                          "a result waits until the chat is free")


class WaitingToDeliverIsIdle(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {
            "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "AK_RUN_ROLE": "orchestrator",
            notify.SINK_ENV: "dry-run", "AGENTKIT_DISCORD_WEBHOOK": "", config.SESSION_ENV: SEAT}))
        (config.CODE / "acme" / ".git").mkdir(parents=True)
        self.repo = str(config.CODE / "acme")
        self.seat = {"name": SEAT, "repo": self.repo, "path": self.repo, "created": NOW - 86400,
                     "attached": False, "exited": False, "legacy": False, "resumable": False}
        config.save_session(self.cfg, SEAT, "astra", ["astra"],
                            {"repo": self.repo, "cwd": self.repo, "created": NOW - 86400})
        config.plan_path(SEAT).write_text(OWED)
        self.pane, self.posts, self.bar_writes = QUIET, [], []
        listed = lambda *_a, **_k: [self.seat]
        for mod, attr, kw in (
                (orch, "sessions", {"side_effect": listed}), (orch, "listing", {"side_effect": listed}),
                (orch, "tmux_out", {"return_value": (0, "")}),
                (orch, "tmux_options", {"side_effect": lambda lists, *_a, **_k: self.bar_writes.append(lists)}),
                (statusbar, "sessions", {"return_value": [("$1", SEAT, "1", "", "")]}),
                (statusbar, "seats", {"return_value": [("$1", SEAT, "idle")]}),
                (watch, "pane_text", {"side_effect": lambda *_a, **_k: self.pane}),
                (worker, "auth_ok", {"side_effect": lambda h, seat=False: (True, h)}),
                (notify, "terminal_notice", {}), (notify, "post", {"side_effect": self._post})):
            self.stack.enter_context(patch.object(mod, attr, **kw))

    def _post(self, _payload, _files, message, receipt):
        self.posts.append(message)
        receipt.update(status="delivered", message_id=str(len(self.posts)), webhook="sink")
        return 0

    def hook(self, event, at=NOW - 600):
        config.hook_facts_path(SEAT).write_text(json.dumps(
            {"session": SEAT, "event": event, "kind": "", "text": "", "at": at}))

    def run_rec(self, run_id, owner, **extra):
        directory = config.RUNS / run_id
        directory.mkdir(parents=True, exist_ok=True)
        record.save_state(directory, {
            "run_id": run_id, "title": f"Task {run_id}", "state": "pass", "verdict": "PASS",
            "merged": True, "launched_session": owner, "repo": self.repo,
            "started_at": NOW - 3600, "finished_at": NOW - 1200, **extra})
        return directory

    def look_and_state(self, now=NOW):
        harness, live = watch.look_at(self.seat, cfg=self.cfg)
        return watch.session_state(SEAT, now=now, session=self.seat, cfg=self.cfg,
                                   records=menu.run_records(), live=live, harness=harness,
                                   auth_out={}, gh_out={}, token_out=None, stalls={})

    def wait_tick(self):
        sent, logs = [], []

        def tmux(*args, **_kw):
            if args[0] == "send-keys" and "-l" in args:
                sent.append(args[-1])
                self.pane = QUIET.replace("\x1b[2mAsk Codex to do anything\x1b[0m", args[-1])
            elif args[0] == "send-keys":
                self.pane = QUIET
            return 0, ""

        with patch.object(orch, "tmux_out", side_effect=tmux), \
                patch.object(watch.time, "sleep", lambda _s: None):
            job.deliver_job_handbacks(logs.append)
            watch.wait_over(self.cfg, logs.append)
        return sent, logs

    def test_idle_codex_prompt_with_open_plan_and_blocked_result(self):
        self.hook("Stop")
        watch.seat_write(SEAT, wait={"on": THEIRS, "kind": "run", "at": NOW - 3600, "over": OVER})
        found = self.look_and_state()
        self.assertEqual((found["word"], found["reason"]),
                         ("idle", f"waiting to deliver end of wait on {THEIRS}"))
        self.bar_writes.clear()
        self.assertEqual(menu.v5o_seat_info(self.cfg, 1, self.seat, menu.run_records(), {}, {}, NOW)["word"], "idle")
        explained = "\n".join(orch.explain(self.seat, self.cfg))
        self.assertIn("idle", explained)
        self.assertIn(f"waiting to deliver end of wait on {THEIRS}", explained)
        top = [t for lists in self.bar_writes for _, opts in lists for _, o, t in opts if o == statusbar.TOP]
        self.assertTrue(top and "idle" in top[-1] and "working" not in top[-1], top)
        under = [t for lists in self.bar_writes for _, opts in lists for _, o, t in opts if o == statusbar.WHY]
        self.assertIn(OVER_SAID, under[-1])
        self.assertNotIn(THEIRS, under[-1])
        self.assertEqual(notify.transition(SEAT, now=NOW + 120, seat=self.seat, wait=0), 0)
        self.assertEqual(self.posts, [])
        wait = watch.seat_read(SEAT)["wait"]
        self.assertTrue(wait["over"] and not wait.get("told"))
        self.assertIsNone(plan.finished(SEAT))
        self.assertEqual(len(plan.open_lines(SEAT)), 1)
        with patch.object(orch, "sweep_finished"):
            orch.sweep(lambda _: None)
        self.assertIn(SEAT, config.session_records())
        watch.seat_write(SEAT, wait=None)
        run_dir = self.run_rec(OURS, SEAT, handback_pending=True)
        found = self.look_and_state()
        self.assertEqual((found["word"], found["reason"]),
                         ("idle", f"waiting to deliver run {OURS} result"))
        self.bar_writes.clear()
        self.assertIn(f"waiting to deliver run {OURS} result",
                      "\n".join(orch.explain(self.seat, self.cfg)))
        under = [t for lists in self.bar_writes for _, opts in lists for _, o, t in opts if o == statusbar.WHY]
        self.assertIn(RESULT_SAID, under[-1])
        self.assertNotIn(OURS, under[-1])
        self.assertTrue(record.read_state(run_dir).get("handback_pending") and not record.read_state(run_dir).get("handed_back"))

    def test_real_draft_protects_composer_and_stays_idle_without_paging(self):
        self.run_rec(THEIRS, OTHER)
        self.hook("Stop")
        watch.seat_write(SEAT, wait={"on": THEIRS, "kind": "run", "at": NOW - 3600})
        self.pane = DRAFT
        self.assertEqual(self.wait_tick()[0], [])
        wait = watch.seat_read(SEAT)["wait"]
        self.assertEqual((wait["over"], "told" in wait), (OVER, False))
        found = self.look_and_state()
        self.assertEqual((found["word"], found["reason"], found.get("unsent")),
                         ("idle", f"waiting to deliver end of wait on {THEIRS}",
                          "Fix the login redirect"))
        self.assertEqual(notify.transition(SEAT, now=NOW + 120, seat=self.seat, wait=0), 0)
        self.assertEqual(self.posts, [])
        waits = [(watch.seat_write(SEAT, wait={"kind": "pr", "on": f"https://github.com/acme/api/pull/{n}",
                                               "at": NOW - 600, "over": "merged"}),
                  orch.explain(self.seat, self.cfg)[1])[1] for n in ("7", "8")]
        self.assertEqual(waits, [
            "  reason:    waiting to deliver end of wait on https://github.com/acme/api/pull/7",
            "  reason:    waiting to deliver end of wait on https://github.com/acme/api/pull/8"])

    def test_job_result_behind_a_draft_keeps_its_seat_idle_until_delivery(self):
        self.pane = DRAFT
        directory = config.JOBS / "job-acme"
        directory.mkdir()
        job.run_job_loop({}, directory, {"job_id": directory.name, "seat": SEAT,
                                         "opts": {"--in-order": True},
                                         "tasks": [{"name": "a.md", "state": "merged",
                                                    "after": [], "verdict_line": "a.md: PASS"}]})
        line = job.read_job(directory)["handback_pending"]
        self.assertIsNone(watch.news_owed(OTHER, []))
        found = self.look_and_state()
        self.assertEqual((found["word"], found["reason"], found.get("unsent")),
                         ("idle", "waiting to deliver job job-acme result",
                          "Fix the login redirect"))
        self.bar_writes.clear()
        self.assertEqual(orch.explain(self.seat, self.cfg)[1],
                         "  reason:    waiting to deliver job job-acme result")
        under = [t for lists in self.bar_writes for _, opts in lists for _, o, t in opts if o == statusbar.WHY]
        self.assertIn(RESULT_SAID, under[-1])
        self.assertNotIn("job-acme", under[-1])
        self.assertEqual(notify.transition(SEAT, now=NOW, seat=self.seat, wait=0), 0)
        self.assertEqual(self.posts, [])
        self.pane = QUIET
        self.assertEqual(self.wait_tick()[0], [line])
        self.assertIsNone(watch.news_owed(SEAT, []))

    def test_unreadable_job_does_not_hide_the_next_seats_question(self):
        broken = config.JOBS / "old-job"
        broken.mkdir()
        job.receipt_path(broken).write_text('{"tasks":' + "[" * 10000 + "null" + "]" * 10000 + "}")
        watch.seat_write(OTHER, state="at_prompt", authority="screen", began=9000)
        watch.seat_write(SEAT, state="asking", authority="screen", began=9000,
                         evidence="Allow this command?")
        with patch.object(orch, "listing", return_value=[{"name": OTHER}, self.seat]):
            notify.tick_cards()
        self.assertEqual(self.posts, [f"Needs you · {SEAT}: Allow this command?"])

    def test_active_work_revive_retry_and_live_wait_stay_working(self):
        self.hook("Stop")
        watch.seat_write(SEAT, wait={"on": THEIRS, "kind": "run", "at": NOW - 3600, "over": OVER})
        watch.owe_line(SEAT, None, {"line": ENDED})
        self.assertEqual(self.look_and_state()["word"], "working")
        watch.seat_write(SEAT, owed_lines=None)
        self.pane = STALL
        stalled = self.look_and_state()
        self.assertEqual((stalled["word"], stalled["reason"].startswith("retrying: ")), ("working", True))
        self.pane = QUIET
        self.hook("UserPromptSubmit", at=NOW - 10)
        self.assertEqual(self.look_and_state()["word"], "working")
        self.hook("Stop", at=NOW - 5)
        self.run_rec(OURS, SEAT, state="running", verdict=None, merged=False, finished_at=None)
        self.assertEqual(self.look_and_state()["word"], "working")
        self.run_rec(OURS, SEAT, handed_back=NOW - 1)
        watch.seat_write(SEAT, wait={"on": THEIRS, "kind": "run", "at": NOW - 3600})
        live_wait = self.look_and_state()
        self.assertEqual((live_wait["word"], live_wait["reason"]), ("working", f"waiting on {THEIRS}"))

    def test_outstanding_question_keeps_needs_you(self):
        self.hook("Stop")
        watch.seat_write(SEAT, wait={"on": THEIRS, "kind": "run", "at": NOW - 3600, "over": OVER})
        self.pane = ASKING
        asking = self.look_and_state()
        self.assertEqual((asking["word"], asking.get("question")), ("needs you", True))
        self.pane = QUIET
        with notify.session_lock(SEAT):
            notify._said(SEAT, "needs", "Which schema should win?", at=NOW - 30)
        asked = self.look_and_state()
        self.assertEqual((asked["word"], asked["reason"], asked.get("question")),
                         ("needs you", "Which schema should win?", True))

    def test_later_delivery_succeeds_once_composer_clears(self):
        self.run_rec(THEIRS, OTHER)
        self.hook("Stop")
        watch.seat_write(SEAT, wait={"on": THEIRS, "kind": "run", "at": NOW - 3600})
        self.pane = DRAFT
        self.assertEqual((self.wait_tick()[0], self.look_and_state()["word"]), ([], "idle"))
        self.pane = QUIET
        self.assertEqual(self.wait_tick()[0], [ENDED])
        self.assertTrue(watch.seat_read(SEAT)["wait"].get("told"))
        self.assertEqual(self.wait_tick()[0], [])
        self.hook("UserPromptSubmit", at=NOW + 10)
        self.assertEqual(self.look_and_state(now=NOW + 15)["word"], "working")
        self.hook("Stop", at=NOW + 30)
        nudging = self.look_and_state(now=NOW + 35)
        self.assertEqual((nudging["word"], nudging["reason"]),
                         ("working", "going back to its open work: the parser reads both schemas"))
        marks = watch.seat_read(SEAT)
        watch.seat_write(SEAT, stop_nudged=watch.stop_episode(
            "codex", watch._stamp(marks.get("turn_began")), marks.get("stop_said")))
        stopped = self.look_and_state(now=NOW + 40)
        self.assertEqual((stopped["word"], stopped["reason"]),
                         ("needs you", "stopped with work open: the parser reads both schemas"))

    def test_wait_completing_during_read_never_flashes_needs_you_or_done(self):
        self.pane, wait = DRAFT, {"on": THEIRS, "kind": "run", "at": NOW - 3600}
        harness, live = watch.look_at(self.seat, cfg=self.cfg)
        asks = watch.owner_question
        for lines in (OWED, "- [x] the parser reads both schemas\n"):
            config.plan_path(SEAT).write_text(lines)
            watch.seat_write(SEAT, wait=wait)
            done = []
            finish = lambda *a, **kw: (done or done.append(watch.wait_mark(SEAT, wait, over=OVER)), asks(*a, **kw))[1]
            with patch.object(watch, "owner_question", side_effect=finish):
                raced = watch.session_state(SEAT, now=NOW, session=self.seat, cfg=self.cfg, records=[],
                                            live=live, harness=harness, auth_out={}, gh_out={},
                                            token_out=None, stalls={}, previous={})
            self.assertEqual(done, [True])
            self.assertIn(raced["word"], ("working", "idle"), raced)
            self.assertEqual(self.look_and_state()["word"], "idle")

    def test_retry_pending_defers_stale_needs_you_while_result_awaits_delivery(self):
        self.pane, attempts = DRAFT, []
        flaky = lambda _p, _f, m, r: (attempts.append(m), r.update(status="pending" if len(attempts) == 1 else "delivered"))
        with patch.object(notify, "post", side_effect=flaky):
            watch.look_at(self.seat, cfg=self.cfg)
            notify.transition(SEAT, now=NOW, seat=self.seat)
            with patch.object(notify.time, "time", return_value=NOW + 120):
                notify.transition(SEAT, now=NOW + 120, seat=self.seat)
            key = notify._card_key(notify._card_read(SEAT)["episode"])
            retry_at = notify._read_event(key)["next_attempt"] + 1
            self.run_rec(OURS, SEAT, started_at=retry_at, finished_at=retry_at, handback_pending=True)
            with patch.object(notify.time, "time", return_value=retry_at):
                self.assertEqual(self.look_and_state(now=retry_at)["word"], "idle")
                notify.retry_pending()
        self.assertEqual((len(attempts), notify._read_event(key)["status"]), (1, "pending"))


if __name__ == "__main__":
    unittest.main()
