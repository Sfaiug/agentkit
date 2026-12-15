"""A task `from:` a branch whose change spent its review budget is refused before it queues.

With every slot taken, a task launched alone or as a job's step `from:` a branch whose change's
recorded verdicts spent the budget hears the sentence its run would have ended on, and nothing
is made for it: no run waits for a slot, no job is written, and its seat keeps its place in the
queue.  A branch whose change has a round left queues as before, though a run of that change is
under way on its last: that round comes back should its run end without a verdict.  So does a
launch reviewing nothing, as its seat binds no reviewers: it spends no round.  Offline, on the
`fixtures.own_pr` stage.
"""

from contextlib import redirect_stderr
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from fixtures.own_pr import FullHost
from agentkit import config, gate, job as jobs, record, run

SPENT = "3 review rounds spent on branch ak/spent across 1 run: "


class SpentBranch(FullHost):
    def setUp(self):
        super().setUp()
        self.earlier("ak/spent", state="fail", round_summaries=[{}] * 3)
        self.earlier("ak/left", state="running", round_summaries=[{}] * 2, step_round=3)
        self.before = set(config.RUNS.iterdir())

    def earlier(self, branch, **state):
        """A run ak cut that branch for, whose change a task `from:` it continues."""
        self.git("branch", branch, "main")
        run_dir = config.RUNS / branch.replace("/", "-")
        run_dir.mkdir()
        record.save_state(run_dir, {"run_id": run_dir.name, "repo": str(self.repo), "branch": branch,
                                    "worktree": str(self.root / run_dir.name), **state})

    def task(self, branch):
        path = self.root / f"{branch.replace('/', '-')}.md"
        path.write_text(f"---\nrepo: {self.repo}\nfrom: {branch}\n---\n# Mend the gate\n\n"
                        "## Goal\nThe gate closes.\n\n## Done when\n```bash\ntest -f fence.txt\n```\n")
        return path

    def launch(self, branch, as_job=False):
        """(its exit code, what it said) for a task `from:` that branch, launched alone or as a
        job's step: a refusal raised is exit 2 and its sentence, as bin/ak ends it."""
        said = io.StringIO()
        with patch.object(run, "spawn_bg", return_value=0), redirect_stderr(said), \
                patch.object(gate, "wait_for_slot", side_effect=AssertionError("waited for a slot")):
            try:
                if not as_job:
                    return run.main([str(self.task(branch)), "--bg"]), said.getvalue()
                job_dir, job = jobs.job_create(self.cfg, [self.task(branch)], {}, None)
                jobs.job_start_task(self.cfg, job_dir, job["tasks"][0], job["opts"], lambda _: None)
            except config.Error as refused:
                return 2, said.getvalue() + str(refused)
        return 0, said.getvalue()

    def made(self):
        """The record of each run made since setUp."""
        return [record.read_state(path) for path in set(config.RUNS.iterdir()) - self.before
                if path.is_dir()]

    def assertRefused(self, launched):
        code, said = launched
        self.assertEqual(code, 2)
        self.assertIn(SPENT, said)

    def assertNothingMade(self):
        self.assertEqual((self.made(), gate.slot_queue()[2]), ([], []))
        self.assertFalse(config.JOBS.exists() and any(config.JOBS.iterdir()))
        self.assertIsNone(gate.seat_full("fix-api", 1))

    def assertOneWaiting(self):
        (state,) = self.made()
        self.assertEqual((state["state"], state["slot_waiting"]), ("queued", True))
        self.assertEqual(gate.slot_queue()[2], [state["run_id"]])
        self.assertIn("1 waiting and 1 holding", gate.seat_full("fix-api", 1))
        return state

    def test_a_task_from_a_spent_branch_is_refused_at_launch(self):
        self.assertRefused(self.launch("ak/spent"))
        self.assertNothingMade()

    def test_a_task_from_a_branch_with_a_round_left_queues(self):
        self.assertEqual(self.launch("ak/left"), (0, ""))
        self.assertOneWaiting()

    def test_a_job_step_from_a_spent_branch_is_refused_at_launch(self):
        self.assertRefused(self.launch("ak/spent", as_job=True))
        self.assertNothingMade()

    def test_a_job_step_from_a_branch_with_a_round_left_queues(self):
        self.assertEqual(self.launch("ak/left", as_job=True), (0, ""))
        self.assertOneWaiting()

    def test_a_task_reviewing_nothing_queues_from_a_spent_branch(self):
        self.review_nothing()
        self.assertEqual(self.launch("ak/spent"), (0, ""))
        self.assertTrue(record.review_off(self.assertOneWaiting()))

    def test_a_job_step_reviewing_nothing_queues_from_a_spent_branch(self):
        self.review_nothing()
        self.assertEqual(self.launch("ak/spent", as_job=True), (0, ""))
        self.assertTrue(record.review_off(self.assertOneWaiting()))

    def review_nothing(self):
        """The seat binds no reviewers."""
        config.save_session(self.cfg, "fix-api", "opus", ["opus"], {"reviewers": []})


if __name__ == "__main__":
    unittest.main(verbosity=2)
