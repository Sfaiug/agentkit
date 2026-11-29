"""Only the declared `tests:` suite line itself runs once at landing; a part of it runs every round."""

import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import run, task

PART = "scripts/test.sh"
SUITE = f"{PART} 2>&1 | tee LOG"


class SuiteLine(unittest.TestCase):
    def checkouts(self, suite):
        tmp = tempfile.TemporaryDirectory(prefix="suite-line-")
        self.addCleanup(tmp.cleanup)
        wt = Path(tmp.name)
        (wt / "AGENTS.md").write_text(f"---\ntests: {suite}\n---\n# acme\n")
        return wt

    def test_declared_suite_runs_once_edge_whitespace_aside(self):
        wt = self.checkouts(SUITE)
        for line in (SUITE, f"  {SUITE}  "):
            with self.subTest(line=line):
                cmds = run.with_suite(["true", line], wt)
                self.assertEqual(cmds, ["true", f"{SUITE}  # once"])
                every, once = task.group_commands(cmds)
                self.assertEqual(every, ["true"])
                self.assertEqual(once, [SUITE])

    def test_other_spacing_inside_the_suite_line_runs_every_round(self):
        wt = self.checkouts(SUITE)
        spaced = f"{PART}  2>&1  |  tee  LOG"
        cmds = run.with_suite(["true", spaced], wt)
        self.assertEqual(cmds, ["true", spaced, f"{SUITE}  # once"])
        every, once = task.group_commands(cmds)
        self.assertEqual(every, ["true", spaced])
        self.assertEqual(once, [SUITE])

    def test_part_of_a_suite_command_runs_every_round(self):
        cases = (
            ("git ls-files --error-unmatch tests/test_api.py | xargs python3",
             "git ls-files --error-unmatch tests/test_api.py"),
            ("sh check.sh 2>&1 --all", "sh check.sh"),
            ("cd server && npm test", "cd server"),
            (SUITE, PART),
        )
        for suite, part in cases:
            with self.subTest(suite=suite):
                wt = self.checkouts(suite)
                cmds = run.with_suite(["true", part], wt)
                self.assertEqual(cmds, ["true", part, f"{suite}  # once"])
                every, once = task.group_commands(cmds)
                self.assertEqual(every, ["true", part])
                self.assertEqual(once, [suite])

    def test_without_landing_the_suite_runs_nowhere_and_every_other_line_each_round(self):
        wt = self.checkouts(SUITE)
        cmds = ["true", SUITE, PART, f"{SUITE}  # once", f"{PART}  # once"]
        self.assertEqual(run.with_suite(cmds, wt, landing=False), ["true", PART, PART])

    def test_suite_followed_by_another_check_runs_every_round(self):
        wt = self.checkouts(SUITE)
        line = f"{SUITE} && another-check"
        cmds = run.with_suite(["true", line], wt)
        self.assertEqual(cmds, ["true", line, f"{SUITE}  # once"])
        every, once = task.group_commands(cmds)
        self.assertIn(line, every)
        self.assertEqual(once, [SUITE])

    def test_once_line_keeps_todays_meaning(self):
        wt = self.checkouts(SUITE)
        self.assertEqual(run.with_suite(["true", f"{SUITE}  # once"], wt),
                         ["true", f"{SUITE}  # once"])
        line = f"{PART}  # once"
        self.assertEqual(run.with_suite(["true", line], wt),
                         ["true", line, f"{SUITE}  # once"])


if __name__ == "__main__":
    unittest.main()
