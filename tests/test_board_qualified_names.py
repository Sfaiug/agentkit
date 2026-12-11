"""A board's name that is the model with a qualifier in brackets matches the model.

A model no board names exactly, nor as a stem it extends with a version, matches the one board
name that is the model with a qualifier, so the variant's numbers reach the model.  Where the
board names the model exactly too, the exact name wins; two qualified names stand for nothing.

Offline: the boards' rows are handed in.
"""

from pathlib import Path
import sys
import unittest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import matrix

ROWS = [
    {"model": "Acme 5 (Default Fallback)", "effort": "max", "values": {"aa.score": 1}},
    {"model": "Acme 5 (Default Fallback)", "effort": "low", "values": {"aa.score": 2}},
    {"model": "Acme 4", "effort": "high", "values": {"aa.score": 3}},
    {"model": "Acme 4 (High)", "effort": "none", "values": {"aa.score": 4}},
    {"model": "Beta 2 (Fast)", "effort": "max", "values": {"aa.score": 5}},
    {"model": "Beta 2 (Slow)", "effort": "max", "values": {"aa.score": 6}},
]


def index(rows):
    return {matrix.normal(row["model"]): [r for r in rows if matrix.normal(r["model"])
                                          == matrix.normal(row["model"])] for row in rows}


class QualifiedNames(unittest.TestCase):
    def test_the_one_qualified_name_matches_the_model_the_board_has_no_other_name_for(self):
        held = index(ROWS)
        self.assertEqual([(row["model"], row["effort"]) for row in matrix.found(held, "acme-5")],
                         [("Acme 5 (Default Fallback)", "max"), ("Acme 5 (Default Fallback)", "low")])
        # the exact name wins over a qualified one
        self.assertEqual([row["values"] for row in matrix.found(held, "acme-4")], [{"aa.score": 3}])
        self.assertEqual(matrix.found(held, "beta-2"), [])      # two qualified names: nothing


if __name__ == "__main__":
    unittest.main()
