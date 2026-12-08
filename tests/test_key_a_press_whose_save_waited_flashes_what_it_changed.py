"""A press whose save waited flashes what it changed, as one saved at once does: Space on the
second model's worker mark on `c`, and on Money's `Currency`, each with the config lock (the
directory config.toml is in) held, `saving config` standing over the page; the lock let go,
what changed is on the accent, all else as before the press, and past motion.FADE the page as
opened afresh shows the new value, which config.toml holds.  A save refused after its wait,
config.toml changed meanwhile by another process, flashes nothing (the owner, 28 Nov 2026).

Black-box: `AK_BIN` in colour on a held `AK_MOTION_CLOCK`, judged by
tests/test_key_a_press_that_changes_a_value_flashes.py's `blinks` and `past`, the lock held
as tests/test_key_saving_roles_and_the_config_waits_with_the_rule.py holds it."""

from pathlib import Path
import re
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import plain
import test_key_a_press_on_the_model_grid_blinks_its_cell as grid
import test_key_a_press_that_changes_a_value_flashes as value_flashes
import test_key_saving_roles_and_the_config_waits_with_the_rule as saving

MODELS = {"fable": "claude", "opus": {"harness": "claude", "effort": "high"}}
SAVING = re.compile(r"  \S saving config *")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class APressWhoseSaveWaitedFlashesWhatItChanged(unittest.TestCase):
    opened, at, shows, settled, blinks, past = (
        value_flashes.APressThatChangesAValueFlashes.opened,
        value_flashes.APressThatChangesAValueFlashes.at,
        value_flashes.APressThatChangesAValueFlashes.shows,
        value_flashes.APressThatChangesAValueFlashes.settled,
        value_flashes.APressThatChangesAValueFlashes.blinks,
        value_flashes.APressThatChangesAValueFlashes.past)
    terminal = grid.APressOnTheModelGridBlinksItsCell.terminal
    held = saving.SavingTheConfigWaitsWithTheRule.held

    def saved_late(self, *keys):
        """`keys` typed with the config lock held until `saving config` stands over the page."""
        with self.held(self.home.path / ".agentkit", *keys):
            self.shows(lambda rows: any(SAVING.fullmatch(plain(row)) for row in rows))

    def on_opus(self):
        """`c` at rest on the held clock, the highlight on Opus 5.5's worker mark (off): the
        screen, Opus 5.5's row and the mark's cells."""
        self.move = ()
        self.opened(models=MODELS, workers=["fable"])
        self.move = ("Down", "Right")
        self.term.keys(*self.move)
        self.shows(lambda rows: any(
            plain(row).startswith("› Opus 5.5") and "□" in grid.cell_text(row) for row in rows))
        before = self.settled()
        opus = next(n for n, row in enumerate(before) if plain(row).startswith("› Opus 5.5"))
        return before, opus, grid.lit(before[opus])

    def test_a_mark_whose_save_waited_flashes_its_cell(self):
        before, opus, mark = self.on_opus()
        self.reached = lambda rows: plain(rows[opus]).startswith("›") and "■" in grid.cell_text(
            rows[opus])
        self.saved_late("Space")
        self.blinks(before, opus, mark)
        self.assertIn("■", grid.cell_text(self.past(opus)[opus]))
        self.assertIn("opus", akconfig.read(self.home)["defaults"]["workers"])

    def test_currency_whose_save_waited_flashes_its_row(self):
        self.move, self.reached = ("j",) * 30 + ("Enter",), lambda rows: any(
            plain(row).startswith("› Currency") for row in rows)
        before = self.opened("config_money")
        currency = next(n for n, row in enumerate(before) if plain(row).startswith("› Currency"))
        self.assertIn("$ US dollars", plain(before[currency]))
        self.saved_late("Space")
        self.blinks(before, currency, range(100))
        self.assertIn("€ euros", plain(self.past(currency)[currency]))
        self.assertEqual(akconfig.read(self.home)["money"], {"currency": "EUR"})

    def test_a_save_refused_after_its_wait_flashes_nothing(self):
        _, opus, _ = self.on_opus()
        with self.held(self.home.path / ".agentkit", "Space"):
            self.shows(lambda rows: any(SAVING.fullmatch(plain(row)) for row in rows))
            akconfig.write(self.home, MODELS, workers=["fable"], settings={"review_rounds": 2})
        # a flash would stand on the held clock, the screen under it unchanged till it passes
        after = self.shows(lambda rows: any(
            "config.toml changed since this screen read it" in plain(row) for row in rows))
        self.assertTrue(all(self.accent not in look for row in after for _, look in row))
        self.assertIn("□", grid.cell_text(after[opus]))
        self.assertEqual(akconfig.read(self.home)["defaults"]["workers"], ["fable"])
        self.assertEqual(akconfig.read(self.home)["review_rounds"], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
