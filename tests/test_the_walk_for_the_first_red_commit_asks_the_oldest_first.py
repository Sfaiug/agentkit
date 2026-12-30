"""The walk for a red target's first red commit checks the oldest commit of its window first:
red there, the red is older than the window and one check ends the walk; green there, halving
names the first red commit as before, and what it broke counts as a landing its test stopped.

Offline: a local Git history, with each check faked by the commit it runs on.
"""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import config, history, land

TESTS = ["t/bad.sh"]


class TheWalkAsksTheOldestFirst(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.scratch = self.root / "scratch"
        environ = patch.dict(os.environ, {"HOME": str(self.root), "GIT_CONFIG_NOSYSTEM": "1"})
        environ.start()
        self.addCleanup(environ.stop)
        self.enterContext(patch.object(config, "HOME", self.root))
        self.git("init", "-q", str(self.scratch))
        for n in range(6):
            self.git("-C", str(self.scratch), "-c", "user.name=acme", "-c",
                     "user.email=acme@example.invalid", "commit", "-q", "--allow-empty",
                     "-m", f"acme-{n}")
        self.commits = self.git("-C", str(self.scratch), "rev-list", "--reverse", "HEAD").split()
        self.checked, self.said = [], []

    def git(self, *args):
        return subprocess.run(["git", *args], check=True, capture_output=True,
                              text=True).stdout.strip()

    def walk(self, first_red, first_exit=1, also=None, batch_start=None):
        """From `first_red` on, the runner exits `first_exit`, then fails TESTS by name; each
        test of `also` fails on its own commits."""
        reds = {**dict.fromkeys(TESTS, range(first_red, len(self.commits))), **(also or {})}

        def check(directory, state, scratch, cmds, log_path, log, *, only, exits, **_kw):
            sha = self.git("-C", str(scratch), "rev-parse", "HEAD")
            self.checked.append(sha)
            red = [test for test in only if self.commits.index(sha) in reds[test]]
            exits.append([first_exit, 1] if red else [0])
            return not red, "", {"tests": red} if red else {}

        with (patch.object(land, "_check", side_effect=check),
              patch.object(history, "blame_merge", return_value="acme-run") as blame):
            land._blame_tip(self.root, {}, self.scratch, self.commits[-1], "sh suite.sh", "2/2",
                            list(reds), self.said.append, batch_start=batch_start)
        self.assertEqual(self.git("-C", str(self.scratch), "rev-parse", "HEAD"), self.commits[-1])
        return blame

    def test_a_red_on_every_commit_ends_the_walk_at_the_oldest_in_one_check(self):
        blame = self.walk(0)
        self.assertEqual(self.checked, [self.commits[0]])
        self.assertEqual(self.said, [f"red before {self.commits[0][:12]}: nobody is blamed"])
        blame.assert_not_called()

    def test_a_green_oldest_halves_to_the_first_red_commit(self):
        blame = self.walk(3)
        self.assertEqual(self.checked[0], self.commits[0])
        self.assertEqual(self.checked[-1], self.commits[3])
        blame.assert_called_once_with(self.commits[3], "tip", log=self.said.append)
        self.assertEqual(self.said, [f"{self.commits[3][:12]} first turned the target red: "
                                     "acme-run"])

    def test_a_red_before_the_batch_halves_back_towards_the_oldest(self):
        blame = self.walk(2, batch_start=self.commits[-1])
        self.assertEqual(self.checked, [self.commits[i] for i in (0, 4, 2, 1)])
        blame.assert_called_once_with(self.commits[2], "tip", log=self.said.append)

    def test_a_batch_outside_the_window_keeps_the_ordinary_walk(self):
        blame = self.walk(2, batch_start="0" * 40)
        self.assertEqual(self.checked, [self.commits[i] for i in (0, 2, 1)])
        blame.assert_called_once_with(self.commits[2], "tip", log=self.said.append)

    def test_the_tests_that_found_the_merge_count_against_it_like_a_stopped_landing(self):
        for run in ("acme-run", "acme-next"):
            history.start_run(run, repo="acme", task_files='["api.py"]')
        self.walk(3)
        self.assertEqual(history.round_audit("acme", 0),
                         ({"t/bad.sh": {"acme-run"}}, [("acme-run", "t/bad.sh", {"api.py"}, 1)]))

    def test_a_test_a_later_merge_broke_does_not_count_against_the_first(self):
        history.start_run("acme-run", repo="acme", task_files='["api.py"]')
        self.walk(3, also={"t/web.sh": [5]})
        self.assertEqual(history.round_audit("acme", 0),
                         ({"t/bad.sh": {"acme-run"}}, [("acme-run", "t/bad.sh", {"api.py"}, 1)]))

    def test_a_test_green_at_a_midpoint_is_still_asked_for_before_it(self):
        history.start_run("acme-run", repo="acme", task_files='["api.py"]')
        blame = self.walk(2, also={"t/api.sh": [1, 4, 5]})
        blame.assert_called_once_with(self.commits[1], "tip", log=self.said.append)
        self.assertEqual(history.round_audit("acme", 0)[0], {"t/api.sh": {"acme-run"}})

    def test_an_interruption_then_one_named_failure_ends_the_walk_without_blame(self):
        blame = self.walk(2, first_exit=143)
        self.assertEqual(self.checked, [self.commits[0], self.commits[2]])
        blame.assert_not_called()


if __name__ == "__main__":
    unittest.main()
