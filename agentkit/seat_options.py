"""The options beside the name on the main screen's lit row, and at the right end of a seat's own
bar: what the owner does to that seat without opening it, or leaving it.

Known here alone: their order, their words, the cells each stands in and what a press of a mark
writes.  `menu` gives them their column of the row (`menu.seat_cells`), draws what `drawn` says,
goes along them with ← and → (`ALONG`) and answers their press: a mark's by `press`, and `models`
and `stop`, each a screen of its own, itself.  On the bar, `on_bar`'s, a click presses them
(`statusbar`).
"""

import threading

from . import config, terminal

# Each, left to right: its words off and on, what the key line says of it where `⏎ open` stands,
# `{}` being its word, and whether a seat's row (`menu.v5o_seat_info`) has it on.  The owner,
# 21 Dec 2026: "should be like a button the user can press either with mouse and coursor or arrow
# keys and then space or enter to select".
OPTIONS = {
    "pause": ("║ pause", "▸ play", "␣ {}", lambda row: row.get("paused")),
    "models": ("models", "models", "⏎ {}", lambda row: False),
    "first": ("□ first", "■ first", "␣ {}", lambda row: row.get("first")),
    "stop": ("stop", "close", "⏎ {}", lambda row: row["word"] == "done"),
}
ALONG = None, *OPTIONS       # the row itself, then each option
BAR = 120    # the narrowest client whose bar has them: the widest that screen is (layout_width)
WORDS = sum(2 + max(map(terminal.cells, words[:2])) for words in OPTIONS.values())  # their cells
_ASCII = str.maketrans({"■": "#", "□": "-", "║": "|", "▸": ">", "␣": "space", "⏎": "enter"})


def _said(option, room):
    """Its words off and on; where `room` cells do not hold every option's, one's sign alone."""
    return [said if room >= WORDS else said.split()[0] for said in OPTIONS[option][:2]]


def rooms(room):
    """{option: the cells it has} where they have `room` in all: those of its longer words and one
    either side, which its light covers, so none moves as it is pressed, nor from one row to the
    next."""
    return {option: 2 + max(map(terminal.cells, _said(option, room))) for option in OPTIONS}


def drawn(row, room, first, lit=None, col=None):
    """The options of the seat `row` says, in `room` cells from the column `first`: (their text,
    {option: (first, last)}, the one lit), which is the one the pointer's column `col` is on, else
    `lit`; their row lights that one (`terminal.selected`)."""
    text, places = "", {}
    for option, cells in rooms(room).items():
        places[option] = first, first + cells - 1
        first += cells
    if col is not None:
        lit = next((option for option, (first, last) in places.items() if first <= col <= last),
                   None)
    for option, (first, last) in places.items():
        before, after = "[]" if option == lit and not terminal.colour_depth() else "  "
        said, face = _face(option, row, room, terminal.styled)
        text += before + face + after + " " * (last - first - 1 - terminal.cells(said))
    return text, places, lit


def _face(option, row, room, paint):
    """What `option` says of the seat `row` says, and that with each part as `paint` colours it."""
    off, on = _said(option, room)
    said, colour = (on, "accent") if OPTIONS[option][3](row) else (off, "dim")
    return said, " ".join(paint(part, "muted" if part.isalpha() else colour)
                          for part in _plain(said).split())


def on_bar(row):
    """The options of the seat `row` says as its bar has them, tmux text: each takes a click over
    its cells, which is told the word it was on."""
    text = " "
    for option, cells in rooms(BAR).items():
        said, face = _face(option, row, BAR, lambda part, kind: (
            f"#[fg=#{terminal.colour(kind, tmux=True)}]{part}"))
        gap = " " * (cells - 1 - terminal.cells(said))
        face = f"{gap}{face} " if option == "stop" else f" {face}{gap}"      # it ends the line
        text += f"#[range=user|{said.split()[-1]}]{face}#[norange]"
    return text + "#[default]"


def _plain(said):
    return said if terminal.utf8() else said.translate(_ASCII)


def keys(line, option, row):
    """The key line `line`, as drawn, while `option` of the seat `row` says is lit, which Space and
    Enter both press: it has the option's word, which a phone's row has no room for.  The cells a
    word is longer than `open` by come out of the gaps beside it, so nothing else moves, and where
    it ends a line that is full, out of the one before it alone."""
    off, on, said, is_on = OPTIONS[option]
    said = said.format((on if is_on(row) else off).split()[-1])
    opens, says = (terminal.key_line(_plain(text))[0].strip() for text in ("⏎ open", said))
    longer = terminal.cells(says) - terminal.cells(opens)
    after = longer - longer // 2
    if line.endswith(opens):
        after = min(after, terminal.layout_width() - terminal.cells(line))
        line += " " * after
    return line.replace(" " * (longer - after) + opens + " " * after, says)


def press(row, option, daemon=True):
    """Turn that mark of the seat `row` says; what its row says of it from then on.  The menu
    leaves at once whatever a thread is doing; a job that ends here is no `daemon`'s: it waits."""
    field, write = {"pause": ("paused", config.set_seat_paused),
                    "first": ("first", config.set_seat_first)}[option]
    marked = not row[field]
    if not write(row["name"], marked):
        raise config.Error(f"{row['name']} has no record to mark")
    if option == "first":      # beside the screen: a tick comes to it a minute after its start
        from . import front
        threading.Thread(target=front.once, daemon=daemon).start()
    elif not marked:       # what waited for the play goes on now
        from . import watch
        watch.start_tick()
    return {field: marked}
