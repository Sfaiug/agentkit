"""Every mark in ak fills when set and empties when cleared, and a refused one shakes.

On the `c` screen, the `n` screen and a project's feature switches a mark goes `□`, its full
shape in the colour its open one has, `■` -- under the keys, on the selection as it is -- over
two frames, 100 ms, and back the same way, saved at the key; one ak refuses nudges
a cell left, right, left and back over 240 ms, the reason under the rows and nothing saved.
All of it is on the menu's one clock, beside the rule gliding while a project's
switches are asked, and the cell a click lit stays lit through it; a key during it ends it on
its last frame.

Each screen runs in a child on a pty of its own through the harness of its own test --
tests/test_config_matrix.py's `c` on the seat `fix-api`, tests/test_new_session_screen.py's
menu for `n`, tests/test_features_screen.py's menu over a fake ACME project -- each in a
temporary HOME, the catalog, meters and project command faked as there.  The cells a frame
writes are read back from where it places the cursor.  Nothing here reads or writes the
owner's ~/.agentkit, and the only process signalled is each test's own child.
The unit clock tests sample every phase; a descheduled pty child may skip intermediate frames
but must reach the last one.
"""

import json
import os
import re
import time
import unittest
from unittest.mock import patch

import test_features_screen as features
import test_new_session_screen as new_session
from test_config_matrix import CHILD, RIGHT, SPACE, Screen, down, highlighted, lit, row
from agentkit import motion, terminal, themes

PLACE = re.compile(r"\x1b\[(\d+);(\d+)H")      # where a frame writes a cell
MARKS = "●○■□—"
# the background the pointer lights a cell on, in the true colour a terminal of 256 takes, on the
# dark one a pty answers with
LIT = "48;2;" + ";".join(map(str, bytes.fromhex(themes.ROLES["selection"][themes.BLACK]))) + "m"

# Each finite animation is bracketed outside terminal.over so markers never enter terminal._OVER
# (which terminal.put_back replays after a slow save's wait screen), and idle poll timers never
# cut a running toggle off mid-flight.
OBSERVE = r'''
import sys
from agentkit import menu, motion, terminal
terminal.TICK = 3600
start, frame, moving, over = motion.Clock.start, motion.Clock.frame, menu.moving, terminal.over
pending = []
def finite(clock):
    return any(until is not None for _, until in clock.cells.values())
def started(clock, cells, animation, until=None, **kwargs):
    if until is not None and not getattr(clock, "test_moving", False):
        clock.test_moving = "start"
    return start(clock, cells, animation, until, **kwargs)
def framed(clock):
    out = frame(clock)
    if getattr(clock, "test_moving", False) == "start":
        clock.test_moving = True
        pending.append("start")
    if getattr(clock, "test_moving", False) and not finite(clock):
        clock.test_moving = False
        pending.append("settled")
    return out
def overed(frame, rows=""):
    events, pending[:] = list(pending), []
    if "start" in events:
        sys.stdout.write("<motion started>")
    over(frame, rows)
    if "settled" in events:
        sys.stdout.write("<motion settled>")
    if events:
        sys.stdout.flush()
def settled(clock, wake=None, timeout=menu.TICK, going=None, rest=True):
    if finite(clock):
        timeout = 3600
    return moving(clock, wake=wake, timeout=timeout, going=going, rest=rest)
motion.Clock.start, motion.Clock.frame, menu.moving, terminal.over = started, framed, settled, overed
'''


class Screens(unittest.TestCase):
    def setUp(self):
        create = Screen
        self.enterContext(patch(__name__ + ".Screen", side_effect=lambda *args, child=CHILD,
                               **kwargs: create(*args, child=child.replace(
                                   "with closing(", OBSERVE + "\nwith closing(", 1), **kwargs)))
        for module in (features, new_session):
            extra = "menu.TICK = 3600\n" if module is features else ""
            self.enterContext(patch.object(module, "CHILD", module.CHILD.replace(
                "sys.exit(", OBSERVE + "\n" + extra + "sys.exit(", 1)))
        self.enterContext(patch.object(features, "FAKE", features.FAKE.replace(
            'if sys.argv[1] == "list":', 'if sys.argv[1] == "list":\n'
            '    if (here / "list.hold").exists(): (here / "list.held").touch()\n'
            '    while (here / "list.hold").exists(): time.sleep(.01)')))


def written(screen, mark):
    """Every cell written by the motion since `mark`: [(row, column, what it shows, as written)]."""
    _, found, chunk = screen.text()[mark:].partition("<motion started>")
    screen.case.assertTrue(found, f"missing motion start:\n{screen.text()[mark:][-3000:]!r}")
    chunk = chunk.split("<motion settled>")[0]
    parts, cells = PLACE.split(chunk), []
    for at, column, text in zip(parts[1::3], parts[2::3], parts[3::3]):
        text = text.split("\x1b[H")[0]            # a whole draw after it is no frame's
        cells.append((int(at), int(column), terminal.ANSI.sub("", text), text))
    return [cell for cell in cells if cell[1] > 1]      # column 1: a row a draw wrote


def until(screen, ready, what):
    deadline = time.monotonic() + 15
    while not ready():
        screen.case.assertLess(time.monotonic(), deadline,
                               f"timed out waiting for {what}:\n{screen.text()[-3000:]!r}")
        time.sleep(.01)


def moved(screen, keys):
    mark = len(screen.text())
    os.write(screen.master, keys)
    def settled():
        _, found, after = screen.text()[mark:].partition("<motion started>")
        return found and "<motion settled>" in after
    until(screen, settled, "motion to settle")
    return written(screen, mark)


def glyphs(cells, number):
    """The marks the frames wrote on screen row `number`, in order."""
    return [char for at, _, text, _ in cells if at == number for char in text if char in MARKS]


def shifts(cells, number, column):
    """How far each frame on screen row `number` put its mark from `column`, where it is drawn."""
    return [first + next(at for at, char in enumerate(text) if char in MARKS) - column
            for at, first, text, _ in cells if at == number]


def landed(case, actual, expected):
    """The frames a pty saw stay in order and land, even if its child was descheduled."""
    # A pause before Clock.start can skip the whole animation; the full draw already landed.
    if actual:
        case.assertEqual(actual[-1:], expected[-1:])
    remaining = iter(expected)
    for frame in actual:
        case.assertIn(frame, remaining, f"{actual} is not a subsequence of {expected}")


def click(column, number):
    """The left button down and up at `column` on screen row `number`, as mode 1006 reports it."""
    return f"\x1b[<0;{column};{number}M\x1b[<0;{column};{number}m".encode()


def lit_through(case, cells, number):
    """Every frame on screen row `number` shows the clicked cell as the draw did: on the
    selection, the one light the keys and the pointer share, never reversed."""
    frames = [written for at, _, _, written in cells if at == number]
    for frame, written in enumerate(frames):
        with case.subTest(frame=frame):
            case.assertIn(LIT, written)
            case.assertNotIn("\x1b[7m", written)


def mark_column(line, number):
    """The terminal column of a drawn line's `number`th mark, counted from 1."""
    return [at for at, char in enumerate(line, 1) if char in MARKS][number]


def numbered(lines, name):
    """(the terminal row, the line) of the first line `name` is on."""
    return next((number, line) for number, line in enumerate(lines, 1) if name in line)


class Frames(unittest.TestCase):
    """What each motion shows at each moment of its clock."""

    def setUp(self):
        self.enterContext(patch.object(terminal, "colour_depth", return_value=24))
        # Clock.start drops animations whose `until` has passed; freeze the clock for unit checks.
        self.enterContext(patch.object(motion, "moment", return_value=100.0))

    def animation(self, start, before, cell):
        clock, since = motion.Clock(), motion.moment()
        start(clock, 5, since, before)
        (at, until), = [clock.cells[cell]]
        return at, until - since, since

    def test_a_mark_fills_and_empties_over_two_frames_in_100_ms(self):
        for before, after, kind, half in (
                ("□", "■", "accent", terminal.toggle("■", 4, "dim")),
                ("■", "□", "dim", terminal.toggle("■", 4, "dim")),
                ("○", "●", None, terminal.toggle("●", 4, "dim")),
                ("●", "○", "dim", terminal.toggle("●", 4, "dim")),
                ("▒", "■", "accent", terminal.toggle("■", 4, "dim")),     # continue with to main
                ("●", "▒", "accent", terminal.toggle("▒", 4, "dim"))):
            with self.subTest(before=before, after=after, kind=kind):
                at, lasts, since = self.animation(motion.toggled(after, 4, kind, False, 10),
                                                  before, (5, 10))
                self.assertAlmostEqual(lasts, 0.1)
                # the frame the draw writes, and the one a frame later, each its whole column
                self.assertEqual([at(since + t) for t in (0, motion.FRAME)],
                                 [half, terminal.toggle(after, 4, kind)])

    def test_a_refused_mark_nudges_left_right_left_and_back_in_240_ms(self):
        at, lasts, since = self.animation(motion.toggled("■", 4, None, False, 10), "■", (5, 9))
        self.assertAlmostEqual(lasts, 0.24)
        frames = [at(since + t) for t in (0, 0.07, 0.13, 0.19, 0.24)]
        self.assertEqual([text.index("■") - 2 for text in frames], [-1, 1, -1, 0, 0])
        self.assertEqual(frames[-1], "  ■   ")      # back where the draw has it

    def test_without_utf8_a_mark_lands_at_once(self):
        clock = motion.Clock()
        motion.toggled("x", 4, None, False, 10)(clock, 5, motion.moment(), ".")
        self.assertEqual(clock.cells, {})


class ConfigScreen(Screens):
    def test_a_mark_fills_when_set_and_empties_when_cleared(self):
        screen = Screen(self)
        screen.frame()
        number, line = row(screen.press(RIGHT, lambda lines: lit(lines, "fable") == "□"), "fable")
        column = mark_column(line, 1)
        cells = moved(screen, SPACE)
        landed(self, glyphs(cells, number), ["■", "■"])
        self.assertLessEqual({at for at, _, _, _ in cells}, {number})
        self.assertEqual(screen.record()["workers"], ["opus", "astra", "fable"])
        cells = moved(screen, click(column, number))
        landed(self, glyphs(cells, number), ["■", "□"])
        landed(self, shifts(cells, number, column), [0, 0])     # in place, no nudge
        lit_through(self, cells, number)
        self.assertEqual(screen.record()["workers"], ["opus", "astra"])
        screen.leave()

    def test_a_refused_mark_shakes_and_nothing_is_saved(self):
        # new seats' Astra leaving the builders leaves Opus, which cannot run
        screen = Screen(self, session=None, child=down("opus"))
        number, line = row(screen.frame(), "astra")
        before = screen.path.read_bytes()
        cells = moved(screen, click(mark_column(line, 1), number))
        self.assertIn("  Opus 5.5 cannot build: not logged in", screen.frame())
        landed(self, glyphs(cells, number), ["■"] * 4)
        landed(self, shifts(cells, number, mark_column(line, 1)), [-1, 1, -1, 0])
        lit_through(self, cells, number)
        self.assertEqual(screen.path.read_bytes(), before)
        screen.leave()

    def test_a_refusal_can_skip_frames(self):
        # A scheduler pause can outlast the shake without changing the refusal or its landing.
        delayed = """
import time
from agentkit import motion
wait_key = menu.wait_key
def delayed_wait_key(prompt, timeout=None, wake=None):
    key = wait_key(prompt, timeout, wake)
    if key is None and timeout is not None and timeout <= motion.FRAME:
        time.sleep(motion.SHAKE)
    return key
menu.wait_key = delayed_wait_key
with closing("""
        create = Screen
        with patch(__name__ + ".Screen", side_effect=lambda *args, child, **kwargs:
                   create(*args, child=child.replace("with closing(", delayed, 1), **kwargs)):
            self.test_a_refused_mark_shakes_and_nothing_is_saved()

class NewSessionScreen(Screens):
    def picker(self):
        screen = new_session.Screen(self)
        screen.menu()
        screen.models()
        screen.picker()
        mark = len(screen.text())
        screen.send(new_session.DOWN + RIGHT * 2)       # Opus's exec, past its orch effort
        return screen, screen.picker(
            lambda lines: new_session.full("opus") in highlighted(lines) and "␣ mark" in lines[-1],
            after=mark)

    def test_a_mark_empties_when_cleared_and_fills_when_set(self):
        screen, lines = self.picker()
        number, line = numbered(lines, new_session.full("opus"))
        cells = moved(screen, new_session.SPACE)
        landed(self, glyphs(cells, number), ["■", "□"])
        cells = moved(screen, click(mark_column(line, 1), number))
        landed(self, glyphs(cells, number), ["■", "■"])
        lit_through(self, cells, number)
        screen.start()
        screen.saw("<created new opus astra,opus opus,astra>")
        screen.leave()

    def test_the_last_reviewer_empties_and_the_seat_is_made_with_none(self):
        screen, lines = self.picker()
        # Wait for Opus's clear motion to settle so its marker cannot satisfy Astra's move below.
        moved(screen, RIGHT * 2 + new_session.SPACE)      # Opus's review off: Astra is the last one
        lines = screen.picker(lambda lines: new_session.marks(highlighted(lines)) == "●■□")
        number, line = numbered(lines, new_session.full("astra"))
        cells = moved(screen, click(mark_column(line, 2), number))
        landed(self, glyphs(cells, number), ["■", "□"])
        lit_through(self, cells, number)
        self.assertEqual(new_session.marks(highlighted(screen.picker())), "○■□")
        screen.start()
        screen.saw("<created new opus opus,astra >")
        screen.leave()


class FeaturesScreen(Screens):
    def test_a_switch_fills_when_set_on_and_empties_when_set_off(self):
        menu = features.Menu(self)
        number, _ = numbered(menu.opened(), "Dark mode")
        cells = moved(menu, SPACE)                    # the project's `set` answers first
        landed(self, glyphs(cells, number), ["●", "●"])
        cells = moved(menu, SPACE)
        landed(self, glyphs(cells, number), ["●", "○"])
        self.assertEqual(menu.calls().count("set dark you on"), 1)
        self.assertIn("set dark you off", menu.calls())
        menu.leave(screen=True)

    def test_a_switch_the_project_refused_shakes_and_stays(self):
        menu = features.Menu(self)
        number, line = numbered(menu.opened(), "Dark mode")
        (menu.fake / "refuse").write_text("only the owner may switch dark\n")
        before = (menu.fake / "features.json").read_text()
        cells = moved(menu, click(mark_column(line, 0), number))
        self.assertIn("  only the owner may switch dark",
                      menu.frame(features.SCREEN, features.has("only the owner")))
        landed(self, shifts(cells, number, mark_column(line, 0)), [-1, 1, -1, 0])
        lit_through(self, cells, number)
        self.assertEqual((menu.fake / "features.json").read_text(), before)
        self.assertEqual(json.loads(before)[0]["you"], False)
        menu.leave(screen=True)

    def test_a_switch_moves_on_while_its_list_is_asked(self):
        # Keep the list unanswered while both switches land; elapsed time cannot release it.
        with patch.object(features, "CHILD", features.CHILD.replace(
                "sys.exit(", "menu.TICK = 1.0\nsys.exit(")):
            menu = features.Menu(self)
        number, line = numbered(menu.opened(), "Dark mode")
        hold = menu.fake / "list.hold"
        hold.touch()
        self.addCleanup(lambda: hold.unlink(missing_ok=True))
        menu.until(lambda: (menu.fake / "list.held").exists(), "a list held")
        cells = moved(menu, SPACE)
        landed(self, glyphs(cells, number), ["●", "●"])
        (menu.fake / "refuse").write_text("only the owner may switch dark\n")
        cells = moved(menu, SPACE)
        landed(self, shifts(cells, number, mark_column(line, 0)), [-1, 1, -1, 0])
        hold.unlink()
        menu.leave(screen=True)


if __name__ == "__main__":
    unittest.main()
