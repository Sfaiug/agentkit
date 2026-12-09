"""A job launches a new task where its seat's continue-with marks can run.

The owner, 1 Dec 2026: "I want the following main models, but if out of usage, then continue
with the following model/s".  With acme-one spent, a job of two tasks in order, launched from a
seat building with acme-one and continuing with beta-one, launches each: its run parks for a
builder, and the job resumes it on beta-one, so both are built there and the job ends with both
passed, one run a task.  Launched from a seat with no continue-with table, or with beta-one spent
too, its first task waits as on main, no run made.  Black-box, no tick run: seats and spent
windows staged as tests/test_key_a_run_continues_with_its_continue_with_marks.py stages them,
the job launched as tests/test_key_a_job_waits_for_usage.py launches its ordered one.
"""

import json
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import fakeadapter, taskfile
from fixtures.akseat import plan_line
from fixtures.fakegh import GitHub
from test_key_a_run_continues_with_its_continue_with_marks import BARE, SEAT, seat, staged
from test_key_exhausted_resume import TITLES, record, wait_for, workspaces

CHECKS = ("test -f retry.txt", "test -f notes.txt")
# beta-one builds each task its own file and reviews it: the second task's builder is its third
# turn
NOTES = {**fakeadapter.WORK, "write": {"notes.txt": "notes\n"}, "commit": "add notes.txt"}
JOB_PACE = 600  # a job looks at a waiting task once a minute: room for each task's wait


def job(case, held):
    """The job of TITLES launched in order from seat fix-api holding `held`, running."""
    seat(case, "fix-api", held)
    case.home.write(".agentkit/state/plan-fix-api.md",
                    "".join(f"{plan_line(check)}\n" for check in CHECKS))
    GitHub(case.home).grant(case.rig.slug, "WRITE")
    tasks = [str(taskfile.write(case.home, case.rig.path, title, done_when=(check,)))
             for title, check in zip(TITLES, CHECKS)]
    return case.home.spawn("run", *tasks, "--in-order", env={"AGENTKIT_SESSION": "fix-api"})


def tasks(home):
    """The job's tasks as its receipt holds them, or [] while it reads as nothing."""
    try:
        path, = home.path.glob(".agentkit/jobs/*/job.json")
        return json.loads(path.read_text())["tasks"]
    except (OSError, ValueError):
        return []


class Continues(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        staged(cls, {"claude": 100, "codex": 10}, claude="work",
               codex=["work", "work", NOTES, "work"])
        cls.code = job(cls, SEAT).wait(timeout=JOB_PACE)
        cls.out = cls.home.log("spawn-1.out").read_text() + cls.home.log("spawn-1.err").read_text()
        cls.runs = taskfile.runs(cls.home)
        cls.states = sorted(map(record, cls.runs), key=lambda state: state["started_at"])

    def test_both_tasks_are_built_by_beta_one_continued_from_acme_one(self):
        self.assertEqual([(state["title"], state["executor"], state["workers"])
                          for state in self.states],
                         [(title, "beta-one", ["beta-one"]) for title in TITLES])
        self.assertEqual([state["continued"] for state in self.states],
                         [{"workers": ["acme-one"]}] * 2)
        self.assertEqual(workspaces(self.fakes["codex"]),
                         [state["worktree"] for state in self.states])
        self.assertEqual(workspaces(self.fakes["claude"]), [])

    def test_the_job_ends_with_both_passed_one_run_a_task(self):
        self.assertEqual(self.code, 0, self.out)
        self.assertEqual([(state["state"], state["merged"]) for state in self.states],
                         [("pass", True)] * 2)
        self.assertEqual(sorted(task["run_id"] for task in tasks(self.home)),
                         [run.name for run in self.runs])


class Waits(unittest.TestCase):
    def held(self, used, held):
        """The job's tasks once its first waits, launched from a seat holding `held` with
        `used` of each harness's week spent."""
        staged(self, used, claude="work", codex="work")
        job(self, held)
        wait_for(lambda: tasks(self.home) and tasks(self.home)[0].get("budget_wait"),
                 "held the first task", JOB_PACE)
        return tasks(self.home)

    def assert_waits_as_on_main(self, held):
        self.assertEqual([(task["state"], task.get("run_id")) for task in held],
                         [("queued", None)] * 2)
        self.assertEqual(taskfile.runs(self.home), [])
        self.assertEqual(self.fakes["codex"].runs(), [])

    def test_from_a_seat_with_no_table_its_first_task_waits_as_on_main(self):
        self.assert_waits_as_on_main(self.held({"claude": 100, "codex": 10}, BARE))

    def test_with_beta_one_spent_too_it_waits_as_on_main(self):
        self.assert_waits_as_on_main(self.held({"claude": 100, "codex": 100}, SEAT))


if __name__ == "__main__":
    unittest.main()
