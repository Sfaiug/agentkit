"""A list dropped open where a press was, a box over a page's lines from under the cell pressed,
so clicks, resizes, redraws and turning the page stay the page's own loop's (menu.matrix_key)."""

import re

from . import terminal

# Every place of a page with a list open but the list's rows, the row it is kept, its cells this:
# a click there closes the list and does nothing else, matrix_key answering it with Enter, as on
# a row of a page's own.
BESIDE = ("row", None)


class Over(str):
    """A line that says what a list hangs from, which stays over it (menu.page_said)."""


def hung(lines):
    """Which of a page's `lines` an open list hangs from (Over), its model's or harness's name
    first; none without one."""
    return [number for number, line in enumerate(lines) if isinstance(line, Over)]


def laid(lines, places, cell, rows, lit):
    """(lines, places) of a page with a list open: over the lines under `cell`, (its row in
    `places`, which of its lines, the box's first column from 1, its width), blank ones added
    past the last as it takes, a box of `rows`, (identity, mark, text, on), a line each, its mark
    in the accent and text as it is where `on`, else both dim, row `lit` as a lit cell
    (terminal.toggle), what is left beside it of a word it covers part of blank.  The places are
    matrix_key's: each row over its inside, every other place's cells BESIDE, each row of the
    page still on its line (menu.rows_on), over no column."""
    row, nth, first, width = cell
    own = sorted(line for line, (what, _) in places.items() if what == row)
    at = own[nth] + 1
    edge, side, corner = ("─", "│", "┌┐└┘") if terminal.utf8() else ("-", "|", "++++")
    drawn = [corner[0] + edge * (width - 2) + corner[1]]
    for identity, mark, text, on in rows:
        text = terminal.cut(text, width - 5)     # past the sides and the mark's own cells
        size, text = terminal.cells(text), text if on else terminal.styled(text, "dim")
        face = terminal.toggle(mark, 3, "accent" if on else "dim", identity == lit) + (
            terminal.selected(text, 1, size) if identity == lit else text)
        drawn.append(side + face + " " * (width - 5 - size) + side)
    drawn.append(corner[2] + edge * (width - 2) + corner[3])
    lines = [*lines, *[""] * (at + len(drawn) - len(lines))]
    lines[own[0]], lines[own[nth]] = Over(lines[own[0]]), Over(lines[own[nth]])
    still = {number: [(1, 0, None, what) for what in (row, *(
        cell[3] for cell in cells if len(cell) > 3))] for number, (row, cells) in places.items()}
    spots = {number: (row, [(1, terminal.layout_width(), None, BESIDE), *still[number]])
             for number, (row, _) in places.items()}
    for number, box in enumerate(drawn, at):
        line, end = lines[number], terminal.cells(lines[number])
        text, last, after = terminal.plain(line, True), first - 1, first + width
        for word in re.finditer(r"\S+", text):
            begins, ends = (terminal.cells(text[:at]) for at in word.span())    # cells before each
            last = min(last, begins) if begins < first <= ends else last
            after = max(after, ends + 1) if begins < first + width - 1 < ends else after
        left, right = terminal.columns(line, 1, last), terminal.columns(line, after, end)
        lines[number] = (left + " " * (first - 1 - terminal.cells(left)) + box + " " * (
            end - first - width + 1 - terminal.cells(right)) + right).rstrip()
    for number, (identity, *_) in enumerate(rows, at + 1):
        spots[number] = (identity, [(1, first, None, BESIDE), (first + 1, first + width - 2, 0),
                                    (first + width - 1, terminal.layout_width(), None, BESIDE),
                                    *still.get(number, ())])
    return lines, spots
