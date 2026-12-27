"""A page's table, a line a row, lit or not; each page keeps its loop over `menu.matrix_key`."""

from . import terminal


def _shown(sizes, most, on, lo):
    """Contiguous word indices fitting in `most` with `on` in view, keeping words already standing
    when `on` is among them so hovering one never slides another under the pointer."""
    if not sizes:
        return []
    lo = min(lo, len(sizes) - 1) if on is None or on >= lo else on
    hi, used = lo, sizes[lo]
    while hi + 1 < len(sizes) and used + sizes[hi + 1] <= most:
        hi += 1
        used += sizes[hi]
    if on is not None and on > hi:
        lo, hi, used = on, on, sizes[on]
    while lo > 0 and used + sizes[lo - 1] <= most:
        lo -= 1
        used += sizes[lo]
    while hi + 1 < len(sizes) and used + sizes[hi + 1] <= most:
        hi += 1
        used += sizes[hi]
    return list(range(lo, hi + 1))


def clear(rows, words, width):
    """Whether every column of `rows` fits in `width`, no row's `words`, texts of one each, over
    any but the last."""
    *wide, last = (max(map(terminal.cells, column)) + 2 for column in zip(*rows))
    return sum(wide) + max([last, *(1 + sum(terminal.cells(word) + 2 for word in said)
                                    for said in words)]) <= width


def laid(columns, going, rows, width, lit=None, words=(), on=None, was=None, own=None):
    """(lines, `matrix_key`'s places) of `rows`, (row, a text a column), under the names `columns`,
    those numbered in `going` going in that order as `width` narrows.  Rows None, the last, are
    nobody's, as a sum is.  Row `lit` ends in `words`, (text, identity), number `on` lit: those by
    `on` that fit beside its name, over other cells, keeping what stood on `was` (`places` of the
    draw before) while `on` is among them.  `own`, (column, {row: identity}), makes each of those
    rows' cell there an act too, lit row or not: its number 0, of no text in `words`."""
    kept, rows = list(range(len(columns))), [(None, columns), *rows]
    wide = [max(terminal.cells(cells[n]) for _, cells in rows) for n in kept]
    most = width - 4 - min(wide[0], width // 3)     # a name keeps its place, a third at most
    words = [(terminal.cut(word, most - 2), identity) for word, identity in words]
    sizes = [terminal.cells(word) + 2 * bool(word) for word, _ in words]
    prev = next((cells[0][4] for row, cells in (was or {}).values()
                 if row == lit and cells and cells[0][2] is not None and len(cells[0]) > 4), None)
    lo = 0 if prev is None else next((n for n, (_, id_) in enumerate(words) if id_ == prev), 0)
    for n in going:
        if sum(wide[each] + 2 for each in kept) > width:
            kept.remove(n)
    lines, places = [], {}
    for at, (row, cells) in enumerate(rows):
        shown = [n for n in _shown(sizes, most, on, lo) if sizes[n] and row == lit is not None]
        cell, gap = None, "  "
        # each has a cell either side, which its light covers, so none moves as it is lit
        faces = [f"[{words[n][0]}]" if n == on and not terminal.colour_depth() else
                 f" {terminal.styled(words[n][0], 'muted')} " for n in shown]
        room = (start := width - sum(map(terminal.cells, faces))) - bool(shown)
        line = "  " + terminal.pad(cells[0], min(wide[0], room - 2))
        for n in kept[1:]:
            if terminal.cells(line + cells[n].rstrip()) + 2 > room:
                break
            line += gap + cells[n] + " " * (wide[n] - terminal.cells(cells[n]))
            gap = "  "
            if own and n == own[0] and row in own[1]:
                cell = (end := terminal.cells(line)) - wide[n], end + 1, 0, row, own[1][row]
                if row == lit and on == 0 and not terminal.colour_depth():
                    line = line[:-wide[n] - 1] + f"[{cells[n].strip()}".rjust(wide[n] + 1)
                    gap = "] "       # in the blank either side, so no column moves
        line, places[at] = (line + gap).rstrip(), (row, [(1, width, None)])
        if row == lit is not None:
            line = terminal.highlight(line, band=not shown)
            line += " " * (start - terminal.cells(line)) * bool(shown)
        for n, face in zip(shown, faces):
            size = terminal.cells(face)
            line += terminal.selected(face, 1, size) if n == on else face
            places[at][1].insert(-1, (start + 1, start + size, n, row, words[n][1]))
            start += size
        if cell:
            line = terminal.selected(line, *cell[:2]) if row == lit and on == 0 else line
            places[at][1].insert(-1, cell)
        lines.append(line if at else terminal.styled(line, "dim"))
    places = {at: place for at, place in places.items() if place[0] is not None}
    return lines if places else [], places
