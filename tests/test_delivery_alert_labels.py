"""The history's `alerts` row says what each merged change's row recorded, and no more: how
many had a post-merge alert, counted once each by the source its mark names, apart from red
at landing and flakes, and a row from before tracking as unknown.  A mark is evidence of an
alert, never of a defect or its cause, so a source ak does not name is unspecified.  Offline:
a sandbox HOME's history.
"""

from contextlib import ExitStack, closing
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import config, history, scoreboard

NOW = 1_800_000_000
DAY = 86400


class AlertLabels(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix=".ak-test-alert-labels-", dir=REPO)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(config, "HOME", root))
        stack.enter_context(patch.dict(os.environ, {"HOME": str(root)}))
        for name in ("RUNS", "REPO", "CODE"):
            stack.enter_context(patch.object(config, name, root / name.lower()))
        stack.enter_context(patch.object(scoreboard.time, "time", return_value=NOW))
        stack.enter_context(patch.object(scoreboard, "_git", return_value=None))
        stack.enter_context(patch.object(config, "session_records", return_value={}))
        history._OPEN.clear()

    def ended(self, run_id, ago=DAY, mark=None, landing=0, flakes=0, merged=True):
        """A run's row ended `ago` before now; None for `landing` is a row from before tracking."""
        history.start_run(run_id, repo="widget", started_at=NOW - ago - 3600, change=run_id)
        if mark is not None:
            history.update_run(run_id, broke_after_merge=mark)
        history.finish_run(run_id, final_state="pass" if merged else "fail", finished_at=NOW - ago,
                           changed_lines=10 if merged else None, landing_breaks=landing, landing_flakes=flakes)
        if landing is None:
            with closing(sqlite3.connect(history.path())) as db, db:
                db.execute("UPDATE runs SET landing_breaks=NULL, broke_after_merge=NULL WHERE run_id=?",
                           (run_id,))

    def row(self, board=None):
        """The `alerts` row's two weeks' counts and cells, as the history prints them."""
        board = scoreboard.compute(NOW) if board is None else board
        with patch.object(scoreboard.terminal, "content_width", return_value=400):
            line = next(line for line in scoreboard.render(board) if line.startswith("alerts "))
        return board["broke"], re.split(" {2,}", line)[1:]

    def test_each_alert_counts_once_by_the_source_its_mark_names(self):
        for run_id, mark in (("live", "health"), ("target", "tip"), ("main", "checks"),
                             ("paged", "pager"), ("again", "health"), ("blank", "")):
            self.ended(run_id, mark=mark)
        self.ended("red", landing=2)
        self.ended("flaky", flakes=3)
        self.ended("legacy", landing=None)
        self.ended("unmerged", mark="tip", merged=False)
        (counts, _), (this, _) = self.row()
        self.assertEqual(counts, {"merged": 8, "after_merge": 5, "landing": 1, "flakes": 1, "unknown": 1,
                                  "sources": {"health": 2, "tip": 1, "checks": 1, "other": 1}})
        self.assertEqual(this, "5 of 8 merged changes had a post-merge alert (2 health, 1 target check, "
                               "1 earlier check, 1 unspecified); 1 went red at landing; 1 flaked at landing; "
                               "1 merged before tracking began")

    def test_each_week_names_only_its_own_alerts(self):
        for run_id, mark in (("live", "health"), ("target", "tip"), ("clean-a", None), ("clean-b", None),
                             ("clean-c", None), ("clean-d", None)):
            self.ended(run_id, mark=mark)
        self.ended("before", ago=9 * DAY)
        self.ended("unmerged", ago=9 * DAY, mark="health", merged=False)
        self.assertEqual(self.row()[1], [
            "2 of 6 merged changes had a post-merge alert (1 health, 1 target check); 0 went red at "
            "landing; 0 flaked at landing",
            "0 of 1 merged changes had a post-merge alert; 0 went red at landing; 0 flaked at landing"])

    def test_nothing_merged_and_an_older_board_read_as_before(self):
        self.assertEqual(self.row(), ([None, None], ["no merged change", "no merged change"]))
        older = {key: [None, None] for key, _, _ in scoreboard.MEASURES}
        older["broke"] = [{"merged": 2, "after_merge": 1, "landing": 0, "flakes": 0, "unknown": 1}, None]
        self.assertEqual(self.row(older)[1], [
            "1 of 2 merged changes had a post-merge alert; 0 went red at landing; 0 flaked at landing; "
            "1 merged before tracking began", "no merged change"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
