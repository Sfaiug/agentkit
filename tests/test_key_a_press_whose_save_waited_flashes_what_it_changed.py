"""A press whose save waited flashes what it changed, as one saved at once does: Space on the
second model's worker mark on `c`, and on Money's `Currency` while its page still comes up,
each with the config lock (the directory config.toml is in) held, `saving config` standing over
the page; the lock let go, what changed is on the accent, all else as before the press, and
past motion.FADE the page as opened afresh shows the new value, which config.toml holds.  A
wait resized away and back flashes nothing, nor does a save refused after its wait, config.toml
changed meanwhile by another process, nor a seat's reviewer mark another window put on while
`saving <seat>'s roles` stood (the owner, 28 Nov 2026: "A press that changes nothing blinks
nothing").

Black-box: `AK_BIN` in colour on a held `AK_MOTION_CLOCK`, judged by
tests/test_key_a_press_that_changes_a_value_flashes.py's `blinks` and `past`, the lock held
as tests/test_key_saving_roles_and_the_config_waits_with_the_rule.py holds it."""

from contextlib import contextmanager
import json
from pathlib import Path
import re
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig
from fixtures.akbin import REAL_TMUX
from fixtures.aklooks import plain
import test_key_a_press_on_the_model_grid_blinks_its_cell as grid
import test_key_a_press_that_changes_a_value_flashes as value_flashes
from test_key_one_highlight import BLACK, SELECTION, grounds
import test_key_saving_roles_and_the_config_waits_with_the_rule as saving
from test_key_restart_says_restarting import SEAT

MODELS = {"fable": "claude", "opus": {"harness": "claude", "effort": "high"}}
SAVING = re.compile(r"  \S saving config *")
SHOWS = value_flashes.APressThatChangesAValueFlashes.shows


def row_of(rows, start):
    """The number of the row of `rows` that starts with `start`."""
    return next(n for n, row in enumerate(rows) if plain(row).startswith(start))


def accent_of(rows):
    """The accent as a background: the `›`'s colour."""
    mark = rows[row_of(rows, "›")][0][1]
    return next("48" + part[2:] for part in mark if part.startswith("38;"))


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class APressWhoseSaveWaitedFlashesWhatItChanged(unittest.TestCase):
    opened, at, shows, settled, blinks, past = (
        value_flashes.APressThatChangesAValueFlashes.opened,
        value_flashes.APressThatChangesAValueFlashes.at, SHOWS,
        value_flashes.APressThatChangesAValueFlashes.settled,
        value_flashes.APressThatChangesAValueFlashes.blinks,
        value_flashes.APressThatChangesAValueFlashes.past)
    terminal = grid.APressOnTheModelGridBlinksItsCell.terminal
    held = saving.SavingTheConfigWaitsWithTheRule.held

    @contextmanager
    def saving(self, *keys):
        """`keys` typed with the config lock held, from once `saving config` stands over the
        page until the block ends."""
        with self.held(self.home.path / ".agentkit", *keys):
            self.shows(lambda rows: any(SAVING.fullmatch(plain(row)) for row in rows))
            yield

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
        opus = row_of(before, "› Opus 5.5")
        return before, opus, grid.lit(before[opus])

    def on_currency(self):
        """Money opened from `c` at rest, coming up on the held clock: the screen as it stands
        part way, and Currency's row."""
        self.move = ()
        rest = self.opened()
        # Walk down one row at a time so `› Money` is reached with no queued keys left behind:
        # overshooting past it onto `Your runs` and stepping back with `k` lets `shows` match
        # `› Money` on the way down while `k` still lands after `settled()` advances the clock,
        # stranding the highlight's glow on the held clock.
        steps = 0
        while not any(plain(row).startswith("› Money") for row in rest):
            at = row_of(rest, "›")
            self.term.keys("j")
            steps += 1
            rest = self.shows(lambda rows: any(
                n != at and plain(row).startswith("›") for n, row in enumerate(rows)))
        self.settled()
        self.page, self.move, self.reached = "config_money", ("j",) * steps + ("Enter",), lambda rows: any(
            plain(row).startswith("› Currency") for row in rows)
        self.term.keys("Enter")
        was = None
        while (rows := self.shows(self.reached)) != was:
            was = time.sleep(0.2) or rows
        self.assertIn("$ US dollars", plain(rows[row_of(rows, "› Currency")]))
        return rows, row_of(rows, "› Currency")

    def test_a_mark_whose_save_waited_flashes_its_cell(self):
        before, opus, mark = self.on_opus()
        self.reached = lambda rows: plain(rows[opus]).startswith("›") and "■" in grid.cell_text(
            rows[opus])
        with self.saving("Space"):
            pass
        self.blinks(before, opus, mark)
        self.assertIn("■", grid.cell_text(self.past(opus)[opus]))
        self.assertIn("opus", akconfig.read(self.home)["defaults"]["workers"])

    def test_currency_whose_save_waited_flashes_its_row_over_the_page_coming_up(self):
        before, currency = self.on_currency()
        with self.saving("Space"):
            pass
        self.blinks(before, currency, range(100))
        self.assertIn("€ euros", plain(self.past(currency)[currency]))
        self.assertEqual(akconfig.read(self.home)["money"], {"currency": "EUR"})

    def test_a_wait_resized_away_and_back_flashes_nothing(self):
        _, currency = self.on_currency()
        with self.saving("Space"):
            for width in (70, 100):
                self.term.resize(width, 30)
                # the wait drawn at that width: tmux shows a row's cells past a narrower one
                # again as it widens, the wall clock (`#####`) then twice
                self.shows(lambda rows: len(header := plain(rows[0]).rstrip()) == width
                           and re.fullmatch(r"agentkit · config · money · saving +#####", header))
        # a flash would stand on the held clock, its row showing dollars till it passes
        after = self.shows(lambda rows: "€ euros" in plain(rows[currency]))
        self.assertTrue(all(self.accent not in look for _, look in after[currency]))

    def test_a_save_refused_after_its_wait_flashes_nothing(self):
        _, opus, _ = self.on_opus()
        with self.saving("Space"):
            akconfig.write(self.home, MODELS, workers=["fable"], settings={"review_rounds": 2})
        # a flash would stand on the held clock, the screen under it unchanged till it passes
        after = self.shows(lambda rows: any(
            "config.toml changed since this screen read it" in plain(row) for row in rows))
        self.assertTrue(all(self.accent not in look for row in after for _, look in row))
        self.assertIn("□", grid.cell_text(after[opus]))
        self.assertEqual(akconfig.read(self.home)["defaults"]["workers"], ["fable"])
        self.assertEqual(akconfig.read(self.home)["review_rounds"], 2)


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class AMarkAnotherWindowMadeWhileItsSaveWaitedFlashesNothing(unittest.TestCase):
    setUp, at, held = (saving.SavingASeatsRolesWaitsWithTheRule.setUp,
                       saving.SavingASeatsRolesWaitsWithTheRule.at,
                       saving.SavingASeatsRolesWaitsWithTheRule.held)
    shows = SHOWS

    def test_a_reviewer_mark_put_on_meanwhile_flashes_nothing(self):
        # Opus 5.5 orchestrates and builds: four Rights land on its reviewer mark, off
        self.term.keys("Right", "Right", "Right", "Right")
        on_mark = lambda rows: any(
            plain(row).startswith("› Opus 5.5") and "□" in grid.cell_text(row) for row in rows)
        self.shows(on_mark)
        self.at(1010.0)
        before = self.shows(lambda rows: on_mark(rows)
                            and grounds(rows) <= {None, BLACK, SELECTION})
        opus, accent = row_of(before, "› Opus 5.5"), accent_of(before)
        mark = grid.lit(before[opus])
        with self.held(self.state / f".session-{SEAT}.lock", "Space"):
            self.shows(lambda rows: any(f"saving {SEAT}'s roles" in plain(row) for row in rows))
            record = json.loads(self.record.read_text())
            self.record.write_text(json.dumps({**record, "reviewers": [*record["reviewers"],
                                                                        "opus"]}))
        # a flash would stand on the held clock over the mark as drawn, `□`
        after = self.shows(lambda rows: "■" in "".join(rows[opus][cell][0] for cell in mark))
        self.assertTrue(all(accent not in look for _, look in after[opus]))
        self.assertEqual(json.loads(self.record.read_text())["reviewers"], ["astra", "opus"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
