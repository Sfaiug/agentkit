"""Saving a seat's roles, or the config, waits as every wait does (menu.waited): while another
writer holds the lock the save takes, `saving <seat>'s roles` or `saving config` stands beside
the spinner, the header is the screen's own title followed by `saving`, no `esc back` is
offered, and the rule's rainbow glides past `motion.WAIT` with its characters unchanged; once
the lock is let go, the save lands as it always has, what the press changed flashing first
(tests/test_key_a_press_whose_save_waited_flashes_what_it_changed.py).

The owner (24 Nov 2026): every wait shows the header rule's light.  Black-box: Space on a
reviewer mark on the seat's page of
tests/test_key_saving_a_seats_held_efforts_waits_with_the_rule.py, the seat's record lock held,
and Space on a limit on `config · settings`, the config lock (the directory config.toml is in)
held, each held by this test until ak waits on it and judged as that test judges the efforts'
wait.  Fails against `/bin/false`.
"""

from itertools import count
import json
from pathlib import Path
import re
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from fixtures.akterm import Terminal
import test_key_c_saves_nothing_over_a_changed_config as saves
import test_key_saving_a_seats_held_efforts_waits_with_the_rule as efforts
from test_key_restart_says_restarting import SEAT, lines


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class SavingASeatsRolesWaitsWithTheRule(unittest.TestCase):
    setUp, at, wait_rule, held, judged = (
        efforts.SavingASeatsHeldEffortsWaitsWithTheRule.setUp,
        efforts.SavingASeatsHeldEffortsWaitsWithTheRule.at,
        efforts.SavingASeatsHeldEffortsWaitsWithTheRule.wait_rule,
        efforts.SavingASeatsHeldEffortsWaitsWithTheRule.held,
        efforts.SavingASeatsHeldEffortsWaitsWithTheRule.judged)

    def test_a_reviewer_mark_waits_with_the_rule_then_the_record_holds_it(self):
        self.at(1001.0)
        # Opus 5.5 orchestrates and builds: four Rights land on its reviewer mark
        with self.held(self.state / f".session-{SEAT}.lock",
                       "Right", "Right", "Right", "Right", "Space"):
            self.judged(f"saving {SEAT}'s roles", f"{SEAT} · models · saving")

        self.term.wait(lambda screen: re.fullmatch(rf"agentkit · {SEAT} · models +\d\d:\d\d",
                                                   lines(screen)[0]))
        self.assertIn("opus", json.loads(self.record.read_text())["reviewers"])


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class SavingTheConfigWaitsWithTheRule(unittest.TestCase):
    at, wait_rule, held, judged = (efforts.SavingASeatsHeldEffortsWaitsWithTheRule.at,
                                   efforts.SavingASeatsHeldEffortsWaitsWithTheRule.wait_rule,
                                   efforts.SavingASeatsHeldEffortsWaitsWithTheRule.held,
                                   efforts.SavingASeatsHeldEffortsWaitsWithTheRule.judged)

    def setUp(self):
        saves.CSavesNothingOverAChangedConfig.setUp(self)
        self.clock = self.home.root / "clock"
        self.at(1000.0)
        self.term = Terminal(self.home, env={
            "COLORTERM": "truecolor", "AK_MOTION_CLOCK": str(self.clock)})
        self.term.open("Settings")
        self.term.keys("Enter", "Up")
        self.term.wait("› ○ tasks of 201 to 250 lines")

    def test_a_limit_chosen_on_a_page_waits_with_the_rule_then_is_written(self):
        self.at(1001.0)
        with self.held(self.home.path / ".agentkit", "Space"):
            self.judged("saving config", "config · settings · saving")

        # its flash stands on the held clock: moved on at each look till it has passed
        moments = count(1003)
        self.term.wait(lambda screen: self.at(float(next(moments)))
                       or "› ● tasks of 201 to 250" in screen)
        self.assertEqual(akconfig.read(self.home)["executor_lines"], 250)


if __name__ == "__main__":
    unittest.main()
