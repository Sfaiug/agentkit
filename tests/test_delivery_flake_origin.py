"""A flaky repair distinguishes candidate trees from the target and keeps each repeat's logs."""

import unittest

from test_flaky_test_gets_a_repair import TEST
from test_lander import LanderFixture, record
from agentkit import prompts


class FlakeOrigin(LanderFixture, unittest.TestCase):
    def test_each_observation_names_its_candidate_tree_test_and_logs(self):
        first = record.read_state(self.member("one"))["review"]["tree_sha"]
        second = record.read_state(self.member("two", extra="new"))["review"]["tree_sha"]
        self.assertNotEqual(first, second)
        a, b, c = f"{TEST}::test_a[1]", f"{TEST}::test_b", f"{TEST}#smoke"
        task = prompts.flaky_test_text(TEST, self.repo, "origin/release", [
            {"tree": first, "test": a, "logs": ["red.log", "later.log"]},
            {"tree": first, "test": b, "logs": ["later.log"]},
            {"tree": first, "test": a, "logs": ["again.log"]},
            {"tree": second, "test": c, "logs": ["group.log"]},
            {"tree": second, "test": a, "logs": ["group.log"]},
        ])
        self.assertEqual([block for block in task.split("\n\n") if block.startswith("Tree ")], [
            f"Tree `{first}` / `{a}`:\n- red.log\n- later.log",
            f"Tree `{first}` / `{b}`:\n- later.log",
            f"Tree `{first}` / `{a}`:\n- again.log",
            f"Tree `{second}` / `{c}`:\n- group.log",
            f"Tree `{second}` / `{a}`:\n- group.log",
        ])
        for phrase in ("5 times within a week", "3 distinct tests across 2 observed trees",
                       "can test origin/release directly or check candidates for it",
                       "may share unmerged changes", "cannot tell you what landed",
                       "whether the whole group passed or what caused the failures",
                       "Compare what passed alone with what failed in context",
                       "One passing repeat doesn't rule out a flake",
                       "compare the observed trees with origin/release",
                       "the fix belongs with that change", "Never adjust a healthy test",
                       "Never make them retry, skip them or loosen what they assert"):
            self.assertIn(phrase, task)


if __name__ == "__main__":
    unittest.main()
