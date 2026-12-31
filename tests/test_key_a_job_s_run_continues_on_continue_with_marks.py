"""A job's run parked out of usage continues on its seat's continue-with marks, and goes back.

The owner, 1 Dec 2026: "I want the following main models, but if out of usage, then continue
with the following model/s"; 3 Dec 2026: "when the main model comes back, then the system should
switch automatically back from the fallback model".  An in-order job of seat fix-api, whose worker
acme-one continues with acme-two: acme-one refuses its first task's turn, so the run parks, and
the job resumes it on acme-two, whose next turn refuses too.  With neither able to run the task
waits, its run kept; once acme-one has room again the job resumes the run there, where it passes,
and the job goes on.  Black-box, staged as
tests/test_key_a_run_continues_with_its_continue_with_marks.py stages its runs, acme-one's
refusal marked and lifted as tests/test_key_a_refilled_login_is_used_again.py marks and lifts it.
"""

import json
import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter, taskfile
from fixtures.akbin import Home
from fixtures.gitrig import Rig
from test_key_a_refilled_login_is_used_again import DAYS_AWAY, feed
from test_key_a_job_s_task_continues_on_its_continue_with_marks import job
from test_key_exhausted_resume import OFFLINE, SPENT, WEEK, record, workspaces

SEAT = {"orchestrator": "acme-one", "workers": ["acme-one"], "reviewers": ["acme-one", "acme-two"],
        "continue_with": {"workers": ["acme-two"]}}
# each task serves a plan line of its own; the second's holds once the first merged, so the job
# ends on its not-needed hand-in
CHECKS = ("test -f retry.txt", "test -s retry.txt")


class AJobsRunContinuesOnContinueWithMarks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = home = Home()
        cls.addClassCleanup(home.close)
        home.env.update(OFFLINE)
        cls.rig = Rig(home, "widgets")
        akconfig.write(home, {"acme-one": "claude", "acme-two": "codex"},
                       providers={"anthropic": {"mode": "subscription"}})
        resets = int(time.time()) + DAYS_AWAY
        # acme-one's refusal shows on its meter, so a reading that fell lifts it; acme-two's
        # names a moment a day off, which no reading lifts
        shown = json.dumps({"type": "rate_limit_event", "rate_limit_info": {
            "status": "rejected", "unifiedWindows": {
                "seven_day": {"utilization": 1.0, "resetsAt": resets}}}}) + "\n"
        cls.fakes = fakeadapter.install(
            home, claude=[{"events": shown, "final": f"You've hit your limit · resets "
                                                     f"{{in {DAYS_AWAY}}}", "exit": 1},
                          "work", "pass", "not-needed", "pass"],
            codex={"final": f"{SPENT} Try again at {{in 86400}}.", "exit": 1})
        feed(home, cls.fakes["claude"], 98, resets)
        cls.fakes["codex"].answer("usage", json.dumps({"meters": [
            {"name": "weekly", "used": 10, "resets_at": resets, "window_secs": WEEK}],
            "error": None}))
        running = job(cls, SEAT, CHECKS)
        running.waiting(0)
        running.retry()
        cls.second = running.waiting(0)
        cls.directory = taskfile.only_run(home)
        cls.on_two = record(cls.directory)
        # a look that finds neither able to run paces the next one again
        running.retry()
        cls.waiting, cls.kept = running.waiting(0), record(cls.directory)

        feed(home, cls.fakes["claude"], 76, resets)
        cls.lifted = home.ak("usage")
        running.retry()
        cls.done = running.result()
        cls.after = record(cls.directory)

    def test_parked_on_acme_one_the_job_resumes_it_on_acme_two(self):
        self.assertEqual(self.second["exhausted_waits"], 2)
        state, worktree = self.on_two, self.on_two["worktree"]
        self.assertEqual((state["state"], state["executor"], state["workers"]),
                         ("exhausted", "acme-two", ["acme-two"]))
        self.assertEqual(state["continued"], {"workers": ["acme-one"]})
        self.assertEqual(workspaces(self.fakes["codex"]), [worktree])
        self.assertIn("workers continue with acme-two: none of acme-one can run now",
                      (self.directory / "log.txt").read_text())

    def test_with_neither_able_to_run_the_task_waits_its_run_kept(self):
        self.assertEqual((self.waiting["state"], self.waiting["run_id"]),
                         ("queued", self.directory.name))
        self.assertTrue(self.waiting["budget_wait"])
        self.assertEqual(self.kept, self.on_two)

    def test_once_acme_one_has_room_again_the_job_resumes_it_there(self):
        self.assertEqual(self.lifted.code, 0, self.lifted.out + self.lifted.err)
        self.assertEqual(self.done.code, 0, self.done.out + self.done.err)
        state = self.after
        self.assertEqual((state["state"], state["merged"], state["executor"], state["workers"]),
                         ("pass", True, "acme-one", ["acme-one"]))
        self.assertFalse(state["continued"])
        self.assertEqual(workspaces(self.fakes["claude"])[:2], [state["worktree"]] * 2)
        self.assertEqual(len(workspaces(self.fakes["codex"])), 1)
        self.assertIn("workers go back to acme-one: one of them can run again",
                      (self.directory / "log.txt").read_text())


if __name__ == "__main__":
    unittest.main()
