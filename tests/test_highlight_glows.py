"""Where the highlight comes, by a key or the pointer, it starts 45% of the way from the theme's
selection to its accent and settles onto the selection in 0.25 s; where it left it fades from the
selection into the background in 0.2 s (the owner, 12 Nov 2026: "glowing effect ... when selection
things"), on tests/test_news_motion.py's clock, in a terminal of 24-bit colour that sets no
background: the cells ak writes, read as written."""

import io
import itertools
import os
import re
import sys
import types
import unittest
from unittest.mock import patch

from test_news_motion import CELL, Keyboard, Menu, painted
from agentkit import config, menu, motion, seat_options, terminal

ESC, DOWN, RIGHT, LEFT = b"\x1b", b"\x1b[B", b"\x1b[C", b"\x1b[D"
# the black theme's background, its selection, and where the highlight comes
BLACK, SELECTION, COMES, ACCENT = "000000", "08305d", "2764a6", "4da3ff"
POINT = "\x1b[<35;{};{}M"             # the pointer moved, as modes 1003 and 1006 report it
DRAW = re.compile(r"(\x1b\[H.*?\x1b\[J)", re.S)


def lines(screen):
    """A whole draw's lines, row 1 first, as written."""
    return DRAW.search(screen).group()[3:-3].split("\n")


def backs(text):
    """The backgrounds `text`'s cells are on, as a terminal shows them, `rrggbb` each: a cell on
    none adds none."""
    return {bytes(map(int, ground.split(";")[2:])).hex()
            for ground in terminal._grounds(text) if ground}


def xterm(text):
    """`text` painted as it leaves for the terminal, as xterm.js reads it: the first 32
    parameters of each code alone."""
    return terminal._SGR.sub(lambda code: f"\x1b[{';'.join(code[1].split(';')[:32])}m",
                             terminal._painted(text))


def writes(waits, since):
    """Each cell written from wait `since` on, in order: (when, (row, column), text), a whole
    draw's lines each at its row's first column."""
    found = []
    for _, when, text in waits[since:]:
        for part in DRAW.split(text):
            found += ([(when, (row, 1), line) for row, line in enumerate(lines(part), 1)]
                      if DRAW.fullmatch(part) else
                      [(when, (int(row), int(column)), what)
                       for row, column, what in CELL.findall(part)])
    return found


class Fades(Menu):
    def setUp(self):
        super().setUp()
        self.words = {"fix-api": "idle", "web-portal": "idle"}      # nothing breathes
        # the keyboard's own clock is the menu's, so a move is answered as the frames go
        self.stack.enter_context(patch.object(terminal, "time", menu.time))

    def typed(self, script, after=1.0, dry_run=True):
        """`menu.loop`'s waits, and after which each step but None was taken: the bytes of a key
        typed, or a function run as a frame's time passes, as None is that time alone; then the
        frames on until nothing moves or `after`, and Esc."""
        read, write = os.pipe()
        out, waits, read_at, steps = io.StringIO(), [], [], list(script)
        out.isatty = lambda: True
        real, began = terminal.read_key, self.now

        def read_key(timeout=None, wake=None):
            waits.append((timeout, self.now, re.sub(r"\x1b\[\?2026[hl]", "", out.getvalue())))
            out.seek(0)
            out.truncate()
            if steps:
                step = steps.pop(0)
                if step is None or callable(step):
                    self.sleep(motion.FRAME if timeout is None else min(timeout, motion.FRAME))
                    if step:
                        step()
                        read_at.append(len(waits))
                    return None
            elif timeout is not None and timeout <= motion.FRAME and self.now - began < after:
                self.sleep(timeout)
                return None
            else:
                step = ESC
            read_at.append(len(waits))      # its draw is written before the next wait
            os.write(write, step)
            return real(0)

        with open(read, "rb", buffering=0) as stdin, patch.object(sys, "stdin", stdin), \
                patch("sys.stdout", out), patch.object(terminal, "read_key", read_key), \
                patch.multiple(terminal, _TAKEN=types.SimpleNamespace(again=(None, None)),
                               _KEYED=b"", _PRESSED=False, _POINTER=None, _SPOTS={},
                               _POINTED=terminal.Spot(), _MOVED=0.0, _NEXT=None, _HELD=None,
                               _AWAY=False, _ASKED=False, _UP=None):
            self.assertEqual(menu.loop(self.cfg, dry_run=dry_run), 0)
        os.close(write)
        return waits, read_at

    def row(self, waits, name):
        return self.cell(waits[0][2], name, name)[0]

    def moves(self, cells, at, start, took, end=None):
        """`cells`' writes at `at`, (row, column), each moment's last: the first on `start`, each
        after it nearer `end` -- the background where None -- and from `took` seconds on, on it,
        or on none of its own."""
        frames = {when: backs(text) for when, cell, text in cells if cell == at}
        self.assertTrue(frames, f"nothing written at {at}")
        first = min(frames)
        moving = [backs for when, backs in frames.items() if when < first + took]
        self.assertEqual(moving[0], {start})
        self.assertTrue(all(len(backs) == 1 for backs in moving), moving)
        steps = [sum(abs(a - b) for a, b in zip(bytes.fromhex(rgb), bytes.fromhex(end or BLACK)))
                 for (rgb,) in moving]
        self.assertGreaterEqual(len(steps), 4, steps)
        self.assertEqual(steps, sorted(set(steps), reverse=True), steps)
        rest = [backs for when, backs in frames.items() if when >= first + took]
        self.assertTrue(rest)
        self.assertEqual([backs for backs in rest if backs != ({end} if end else set())], [])

    def comes(self, cells, at):
        self.moves(cells, at, COMES, motion.LANDS, SELECTION)

    def leaves(self, cells, at):
        self.moves(cells, at, SELECTION, motion.LEAVES)

    def lit_alone(self, waits, at, name):
        """From the screen drawn whole at wait `at` on -- after the last frame of what the key
        read there ended -- `name`'s row on the selection and no other cell on a background."""
        _, when, text = waits[at]
        drawn = [(None, when, text[DRAW.search(text).start():]), *waits[at + 1:]]
        row = self.cell(drawn[0][2], "› ", name)[0]
        self.assertEqual({(number, back) for _, (number, _), text in writes(drawn, 0)
                          for back in backs(text)}, {(row, SELECTION)})

    def test_down_lights_the_next_row_from_toward_the_accent_and_fades_the_one_it_left(self):
        waits, (down, *_) = self.typed([None, DOWN])
        self.comes(writes(waits, down), (self.cell(waits[down][2], "› ", "web-portal")[0], 1))
        self.leaves(writes(waits, down), (self.row(waits, "fix-api"), 1))

    def test_on_a_white_terminal_the_highlight_comes_from_its_own_accent(self):
        with patch.object(terminal, "THEME", terminal.WHITE):
            waits, (down, *_) = self.typed([None, DOWN])
        self.moves(writes(waits, down), (self.cell(waits[down][2], "› ", "web-portal")[0], 1),
                   "79b0e5", motion.LANDS, "dcecff")

    def test_a_second_down_ends_the_first_fade_and_starts_its_own(self):
        self.words["acme"] = "idle"
        waits, (_, again, *_) = self.typed([None, DOWN, None, DOWN])
        self.cell(waits[again][2], "› ", "acme")
        cells, first = writes(waits, again), self.row(waits, "fix-api")
        self.assertEqual([text for _, (row, _), text in cells
                          if row == first and backs(text)], [])
        self.leaves(cells, (self.row(waits, "web-portal"), 1))

    def test_a_number_waits_for_its_second_digit_with_the_fade_ended(self):
        self.words.update({f"acme-{n}": "idle" for n in range(8)})    # ten: 1 waits for a 0
        with patch.object(menu, "open_session", return_value=None):
            waits, (_, digit, *_) = self.typed([None, DOWN, None, b"1"])
        self.assertEqual(waits[digit][0], 0.5)      # for a second digit, nothing drawn
        row = self.row(waits, "fix-api")
        ended = [text for at, _, text in CELL.findall(waits[digit][2]) if int(at) == row]
        self.assertTrue(ended)
        self.assertEqual(backs(ended[-1]), set())

    def test_a_number_typed_as_the_pointer_moves_ends_its_fades_and_comes_back_at_rest(self):
        self.words.update({f"acme-{n}": "idle" for n in range(8)})
        rows = [self.row(self.typed([])[0], name) for name in ("web-portal", "acme-0")]
        points = [POINT.format(12, row).encode() for row in rows]
        with patch.object(menu, "open_session", return_value=None):
            waits, (*_, opened, _) = self.typed([b"1", points[0], None, points[1], None, b"0"])
        self.lit_alone(waits, opened, "acme-7")         # seat 10, as the menu is back from it

    def test_the_pointer_moving_while_a_number_waits_fades_the_row_it_left(self):
        self.words.update({f"acme-{n}": "idle" for n in range(8)})
        screen = self.typed([])[0]
        to = POINT.format(12, self.row(screen, "web-portal")).encode()
        with patch.object(menu, "open_session", return_value=None):
            waits, (_, moved, *_) = self.typed([None, b"1", to, *[None] * 5, b"0"])
        self.leaves(writes(waits, moved), (self.row(screen, "fix-api"), 1))

    def test_a_number_on_past_sessions_waits_with_the_fade_ended(self):
        found = [{"name": f"acme-{n}", "repo": None, "path": "/", "created": 9000,
                  "closed": 9500 - n} for n in range(10)]
        with patch.object(menu, "open_session", return_value=None), \
                patch.object(terminal, "taken", return_value=True):
            waits, _ = self.run_menu([None, terminal.Key("down"), None, terminal.Key("char", "1")],
                                     screen=lambda: menu.show_past(self.cfg, found,
                                                                   keyboard=Keyboard()))
        digit = next(n for n, (timeout, _, _) in enumerate(waits) if timeout == 0.5)
        row = next(at for _, (at, _), text in writes(waits, 0) if "acme-0" in terminal.plain(text))
        written = [backs(text) for _, (at, _), text in writes(waits[:digit + 1], 0)
                   if at == row]
        self.assertIn({SELECTION}, written)         # lit till Down, then fading
        self.assertEqual(written[-1], set())

    def test_the_pointer_lights_a_meter_and_fades_it_as_it_goes(self):
        self.metered()
        screen = self.typed([])[0][0][2]
        meter = self.cell(screen, "Claude", "Claude")
        blank = next(row for row, line in enumerate(lines(screen), 1)
                     if row > meter[0] and not terminal.ANSI.sub("", line).strip())
        to = [POINT.format(meter[1] + 2, row).encode() for row in (meter[0], blank)]
        waits, (onto, off, *_) = self.typed([None, to[0], *[None] * 8, to[1]])
        on = lines(waits[onto][2])[meter[0] - 1]
        lit = [n for n, back in enumerate(terminal._grounds(on), 1) if back == "48;2;8;48;93"]
        self.assertIn(meter[1], lit)
        self.assertEqual(lit, list(range(lit[0], lit[-1] + 1)))     # its cell, whole
        self.comes(writes(waits[:off], onto), (meter[0], lit[0]))
        self.leaves(writes(waits, off), (meter[0], lit[0]))

    def test_a_row_goes_out_whole_from_an_option_that_ends_it(self):
        self.words["checkout-redesign-26"] = "idle"
        with patch.object(terminal, "width", return_value=60):
            row = self.row(self.typed([])[0], "checkout")
            to = [POINT.format(59, at).encode() for at in (row, 1)]
            waits, (on, off, *_) = self.typed([None, to[0], *[None] * 8, to[1]])
        self.assertEqual(backs(terminal.columns(lines(waits[on][2])[row - 1], 60, 60)), {"4da3ff"})
        frames = [terminal._grounds(text) for _, at, text in writes(waits, off) if at == (row, 1)]
        self.assertEqual({(len(cells), len({*cells})) for cells in frames if any(cells)}, {(60, 1)})

    def test_an_option_the_arrow_left_fades_from_the_accent_onto_its_row_s_light(self):
        screen = self.typed([None, RIGHT])[0][2][2]
        row, first = self.cell(screen, "║ pause", "║")
        to = [POINT.format(self.cell(screen, "║ pause", at)[1], row).encode()
              for at in ("║", "models")]
        for first_on, then, again in ((RIGHT, RIGHT, LEFT), (*to, to[0])):
            with self.subTest(then=then):
                waits, (_, on, back, *_) = self.typed(
                    [None, first_on, None, then, *[None] * 8, again])
                left = [(when, at, xterm(text)) for when, at, text in writes(waits[:back], on)]
                self.moves(left, (row, first - 1), ACCENT, motion.LEAVES, SELECTION)
                # the one it comes to is on the accent at once
                self.assertEqual(backs(lines(waits[on][2])[row - 1]), {SELECTION, ACCENT})
                self.assertNotIn((row, first - 1), [at for _, at, _ in writes(waits, back)])

    def test_an_option_fading_as_news_moves_the_options_never_covers_the_lit_one(self):
        self.words = {"fix-api": "idle", "web-portal-2026": "idle"}

        def rename():
            self.words["web"] = self.words.pop("web-portal-2026")
        right = terminal.Key("right")
        waits, at = self.run_menu([None, right, right, None, self.news(rename)])
        row, first = self.cell(waits[at][2], "fix-api", "models")
        self.assertLess(first, self.cell(waits[2][2], "fix-api", "models")[1])
        self.assertEqual([cell for _, cell, _ in writes(waits, at)
                          if cell[0] == row and cell[1] > 1], [])
        self.assertEqual(backs(terminal.columns(lines(waits[at][2])[row - 1], first, first + 5)),
                         {ACCENT})

    def test_an_option_s_mark_is_seen_all_the_way_through_its_fade(self):
        self.words = {"fix-api": "paused"}
        rise = motion.Clock.rise
        with patch.object(terminal, "width", return_value=40), \
                patch.object(config, "seat_paused", return_value=True), \
                patch.object(config, "seat_first", return_value=True):
            # its first frame on the accent itself, then a draw later
            for (mark, count), took in itertools.product((("▸", 1), ("■", 3)), (0, 0.008)):
                def draw(clock, screen):
                    rising = rise(clock, screen)
                    self.sleep(took)
                    return rising
                with self.subTest(mark=mark, took=took), \
                        patch.object(motion.Clock, "rise", draw):
                    waits, steps = self.typed([None, *[RIGHT] * count, None, RIGHT])
                    frames = [xterm(text) for _, (_, column), text in writes(waits, steps[count])
                              if column > 1 and mark in text]
                    self.assertEqual(backs(frames[0]) == {ACCENT}, not took)
                    inks = [bytes(ink).hex() for text in frames
                            for char, ink in painted(text) if char == mark]
                    on, words = terminal.colour("on-accent"), terminal.colour("text")
                    # in the ink that reads on the accent, then in the text's, its own at rest
                    self.assertEqual([ink for ink, _ in itertools.groupby(inks)],
                                     [on, words, ACCENT])
                    self.assertEqual((inks.count(ACCENT), backs(frames[-1])), (1, {SELECTION}))

    def test_a_press_on_an_option_shows_it_off_the_accent_for_a_moment(self):
        at = self.cell(self.typed([None, RIGHT])[0][2][2], "□ first", "□")
        click = "".join(f"\x1b[<0;{at[1]};{at[0]}{end}" for end in "Mm").encode()
        for on, press in (([RIGHT] * 3, b" "), ([POINT.format(*at[::-1]).encode()], click)):
            with self.subTest(press=press), patch.object(
                    seat_options, "press", lambda *_: {"first": True}):
                waits, (*_, pressed, _) = self.typed([None, *on, None, press], dry_run=False)
                flash = next(text for _, cell, text in writes(waits, pressed)
                             if cell == (at[0], 1))
                after = lines(waits[pressed][2])[at[0] - 1]
                self.assertEqual([(terminal.plain(text).count("□ first"), backs(xterm(text)))
                                  for text in (flash, after)],
                                 [(1, {SELECTION}), (0, {SELECTION, ACCENT})])

    def test_the_ak_screen_is_first_drawn_with_its_highlight_alone_at_rest(self):
        waits, _ = self.typed([None] * 6)
        self.lit_alone(waits, 0, "fix-api")

    def test_a_resize_in_the_middle_of_a_fade_draws_the_highlight_alone_at_rest(self):
        size = [100]

        def resized():
            size[0], terminal._ASKED = 90, True
        with patch.object(terminal, "width", lambda *args: size[0]):
            waits, (_, at, _) = self.typed([None, DOWN, None, resized])
        self.lit_alone(waits, at, "web-portal")


if __name__ == "__main__":
    unittest.main(verbosity=2)
