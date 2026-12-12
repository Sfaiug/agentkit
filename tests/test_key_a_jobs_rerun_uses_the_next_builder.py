"""A job reruns a task that fell short at its round budget on the next marked builder.
The next builder may be its own reviewer or another model of that lab."""

import json
import subprocess
import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import taskfile
from fixtures.akbin import owner
from test_key_writer_reviews_only_without_room import meter, record, roles, staged

JOB = "20261121-090000-acme"
SHORTFALL = ("done-when and review are pending at round 2, but the round budget (1) is spent; "
             "split or re-scope the task")


def resumed(case, models, workers, reviewers):
    """astra's run, ended at its spent round budget, resumed as a job's one task."""
    week = [meter(10, time.time() + 86400)]
    home = staged(case, models, reviewers, {"claude": week, "codex": week}, workers=workers,
                  claude="work", codex="work")
    task = taskfile.write(home, case.rig.path, front={"rounds": 1},
                          done_when=("test -f missing",))
    home.ak("run", str(task), "--exec", "astra", "--no-merge", timeout=300)
    case.run_dir = taskfile.only_run(home)
    # as integration leaves a review it invalidated at the last round
    (case.run_dir / "run.json").write_text(json.dumps({
        **record(case.run_dir), "state": "exhausted", "verdict": "FAIL", "error": SHORTFALL,
        "review_pending": {"round": 2, "reason": "integration moved main"}}))
    gone = subprocess.Popen(["sleep", "60"])
    launched = owner(gone.pid)
    gone.kill()
    gone.wait()
    receipt = home.write(f".agentkit/jobs/{JOB}/job.json", {
        "job_id": JOB, "seat": None, "started_at": time.time(), "finished_at": None,
        "parallel": None, "opts": {"--no-merge": True}, **launched,
        "tasks": [{"name": task.name, "title": "Add retry file", "state": "running",
                   "run_id": case.run_dir.name, "task_file": str(task)}]})
    case.done = home.ak("run", "resume", JOB, timeout=300)
    case.task, = json.loads(receipt.read_text())["tasks"]


class TheRerunStartsOnTheReviewer(unittest.TestCase):
    """opus and astra, on another provider, build; opus alone reviews."""

    @classmethod
    def setUpClass(cls):
        resumed(cls, ["opus", "astra"], ["opus", "astra"], ["opus"])

    def test_the_rerun_starts_on_opus(self):
        self.assertEqual(self.task["rerun_executor"], "opus")
        self.assertNotEqual(self.task["run_id"], self.run_dir.name)
        self.assertIn("executor", roles(self.fakes["claude"]))


class TheRerunStartsOnTheReviewersOtherModel(unittest.TestCase):
    """astra and nova, on astra's provider, build; astra alone reviews."""

    @classmethod
    def setUpClass(cls):
        resumed(cls, {"astra": {}, "nova": {"harness": "codex", "model": "gpt-nova-1"}},
                ["astra", "nova"], ["astra"])

    def test_the_rerun_starts_on_nova(self):
        self.assertEqual(self.task["rerun_executor"], "nova")
        self.assertNotEqual(self.task["run_id"], self.run_dir.name)
        self.assertIn(("executor", "gpt-nova-1"),
                      [(run["role"], run["argv"][0]) for run in self.fakes["codex"].runs()])


if __name__ == "__main__":
    unittest.main()
