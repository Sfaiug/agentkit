"""An `exhausted` run keeps its seat working only while the tick can resume it by itself.

A quota run waits on a window and a run off a dead reviewer waits on a reviewer: those two
`watch.resume_exhausted` brings back, by the one test `transitions.exhausted_wait` holds, so they
are going.  Any other `exhausted` run -- rounds spent, a stopped tool, no verdict -- waits
on nobody: it is not going, its seat reads `needs you` with the run's hand-back, and it
counts as needing him, never as running.  Offline: a fake seat, fake run receipts, the real ladder.
"""

import json
import os
import unittest
from unittest.mock import patch

from fixtures.sandbox import Sandbox
from agentkit import config, handback, menu, orch, run, status, transitions, watch, worker
from agentkit import record

NOW = 1_800_000_000
NO_VERDICT = "reviewer astra gave no verdict twice and no eligible reviewer is left"


class ExhaustedNotGoing(Sandbox):
    def setUp(self):
        super().setUp()
        self.stack.enter_context(patch.dict(os.environ, {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}))
        (config.CODE / "acme" / ".git").mkdir(parents=True)
        self.repo = str(config.CODE / "acme")
        self.seat = {"name": "acme", "repo": self.repo, "path": self.repo,
                     "created": NOW - 5 * 86400, "attached": False, "exited": False,
                     "legacy": False, "resumable": False}
        config.save_session(self.cfg, "acme", "fable", ["opus"],
                            {"repo": self.repo, "cwd": self.repo})
        self.stack.enter_context(patch.object(orch, "sessions", return_value=[self.seat]))
        self.stack.enter_context(patch.object(orch, "listing", return_value=[self.seat]))
        self.stack.enter_context(patch.object(orch, "tmux_out", return_value=(0, "")))
        self.stack.enter_context(patch.object(watch, "seat_model",
                                              return_value=("claude", "anthropic")))
        self.stack.enter_context(patch.object(watch, "pane_text", return_value="$ "))
        # the harness's `auth` verb, stubbed: no real adapter is asked about a real token
        self.stack.enter_context(patch.object(
            worker, "auth_ok", side_effect=lambda h, seat=False: (True, f"{h}: stub")))

    def receipt(self, name, **extra):
        """One `exhausted` run of this seat's, stopped ten minutes ago."""
        directory = config.RUNS / name
        directory.mkdir(parents=True, exist_ok=True)
        state = {"run_id": name, "title": f"Task {name}", "state": "exhausted", "verdict": None,
                 "launched_session": "acme", "reported": False, "repo": self.repo,
                 "executor": "opus", "reviewer": "astra", "rounds": 3, "round_summaries": [],
                 "finished_at": NOW - 600, "started_at": NOW - 3600, **extra}
        record.save_state(directory, state)
        return directory, state

    def decide(self):
        harness, live = watch.look_at(self.seat, cfg=self.cfg)
        return watch.session_state("acme", NOW, session=self.seat, cfg=self.cfg,
                                   live=live, harness=harness)

    def test_a_quota_dry_run_keeps_its_seat_working(self):
        _, state = self.receipt("20260101-0900-window", quota_dry=True,
                                error="every provider is out of budget", title="Parked on a window")
        self.assertEqual(transitions.exhausted_wait(state), "window")
        self.assertTrue(transitions.going(state))
        self.assertEqual(menu.run_state_word(state), "out of usage")
        found = self.decide()
        self.assertEqual((found["word"], found["reason"], found["since"]),
                         ("working", "1 running · Parked on a window", NOW - 3600))

    def test_b_run_off_a_dead_reviewer_keeps_its_seat_working(self):
        directory, state = self.receipt("20260101-0900-reviewer", title="Waiting for a reviewer",
                                        error="reviewer astra died on API/transport errors")
        self.assertEqual(transitions.exhausted_wait(state), "reviewer")
        self.assertTrue(transitions.going(state))
        self.assertEqual(status.parked_line(state, directory.name, now=NOW),
                         "exhausted · resumes when a reviewer is eligible")
        found = self.decide()
        self.assertEqual((found["word"], found["reason"]),
                         ("working", "1 running · Waiting for a reviewer"))

    def test_c_unanswered_landing_review_is_not_going_and_its_seat_needs_him(self):
        directory, state = self.receipt(
            "20260101-0900-unanswered", error=NO_VERDICT, handed_back=NOW - 590,
            recovery_notified="orchestrator",
            review_pending={"round": 3, "record": False,
                            "summary": "Re-review after the merge of origin/main"})
        self.assertEqual(transitions.exhausted_wait(state), "")
        self.assertFalse(transitions.going(state))
        self.assertEqual(menu.run_state_word(state), "needs you")
        found = self.decide()
        self.assertEqual(found["word"], "needs you")
        self.assertEqual(found["reason"], f"run {directory.name} parked: {NO_VERDICT}")
        self.assertEqual(found["since"], NOW - 600)
        # ... above the seat's own last word, which would otherwise call it recovering,
        # and past its own age: nothing else will ever move it, so it stays his
        config.plan_path("acme").write_text("- [x] Shipped it\n")
        record.save_state(directory, {**state, "finished_at": NOW - 8 * 86400})
        found = self.decide()
        self.assertEqual((found["word"], found["reason"]),
                         ("needs you", f"run {directory.name} parked: {NO_VERDICT}"))
        # ... and past a relaunch of the same task that has not merged: only a merged
        # replacement ends the question, and `ak run status` reads the same word
        relaunch, _ = self.receipt("20260101-1200-relaunch", state="pass", verdict="PASS",
                                   title=state["title"], finished_at=NOW - 60)
        found = self.decide()
        self.assertEqual((found["word"], found["reason"]),
                         ("needs you", f"run {directory.name} parked: {NO_VERDICT}"))
        index = transitions.supersession_index(state for _, state in menu.run_records())
        reread = record.read_state(directory)
        self.assertFalse(run.settled(reread, index))
        self.assertEqual(status.status_state_word(reread, index), "needs you")
        # `ak run stop` is still a way out: stopped, the seat's own word stands
        record.save_state(directory, {**reread, "state": "stopped",
                                   "error": "stopped by the user"})
        self.assertEqual(self.decide()["word"], "done")
        # past the stop guard on purpose: the fixture goes back to parked
        (directory / "run.json").write_text(json.dumps(reread))
        # ... but once that relaunch merges, the parked run is settled: the seat's own
        # word stands, and the status row reads done
        record.save_state(relaunch, {**record.read_state(relaunch), "merged": True})
        self.assertEqual(self.decide()["word"], "done")
        index = transitions.supersession_index(state for _, state in menu.run_records())
        reread = record.read_state(directory)
        self.assertTrue(transitions.is_superseded(reread, None, index))
        self.assertTrue(run.settled(reread, index))
        self.assertEqual(status.status_state_word(reread, index), "done")

    def test_d_such_a_run_is_in_no_running_tally(self):
        self.receipt("20260101-0900-unanswered", error=NO_VERDICT, handed_back=NOW - 590,
                     recovery_notified="orchestrator")
        self.receipt("20260101-1000-window", quota_dry=True, title="Parked on a window")
        tallies = handback.seat_tallies((state for _, state in menu.run_records()), now=NOW)
        self.assertEqual(tallies["acme"][:2], (1, 1))
        self.assertEqual(menu.tally(tallies["acme"]), "1 running · 1 needs you")
        self.assertEqual(self.decide()["reason"], "1 running · Parked on a window")


if __name__ == "__main__":
    unittest.main()
