"""One role's closed cell on `c`: words, ranges or a count."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import effort_row, terminal


class EffortCell(unittest.TestCase):
    def test_only_neighbours_in_the_models_order_form_ranges(self):
        offered = ["low", "medium", "high", "xhigh", "max", "auto", "fast", "slow"]
        for utf8, dash in ((True, "–"), (False, "-")):
            with patch.object(terminal, "utf8", return_value=utf8):
                for chosen, text in (
                        (offered[:3], f"low {dash} high"),
                        (["xhigh", "high"], "high, xhigh"),
                        (["max", "high", "low", "xhigh"], f"low, high {dash} max"),
                        (offered[:3] + offered[4:] + ["old"], f"low {dash} high, max {dash} slow, old")):
                    self.assertEqual(effort_row.cell(chosen, len(text), offered), text)
                    self.assertEqual(effort_row.cell(chosen, len(text) - 1, offered), f"{len(chosen)} efforts")

    def test_words_in_marked_order_or_their_count(self):
        for utf8, chosen, text in (
                (True, ["high"], "high"),
                (False, ["星"], r"\u661f"),
                (True, ["xhigh", "high"], "xhigh, high"),
                (True, ["low", "星"], "low, 星"),
                (False, ["低", r"\u4f4e"], r"\u4f4e, \x5cu4f4e")):
            with patch.object(terminal, "utf8", return_value=utf8):
                self.assertEqual(effort_row.cell(chosen, terminal.cells(text)), text)
        words = ["low", "high", "xhigh"]
        self.assertEqual(effort_row.cell(words, 15), "3 efforts")
        self.assertEqual(effort_row.cell(words, 8), "3 efforts")
        self.assertEqual(effort_row.cell(["experimental"], 11), "1 effort")


if __name__ == "__main__":
    unittest.main()
