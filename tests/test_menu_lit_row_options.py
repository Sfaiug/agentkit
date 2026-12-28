"""The row the owner points at on the main screen has its seat's options beside its name, `first`
among them: the arrows and Space or Enter, or a click, turn it, its seat left closed and nothing
else moved."""

import itertools
import json
import os
import re
import sys
import unittest
from unittest.mock import patch

import test_menu_keys as pty
from agentkit import menu, motion, seat_options, terminal
from fixtures.sandbox import Sandbox
from test_hover import move
from test_open_line_only_while_pointed import row
from test_pages_turn import LEFT, RIGHT
from test_unsent_text_whole import seat

THERE = seat_options.ALONG.index("first")       # arrow presses from the row itself to the option


class LitRow(unittest.TestCase):
    """The menu of a few saved seats, driven to the options of one."""

    def open(self, names=("seat-01", "seat-02", "seat-03"), **how):
        self.menu = pty.Menu(self, names, saved=True, **how)
        return self.menu.frame()

    def lit(self, name, option, key, after=0):
        """The menu once `name`'s row is lit and says `option`, Enter's place saying `key`."""
        return self.menu.frame(lambda lines: key in lines[-1] and any(
            line.startswith("›") and name in line and option in line for line in lines), after)

    def record(self, name):
        state = self.menu.seats.parent / ".agentkit/state"
        return json.loads((state / f"session-{name}.json").read_text())


class FirstOption(LitRow):
    def test_the_arrows_reach_it_and_space_and_enter_turn_it(self):
        self.assertNotIn("□", "".join(self.open()))     # at rest
        self.menu.send(pty.DOWN)
        self.lit("seat-02", "□ first", "move   ⏎ open   n new")
        self.menu.send(RIGHT * THERE)
        self.lit("seat-02", "□ first", "move   ␣ first  n new")
        for key, option in ((b" ", "■ first"), (pty.ENTER, "□ first")):
            self.menu.send(key)
            self.lit("seat-02", option, "␣ first")
            self.assertEqual("seat_first" in self.record("seat-02"), option == "■ first")
        self.menu.send(LEFT * THERE)
        self.lit("seat-02", "□ first", "⏎ open")
        self.assertNotIn("<opened", self.menu.text())
        self.menu.send(pty.ENTER)
        self.menu.saw("<opened seat-02>")

    def test_a_click_on_it_turns_it_and_one_elsewhere_on_the_row_opens_the_seat(self):
        number = row(self.open(), "seat-02")
        first = self.menu.highlighted(self.menu.after_key(move(10, number))).index("□") + 1
        self.menu.send(move(first, number))
        self.lit("seat-02", "□ first", "␣ first")
        self.menu.click(first, number)
        self.lit("seat-02", "■ first", "␣ first")
        self.assertIn("seat_first", self.record("seat-02"))
        self.assertNotIn("<opened", self.menu.text())
        self.menu.click(10, number)
        self.menu.saw("<opened seat-02>")

    def test_a_phones_key_line_has_the_words_its_row_has_no_room_for(self):
        for cols, seats, rest in (46, 3, "n new   c config"), (40, 30, ""):
            self.open([f"seat-{n:02}" for n in range(seats)], cols=cols)
            self.menu.send(pty.DOWN)
            for said in "   ␣ pause  ", "  ⏎ models  ", "   ␣ first  ", "   ⏎ stop   ":
                self.menu.send(RIGHT)
                self.menu.frame(lambda lines: lines[-2].rstrip().endswith(f"move{said}{rest}".rstrip())
                                and any("║  models  □  stop" in line for line in lines))

    def test_of_more_pages_than_one_the_options_come_first_once_the_row_is_pointed_at(self):
        self.open([f"seat-{n:02}" for n in range(30)], rows=14)
        self.menu.send(RIGHT)               # at rest: the next page
        lines = self.menu.frame(lambda lines: "seat-00" not in "".join(lines))
        self.assertNotIn("first", "".join(lines))
        name = self.menu.highlighted(lines).split()[2]
        self.menu.send(pty.DOWN + b"k" + RIGHT * THERE)
        self.lit(name, "□ first", "␣ first")
        self.menu.send(RIGHT * (len(seat_options.OPTIONS) + 1 - THERE))
        self.menu.frame(lambda lines: name not in "".join(lines) and "⏎ open" in lines[-1])

    def test_lit_on_a_seat_that_goes_it_is_lit_on_no_other(self):
        self.open(tick=0.2)
        self.menu.send(pty.DOWN + RIGHT * THERE)
        self.lit("seat-02", "□ first", "␣ first")
        self.menu.set_seats(["seat-01", "seat-03"])
        self.lit("seat-03", "□ first", "⏎ open")
        self.menu.send(RIGHT * THERE + b"n")    # nor on the way back from what a key opens
        self.menu.frame(pty.born_row, tip="tab models")
        self.menu.send(pty.ESC)
        self.lit("seat-03", "□ first", "⏎ open")

    def test_a_press_that_cannot_be_written_says_why_and_marks_nothing(self):
        self.open()
        state = self.menu.seats.parent / ".agentkit/state"
        (state / "session-seat-02.tmp").mkdir()       # in the way of the new record
        (state / "session-seat-03.json").unlink()
        for name, why in ("seat-02", "Is a directory"), ("seat-03", "has no record"):
            self.menu.send(pty.DOWN + RIGHT * THERE + b" ")
            self.menu.saw(why)
            self.menu.send(pty.ESC)
            self.lit(name, "□ first", "␣ first")


class Drawn(Sandbox):
    SEATS = {"acme-api": ("working", (3, 8)), "acme-billing-export-2026": ("working", None),
             "checkout-redesign": ("needs you", None), "acme-web": ("out of usage", None)}

    def row(self, width, name, pointing=True, utf8=True, names=tuple(SEATS), first=None, clock=None, option=None,
            keys=menu.KEYS):
        """The screen drawn `width` columns wide among `names`, `name` lit, and which of its lines
        that seat's row starts on."""
        infos = [dict(seat(n, each, self.SEATS[each][0], ""), bar=self.SEATS[each][1], first=each == first,
                      tasks=("t1",) * (self.SEATS[each][0] == "working"), orchestrator="Opus 5.5 xhigh")
                 for n, each in enumerate(names, 1)]
        with patch.object(terminal, "written"), \
                patch.object(terminal, "utf8", return_value=utf8), \
                patch.object(terminal, "width", return_value=width), \
                patch.object(terminal, "height", return_value=40):
            drawn = {}
            menu.draw(self.cfg, [], keys, drawn=drawn, look=False, cursor=name, pointing=pointing, clock=clock, option=option,
                      groups=([{"name": "acme", "checkout": None, "seats": infos}], infos, 0, 0))
            return ([terminal.plain(line, spaced=True) for line in terminal.on_screen()],
                    min(at for at, (what, *_) in drawn["spots"].items() if what == name) - 1)

    def test_they_take_the_place_of_whole_cells_beside_the_name_and_no_word_moves(self):
        def cells(line):
            return {found.start(): found[0] for found in re.finditer(r"\S+(?: \S+)*", line)}
        for names in (tuple(self.SEATS), ("checkout-redesign", "acme-web")):
            for width, name, mark in itertools.product(range(40, 131, 2), names, "□■"):
                with self.subTest(width=width, name=name, mark=mark, seats=len(names)):
                    how = {"names": names, "first": name if mark == "■" else None}
                    rest, at = self.row(width, name, pointing=False, **how)
                    lit, lit_at = self.row(width, name, **how)
                    options = (f" ║ pause  models  {mark} first  stop  " if width > 59 else
                               f" ║  models  {mark}  stop  ")
                    top, model = rest.index("acme"), rest[at].index("Opus")
                    if -1 < rest[at].find("! needs you") < model - 1 + len(options):
                        # said where its count would stand (below)
                        lit[at:at + 2] = [line.replace("! needs you", "").rstrip() for line in lit[at:at + 2]]
                    line = lit.pop(at).ljust(min(width, 120))
                    self.assertEqual((lit_at, len(line)), (at, min(width, 120)))
                    before, there, after = line.partition(options)
                    self.assertEqual(there, options)
                    # what they reach is gone whole, and all else is what it was, where it was
                    last = len(before + options)
                    was = cells(rest.pop(at))
                    kept = cells(before + " " * len(options) + after)
                    self.assertEqual(kept, {first: text for first, text in was.items()
                                            if first + len(text) <= len(before) or first >= last})
                    self.assertEqual((lit[top:at], lit[at:-6]), (rest[top:at], rest[at:-6]))
                    # right beside the name, and only the model gives way where the screen has the room
                    self.assertRegex(before, r"^› +\d+ [ ■] \S+ *$")
                    self.assertTrue(was[len(before) + 1].startswith("Opus"))
                    if width > 113:
                        self.assertEqual(len(was) - len(kept), 1)
        rest, at = self.row(81, "acme-api", pointing=False, names=("acme-api", "acme-web"))
        self.assertRegex(rest[at], r" 3 of 8 +1 task +[━╸]+─+$")     # no row at rest says less for them
        self.assertEqual(self.row(30, "acme-web"), self.row(30, "acme-web", pointing=False))
        lit, at = self.row(80, "acme-api", utf8=False)
        self.assertIn("  | pause  models  - first  stop  ", lit[at])
        self.assertTrue("".join(self.row(40, "acme-api", utf8=False)[0]).isascii())   # a cut name's too
        with patch.object(terminal, "colour_depth", return_value=24):
            self.assertRegex(terminal.selected(terminal.highlight("  hello world"), 3, 7),
                             r"hello\x1b\[39;48;2;[\d;]+m world")

    def test_a_full_key_line_has_an_options_word_within_its_width(self):
        names = tuple(f"seat-{n:02}" for n in range(30))
        with patch.dict(self.SEATS, dict.fromkeys(names, ("working", None))):
            for option, said in ((None, "   enter open"), ("pause", "  space pause"), ("models", " enter models"),
                                 ("first", "  space first"), ("stop", "   enter stop")):
                with self.subTest(option=option):
                    lines, _ = self.row(40, "seat-00", utf8=False, names=names, option=option,
                                        keys="arrows move   enter open   " + menu.KEYS)
                    self.assertRegex(lines[-2], rf"^  <  1 / \d  >   arrows move{said}$")
                    self.assertEqual(lines[-1], "  n new   c config   esc leave")
                    # a click on it is its key, and one on the words before it none
                    self.assertEqual([terminal.under(terminal.Key("click", "", col, len(lines) - 1),
                                                     terminal._SPOTS).cell for col in (25, 32, 39)],
                                     [None, *[said.split()[0]] * 2])

    def test_one_that_needs_its_owner_says_so_in_its_counts_place_where_they_reach_its_state(self):
        with patch.dict(self.SEATS, {"checkout-redesign": ("needs you", (3, 8))}):
            for width in range(40, 131, 2):
                with self.subTest(width=width):
                    rest, at = self.row(width, "checkout-redesign", pointing=False)
                    lit, _ = self.row(width, "checkout-redesign")
                    self.assertIn("  stop  ", lit[at])
                    at += "3 of 8" not in rest[at]      # a phone's second line
                    count, wide = rest[at].index("3 of 8"), len(terminal.NO_PLAN)
                    said = "3 of 8" if width > 113 else "! needs you"
                    self.assertEqual(lit[at][count:].rstrip(),
                                     (said.ljust(wide) + rest[at][count + wide:]).rstrip())

    def test_pausing_a_seat_at_rest_moves_no_row_on_a_phone(self):
        name, rows = "acme-web", []
        for word in "idle", "paused":
            with patch.dict(self.SEATS, {name: (word, None)}):
                lines, _ = self.row(60, name, names=(name, "acme-api"))
                rows.append([row(lines, each) for each in (name, "acme-api")])
        self.assertEqual(*rows)

    def test_a_press_is_none_once_a_draw_changed_what_it_acts_on(self):
        both = "acme-api", "acme-billing-export-2026"
        for after in ([(both, "working")], [(both[:1], "working")], [(both, "done")],
                      [(both[:1], "working"), (both, "working")]):
            read, write = os.pipe()
            with self.subTest(after=after), os.fdopen(read, "rb", buffering=0) as stdin, \
                    os.fdopen(write, "wb", buffering=0) as keys, patch.object(sys, "stdin", stdin), \
                    patch.object(terminal, "CLICK", 0):      # held as long as the screen waits
                stop = None
                for shown, now in [(both, "working"), *after]:
                    with patch.dict(self.SEATS, {"acme-api": (now, (3, 8))}):
                        lines, at = self.row(100, "acme-api", names=shown)
                    if stop is None:                 # the button goes down on this one
                        stop = f"\x1b[<0;{lines[at].index('stop') + 1};{at + 1}"
                        keys.write(f"{stop}M".encode())
                        self.assertIsNone(terminal.read_key(0))
                keys.write(f"{stop}m".encode())
                self.assertIsNone(terminal.read_key(0))

    def test_a_row_moves_on_while_its_options_stand_over_its_state(self):
        """The light on its line without a plan, and the one over a line just done."""
        def moving(width, word, bar, pointing):
            clock = motion.Clock()
            clock.grows = {}        # its lines grew in as the menu opened
            with patch.object(terminal, "colour_depth", return_value=24), \
                    patch.object(motion, "moment", return_value=100) as now:
                for said in "working", word:
                    with patch.dict(self.SEATS, {"acme-api": (said, bar)}):
                        _, at = self.row(width, "acme-api", pointing=pointing, clock=clock)
                now.return_value = 100.4
                return re.findall(rf"\x1b\[({at + 1}|{at + 2});(\d+)H(?:\x1b\[[\d;]*m)*[━╸─]", clock.frame())
        for width, (word, bar) in itertools.product((60, 100), (("working", None), ("done", (8, 8)))):
            with self.subTest(width=width, word=word):
                line = moving(width, word, bar, pointing=True)
                self.assertTrue(line)
                self.assertEqual(line, moving(width, word, bar, pointing=False))


if __name__ == "__main__":
    unittest.main()
