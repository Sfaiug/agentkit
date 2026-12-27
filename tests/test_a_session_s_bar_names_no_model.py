"""A session's bar names no model: line one is its state, name and progress, who else needs you and
the options at its right end; line two its tasks' squares and the keys."""

import re
import sys
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akseat import Seat
from fixtures.sandbox import Sandbox
from test_key_a_bar_draws_its_tasks_first import OPENS, WIDE, Attached, line_two
from agentkit import config, statusbar

TOP = re.compile(r"^ +● working +fix-api   [━╸─]+ 1 of 2 +! 1 other seat needs you   "
                 r"║ pause  models  □ first   stop$")


class ItsLines(Attached):
    def test_they_are_its_state_name_progress_and_squares(self):
        self.home.write(".agentkit/state/plan-fix-api.md", "- [x] done\n- [ ] next\n")
        Seat(self.home, "beta", screen="claude-question-pane.txt")
        self.seat.resize(140, 30)
        for name in ("beta", "fix-api"):
            self.assertEqual(self.home.ak("orch", "why", name).code, 0)
        self.seat.wait(lambda screen: WIDE.match(line_two(screen))
                       and TOP.match(screen.rstrip("\n").split("\n")[-2].rstrip()), bound=OPENS)


class ItsWriter(Sandbox):
    def test_it_reads_no_config_and_no_session_s_models(self):
        with patch.object(config, "load", side_effect=AssertionError), \
                patch.object(config, "load_session", side_effect=AssertionError), \
                patch.object(statusbar, "_tell") as told:
            statusbar.redress({"name": "acme"}, {"word": "working"}, records=[])
            statusbar.dress("acme")
        self.assertEqual(told.call_count, 2)


if __name__ == "__main__":
    unittest.main()
