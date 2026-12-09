"""The tick leaves a job's parked run to its job.

A job resumes its own runs parked out of usage (`job.job_adopt_worker`), as it settles its error
and waiting runs (tests/test_tick_resume_scope.py): a tick resuming one too would race it.  So
once opus's window refilled `ak watch`, dry or real, leaves a job's run as it is and resumes a
single run beside it; a job's run a later merged run replaced it still stamps `replaced`.
Black-box, staged as tests/test_key_a_run_continues_with_its_continue_with_marks.py stages its
runs, opus's week spent and refilled as tests/test_key_a_refilled_login_is_used_again.py feeds it.
"""

import sys
import time
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import taskfile
from fixtures.akbin import boxable
from fixtures.fakegh import GitHub
from test_key_a_refilled_login_is_used_again import feed
from test_key_exhausted_resume import WAITING, record, staged, tick, wait_for, workspaces

TITLES = ("Add retry file", "Add notes file", "Add todo file")


@unittest.skipUnless(boxable(), "no bwrap able to box a tick here")
class TheTickLeavesAJobsParkedRun(unittest.TestCase):
    """opus alone builds: with its week spent a single run and two of a job park at launch, then
    with it refilled a later run of the second's task merges."""

    @classmethod
    def setUpClass(cls):
        home = staged(cls, ["opus"], claude="work", codex="pass")
        resets = int(time.time()) + 86400
        feed(home, cls.fakes["claude"], 100, resets)
        tasks = [str(taskfile.write(home, cls.rig.path, title)) for title in TITLES]
        for task in tasks:
            home.ak("run", task, "--no-merge", timeout=300)
        cls.single, cls.mine, cls.replaced = runs = sorted(
            taskfile.runs(home), key=lambda run: record(run)["started_at"])
        for run in (cls.mine, cls.replaced):
            home.write(f".agentkit/runs/{run.name}/run.json",
                       {**record(run), "job_id": "20261209-0000-job"})
        cls.parked = [record(run) for run in runs]
        feed(home, cls.fakes["claude"], 10, resets)
        GitHub(home).grant(cls.rig.slug, "WRITE")
        cls.later = home.ak("run", tasks[2], timeout=300)
        cls.dry = home.ak("watch", "--dry-run").out
        cls.out = tick(home)
        wait_for(lambda: record(cls.single).get("state") not in WAITING, "ended the resumed run")
        cls.after = [record(run) for run in runs]

    def test_with_opus_spent_each_parks_and_the_later_run_merges(self):
        self.assertEqual([state["state"] for state in self.parked], ["exhausted"] * 3)
        self.assertEqual(self.later.code, 0, self.later.out + self.later.err)

    def test_a_dry_and_a_real_tick_resume_the_single_run(self):
        why = f"{self.single.name}: anthropic window refilled"
        self.assertIn(f"would resume {why}", self.dry.splitlines())
        self.assertIn(f"resumed {why}", self.out.splitlines())
        self.assertEqual(self.after[0]["state"], "pass")

    def test_the_job_s_run_beside_it_is_left_as_it_is(self):
        # the reaper's stamp, of its ended loop swept, is the one change: no resume's
        self.assertEqual({key: value for key, value in self.after[1].items()
                          if key != "tree_stopped"}, self.parked[1])
        for out in (self.dry, self.out):
            self.assertNotIn(self.mine.name, out)       # nor a warning of it
        self.assertNotIn(self.parked[1]["worktree"], workspaces(self.fakes["claude"]))

    def test_the_job_s_run_a_later_merged_run_replaced_is_stamped_replaced(self):
        self.assertEqual((self.after[2]["state"], self.after[2].get("replaced")),
                         ("exhausted", True))
        self.assertNotIn(f"resumed {self.replaced.name}:", self.out)
        self.assertNotIn(self.parked[2]["worktree"], workspaces(self.fakes["claude"]))


if __name__ == "__main__":
    unittest.main()
