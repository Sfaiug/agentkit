"""A board's model is never found by a shorter name of another version.

Offline: pure name-matching against an in-memory board index.
"""

from pathlib import Path
import sys
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import matrix


class ModelRows(unittest.TestCase):
    def test_a_shorter_board_name_never_stands_for_a_longer_id_of_another_version(self):
        index = {"claudesonnet5": [{"model": "Claude Sonnet 5", "effort": None, "values": {}}],
                 "claudesonnet55": [{"model": "Claude Sonnet 5.5", "effort": None, "values": {}}]}
        self.assertEqual(matrix.found(index, "claude-sonnet-5-5")[0]["model"], "Claude Sonnet 5.5")
        self.assertEqual(matrix.found({"claudesonnet5": index["claudesonnet5"]},
                                      "claude-sonnet-5-5"), [])


if __name__ == "__main__":
    unittest.main()
