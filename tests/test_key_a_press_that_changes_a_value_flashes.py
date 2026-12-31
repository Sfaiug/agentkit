"""A press on a `c` page that changed something blinks where it landed while the clock stands:
Space on Weekly audit's `On`, highlighted or clicked with the highlight on `Orchestrator`, that row on the
accent, column 1 to the layout's last; → or ← on Settings' `Review rounds` its `▸` or `◂`; the rest
as before; of Space twice the second ends the first's blink.  Past motion.FADE and what moves after,
the page as opened afresh (the owner, 12 and 28 Nov 2026); a press that changes nothing is held
in tests/test_a_press_that_changes_nothing_blinks_nothing.py.
Black-box (tests/fixtures/akterm.py): each screen whole from tmux, the clock in AK_MOTION_CLOCK."""

import re
import sys
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.aklooks import looks, plain
from fixtures.akterm import Terminal
from test_key_one_highlight import BLACK, COMES, SELECTION, grounds

WALL = re.compile(r"\d\d:\d\d")


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class APressThatChangesAValueFlashes(unittest.TestCase):
    def opened(self, page=None, models=None, workers=None, **settings):
        """`page` at rest over a config with `settings`: what it shows; the accent, the `›`'s."""
        self.home = Home()
        self.addCleanup(self.home.close)
        models = models or {"fable": "claude"}
        harnesses = {spec if isinstance(spec, str) else spec["harness"] for spec in models.values()}
        self.fakes = fakeadapter.install(self.home, **dict.fromkeys(harnesses, "pass"))
        akconfig.write(self.home, models, workers=workers, settings=settings)
        self.page, self.clock = page, self.home.root / "clock"
        self.at(1000)
        self.term = self.terminal()
        rest = self.settled()
        mark = next(row[0][1] for row in rest if plain(row).startswith("›"))
        self.accent = next("48" + part[2:] for part in mark if part.startswith("38;"))
        return rest

    def terminal(self):
        """The page in a terminal of its own once drawn: it comes up from that moment."""
        term = Terminal(self.home, size=(100, 30), page=self.page, env={
            "COLORTERM": "truecolor", "AK_MOTION_CLOCK": str(self.clock)})
        term.wait("esc back")
        return term

    def at(self, seconds):
        """ak's motion at `seconds` from now on, its clock's file swapped whole."""
        self.now = seconds
        (new := self.clock.with_name("clock.new")).write_text(repr(seconds))
        new.replace(self.clock)

    def shows(self, test, term=None):
        """The screen, [(character, look)] a row, its wall clock aside, once `test` of it holds."""
        deadline = time.monotonic() + 30
        while True:
            rows = looks((term or self.term).screen(colours=True, blank=True))
            for wall in WALL.finditer(plain(rows[0])):
                rows[0][wall.start():wall.end()] = [("#", frozenset())] * 5
            if test(rows):
                return rows
            self.assertLess(time.monotonic(), deadline,
                            f"never so:\n{(term or self.term).screen()}")
            time.sleep(0.05)

    def settled(self, term=None, name=None):
        """Two identical views of the complete page with every highlight at rest."""
        self.at(self.now + 10)
        name = name or ({"config_audit": "config · weekly audit"}.get(self.page)
                        or (f"config · {self.page.removeprefix('config_').removesuffix('_page').replace('_', ' ')}"
                            if self.page else "agentkit · config"))

        def rested(rows):
            if name not in plain(rows[0]):
                return False
            if grounds(rows) <= {None, BLACK, SELECTION}:
                return True
            # The last key on the way to Your runs and back can start
            # another glow after the first tick.
            self.at(self.now + 1)
            return False

        was = None
        while (rows := self.shows(rested, term)) != was:
            was = time.sleep(0.2) or rows
        return rows

    def blinks(self, before, row, cells):
        """Wait for `cells` of `row` on the accent, their characters and all else as `before`."""
        but = lambda rows: [[char if number == row and cell in cells else (char, look) for cell,
                             (char, look) in enumerate(line)] for number, line in enumerate(rows)]
        self.shows(lambda rows: but(rows) == but(before) and all(
            self.accent in rows[row][cell][1] for cell in cells))

    def past(self, row, reach=None):
        """The page opened afresh, the clock moved on at each look till the blink on `row` ends."""
        self.shows(lambda rows: self.at(self.now + 1) or all(
            self.accent not in look for _, look in rows[row]))
        self.at(self.now + 10)
        fresh = self.terminal()
        if reach:
            self.settled(fresh)
            reach(fresh)
        target = self.settled(fresh)
        return self.shows(lambda rows: rows == target)

    def test_a_flipped_mark_blinks_its_row(self):
        first = self.opened("config_audit")
        on = next(n for n, row in enumerate(first) if plain(row).startswith("› On "))
        self.term.keys("Space")
        self.blinks(first, on, range(100))
        self.assertNotEqual(plain(self.past(on)[on]), plain(first[on]))
        self.term.keys("j")
        # the highlight moves from the moment it is drawn at: on its way while the clock stands,
        # landed once it moves, On's and Orchestrator's ends then swapped.  Each waited for by what it
        # shows, as a loaded host draws late and tmux is read part way through a draw: its rows,
        # the keys' line too, show it landed, then its frame writes it on its way over them,
        # Orchestrator then On (motion.Clock.light), so On's end off the background ends the draw.
        ends = lambda rows: (rows[on][-1], rows[on + 1][-1])
        landed = ends(first)[::-1]
        self.shows(lambda rows: "› Orchestrator" in plain(rows[on + 1]) and rows[on][-1] != landed[0])
        self.at(self.now + 10)
        before = self.shows(lambda rows: ends(rows) == landed)
        self.term.type(f"\x1b[<0;3;{on + 1}M\x1b[<0;3;{on + 1}m")
        self.blinks(before, on, range(100))
        self.assertEqual(plain(self.past(on)[on]), plain(first[on]))

    def test_a_step_blinks_the_arrow_it_went_through(self):
        off = self.opened("config_settings", review_rounds=0)
        rounds = next(n for n, row in enumerate(off) if "Review rounds" in plain(row))
        self.term.keys("Right")
        self.blinks(off, rounds, [plain(off[rounds]).index("▸")])
        one = self.past(rounds)
        self.assertIn("◂ 1 ▸", plain(one[rounds]))
        self.term.keys("Left")
        self.blinks(one, rounds, [plain(one[rounds]).index("◂")])
        self.assertEqual(plain(self.past(rounds)[rounds]), plain(off[rounds]))

    def test_a_second_press_ends_the_first_s_blink(self):
        first = self.opened("config_audit")
        on = next(n for n, row in enumerate(first) if plain(row).startswith("› On "))
        self.term.keys("Space")
        self.blinks(first, on, range(100))
        flipped = self.past(on)
        self.term.keys("Space")                 # the clock standing throughout
        self.blinks(flipped, on, range(100))
        # pressed once the first's save is over: a key sent during a save past motion.WAIT
        # is let go (menu._saving)
        self.term.keys("Space")
        self.blinks(first, on, range(100))

    def test_settled_waits_for_a_moving_highlight_to_land(self):
        # Two identical mid-glow captures 0.2 s apart on a loaded host must not fool settled().
        with tempfile.TemporaryDirectory() as tmp:
            self.page, self.clock = None, Path(tmp) / "clock"
            self.at(1000)
            mid = f"agentkit · config   03:00\n\x1b[{BLACK}m─\n\x1b[{SELECTION}m○\x1b[{COMES}m□\x1b[0m\n"
            rest = f"agentkit · config   03:00\n\x1b[{BLACK}m─\n\x1b[{BLACK}m○\x1b[{SELECTION}m□\x1b[0m\n"
            frames = [mid, mid, rest, rest]
            term = type("FakeTerm", (), {
                "screen": lambda *_, **__: frames.pop(0) if len(frames) > 1 else frames[0]})()
            with patch.object(time, "sleep", return_value=None):
                got = self.settled(term)
        self.assertEqual(grounds(got), {None, BLACK, SELECTION})

    def test_settled_advances_a_highlight_started_after_its_first_tick(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.page, self.clock = None, Path(tmp) / "clock"
            self.at(1000)
            ticks = []

            def screen(**kwargs):
                ticks.append(self.now)
                self.assertLessEqual(len(ticks), 4, "highlight left on a held clock")
                colour = COMES if self.now == ticks[0] else SELECTION
                return f"agentkit · config   03:00\n\x1b[{colour}m› Money\x1b[0m\n"

            with patch.object(time, "sleep", return_value=None):
                got = self.settled(Mock(screen=screen))
            self.assertIn(SELECTION, grounds(got))
            self.assertEqual(ticks[-2], ticks[-1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
