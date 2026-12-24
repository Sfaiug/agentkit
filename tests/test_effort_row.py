"""The effort checklist `c` draws under one model for one role (effort_row.render).

The model's name and role heading come first, then each effort the model offers once and each
chosen one it no longer offers.  Marks are `■`/`□`, or `x`/`.` without UTF-8, the same for
every role.  At 100 columns the checklist is one line.  At 40 it wraps between choices under the
first, or two in where the widest does not fit there.  Nothing is cut: the name wraps at its
words with the heading after it, and a word longer than a line takes lines of its own, which the
keys page through.  Without UTF-8 every character is ASCII, another one its escape.  Each
choice's mark and word, read back as Python reads escapes, is what a click there is on, and every
other cell after the heading is blank: read back through the places a matrix screen pages
(menu.page_places) and terminal.under.  Pure drawing in one fixed theme: no model, no file.
"""

from contextlib import redirect_stdout
from io import StringIO
from itertools import product
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from agentkit import effort_row, menu, orch, terminal

OFFERED = ("low", "medium", "high", "high", "xhigh", "max", "low")
CHOSEN = ("high", "xhigh", "minimal")       # `minimal` is held, no longer offered
VARIANT = "reasoning-high-with-tool-calls"    # a harness's variant listed as an effort
# two more alike past a line at 40 columns, the second held, two with nothing ASCII, and held: an
# alias spelt as the escape of one of them, and one that a combining mark, two spaces and a bell
# would draw as another
FAST, DEEP, ALIAS = VARIANT + "-and-fast-streaming", VARIANT + "-and-deep-analysis", r"\u4f4e"
ODD = "e" + chr(0x301) + "  " + chr(7)
EFFORTS = ((OFFERED, CHOSEN, "minimal"),
           (("low", VARIANT, FAST, "低"), (VARIANT, DEEP, "高", ALIAS, ODD), DEEP))
EDGE = "Astra 6 Pro"      # at 40 columns its first two lines fill every cell
# at 40 columns its words to `2` would take 39 cells, and its next line with the heading 41; a
# wide glyph: two cells, and its escape without UTF-8
LONG = "Astra 6 Ultra 星 Long Preview Edition 2 Thinking Mega Context Windows"
NEAR = LONG[:LONG.index(" 2")]     # at 100 columns FAST's mark falls one cell short beside it


def drawn(width, utf8, name="6 Astra", focus=None, depth=0, role="builds", offered=OFFERED,
          chosen=CHOSEN):
    with patch.object(terminal, "width", return_value=width), \
            patch.object(terminal, "utf8", return_value=utf8), \
            patch.object(terminal, "colour_depth", return_value=depth), \
            patch.object(terminal, "THEME", terminal.BLACK):    # never the saved theme's file
        return effort_row.render(name, role, offered, chosen, focus)


def ascii_(text, utf8):
    return text if utf8 else text.encode("ascii", "backslashreplace").decode()


def clicked(lines, places):
    """{(line, column): what a click there is on}, every cell of each line and two past it, the
    page's first line on screen row 3 as terminal.frame puts it."""
    spots = {3 + line: place for line, place in menu.page_places(places, 0, len(lines)).items()}
    return {(line, column): terminal.under(terminal.Key("click", col=column, row=3 + line),
                                           spots).what
            for line in range(len(lines)) for column in range(1, terminal.cells(lines[line]) + 3)}


def cells_of(line):
    """The drawn `line` a cell at a time, a wide glyph's second cell NUL."""
    return [cell for char in terminal.plain(line, True)
            for cell in [char, *["\0"] * (terminal.cells(char) - 1)]]


class EffortRow(unittest.TestCase):
    def test_how_it_reads_at_100_and_40_columns_the_same_for_every_role(self):
        four = dict(offered=("low", "medium", "high", "xhigh"), chosen=("high", "xhigh"))
        self.assertEqual(drawn(100, True, **four)[0],
                         ["  6 Astra  builds   □ low   □ medium   ■ high   ■ xhigh"])
        self.assertEqual(drawn(100, False, **four)[0],
                         ["  6 Astra  builds   . low   . medium   x high   x xhigh"])
        self.assertEqual(drawn(40, True)[0], ["  6 Astra  builds   □ low   □ medium",
                                              "                    ■ high   ■ xhigh",
                                              "                    □ max   ■ minimal"])
        self.assertEqual(drawn(40, True, LONG)[0][:3], [
            "  Astra 6 Ultra 星 Long Preview Edition", "  2 Thinking Mega Context Windows",
            "    builds   □ low   □ medium   ■ high"])
        self.assertEqual(drawn(40, False, role="reviews", offered=("low", VARIANT, FAST, "低"),
                               chosen=(VARIANT, ALIAS))[0],
                         ["  6 Astra  reviews   . low",
                          "     x reasoning-high-with-tool-calls",
                          "     . reasoning-high-with-tool-calls-an",
                          "       d-fast-streaming",
                          "     . \\u4f4e   x \\x5cu4f4e"])
        for utf8 in (True, False):
            marks = {drawn(100, utf8, role=role, **four)[0][0].split(role, 1)[1]
                     for role in orch.ROLE_HEADS}
            self.assertEqual(len(marks), 1, marks)

    def test_each_word_once_and_a_held_one_after_them(self):
        for width, utf8 in product((100, 40), (True, False)):
            self.assertEqual(drawn(width, utf8)[2], [("effort", word) for word in (
                "low", "medium", "high", "xhigh", "max", "minimal")])

    def test_widths_and_clicks_at_100_and_40_columns(self):
        for width, utf8, name, (offered, chosen, held) in product(
                (100, 40), (True, False), ("6 Astra", EDGE, NEAR, LONG), EFFORTS):
            for focus in (None, held):
                with self.subTest(width=width, utf8=utf8, name=name, held=held, focus=focus):
                    lines, places, targets = drawn(width, utf8, name, focus, offered=offered,
                                                   chosen=chosen)
                    for line in lines:
                        self.assertLessEqual(terminal.cells(line), width)
                        self.assertEqual(line, line.rstrip())
                        self.assertTrue(utf8 or line.isascii(), line)
                    # the model whole and its role before the first choice
                    text = " ".join(map(terminal.plain, lines))
                    self.assertTrue(text.startswith(ascii_(name, utf8) + " builds "), text)
                    # each choice reads its mark and its word, its escapes read as Python
                    # reads them, over the cells a click is on it: no two alike
                    on, off, _ = effort_row.MARKS[not utf8]
                    hits, read = clicked(lines, places), {}
                    for (line, column), what in sorted(hits.items()):
                        if what:
                            read[what] = read.get(what, "") + cells_of(lines[line])[column - 1]
                    self.assertEqual(list(read), targets)
                    labels = {target: text[3:].replace("\0", "") for target, text in read.items()}
                    self.assertEqual(
                        {target: (text[:3], labels[target].encode("latin-1", "backslashreplace")
                                  .decode("unicode_escape")) for target, text in read.items()},
                        {(_, word): (("[{}]" if word == focus else " {} ")
                                     .format(on if word in chosen else off), word)
                         for _, word in targets})
                    # and every other cell after the heading is blank, but the keys' row's mark
                    head = next(n for n, line in enumerate(lines)
                                if "  builds" in terminal.plain(line, True))
                    end = terminal.cells(terminal.plain(lines[head], True).split("  builds")[0])
                    self.assertEqual([(n, column) for n in range(head, len(lines))
                                      for column, cell in enumerate(cells_of(lines[n]), 1)
                                      if cell.strip() and not hits[n, column]
                                      and column > (end + 8 if n == head else 1)], [])
                    for line, (row, cells) in places.items():
                        # the blank between two choices is on neither
                        for (_, last, *_), (first, *_) in zip(cells, cells[1:]):
                            self.assertEqual(first - last, 3)
                            self.assertIsNone(hits[line, last + 1])
                            self.assertIsNone(hits[line, first - 1])
                        # a word has lines of its own only where longer than a line two in,
                        # marked as the keys' row where it has the focus
                        self.assertTrue(row is None or terminal.cells(labels[row]) > width - 7)
                        self.assertEqual(lines[line][:1] != " ", row == ("effort", focus))
                        # a line wraps only where its next choice would not fit
                        below = places.get(line + 1, ("", ()))
                        if row is None is below[0]:
                            first, last = below[1][0][:2]
                            self.assertGreater(cells[-1][1] + 2 + last - first + 1, width)

    def test_the_keys_page_through_a_word_on_lines_of_its_own(self):
        here = ("effort", DEEP)
        with patch.object(terminal, "width", return_value=40), \
                patch.object(terminal, "height", return_value=12), \
                patch.object(terminal, "utf8", return_value=False), \
                patch.object(terminal, "colour_depth", return_value=0), \
                patch.object(terminal, "THEME", terminal.BLACK), \
                patch.object(terminal, "read_key", return_value=terminal.Key("down")), \
                redirect_stdout(StringIO()):
            body, places, rows = effort_row.render("6 Astra", "reviews", ("low",), (DEEP,), DEEP)
            keys = terminal.keys("esc back", space="mark", enter=None)
            note = "a\nb\nc\nd"     # leaves a page of one line
            top, room = menu.matrix_page(body, places, here, 0, menu.note_lines(note), keys)
            _, at, _, turned = menu.matrix_key("config", body, places, rows, here, top, note, keys)
        self.assertEqual((room, top, at, turned), (1, 1, here, 2))
        self.assertEqual([line[:1] for line in body[1:]], [">", ">"])

    def test_focus_on_a_wrapped_held_choice_reads_without_colour(self):
        for utf8 in (True, False):
            on = "■" if utf8 else "x"
            lines, places, _ = drawn(40, utf8, focus="minimal")
            self.assertEqual([line.count("[") for line in lines], [0, 0, 1])
            self.assertTrue(lines[2].endswith(f"[{on}]minimal"))
            # in colour the focus lights that choice's cells alone, its text and width unchanged
            first, last = next(cell[:2] for cell in places[2][1]
                               if cell[3] == ("effort", "minimal"))
            plain = drawn(40, utf8, depth=24)[0]
            lit = drawn(40, utf8, focus="minimal", depth=24)[0]
            self.assertEqual(lit[:2], plain[:2])
            self.assertEqual([terminal.plain(line, True) for line in lit],
                             [terminal.plain(line, True) for line in plain])
            self.assertEqual(terminal.columns(lit[2], 1, first - 1),
                             terminal.columns(plain[2], 1, first - 1))
            for column in range(first, last + 1):
                self.assertNotEqual(terminal.columns(lit[2], column, column),
                                    terminal.columns(plain[2], column, column))


if __name__ == "__main__":
    unittest.main()
