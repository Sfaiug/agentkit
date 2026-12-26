"""One ranking from the diff, past checks and landing stops, with real Git and history."""

import unittest
from unittest.mock import patch

from test_delivery_selection_evidence import BEFORE, LINE, Selection
from agentkit import history, land, round_tests


class LearnedTests(Selection):
    def test_from_text_alone_to_combined_scores(self):
        self.edit(self.wt, "whole_edit.py", 1, "changed")
        self.edit(self.wt, "api.py", 1, "other", commit=True)
        self.keep_times({"whole_edit.py": 30, "other.py": 2, "recent.py": 3,
                         "linked.py": 1, "part.py": 1, "limit.py": 1})

        def chosen(*names):
            with patch.object(land, "red_tests", return_value=()):
                self.assertEqual(round_tests.chosen(self.loop()), (LINE, ["whole_edit.py", *names]))

        chosen("other.py", "limit.py", "linked.py", "part.py", "recent.py")
        self.landed("edit", "limit.py", at=BEFORE)
        # Only three of four checks naming five tests count: (3/5)/2 trails other.py's 1/3.
        for i in range(4):
            self.landed(f"old-{i}", "part.py::a", "a", "b", "c", "d")
        history.start_run("early", repo=self.repo, task_files='["api.py"]')
        history.test_reds(("early", 1, "chosen", "tree"), {"suite": ["linked.py"]}, ["limit.py"])
        chosen("linked.py", "other.py", "part.py", "limit.py", "recent.py")
        # Recent earns both history points: 2/4 ties 1/2, then time breaks the tie.
        self.landed("stop", "recent.py", at=BEFORE)
        chosen("linked.py", "recent.py", "other.py", "part.py", "limit.py")


if __name__ == "__main__":
    unittest.main()
