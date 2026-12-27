"""Model names take a fifth or their full width. Every role keeps its share."""

import unittest

from test_config_effort_words import ConfigBodyHelpers, FIELD


class ModelTable(ConfigBodyHelpers):
    def test_marks_steps_and_counts_leave_heads_and_words_in_place(self):
        self.cfg["models"] = {k: self.cfg["models"][k] for k in ("opus", "astra")}
        record = {"orchestrator": "opus", "workers": ["opus"], "reviewers": ["astra"]}
        for words in (["low"], ["medium"], ["low", "medium", "high"], ["low", "medium", "high", "xhigh"]):
            record[FIELD] = {"executor": {"opus": words}}
            (lines, _), rows, cells = self.draw(record, 100, True)
            self.assertEqual(lines[0].split(), ["orch", "builds", "reviews"])
            self.assertEqual([lines[0].index(head) for head in lines[0].split()], [23, 49, 75])
            self.assertEqual(rows["astra"][0][23:], "○                         □                         ■ xhigh")
            self.assertEqual(cells["opus", 4], "4 efforts" if len(words) == 4 else " + ".join(words))
            self.assertEqual(rows["opus"][0][49:75].rstrip(), "■ " + cells["opus", 4])


if __name__ == "__main__":
    unittest.main()
