"""The options at the right end of the main screen's lit row: what the owner does to its seat
without opening it.

Known here alone: which options there are, their words, the cells each stands in and what a press
of one writes.  `menu` leaves the last line of the row to them (`menu.beside`), draws what `drawn`
says, goes along them with ← and → (`ALONG`) and hands a press of one to `press`.
"""

from . import config, terminal

# Each, left to right: its words off and on, what the key line says of it where `⏎ open` stands,
# in as many cells so nothing after it moves, and whether a seat's row (`menu.v5o_seat_info`) has
# it on.  The owner, 21 Dec 2026: "should be like a button the user can press either with mouse and
# coursor or arrow keys and then space or enter to select".
OPTIONS = {"first": ("□ first", "■ first", "␣ mark", lambda row: row.get("first"))}
ALONG = None, *OPTIONS       # the row itself, then each option
# An option keeps the room of its longer words and a cell either side, which its light covers, so
# none moves as it is pressed, nor from one row to the next.
_ROOM = {option: 2 + max(map(terminal.cells, said[:2])) for option, said in OPTIONS.items()}
WIDTH = sum(_ROOM.values())
_ASCII = str.maketrans({"■": "#", "□": "-", "␣": "space", "⏎": "enter"})


def drawn(row, edge, lit=None, col=None):
    """The options of the seat `row` says, up to the column `edge`: (their text, {option: (first,
    last)}, the one lit), which is the one the pointer's column `col` is on, else `lit`."""
    text, places, first = "", {}, edge - WIDTH + 1
    for option, room in _ROOM.items():
        places[option] = first, first + room - 1
        first += room
    if col is not None:
        lit = next((option for option, (first, last) in places.items() if first <= col <= last),
                   None)
    for option, (off, on, _, is_on) in OPTIONS.items():
        said, colour = (on, "accent") if is_on(row) else (off, "dim")
        glyph, gap, word = _plain(said).rpartition(" ")
        before, after = "[]" if option == lit and not terminal.colour_depth() else "  "
        face = (before + terminal.styled(glyph, colour) + gap + terminal.styled(word, "muted")
                + after + " " * (_ROOM[option] - 2 - terminal.cells(said)))
        text += terminal.selected(face, 1, _ROOM[option]) if option == lit else face
    return text, places, lit


def _plain(said):
    return said if terminal.utf8() else said.translate(_ASCII)


def keys(line, option):
    """The key line `line`, as drawn, while `option` is lit, which Space and Enter both press."""
    return line.replace(*(terminal.key_line(_plain(said))[0].strip()
                          for said in ("⏎ open", OPTIONS[option][2])))


def press(row):
    """Turn the mark of the seat `row` says; what its row says of it from then on."""
    if not config.set_seat_first(row["name"], not row["first"]):
        raise config.Error(f"{row['name']} has no record to mark")
    return {"first": not row["first"]}
