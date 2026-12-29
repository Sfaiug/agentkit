"""A chooser's Enter and Esc answer as their keys do; a click on nothing does nothing.

Read real SGR mouse reports from a pipe against the frame's rendered key line, without
taking a terminal or reading any user state.
"""

from contextlib import contextmanager, redirect_stdout
import io
import os
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentkit import terminal

CHOICES = ["Acme", "Example", "Demo"]


def click(col, row):
    return f"\x1b[<0;{col};{row}M\x1b[<0;{col};{row}m".encode()


def action(spots, key):
    return next((last, row) for row, (_, spans, *_) in spots.items()
                for _, last, cell in spans if cell == key)


@contextmanager
def keyboard():
    """What is written to the file this gives is read as a terminal's keys."""
    read, write = os.pipe()
    with os.fdopen(read, "rb", buffering=0) as stdin, \
            os.fdopen(write, "wb", buffering=0) as writer, \
            patch.object(sys, "stdin", stdin), redirect_stdout(io.StringIO()), \
            patch.multiple(terminal, _TAKEN=types.SimpleNamespace(again=(None, None)),
                           _KEYED=b"", _POINTER=None, _SPOTS={},
                           _POINTED=terminal.Spot(), _NEXT=None, _HELD=None, _RESTS=None, _ROWS={},
                           _MOVED=0.0, _AWAY=False, _UNSEEN=False, _ASKED=False), \
            patch.object(terminal.motion, "moment", return_value=100.0), \
            patch.object(terminal, "width", return_value=100), \
            patch.object(terminal, "colour_depth", return_value=0), \
            patch.object(terminal, "utf8", return_value=True):
        yield writer


class ChooseClick(unittest.TestCase):
    def pick(self, events, keyline="↑↓←→ move   ⏎ add   esc back", **options):
        with keyboard() as writer:
            def around(lines, _):
                spots = terminal.frame("config · add a subscription", lines, keyline)
                if not writer.closed:
                    writer.write(events(spots))
                    writer.close()
                return 3

            return terminal.choose(CHOICES, around=around, **options)

    def test_clicking_enter_picks_the_highlighted_choice(self):
        for keyline, key in (("↑↓←→ move   ⏎ add   esc back", "⏎"),
                             ("arrows move   enter add   esc back", "enter")):
            with self.subTest(key=key):
                self.assertEqual(self.pick(lambda spots: click(*action(spots, key)),
                                           keyline, default="Example"), "Example")

    def test_hovered_enter_first_restores_the_highlight(self):
        def events(spots):
            col, row = action(spots, "⏎")
            return (f"\x1b[<35;{col};{row}M".encode() + click(col, row)
                    + b"\x1b[B" + click(col, row))

        self.assertEqual(self.pick(events, default="Example"), "Demo")

    def test_clicks_on_choices_and_esc_keep_their_actions(self):
        self.assertEqual(self.pick(lambda spots: click(5, 5)), "Demo")
        self.assertIsNone(self.pick(lambda spots: click(*action(spots, "esc"))))

    def test_down_on_one_choice_and_up_on_another_picks_neither(self):
        self.assertEqual(self.pick(lambda spots: b"\x1b[<0;5;3M\x1b[<0;5;5m\r", default="Example"),
                         "Example")

    def test_a_click_on_nothing_leaves_the_list_and_its_highlight(self):
        for col, row in ((1, 2), (40, 3)):     # a blank row, and the empty rest of a choice's
            with self.subTest(col=col, row=row):
                self.assertEqual(self.pick(lambda spots: click(col, row) + b"\x1b[B\r"),
                                 "Example")

    def test_what_a_draw_puts_under_the_still_pointer_takes_no_click_at_once(self):
        """The second press of a double click never answers the question its first one asked."""
        now, row = [100.0], [(1, 20, None)]
        remove, asked = [(1, 6, "remove")], [(1, 3, "yes"), (5, 6, "no")]
        looking, found = [(1, 7, "address")], [(1, 6, "studio"), (8, 14, "address")]

        def answers(*steps):
            """The name of the key read for each press on column 2, or the one a number names, and
            for what else is sent; the cells drawn, or what is called, between."""
            terminal._RESTS, said = None, []
            for step in steps:
                if isinstance(step, list):
                    terminal.frame("acme", ["", ""], places={0: ("acme", step)} if step else {})
                elif isinstance(step, float):
                    now[0] += step
                elif callable(step):
                    step()
                else:
                    writer.write(step if isinstance(step, bytes) else to(2) if step == "point"
                                 else click(2 if step == "click" else step, 3))
                    said.append(terminal.read_key(1).name)
            return said

        def to(col):
            return f"\x1b[<35;{col};3M".encode()

        def held(fd, read=terminal._key):
            """A key, the button of a click up MEANT after it went down."""
            key = read(fd)
            now[0] += terminal.MEANT * (key.name == "release")
            return key

        def waited():
            """A save's wait over the page, the pointer trembling in it (`menu._saving`)."""
            with terminal.put_back():
                terminal.frame("acme · saving", ["", ""], "")
                writer.write(to(3))
                terminal.read_key(1)

        with keyboard() as writer, patch.object(terminal.motion, "moment", lambda: now[0]):
            self.assertEqual(answers(remove, "click", asked, "click", "click", terminal.MEANT,
                                     "click"), ["click", "point", "point", "click"])
            with patch.object(terminal, "_key", held):
                self.assertEqual(answers(remove, "click", asked, "click"), ["click", "point"])
            # a name come in where the pointer rests on another; the row's own words as it is lit;
            # what was there before a draw that had nothing there
            self.assertEqual(answers(looking, "point", looking, 9.0, found, "click"),
                             ["point", "point"])
            for came in "point", "click":
                self.assertEqual(answers(row, came, remove, "click"), [came, "click"])
            self.assertEqual(answers(row, "point", "click", asked, "click"),
                             ["point", "click", "point"])
            # gone to another meanwhile, or a key pressed, it is meant; a tremble is neither
            self.assertEqual(answers(remove, "click", asked, 5, "click"), ["click"] * 3)
            for between, name in ((to(5), "point"), (b"\x1b[B", "down")):
                self.assertEqual(answers(remove, "click", asked, between, "point", "click"),
                                 ["click", name, "point", "click"])
            self.assertEqual(answers(remove, "click", asked, to(3), "click"),
                             ["click", "point", "point"])
            # the same thing after a draw without it or a save's wait, or wider, or saying another
            # state, is no other; a row in another's place is, on a page that numbers its rows
            for between in ([[], remove], [waited], [[(1, 9, "remove")]]):
                self.assertEqual(answers(remove, "click", *between, "click"), ["click", "click"])
            state = [[(1, 6, ("state", word))] for word in ("working", "done")]
            self.assertEqual(answers(state[0], "click", state[1], "click"), ["click", "click"])
            login, spend = ([(1, 6, 0, "acme", act)] for act in ("login", "spend"))
            self.assertEqual(answers(login, "click", spend, "click"), ["click", "point"])
            self.assertEqual(answers(lambda: terminal.rows_are({"acme": "studio"}), row, "click",
                                     lambda: terminal.rows_are({"acme": "example"}), row, "click"),
                             ["click", "point"])

    def test_a_key_that_does_another_thing_takes_no_second_press(self):
        with keyboard() as writer:
            for says, name in ("⏎ open", "click"), ("⏎ add", "point"):
                terminal.frame("acme", keyline=f"{says}   esc back")
                writer.write(click(4, 4))
                self.assertEqual(terminal.read_key(1).name, name)

    def test_a_list_a_click_opened_takes_no_second_press_of_it(self):
        def around(lines, _):
            terminal.frame("acme", lines)
            return 3

        with keyboard() as writer:
            terminal.frame("acme", [""], places={0: (0, [(1, 6, None)])})
            writer.write(click(2, 3) * 2 + b"\x1b[B\r")
            self.assertEqual(terminal.read_key(1).name, "click")
            self.assertEqual(terminal.choose(["studio", "example"], around=around), "example")


if __name__ == "__main__":
    unittest.main(verbosity=2)
