"""One model's efforts for one role on `c`: its closed cell (`cell`), and its open checklist, the
rows of the box it drops open where pressed (`listed`), every effort it may run that role at.
"""

from itertools import groupby

from . import terminal

# `c`'s marks where any may be on (menu.ROLE_MARKS), on, off, then on in only some of Apply's
# sessions, as a group of them is there, then without UTF-8; one kind of mark for every role, as
# a role may run at several efforts whichever it is
MARKS = ("■□−", "x.-")


def listed(offered, chosen, kept=(), one=False):
    """The rows of the list a cell's efforts drop open (drop_list.laid): each effort `offered`, in
    order, each once, then each of `chosen` no longer offered, each a row ("effort", word), its
    mark, its word as no other is drawn (_label) and whether it is on: `chosen` on, any other in
    `kept` on in only some of Apply's sessions, `−`; where the role runs at `one` effort, `●` on
    it and `○` on the others, `kept` or not."""
    plain = not terminal.utf8()
    on, off, some = MARKS[plain]
    if one:
        (on, off), kept = ("●○", "*.")[plain], ()
    return [(("effort", word), on if word in chosen else some if word in kept else off,
             _label(word, plain), word in chosen or word in kept)
            for word in dict.fromkeys([*offered, *chosen])]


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
