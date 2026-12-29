"""No start waits for a collection, however full the disk: the tick's passes clear it."""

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
        self.stack.enter_context(patch.object(gc, "disk_pressure", return_value=(10 * 1024, 85)))
        self.words = self.stack.enter_context(patch.object(gc.jobs, "forget_owner_words"))
        self.collect = self.stack.enter_context(patch.object(gc, "gc"))

    def test_an_own_pr_and_its_fix_start_at_once(self):
        self.review(["FAIL", "PASS"])
        self.assertEqual(self.words.call_count, 2)
        self.collect.assert_not_called()

    def test_a_task_starts_at_once(self):
        task = self.run_dir / "task.md"
        task.write_text("# Mend fence\n\n## Done when\n\n```bash\ntest -f fence.txt\n```\n")
        for prior in (None, {"worktree": str(self.repo)}):
            with self.subTest(prior=prior):
                self.words.reset_mock()
                with patch.object(run, "stamp_origin", side_effect=InterruptedError):
                    with self.assertRaises(InterruptedError):
                        run.loop(self.cfg, self.run_dir, task, {}, lambda _: None, prior)
                self.words.assert_called_once()
                self.collect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
