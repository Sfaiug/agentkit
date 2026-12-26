"""A page's table, a line a row, lit or not; each page keeps its loop over `menu.matrix_key`."""

from . import terminal


def laid(columns, going, rows, width, lit=None, words=(), on=None):
    """(lines, `matrix_key`'s places) of `rows`, (row, a text a column), under the names `columns`,
    those numbered in `going` going in that order as `width` narrows.  Row `lit` ends in `words`,
    (text, identity), number `on` lit: those by `on` that fit beside its name, over other cells."""
    kept, rows = list(range(len(columns))), [(None, columns), *rows]
    wide = [max(terminal.cells(cells[n]) for _, cells in rows) for n in kept]
    most = width - 4 - min(wide[0], width // 3)     # a name keeps its place, a third at most
    words = [(terminal.cut(word, most - 2), identity) for word, identity in words]
    for n in going:
        if sum(wide[each] + 2 for each in kept) > width:
            kept.remove(n)
    lines, places = [], {}
    for at, (row, cells) in enumerate(rows):
        shown = list(range(len(words))) if row == lit is not None else []
        while sum(terminal.cells(words[n][0]) + 2 for n in shown) > most and shown[1:]:
            shown.pop(0 if shown[-1] == on else -1)
        # each has a cell either side, which its light covers, so none moves as it is lit
        faces = [f"[{words[n][0]}]" if n == on and not terminal.colour_depth() else
                 f" {terminal.styled(words[n][0], 'muted')} " for n in shown]
        room = (start := width - sum(map(terminal.cells, faces))) - bool(shown)
        line = "  " + terminal.pad(cells[0], min(wide[0], room - 2))
        for n in kept[1:]:
            if terminal.cells(line + cells[n].rstrip()) + 2 > room:
                break
            line += "  " + cells[n] + " " * (wide[n] - terminal.cells(cells[n]))
        line, places[at] = line.rstrip(), (row, [(1, width, None)])
        if row == lit is not None:
            line = terminal.highlight(line, band=not shown)
            line += " " * (start - terminal.cells(line)) * bool(shown)
        for n, face in zip(shown, faces):
            size = terminal.cells(face)
            line += terminal.selected(face, 1, size) if n == on else face
            places[at][1].insert(-1, (start + 1, start + size, n, row, words[n][1]))
            start += size
        lines.append(line if at else terminal.styled(line, "dim"))
    del places[0]
    return lines if places else [], places
