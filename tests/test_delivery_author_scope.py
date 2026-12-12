"""Task authors see the same recurring check budget that preflight enforces."""

from pathlib import Path
import sys
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, task


class TaskScope(unittest.TestCase):
    def test_writing_a_task(self):
        for path in ("orchestrator.md", "templates/task.md"):
            with self.subTest(path=path):
                text = config.in_force((REPO / path).read_text(), {"orchestrator_lines": 12})
                budget = f"at most {task.MAX_CHECKS} checks per round"
                self.assertIn(budget, text)
                self.assertIsNone(task.checks_refusal(["true"] * task.MAX_CHECKS))
                self.assertTrue(task.checks_refusal(["true"] * (task.MAX_CHECKS + 1)))
                if path == "orchestrator.md":
                    self.assertIn("at most 12 added lines", text)
                    self.assertIn("Delegate risky or multi-part work", text)
                    self.assertIn("Keep tests and normal formatting", text)


if __name__ == "__main__":
    unittest.main()
