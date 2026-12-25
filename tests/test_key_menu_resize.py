"""The menu fits the terminal it is on: narrow when it shrinks, and never wider than 120 columns.

A person resizes a window, or opens ak on a phone at 40 columns: the menu redraws at once in its
narrow form, every line within the screen, each subscription on a line of its own, a seat's
progress line under its row and the keys wrapped whole.  On a wide monitor the frame and every
seat's row stop at 120 columns, all on one right edge (the owner, 25 Dec 2026).  The
terminal is tmux (tests/fixtures/akterm.py), resized as a person's window is.
"""

from pathlib import Path
import re
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import fakeadapter
from fixtures.akbin import REAL_TMUX, Home
from fixtures.akseat import Seat
from fixtures.measured import measured_menu

WEEK = 7 * 24 * 3600
CLOCK = re.compile(r"^agentkit +\d\d:\d\d$")
RULE = "^─{%d}$"           # the rule under the header
# what its state is kept beside: the room of the options, which stand there once it is lit
FIX = "atoll-fix  Fable 5.1 xhigh" + " " * 19 + "● working"
NARROW_FIX = "atoll-fix  Fable 5.1  ● working"     # its effort gives way, whole


def shown(screen):
    return screen.split("\n")


def settled(screen):
    """Every seat says its word and the plan its count: the first frame comes before both."""
    return all(part in screen for part in ("! needs you", "● working", "3 of 7", "esc leave"))


def framed(width):
    """A wait's test: the menu drawn whole and settled at `width`, its header and rule that wide
    and no line wider.  What a test asserts of a screen is what it waits for: a frame on its way
    when the terminal shrinks lands wrapped at the new width, its 100-column key line as the
    40-column form's two, and the terminal may be read part way through the draw after it."""
    def drawn(screen):
        lines = shown(screen)
        return (settled(screen) and CLOCK.match(lines[0]) and len(lines[0]) == width
                and re.match(RULE % width, lines[1]) and all(len(line) <= width for line in lines))
    return drawn


def narrow(screen):
    """The menu drawn whole at 40 columns in its narrow form: each subscription on a line of its
    own, a seat's progress line under its row and the keys wrapped whole."""
    lines = shown(screen)
    return (framed(40)(screen) and "  Claude   ━━━━──────────────   21% left" in lines
            and "  ChatGPT  ━━━━━━━━━━━━╸─────   69% left" in lines
            and re.search(rf"^›  1   {re.escape(NARROW_FIX)}\n    ━+╸?─* 3 of 7$", screen, re.M)
            and [line for line in lines if line.strip()][-2:]
            == ["  ↑↓←→ move   ⏎ open   n new   c config", "  esc leave"])


@unittest.skipUnless(REAL_TMUX, "no tmux installed")
class MenuWidth(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.home = Home()
        cls.addClassCleanup(cls.home.close)
        fakeadapter.install(cls.home, claude="pass", codex="pass")
        atoll = cls.home.path / "code" / "atoll"
        (atoll / ".git").mkdir(parents=True)
        # Seats are numbered in the order they were made, the highlight on the first.
        for name, screen, made in (("atoll-fix", "claude-working-pane.txt", 1200),
                                   ("atoll-ask", "claude-question-pane.txt", 600)):
            Seat(cls.home, name, model="fable", screen=screen, cwd=atoll,
                 record={"repo": str(atoll), "created": int(time.time()) - made})
        cls.home.write(".agentkit/state/plan-atoll-fix.md",
                       "".join(f"- [x] step {n}\n" for n in range(1, 4))
                       + "".join(f"- [ ] step {n}\n" for n in range(4, 8)))
        cls.home.write(".agentkit/state/usage.json", {"fetched_at": time.time(), "providers": {
            "anthropic": {"meters": [{"name": "weekly_all", "used": 79}]},
            "openai": {"meters": [{"name": "weekly", "used": 31, "window_secs": WEEK}]}}})

    def menu(self, width, drawn=settled):
        term = measured_menu(self, self.home, size=(width, 30), ready=None)
        return term, shown(term.wait(drawn))

    def test_a_resize_to_40_columns_redraws_the_menu_in_its_narrow_form(self):
        term, _ = self.menu(100)
        term.resize(40, 30)
        term.wait(narrow)

    def test_past_120_columns_the_frame_and_every_seat_s_row_stop_at_120(self):
        _, lines = self.menu(170, framed(120))
        wide = next(line for line in lines if FIX in line)
        self.assertTrue(wide.endswith(" 3 of 7"), wide)
        self.assertEqual(len(wide), 120)
        # A terminal of its own: one shrunk from 170 keeps the old row, cut by tmux, until a draw.
        # A working seat's line fills smoothly, so only where it runs is the same.
        _, lines = self.menu(120)
        self.assertEqual(layout(next(line for line in lines if FIX in line)), layout(wide))


def layout(row):
    """The row with its progress line as the cells it takes, however much of it is filled."""
    return re.sub(r"[━╸─]+", lambda line: f"<{len(line[0])} cells>", row)


if __name__ == "__main__":
    unittest.main()
