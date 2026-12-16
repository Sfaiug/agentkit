"""A queued result waiting for delivery at a quiet prompt leaves an idle seat idle.

When the main turn has stopped and no work is running, a completed wait or ended run waiting to be
typed into a quiet prompt is neither `working` nor `needs you`: it reuses `idle` with a short
reason naming what is waiting for delivery, keeping the Oct 19 safeguard against paging the owner
while leaving real work, active revives, retries, live waits and unanswered questions unchanged.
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
from agentkit import config, menu, notify, orch, plan, record, statusbar, watch, worker  # noqa: E402

NOW = 1_800_000_000
SEAT, OTHER = "acme-api", "fix-api"
THEIRS = "20260101-0900-schema"
OURS = "20260101-0915-parser"
OWED = "- [ ] the parser reads both schemas · check: `false` · acme · written 2026-10-14 09:00\n"
QUIET = (REPO / "tests/fixtures/codex-suggestion-pane.txt").read_text()
DRAFT = (REPO / "tests/fixtures/codex-draft-pane.txt").read_text()
ASKING = (REPO / "tests/fixtures/codex-question-up-pane.txt").read_text()
STALL = (REPO / "tests/fixtures/codex-stall-pane.txt").read_text()
ENDED = f"run {THEIRS} ended PASS, merged; your wait is over. Decide the next step."


class WaitingToDeliverIsIdle(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {
            "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "AK_RUN_ROLE": "orchestrator",
            notify.SINK_ENV: "dry-run", "AGENTKIT_DISCORD_WEBHOOK": "",
            config.SESSION_ENV: SEAT}))
        (config.CODE / "acme" / ".git").mkdir(parents=True)
        self.repo = str(config.CODE / "acme")
        self.seat = {"name": SEAT, "repo": self.repo, "path": self.repo, "created": NOW - 86400,
                     "attached": False, "exited": False, "legacy": False, "resumable": False}
        config.save_session(self.cfg, SEAT, "astra", ["astra"],
                            {"repo": self.repo, "cwd": self.repo, "created": NOW - 86400})
        config.plan_path(SEAT).write_text(OWED)
        self.pane = QUIET
        self.posts, self.bar_writes = [], []
        listed = lambda *_a, **_k: [self.seat]
        self.stack.enter_context(patch.object(orch, "sessions", side_effect=listed))
        self.stack.enter_context(patch.object(orch, "listing", side_effect=listed))
        self.stack.enter_context(patch.object(orch, "tmux_out", return_value=(0, "")))
        self.stack.enter_context(patch.object(orch, "tmux_options",
                                              side_effect=lambda lists, *_a, **_k: self.bar_writes.append(lists)))
        self.stack.enter_context(patch.object(statusbar, "sessions",
                                              return_value=[("$1", SEAT, "1", "", "")]))
        self.stack.enter_context(patch.object(statusbar, "seats", return_value=[("$1", SEAT, "idle")]))
        self.stack.enter_context(patch.object(watch, "pane_text", side_effect=lambda *_a, **_k: self.pane))
        self.stack.enter_context(patch.object(worker, "auth_ok",
                                              side_effect=lambda h, seat=False: (True, h)))
        self.stack.enter_context(patch.object(notify, "terminal_notice"))
        self.stack.enter_context(patch.object(notify, "post", side_effect=self._post))

    def _post(self, payload, _files, _message, receipt):
        self.posts.append(payload["content"])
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
            watch.wait_over(self.cfg, logs.append)
        return sent, logs

    def test_idle_codex_prompt_with_open_plan_and_blocked_result(self):
        # Reproduced shape: Codex Stop, open plan, completed wait not yet delivered.
        self.hook("Stop")
        watch.seat_write(SEAT, wait={"on": THEIRS, "kind": "run", "at": NOW - 3600,
                                     "over": f"run {THEIRS} ended PASS, merged"})
        found = self.look_and_state()
        self.assertEqual((found["word"], found["reason"]),
                         ("idle", f"waiting to deliver end of wait on {THEIRS}"))
        # Shared across menu, status bar, `ak orch why`, and notices (no paging, no Done).
        self.bar_writes.clear()
        info = menu.v5o_seat_info(self.cfg, 1, self.seat, menu.run_records(), {}, {}, NOW)
        self.assertEqual(info["word"], "idle")
        self.assertIn("idle", "\n".join(orch.explain(self.seat, self.cfg)))
        top = [text for lists in self.bar_writes for _, opts in lists
               for _, opt, text in opts if opt == statusbar.TOP]
        self.assertTrue(top and "idle" in top[-1] and "working" not in top[-1], top)
        self.assertEqual(notify.transition(SEAT, now=NOW + 120, seat=self.seat, wait=0), 0)
        self.assertEqual(self.posts, [])
        # Pending wait stays intact, plan stays open, and sweep does not drop the live seat.
        wait = watch.seat_read(SEAT)["wait"]
        self.assertTrue(wait["over"] and not wait.get("told"))
        self.assertIsNone(plan.finished(SEAT))
        self.assertEqual(len(plan.open_lines(SEAT)), 1)
        with patch.object(orch, "sweep_finished"):
            orch.sweep(lambda _: None)
        self.assertIn(SEAT, config.session_records())
        # Same for an ended run waiting on hand-back.
        watch.seat_write(SEAT, wait=None)
        run_dir = self.run_rec(OURS, SEAT, handback_pending=True)
        found = self.look_and_state()
        self.assertEqual((found["word"], found["reason"]),
                         ("idle", f"waiting to deliver run {OURS} result"))
        self.assertTrue(record.read_state(run_dir).get("handback_pending"))
        self.assertFalse(record.read_state(run_dir).get("handed_back"))

    def test_real_draft_protects_composer_and_stays_idle_without_paging(self):
        self.run_rec(THEIRS, OTHER)
        self.hook("Stop")
        watch.seat_write(SEAT, wait={"on": THEIRS, "kind": "run", "at": NOW - 3600})
        self.pane = DRAFT
        sent, _ = self.wait_tick()
        self.assertEqual(sent, [])
        wait = watch.seat_read(SEAT)["wait"]
        self.assertEqual(wait["over"], f"run {THEIRS} ended PASS, merged")
        self.assertNotIn("told", wait)
        found = self.look_and_state()
        self.assertEqual((found["word"], found["reason"], found.get("unsent")),
                         ("idle", f"waiting to deliver end of wait on {THEIRS}",
                          "Fix the login redirect"))
        self.assertEqual(notify.transition(SEAT, now=NOW + 120, seat=self.seat, wait=0), 0)
        self.assertEqual(self.posts, [])

    def test_active_work_revive_retry_and_live_wait_stay_working(self):
        self.hook("Stop")
        watch.seat_write(SEAT, wait={"on": THEIRS, "kind": "run", "at": NOW - 3600,
                                     "over": f"run {THEIRS} ended PASS, merged"})
        # Active revive (`owed_lines`) stays working.
        watch.owe_line(SEAT, None, {"line": ENDED})
        self.assertEqual(self.look_and_state()["word"], "working")
        watch.seat_write(SEAT, owed_lines=None)
        # Active retry on a screen stall stays working.
        self.pane = STALL
        stalled = self.look_and_state()
        self.assertEqual(stalled["word"], "working")
        self.assertTrue(stalled["reason"].startswith("retrying: "), stalled)
        self.pane = QUIET
        # Actual main turn in flight stays working even with queued result.
        self.hook("UserPromptSubmit", at=NOW - 10)
        self.assertEqual(self.look_and_state()["word"], "working")
        # Active run stays working even after Stop.
        self.hook("Stop", at=NOW - 5)
        self.run_rec(OURS, SEAT, state="running", verdict=None, merged=False, finished_at=None)
        self.assertEqual(self.look_and_state()["word"], "working")
        # Live wait (not yet over) stays working.
        self.run_rec(OURS, SEAT, handed_back=NOW - 1)
        watch.seat_write(SEAT, wait={"on": THEIRS, "kind": "run", "at": NOW - 3600})
        live_wait = self.look_and_state()
        self.assertEqual((live_wait["word"], live_wait["reason"]),
                         ("working", f"waiting on {THEIRS}"))

    def test_outstanding_question_keeps_needs_you(self):
        self.hook("Stop")
        watch.seat_write(SEAT, wait={"on": THEIRS, "kind": "run", "at": NOW - 3600,
                                     "over": f"run {THEIRS} ended PASS, merged"})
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
        self.assertEqual(self.wait_tick()[0], [])
        self.assertEqual(self.look_and_state()["word"], "idle")
        # Once the draft clears, the next tick delivers the queued wait result once.
        self.pane = QUIET
        self.assertEqual(self.wait_tick()[0], [ENDED])
        self.assertTrue(watch.seat_read(SEAT)["wait"].get("told"))
        self.assertEqual(self.wait_tick()[0], [])
        # Starting the turn reads working; stopping again with work open falls back to open-work rules.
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


if __name__ == "__main__":
    unittest.main()
