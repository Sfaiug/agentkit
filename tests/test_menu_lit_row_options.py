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
        for cols, seats, keys in (46, 3, "move   {:<9}n new   c config"), (40, 30, "move{:>9}"):
            self.open([f"seat-{n:02}" for n in range(seats)], cols=cols)
            self.menu.send(pty.DOWN)
            for said in "␣ pause", "⏎ open", "␣ first", "⏎ stop":
                self.menu.send(RIGHT)
                self.menu.frame(lambda lines: lines[-2].rstrip().endswith(keys.format(said))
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

    def row(self, width, name, pointing=True, utf8=True, names=tuple(SEATS), first=None, clock=None,
            option=None):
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
            menu.draw(self.cfg, [], terminal.keys(menu.KEYS, enter="open"), drawn=drawn, look=False,
                      cursor=name, pointing=pointing, clock=clock, option=option,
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
                    top = rest.index("acme")
                    self.assertEqual((lit[top:at], lit[at:-6]), (rest[top:at], rest[at:-6]))
                    # right beside the name, and only the model gives way where the screen has the room
                    self.assertRegex(before, r"^› +\d+ [ ■] \S+ *$")
                    self.assertTrue(was[len(before) + 1].startswith("Opus"))
                    if width > 113:
                        self.assertEqual(len(was) - len(kept), 1)
        rest, at = self.row(80, "acme-api", pointing=False, names=("acme-api", "acme-web"))
        self.assertRegex(rest[at], r" [━╸]+─+ 3 of 8 · 1 task$")     # no row at rest says less for them
        self.assertEqual(self.row(30, "acme-web"), self.row(30, "acme-web", pointing=False))
        lit, at = self.row(80, "acme-api", utf8=False)
        self.assertIn("  | pause  models  - first  stop  ", lit[at])
        self.assertTrue("".join(self.row(40, "acme-api", utf8=False)[0]).isascii())   # a cut name's too
        with patch.object(terminal, "colour_depth", return_value=24):
            self.assertRegex(terminal.selected(terminal.highlight("  hello world"), 3, 7),
                             r"hello\x1b\[39;48;2;[\d;]+m world")

    def read(self, *reports):
        """The keys read of these mouse `reports`, (button, column, row, `M` or `m`), sent at once."""
        read, write = os.pipe()
        with os.fdopen(read) as stdin, os.fdopen(write, "wb", 0) as sent, \
                patch.object(sys, "stdin", stdin):
            sent.write("".join("\033[<{};{};{}{}".format(*report) for report in reports).encode())
            return [key for key in (terminal.read_key(0) for _ in reports) if key]

    def press(self, said, line, row):
        """The button gone down on `said` of the screen's `row`, which says `line`: its click, if it
        comes up there."""
        click = terminal.Key("click", "", line.index(said) + 1, row)
        self.assertEqual(self.read((0, click.col, row, "M")), [])
        return click

    def test_a_press_is_none_once_a_draw_changed_what_it_acts_on(self):
        both = "acme-api", "acme-billing-export-2026"
        same, less, done, gone = (both, "working"), (both[:1], "working"), (both, "done"), (both[1:], "")
        marked = both, "working", "acme-api"
        for width, option, said, after, none in (
                # 100 columns: the options cover the state, and `stop` starts where `working` ends
                *((width, option, said, after, none) for after, none in (
                    ([same], False), ([less], True), ([done], True), ([less, same], True))
                  for width, option, said in ((100, None, "stop"), (100, "stop", "[stop]"),
                                              (120, None, "stop"), (120, "stop", "[stop]"))),
                (100, None, "□ first", [done], False), (100, None, "□ first", [marked], True),
                (120, "stop", "acme-api", [done], False), (120, "stop", "acme-api", [gone], True),
                (120, "stop", "working", [gone], True), (120, "stop", "⏎ stop", [same], False),
                (120, "stop", "⏎ stop", [done], True), (120, "stop", "⏎ stop", [gone], True),
                (120, "stop", "n new", [done, gone], False)):
            with self.subTest(said=said, width=width, after=after), \
                    patch.object(terminal, "_PRESSED", False):
                lines, at = self.row(width, both[0], names=both, option=option)
                at = at if said in lines[at] else len(lines) - 1
                click = self.press(said, lines[at], at + 1)
                for shown, now, *first in after:
                    with patch.dict(self.SEATS, {"acme-api": (now, (3, 8))}):
                        self.row(width, shown[0], names=shown, option=option, first=both[0] if first else None)
                self.assertEqual(terminal._release(click), None if none else click)

    def test_a_press_on_the_key_line_is_none_on_a_session_named_as_its_key(self):
        for name, said in ("n", "n new"), ("c", "c config"), ("esc", "esc leave"):
            with self.subTest(name=name), patch.object(terminal, "_PRESSED", False), \
                    patch.dict(self.SEATS, {name: ("working", None)}):
                lines, at = self.row(120, name, names=(name,), pointing=False)
                click = self.press(said, lines[-1], len(lines))
                self.assertIsNone(terminal._release(click._replace(row=at + 1)))

    def test_a_press_on_a_key_is_none_once_it_does_something_else(self):
        for after, none in ("esc back", False), ("esc leave", True):
            with self.subTest(after=after), patch.object(terminal, "_PRESSED", False):
                terminal.lit([], terminal.key_spots(["esc back"], 1, "acme-api"))
                click = self.press("esc back", "esc back", 1)
                terminal.lit([], terminal.key_spots([after], 1, "acme-api"))
                self.assertEqual(terminal._release(click), None if none else click)

    def test_a_press_while_the_highlight_is_out_only_brings_it_back(self):
        lines, at = self.row(120, "acme-api")
        here = lines[-1].index("⏎ open") + 1, len(lines)
        onto, down, up = (35, *here, "M"), (0, *here, "M"), (0, *here, "m")
        wheel, drag = (64, *here, "M"), (32, here[0], at + 1, "M")
        for reports, clicks in (([down, up], True), ([onto, down, up], False),
                                ([onto, down, wheel, up], False), ([onto, down, drag, up], False)):
            for apart in False, True:       # the pointer's move answered before the button goes down
                with self.subTest(reports=reports, apart=apart), patch.multiple(
                        terminal, _PRESSED=False, _AWAY=False, _UNSEEN=False, _ASKED=False, _HELD=None,
                        _NEXT=None, _MOVED=0.0, _POINTER=None, _POINTED=terminal.Spot()):
                    keys = [key for part in ([reports[:1], reports[1:]] if apart else [reports])
                            for key in self.read(*part)]
                    self.assertEqual("click" in [key.name for key in keys], clicks)
                    self.assertFalse(terminal.away())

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
