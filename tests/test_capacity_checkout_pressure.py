"""A run only collects under disk pressure when it is about to add a checkout."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fixtures.own_pr import OwnPr
from agentkit import gc, run


class CheckoutPressure(OwnPr):
    def setUp(self):
        super().setUp()
        self.pressure = self.stack.enter_context(patch.object(gc, "disk_pressure", return_value=True))
        self.words = self.stack.enter_context(patch.object(gc.jobs, "forget_owner_words"))
        self.collect = self.stack.enter_context(patch.object(gc, "gc"))

    def test_fixing_an_own_pr_reuses_the_checkout(self):
        self.review(["FAIL", "PASS"])
        self.assertEqual(self.words.call_count, 2)
        self.collect.assert_called_once()

    def test_task_only_collects_on_a_full_disk_before_a_fresh_start(self):
        task = self.run_dir / "task.md"
        task.write_text("# Mend fence\n\n## Done when\n\n```bash\ntest -f fence.txt\n```\n")
        for prior, pressure in ((None, False), (None, True), ({"worktree": str(self.repo)}, True)):
            with self.subTest(prior=prior, pressure=pressure):
                self.pressure.return_value = pressure
                self.words.reset_mock()
                self.collect.reset_mock()
                with patch.object(run, "stamp_origin", side_effect=InterruptedError):
                    with self.assertRaises(InterruptedError):
                        run.loop(self.cfg, self.run_dir, task, {}, lambda _: None, prior)
                self.words.assert_called_once()
                self.assertEqual(self.collect.call_count, int(pressure and not prior))


if __name__ == "__main__":
    unittest.main()
