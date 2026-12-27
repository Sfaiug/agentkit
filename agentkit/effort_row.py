"""One model's efforts for one role on `c`: its closed cell (`cell`), and its open checklist, the
lines drawn under that model, its name and role heading first, then every effort it may run that
role at, each a square mark and its word (`render`).
"""

from itertools import groupby

from . import terminal

# `c`'s marks where any may be on (menu.ROLE_MARKS), on, off, then on in only some of Apply's
# sessions, as a group of them is there, then without UTF-8; one kind of mark for every role, as
# a role may run at several efforts whichever it is
MARKS = ("■□−", "x.-")


def render(name, role, offered, chosen, focus=None, kept=()):
    """(lines, places, targets): model `name`'s checklist for `role`, the efforts `offered` in
    order, each once, then each of `chosen` no longer offered, `chosen` marked, any other in
    `kept` partly on, and `focus` lit
    (terminal.toggle, its mark bracketed where there is no colour).  Nothing is cut: the name
    wraps at its words and the choices between one another, and a word longer than a line takes
    lines of its own.  Without UTF-8 a character that is not ASCII is its escape, `\\u661f`,
    and no two words are drawn alike (_label).

    Each choice is a row of its own, ("effort", word), and `targets` are those rows in order.
    `places` are menu.matrix_key's, {line: (row, cells)}: a choice's mark and word one cell,
    (first, last, 0, its row), counted from 1 as the terminal counts, so a click acts on it as
    Space does on a mark; the name, heading and gaps are on nothing.  A line is no row, but one
    of a word's own lines is that word's, so the keys page through it as through a tall row, and
    with the focus each is marked as the keys' row is (terminal.highlight)."""
    chosen = list(chosen)
    words = list(dict.fromkeys([*offered, *chosen]))
    plain = not terminal.utf8()
    on, off, some = MARKS[plain]
    # a plain terminal's stream writes only ASCII
    drawn = (lambda text: text.encode("ascii", "backslashreplace").decode()) if plain else str
    room = terminal.layout_width()
    # the heading after the name, else on a line of its own under it, as `c` folds a role
    *lines, line = ["  " + part for part in terminal.wrap(drawn(name), room - 2)] or ["  "]
    if terminal.cells(line) + 2 + terminal.cells(role) > room:
        lines.append(line)
        line = "  "
    line += "  " + terminal.styled(role, "dim")
    # the choices wrap under the first, or two in where the widest does not fit there
    shown = [_label(word, plain) for word in words]
    at = terminal.cells(line)
    indent = at if at + 5 + max(map(terminal.cells, shown), default=0) <= room else 2
    places, targets = {}, []
    for word, text in zip(words, shown):
        mark, lit = on if word in chosen else some if word in kept else off, word == focus
        tick = terminal.toggle(mark, 3, "dim" if mark == off else "accent", lit)
        targets.append(("effort", word))
        parts = terminal.wrap(text, room - indent - 5) or [""]
        own = targets[-1] if len(parts) > 1 else None
        for number, part in enumerate(parts):
            size = terminal.cells(part)
            if number or at + 5 + size > room:
                lines.append(line)
                line = " " * (at := indent)
            line += "  " + ("   " if number else tick) + (
                terminal.selected(part, 1, size) if lit else part)
            places.setdefault(len(lines), (own, []))[1].append(
                (at + 6 if number else at + 3, at + 5 + size, 0, targets[-1]))
            at += 5 + size
        at = room if own else at       # the next choice starts a line of its own after it
    return [terminal.highlight(text, band=False)
            if places.get(number, (None,))[0] == ("effort", focus) else text
            for number, text in enumerate([*lines, line])], places, targets


def widths(levels):
    """Room for the widest offered word and for the largest count, before any are marked."""
    plain = not terminal.utf8()
    count = len(f"{max(map(len, levels), default=0)} efforts")
    words = (terminal.cells(_label(word, plain)) for offered in levels for word in offered)
    return max(words, default=0), count


def cell(words, room, offered=()):
    """Runs of three or more in offered order, then retired words, or a count if too wide."""
    plain = not terminal.utf8()
    words, offered = dict.fromkeys(words), dict.fromkeys(offered)
    parts = []
    for marked, group in groupby(offered, lambda word: word in words):
        if marked:
            run = [_label(word, plain) for word in group]
            if len(run) >= 3:
                parts.append(run[0] + (" - " if plain else " – ") + run[-1])
            else:
                parts.extend(run)
    parts.extend(_label(word, plain) for word in words if word not in offered)
    text = ", ".join(parts)
    if terminal.cells(text) > room:
        return f"{len(words)} effort{'s' * (len(words) > 1)}"
    return text


def _label(word, plain):
    """`word` as no other word is drawn, each escape read back as Python reads one: a character
    that is not printable, takes no cell, is a space or a backslash or, on a `plain` terminal,
    is not ASCII, as its escape, `\\x5c` for a backslash."""
    return "".join(char if char.isprintable() and terminal.cells(char) and char not in " \\"
                   and (char.isascii() or not plain)
                   else f"\\x{ord(char):02x}" if ord(char) < 256 else ascii(char)[1:-1]
                   for char in word)
