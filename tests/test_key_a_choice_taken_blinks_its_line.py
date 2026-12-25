"""A choice taken in a list on a `c` page blinks its line while the clock stands: Enter on another
model in Weekly audit's `Orchestrator` list, and Space on a model that is off in Models' harness list,
that choice's line on the accent, column 1 to the layout's last, its characters and all else as
before.  Past motion.FADE the screen matches the one opened afresh, the pick in place (the owner,
28 Nov 2026); picking the model already picked is held in
tests/test_a_press_that_changes_nothing_blinks_nothing.py.
Black-box: whole screens from tmux, the clock in AK_MOTION_CLOCK."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import plain
import test_key_a_press_that_changes_a_value_flashes as value_flashes

CATALOG = ("claude-fable-5-1\tFable 5.1\tlow medium high xhigh max\n"
           "claude-opus-5-5\tOpus 5.5\tlow medium high xhigh max\n")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AChoiceTakenBlinksItsLine(unittest.TestCase):
    opened = value_flashes.APressThatChangesAValueFlashes.opened
    terminal = value_flashes.APressThatChangesAValueFlashes.terminal
    at = value_flashes.APressThatChangesAValueFlashes.at
    shows = value_flashes.APressThatChangesAValueFlashes.shows
    settled = value_flashes.APressThatChangesAValueFlashes.settled
    blinks = value_flashes.APressThatChangesAValueFlashes.blinks
    past = value_flashes.APressThatChangesAValueFlashes.past

    def test_picking_another_model_on_weekly_audit_blinks_its_line(self):
        first = self.opened("config_audit", {"fable": "claude", "opus": "claude"})
        row = next(n for n, line in enumerate(first) if "Orchestrator" in plain(line))
        self.term.keys("Down")
        self.term.wait("› Orchestrator")
        self.term.keys("Enter")
        self.term.wait("Opus 5.5")
        self.settled()
        self.term.keys("Down")
        self.term.wait("›   ○ Opus 5.5")
        before = self.settled()
        choice = next(n for n, line in enumerate(before) if plain(line).startswith("›"))
        self.term.keys("Enter")
        self.blinks(before, choice, range(100))
        after = self.past(choice, lambda term: (term.keys("Down"), term.wait("› Orchestrator")))
        self.assertIn("Opus 5.5", plain(after[row]))

    def test_marking_a_model_on_models_blinks_its_line(self):
        self.opened("models_page")
        self.fakes["claude"].answer("models", CATALOG)
        self.term.keys("Enter")
        self.term.wait("□ Opus 5.5")
        self.settled()
        self.term.keys("Down")
        self.term.wait("›   □ Opus 5.5")
        before = self.settled()
        choice = next(n for n, row in enumerate(before) if plain(row).startswith("›"))
        self.term.keys("Space")
        self.blinks(before, choice, range(100))
        after = self.past(choice, lambda term: (
            term.keys("Enter"), term.wait("■ Opus 5.5"),
            term.keys("Down"), term.wait("›   ■ Opus 5.5")))
        self.assertIn("■ Opus 5.5", plain(after[choice]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
