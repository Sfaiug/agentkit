"""A mark fills through its own dim shape, and the spinner turns in cells the terminal draws.

The owner (10 Nov 2026): "in any terminal, on any operating system, ak should always look the
same."  A terminal borrows a character its font lacks from another font, at another size, and
few carry `▣`, `◉` or Braille: so half way, a mark set on `c` is its full shape in the ink its
open one has -- `□`, a dim `■`, `■` -- and one cleared goes the same way back, each after the
blink of its cell (tests/test_key_a_press_on_the_model_grid_blinks_its_cell.py);
and the spinner beside what ak waits on turns through the quadrants a terminal draws itself,
`▖▘▝▗`.

Black-box: the program `AK_BIN` names, in a person's terminal (tests/fixtures/akterm.py) with its
colours, its harnesses the fakes of tests/fixtures/fakeadapter.py, Claude Code's catalog held
while the test needs it waited on.  Its clock injected: `AK_MOTION_CLOCK` names a file of seconds
that stands still until the test moves it, so each motion is read off the screen at the moment
set, however late the host's load makes a frame; every byte the pane is written, from tmux's
`pipe-pane`, is looked through for a borrowed character.  Fails against `/bin/false`.
"""

import re
import shlex
import sys
from pathlib import Path
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import akconfig, aklooks, fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akterm import SERVER, Terminal

TURN = "▖▘▝▗"
SPIN = 0.1      # seconds each of the spinner's glyphs shows (motion.SPIN)
BORROWED = re.compile("[▣◉\u2800-\u28ff]")     # the old half marks, and every Braille cell


def highlighted(screen, name):
    """The highlighted line of the model `name`, or its line in a list open over them, on a screen
    captured in colour, as aklooks.looks reads it, or []."""
    return next((line for line in aklooks.looks(screen)
                 if re.match(rf"(› |│ [□■] ){name} ", aklooks.plain(line))), [])


def first(line):
    """The cells of the first mark on a model's `line`, its own the second, or []."""
    at = next((n for n, (char, _) in enumerate(line) if char in "□■"), 0)
    return line[at - 1:at + 2] if at else []


def marked(screen, name):
    """The first mark on the model `name`'s highlighted line and the ink of its own cell, as
    (ink, mark), or None: tmux may set that ink with any escape before it, the padding's own
    among them."""
    cells = first(highlighted(screen, name))
    return (aklooks.ink(cells[1][1]), cells[1][0]) if cells else None


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class MotionEveryFontCarries(unittest.TestCase):
    def setUp(self):
        self.home = Home()
        self.addCleanup(self.home.close)
        claude = fakeadapter.install(self.home, claude="pass", codex="pass")["claude"]
        self.held = claude.dir / "models.held"      # its catalog waits while this is there
        claude.script.write_text(claude.script.read_text().replace("exec ", (
            f'[ "$1" = models ] && while [ -e {shlex.quote(str(self.held))} ]; do sleep 0.05; '
            "done\nexec "), 1))
        akconfig.write(self.home, {"fable": "claude", "astra": "codex"})
        self.clock = self.home.root / "clock"
        self.at(1000)
        self.term = Terminal(self.home, size=(100, 30), env={"AK_MOTION_CLOCK": str(self.clock)})
        self.term.wait("esc leave")
        self.raw = self.home.root / "raw"
        piped = self.home.tmux("pipe-pane", "-O", "-t", self.term.pane, f"cat >>{self.raw}",
                               server=SERVER)
        self.assertEqual(piped.code, 0, piped.err)

    def at(self, seconds):
        """ak's motion at `seconds` from now on: its clock's file swapped whole, never read half
        written."""
        self.now = seconds
        new = self.clock.with_name("clock.new")
        new.write_text(repr(seconds))
        new.replace(self.clock)

    def shows(self, name, test):
        """The highlighted mark beside `name`, as `marked` reads it, once `test` holds of it."""
        deadline = time.monotonic() + 30
        while not ((got := marked(self.term.screen(colours=True), name))
                   and test(*got)):
            assert time.monotonic() < deadline, f"{name}'s mark never passed; it is {got!r}"
            time.sleep(0.05)
        return got

    def halved(self, name, empty):
        """Space on `name`, its mark read half way while the clock stands: `■` in `empty`, its
        open one's ink, never on the blink's accent.  A press that blinks the mark first
        (menu.blink) holds its characters as drawn, every cell on the accent the line's `›` is
        drawn in, until the clock moves: that alone moves the clock past the blink; any other
        mark, a partial accent or the highlight settling under the key among them, is waited
        past."""
        drawn = highlighted(self.term.screen(colours=True, blank=True), name)
        deadline = time.monotonic() + 30
        accent = next((f"48{part[2:]}" for part in drawn[0][1] if part.startswith("38;")), None)

        def is_half(screen):
            line = highlighted(screen, name)
            return (bool(line) and all(accent not in look for _, look in line)
                    and marked(screen, name) == (empty, "■"))

        self.term.keys("Space")
        while not is_half(screen := self.term.screen(colours=True, blank=True)):
            mark = first(highlighted(screen, name))
            if (mark and all(accent in look for _, look in mark)
                    and aklooks.plain(mark) == aklooks.plain(first(drawn))):
                self.at(self.now + 10)
                while not is_half(self.term.screen(colours=True, blank=True)):
                    assert time.monotonic() < deadline, f"{name}'s mark never halved after its blink"
                    time.sleep(0.05)
                return
            assert time.monotonic() < deadline, f"{name}'s line never blinked nor halved"
            time.sleep(0.05)

    def assertNothingBorrowed(self):
        out = self.raw.read_bytes().decode("utf-8", "replace")
        self.assertIsNone(BORROWED.search(out), out)

    def test_a_wait_turns_its_spinner_through_the_quadrants(self):
        self.term.keys("c", "j", "j", "j", "Enter")
        self.term.wait("› Claude Code")
        self.held.touch()
        self.addCleanup(self.held.unlink, missing_ok=True)
        self.term.keys("Enter")         # the wait begins now, on the clock as it stands
        for n, glyph in enumerate(TURN):
            self.at(1000 + (n + 0.5) * SPIN)
            self.term.wait(f"{glyph} reading the models claude offers")
        self.assertNothingBorrowed()

    def test_a_mark_fills_and_empties_through_its_full_shape_in_its_open_ink(self):
        self.term.keys("c", "j", "j")       # past Codex, to one that orchestrates nothing
        self.term.wait("› 6 Astra")
        self.at(self.now + 10)          # the page up; the clock moves past each key
        empty, _ = self.shows("6 Astra", lambda ink, mark: mark == "□")

        self.halved("6 Astra", empty)
        self.at(self.now + 10)
        full, _ = self.shows("6 Astra", lambda ink, mark: mark == "■" and ink != empty)

        self.halved("6 Astra", empty)
        self.at(self.now + 10)
        self.shows("6 Astra", lambda ink, mark: (ink, mark) == (empty, "□"))
        self.assertNothingBorrowed()

    def test_a_model_taken_in_and_out_of_its_list_has_its_mark_in_these_shapes_too(self):
        self.term.keys("c")
        self.term.drop("Claude Code")
        self.term.keys("Down")          # past Fable, the one it is open on
        empty, _ = self.shows("Opus 5.5", lambda ink, mark: mark == "□")
        for now in "■□":                # no half in a list: after its line's blink it is the other
            self.term.keys("Space")
            self.shows("Opus 5.5", lambda ink, mark: self.at(self.now + 1) or (
                mark, ink == empty) == (now, now == "□"))
            self.assertEqual("opus" in akconfig.read(self.home)["models"], now == "■")
        self.assertNothingBorrowed()


if __name__ == "__main__":
    unittest.main()
