"""An AK_ONLY list changes every night, even for the same measured suite."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_suite_pieces as fixture
from agentkit import config, gate, gitcall, nightly, record, run, task


class NightCost(unittest.TestCase):
    def setUp(self):
        fixture.SuitePieces.setUp(self)
        self.repo = self.root / "acme"
        gitcall.git(self.root, "init", "-q", str(self.repo))

    def test_the_first_check_has_the_suite_cost_before_the_fix_starts(self):
        self.check_cost(self.repo, fixture.SUITE)

    def linked(self):
        linked = self.root / "linked"
        gitcall.git(self.repo, "commit", "--allow-empty", "-qm", "base", env=gitcall.STAMP)
        gitcall.git(self.repo, "worktree", "add", "-q", "--detach", str(linked))
        return linked

    def test_the_first_check_in_a_linked_worktree_has_the_main_checkouts_cost(self):
        self.check_cost(self.linked(), fixture.SUITE)

    def test_a_linked_worktree_takes_only_missing_measures_from_its_main_checkout(self):
        linked = self.linked()
        record.save_state(self.run_dir, {"repo": str(linked)})
        gate.write_suite_cost(gate.suite_cost(fixture.SUITE, linked, self.run_dir)[0], {"cpus": 2})
        self.check_cost(linked, fixture.SUITE, cpus=2)

    def test_the_landing_check_has_the_suite_cost_without_its_once_marker(self):
        self.check_cost(self.repo, fixture.SUITE + "  # once")

    def check_cost(self, checkout, suite, cpus=1.8):
        measured = gate.suite_cost(suite, self.repo, None)[0]
        gate.write_suite_cost(measured, {"cpus": 1.8, "mem_mb": 970, "quiet": [7]})
        prices = {}

        def launch(directory, state, origin, *args, **kwargs):
            record.save_state(directory, origin)
            path = directory / "task.md"
            every, once = task.done_when_groups(task.parse_task(path)[1], path)
            command, = every or once
            key = gate.suite_cost(command, checkout, directory if every else None)[0]
            prices[key] = gate.read_suite_cost(key)

        with (patch.object(config, "run_defaults", return_value={"workers": ["opus"]}),
              patch.object(run, "launch_refusal", return_value=None),
              patch.object(run, "already_under_way", return_value=[]),
              patch.object(run, "launch_for_seat", launch)):
            for day in ("first", "second"):
                nightly._start(checkout, day, ["check_api"], suite)

        self.assertEqual(len(prices), 2)
        for key, price in prices.items():
            self.assertNotEqual(key, measured)
            self.assertEqual(price, {"cpus": cpus, "mem_mb": 970})


if __name__ == "__main__":
    unittest.main()
