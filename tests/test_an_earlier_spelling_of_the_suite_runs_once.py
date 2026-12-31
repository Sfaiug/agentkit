"""A task's `# once` line that is the suite as its base declared it runs as the suite, once.

A flaky test's repair names the target's suite as its check; when the target's `tests:` line
changes before it lands, its copy keeps the old spelling, and landing would run the suite in
both. The lander reads the member's base commit, and the tip a repair was started for, and
runs only the target's line now.

Offline: real git and gate commands in an acme sandbox, as `test_lander` sets them up.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_lander import ONCE, SUITE, LanderFixture
from agentkit import config, land, record, run

NOW = "test ! -f broken.txt && test -f base.txt"


class EarlierSpelling(LanderFixture, unittest.TestCase):
    def ran(self):
        return [cmd for cmds, _, _ in self.checks for cmd in cmds]

    def test_the_suite_as_the_base_declared_it_runs_once_as_the_target_declares_it(self):
        first = self.member(once=SUITE)
        self.advance(**{"AGENTS.md": f"---\ntests: {NOW}\n---\n"})
        land.check_line(self.turn)
        self.assertIn("land", self.wait(first))
        self.assertEqual(self.ran(), [NOW])

    def test_a_repair_whose_base_already_declares_the_new_line_runs_it_once_too(self):
        """Started as the target moved, or rebased onto it since: its base says the new words,
        the tip it repairs the ones its task kept."""
        first = self.member(once=SUITE)
        self.advance(**{"AGENTS.md": f"---\ntests: {NOW}\n---\n"})
        with record.record(first) as current:
            current.update(repair={"target": "main", "command": SUITE},
                           repair_tip=self.base, base_sha=run.git(self.repo, "rev-parse", "main"))
        land.check_line(self.turn)
        self.assertIn("land", self.wait(first))
        self.assertEqual(self.ran(), [NOW])

    def test_a_line_that_was_never_the_suite_still_runs_besides_it(self):
        first = self.member()
        self.advance(**{"AGENTS.md": f"---\ntests: {NOW}\n---\n"})
        land.check_line(self.turn)
        self.assertIn("land", self.wait(first))
        self.assertEqual(sorted(self.ran()), sorted([ONCE, NOW]))

    def test_without_a_readable_base_the_line_stays_the_tasks_own(self):
        first = self.member(once=SUITE)
        self.advance(**{"AGENTS.md": f"---\ntests: {NOW}\n---\n"})
        saved = record.read_state(first)
        for overrides in ({"base_sha": None}, {"base_sha": "0" * 40},
                          {"base_sha": None, "repair_tip": "0" * 40}):
            with self.subTest(**overrides):
                state = {**saved, **overrides}
                self.assertEqual(sorted(land._landing_checks(first, state, self.repo, "main")),
                                 sorted([SUITE, NOW]))
        # An unreadable base does not prevent reading a readable repair tip.
        state = {**saved, "base_sha": "0" * 40, "repair_tip": self.base}
        self.assertEqual(land._landing_checks(first, state, self.repo, "main"), (NOW,))
        # A base commit whose AGENTS.md blob is missing keeps the task's line too.
        blob = run.git(self.repo, "rev-parse", f"{self.base}:AGENTS.md")
        blob_path = self.repo / run.git(self.repo, "rev-parse", "--git-path",
                                        f"objects/{blob[:2]}/{blob[2:]}")
        held_blob = blob_path.rename(self.root / "held-base-blob")
        try:
            self.assertEqual(sorted(land._landing_checks(first, saved, self.repo, "main")),
                             sorted([SUITE, NOW]))
        finally:
            held_blob.rename(blob_path)
        # A missing target object still fails instead of falling back.
        tip = run.git(self.repo, "rev-parse", "main")
        path = self.repo / run.git(self.repo, "rev-parse", "--git-path",
                                   f"objects/{tip[:2]}/{tip[2:]}")
        held = path.rename(self.root / "held-tip")
        try:
            with self.assertRaises(config.Error):
                land._landing_checks(first, {**saved, "base_sha": "0" * 40}, self.repo, tip)
        finally:
            held.rename(path)


if __name__ == "__main__":
    unittest.main()
