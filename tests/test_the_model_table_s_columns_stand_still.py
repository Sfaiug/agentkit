"""The model table at 100 columns."""

import unittest
from test_config_effort_words import ConfigBodyHelpers, EVERY, FIELD


class ModelTable(ConfigBodyHelpers):
    def test_efforts_and_counts_leave_all_columns_in_place(self):
        self.cfg["models"] = {k: self.cfg["models"][k] for k in ("opus", "astra")}
        record = {"orchestrator": "opus", "workers": ["opus"], "reviewers": ["astra"]}
        for words in (["low"], ["medium"], EVERY[:3], EVERY):
            record[FIELD] = {"executor": {"opus": words}}
            (lines, _), rows, _ = self.draw(record, 100, True)
            self.assertEqual([lines[0].index(head) for head in lines[0].split()], [23, 49, 75])
            self.assertEqual(rows["astra"][0][23:], "○                         □                         ■ xhigh")
            text = "5 efforts" if words == EVERY else " + ".join(words)
            self.assertEqual(rows["opus"][0][49:75].rstrip(), "■ " + text)


if __name__ == "__main__":
    unittest.main()
