"""A press whose save waited flashes what it changed, as one saved at once does: Space on the
second model's worker mark on `c`, and → on Settings' `Review rounds` while its page still comes up,
each with the config lock (the directory config.toml is in) held, `saving config` standing in the
page's key line's place; the lock let go, what changed, the arrow on Settings, is on the accent,
every other row as before the press, and past motion.FADE the page as opened afresh shows the new
value, which config.toml holds. A wait resized away and back flashes nothing, nor does a save
refused after its wait, config.toml changed meanwhile by another process, nor a seat's reviewer
mark another window put on while `saving <seat>'s roles` stood (the owner, 28 Nov 2026: "A press
that changes nothing blinks nothing").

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
from fixtures.akterm import Terminal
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
    held = saving.SavingTheConfigWaitsWithTheRule.held

    def terminal(self):
        """`c`, a login's meter over it, or Settings opened from it, in a terminal of its own."""
        self.fakes["claude"].answer("usage", '{"meters": [{"name": "weekly", "used": 20}]}')
        self.home.ak("usage")       # read before it opens: a first reading moves the page down
        if not self.page:
            return grid.APressOnTheModelGridBlinksItsCell.terminal(self)
        term = Terminal(self.home, size=(100, 30), env={
            "COLORTERM": "truecolor", "AK_MOTION_CLOCK": str(self.clock)})
        term.open("Settings")
        term.wait("› Review rounds")
        return term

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

    def on_limits(self):
        """Settings coming up on the held clock: the screen part way, but `Review rounds`' row as
        at rest, which is how its arrow's flash writes it (menu.blink), and that row's number."""
        rest = self.opened("config_settings")
        self.term.keys("Escape")
        self.term.wait("› Settings")
        self.term.keys("Enter")
        was = None
        while (rows := self.shows(lambda rows: any(
                plain(row).startswith("› Review rounds") for row in rows))) != was:
            was = time.sleep(0.2) or rows
        rounds = row_of(rows, "› Review rounds")
        return [*rows[:rounds], rest[rounds], *rows[rounds + 1:]], rounds

    def test_a_mark_whose_save_waited_flashes_its_cell(self):
        before, opus, mark = self.on_opus()
        self.reached = lambda rows: plain(rows[opus]).startswith("›") and "■" in grid.cell_text(
            rows[opus])
        with self.saving("Space"):
            pass
        self.blinks(before, opus, mark)
        self.assertIn("■", grid.cell_text(self.past(opus)[opus]))
        self.assertIn("opus", akconfig.read(self.home)["defaults"]["workers"])

    def test_the_page_stands_while_its_save_waits(self):
        before, *_ = self.on_opus()
        keys = row_of(before, "  ↑↓")
        with self.saving("Space"):      # its key line alone gives way
            self.shows(lambda rows: rows[2:keys] == before[2:keys] and SAVING.fullmatch(
                plain(rows[keys])))

    def test_a_step_whose_save_waited_flashes_its_arrow_over_the_page_coming_up(self):
        before, rounds = self.on_limits()
        with self.saving("Right"):
            pass
        self.blinks(before, rounds, [plain(before[rounds]).index("▸")])
        self.assertIn("◂ 4 ▸", plain(self.past(rounds)[rounds]))
        self.assertEqual(akconfig.read(self.home)["review_rounds"], 4)

    def test_a_wait_resized_away_and_back_flashes_nothing(self):
        _, opus, _ = self.on_opus()
        with self.saving("Space"):
            for width in (70, 100):
                self.term.resize(width, 30)
                # the wait drawn at that width: tmux shows a row's cells past a narrower one
                # again as it widens, the wall clock (`#####`) then twice
                self.shows(lambda rows: len(header := plain(rows[0]).rstrip()) == width
                           and re.fullmatch(r"agentkit · config · saving +#####", header))
        # a flash would stand on the held clock, its row showing `□` till it passes
        after = self.shows(lambda rows: "■" in grid.cell_text(rows[opus]))
        self.assertTrue(all(self.accent not in look for _, look in after[opus]))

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
