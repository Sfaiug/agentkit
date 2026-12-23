"""A job's run parked out of usage goes on with the marks its seat was given while it waited.

The owner, 22 Dec 2026, of a seat whose reviewer was out for days: "make it have the same models
as the other sessions, so it can also continue".  A job of two tasks in order from a seat
reviewing with beta-one, which refuses every turn until tomorrow: its first task's run parks for
its review.  Once the seat reviews with acme-two instead, the job resumes that run on acme-two,
which passes it, and the job goes on to the next.  Black-box, no tick run, staged as
tests/test_key_a_job_s_task_continues_on_its_continue_with_marks.py stages its jobs.
"""

import json
import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import taskfile
from test_key_a_job_s_task_continues_on_its_continue_with_marks import JOB_PACE, NOTES, job
from test_key_a_run_continues_with_its_continue_with_marks import BARE, staged
from test_key_exhausted_resume import SPENT, record, wait_for

SESSION = ".agentkit/state/session-fix-api.json"


class AJobsRunTakesItsSessionsMarks(unittest.TestCase):
    def test_its_seat_s_reviewer_replaced_while_it_waits_reviews_it(self):
        back = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 86400))
        staged(self, {"claude": 10, "codex": 10}, claude=["work", "pass", NOTES, "pass"],
               codex={"final": f"{SPENT} Try again at {back}.", "exit": 1})
        running = job(self, BARE)
        wait_for(lambda: [record(run).get("state") for run in taskfile.runs(self.home)]
                 == ["exhausted"], "parked the first task's run", JOB_PACE)
        parked, = taskfile.runs(self.home)
        held = json.loads((self.home.path / SESSION).read_text())
        self.home.write(SESSION, {**held, "reviewers": ["acme-two"]})
        self.assertEqual(running.wait(timeout=JOB_PACE), 0)
        states = [record(run) for run in taskfile.runs(self.home)]
        self.assertEqual([(state["state"], state["merged"], state["reviewers"],
                           state["review"]["reviewer"]) for state in states],
                         [("pass", True, ["acme-two"], "acme-two")] * 2)
        self.assertIn("reviewers are now acme-two, as its session is marked",
                      (parked / "log.txt").read_text())


if __name__ == "__main__":
    unittest.main()
