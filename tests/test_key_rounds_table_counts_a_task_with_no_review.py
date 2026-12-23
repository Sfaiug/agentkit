"""Counted tasks that reached no review appear first under Review rounds."""

import unittest

from fixtures.akbin import REAL_TMUX
from test_key_limits_evidence_is_its_table import TASK_NOTE
from test_key_limits_rounds_table import FAILED, HEADING, TABLE, drawn, opened, paid_home, run


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class RoundsTableCountsATaskWithNoReview(unittest.TestCase):
    def test_twenty_tasks_with_no_review_precede_twenty_with_one_round(self):
        off = [run(f"fix-api-{n}", 1, reviewer=None, no_review=1, rounds_used=0,
                   reviewer_seconds=0) for n in range(10)]
        failed = [run(f"fix-docs-{n}", 2, rounds_used=0, reviewer_seconds=0, **FAILED)
                  for n in range(10)]
        reviewed = [run(f"fix-menu-{n}", 3, **({} if n < 10 else FAILED)) for n in range(20)]
        home = paid_home(self, {"review_rounds": 0}, reviewed + failed + off,
                         [(row["run_id"], 1, "medium") for row in reviewed], "fix-api-0")
        config = home.path / ".agentkit/config.toml"
        config.write_text(config.read_text().replace("[defaults]\n",
                                                     "[defaults]\nreviewers = []\n"))
        table = [TABLE[0],
                 "0          20  50% 30–70  ───━━•━━───             25%     2.0 h      0.0 h      0.5 h    2.0 h  $0.55 · 1.2%",
                 "1" + TABLE[2][1:].replace("31%", "50%")]
        shown = opened(self, home, "Review rounds", size=(110, 40)).wait(drawn(table, HEADING))
        note = "tasks: built by Bolt max or Crux medium, reviewed by any model, whoever planned"
        self.assertIn(f"  {note}", [line.rstrip() for line in shown.splitlines()])

    def test_counted_tasks_that_never_reached_review_stay_in_row_zero_with_review_on_and_off(self):
        failed = [run(f"fix-docs-{n}", 2, rounds_used=0, reviewer_seconds=0, **FAILED)
                  for n in range(20)]
        reviewed = [run(f"fix-menu-{n}", 3, **({} if n < 10 else FAILED)) for n in range(20)]
        reviews = [(row["run_id"], 1, "medium") for row in reviewed]
        table = [
            "rounds  tasks     merged               merged by then  building  reviewing  own tests  waiting          usage",
            "0          20    0% 0–16  •━━────────              0%    20.0 h      0.0 h      5.0 h   20.0 h  $5.54 · 12.0%  in all",
            "1          20  50% 30–70  ───━━•━━───             25%     2.0 h      1.0 h      0.5 h    2.0 h              -",
        ]
        home = paid_home(self, {"review_rounds": 3}, reviewed + failed, reviews, "fix-docs-0")
        term = opened(self, home, "Review rounds", size=(119, 40))
        shown = term.wait(drawn(table, HEADING))
        self.assertIn(f"  {TASK_NOTE}", [line.rstrip() for line in shown.splitlines()])
        for value in ("◂ 2 ▸", "◂ 1 ▸", "off ▸"):    # a save that waits drops keys typed meanwhile
            term.keys("Left")
            term.wait(value)
        shown = term.wait(lambda screen: "› Review rounds" in screen and "off" in screen
                          and drawn(table, HEADING)(screen))
        self.assertIn(f"  {TASK_NOTE}", [line.rstrip() for line in shown.splitlines()])
        home = paid_home(self, {"review_rounds": 0}, reviewed + failed, reviews, "fix-docs-0")
        shown = opened(self, home, "Review rounds", size=(119, 40)).wait(drawn(table, HEADING))
        self.assertIn(f"  {TASK_NOTE}", [line.rstrip() for line in shown.splitlines()])


if __name__ == "__main__":
    unittest.main()
