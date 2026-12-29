"""The first review's size limit ak enforces is the one every task is written to up front.

The orchestrator's rulebook carries the host's `executor_lines`, so a task is cut to fit before
anyone builds it; the builder's done is refused past it
(tests/test_key_done_counts_the_lines.py).
"""

from pathlib import Path
import sys
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config

DEFAULT = config.POLICY["executor_lines"][0]


class SizeLimitTold(unittest.TestCase):
    def test_the_orchestrator_carries_the_limit(self):
        written = (REPO / "orchestrator.md").read_text()
        for lines, table in ((DEFAULT, {}), (150, {"executor_lines": 150})):
            self.assertIn(f"at most {lines} added lines with its tests", config.in_force(written, table))


if __name__ == "__main__":
    unittest.main()
