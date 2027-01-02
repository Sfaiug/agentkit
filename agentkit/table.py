"""A page's table, a line a row, lit or not; each page keeps its loop over `menu.matrix_key`."""

from . import terminal

OPEN = ("add",)      # a page's `+ add a …`, its row ("row", "add"), open on its choices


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


def laid(columns, going, rows, width, lit=None, by_row=None, selected=None, was=None, own=(),
         runs=False):
    """(lines, `matrix_key`'s places) of `rows`, (row, a text a column), under the names `columns`,
    those numbered in `going` going in that order as `width` narrows.  Rows None, the last, are
    nobody's, as a sum is.  `by_row` maps rows to their words, (text, identity) pairs.  Each row
    ends in those that fit beside its name, over other cells, keeping what stood on `was` (the
    previous places) while word `selected` of row `lit` is among them.  With `own`, columns, the
    first words of the lit row are those cells themselves, the rest right of them alone.  A word
    with no identity only explains.  With `runs`, the second cell runs over empty cells after it,
    cut with `…`, and names shrink to 7 once all of `going` is gone."""
    texts = {row: cells[1] for row, cells in rows if runs and not cells[2]}
    kept, rows = list(range(len(columns))), [(None, columns), *(
        (row, (cells[0], "", *cells[2:]) if row in texts else cells) for row, cells in rows)]
    wide = [max(terminal.cells(cells[n]) for _, cells in rows) for n in kept]
    for n in going:
        if sum(wide[each] + 2 for each in kept) > width:
            kept.remove(n)
    if runs:
        wide[0] = min(wide[0], max(7, width - 2 - sum(wide[n] + 2 for n in kept[1:])))
    previous = {row: cells[0][4] for row, cells in (was or {}).values()
                if cells and len(cells[0]) > 4}
    lines, places = [], {}
    for at, (row, cells) in enumerate(rows):
        active = row == lit is not None
        on = selected if active else None
        # past its own cells and their light, else past its name, which keeps a third at most
        most = (width - 1 - sum(wide[n] + 2 for n in kept if n <= max(own)) if active and own else
                width - 4 - min(wide[0], width // 3))
        words = [(terminal.cut(word, most - 2), identity)
                 for word, identity in (by_row or {}).get(row, ())]
        sizes = [terminal.cells(word) + 2 if word else 0 for word, _ in words]
        if active:
            sizes[:len(own)] = [0] * len(own)
        lo = next((n for n, (_, id_) in enumerate(words) if id_ == previous.get(row)), 0)
        shown = [n for n in _shown(sizes, most, on, lo) if sizes[n]]
        mine, gap = [], "  "
        # each has a cell either side, which its light covers, so none moves as it is lit
        faces = [f"[{words[n][0]}]" if n == on and not terminal.colour_depth() else
                 f" {terminal.styled(words[n][0], 'muted')} " for n in shown]
        room = (start := width - sum(map(terminal.cells, faces))) - bool(shown)
        size, rest = min(wide[0], room - 2), kept[1:]
        line = "  " + (terminal.pad(cells[0], size) if terminal.cells(cells[0]) > size else
                       cells[0] + " " * (size - terminal.cells(cells[0])))
        if row in texts:        # over its empty cells, up to the next that is not or the end
            then = next((n for n in rest if cells[n]), None)
            free = (sum(wide[n] + 2 for n in rest if n < then) if then else
                    room - terminal.cells(line))
            line += f"  {terminal.pad(texts[row], free - 2)}"[:free]
            rest = rest[rest.index(then):] if then else []
        for n in rest:
            if terminal.cells(line + cells[n].rstrip()) + 2 > room:
                break
            line += gap + cells[n] + " " * (wide[n] - terminal.cells(cells[n]))
            gap = "  "
            if n in own and active:
                at_word, end = own.index(n), terminal.cells(line)
                mine.append((end - wide[n], end + 1, at_word, row, words[at_word][1]))
                if on == at_word and not terminal.colour_depth():
                    line = line[:-wide[n] - 1] + f"[{cells[n].strip()}".rjust(wide[n] + 1)
                    gap = "] "       # in the blank either side, so no column moves
        line, places[at] = (line + gap).rstrip(), (row, [(1, width, None)])
        if active:
            line = terminal.highlight(line, band=not shown)
        if shown:       # by column: a terminal may draw an emoji before them narrower than counted
            line += f"{' ' * (start - terminal.cells(line))}\033[K\033[{start + 1}G"
        for n, face in zip(shown, faces):
            size = terminal.cells(face)
            line += terminal.selected(face, 1, size) if n == on else face
            places[at][1].insert(-1, (start + 1, start + size, *(
                (n, row, words[n][1]) if words[n][1] else (None, None))))
            start += size
        for cell in mine:
            line = terminal.selected(line, *cell[:2]) if on == cell[2] else line
            places[at][1].insert(-1, cell)
        lines.append(line if at else terminal.styled(line, "dim"))
    places = {at: place for at, place in places.items() if place[0] is not None}
    return lines if places else [], places


def offered(lead, words, width, on=None):
    """(lines, `matrix_key`'s places from 0) of row OPEN: `lead`, then `words`, (text, identity)
    each and that a row of its own, number `on` lit, wrapped in `width` between two of them,
    under the first where that leaves them two thirds of it; one wider than a line of its own is
    cut, as a name in a table is."""
    *lines, line = [f"  {part}" if on is None else terminal.highlight(f"  {part}", not n, False)
                    for n, part in enumerate(terminal.wrap(lead, width - 2))]
    begins, spots, gap = terminal.cells(lead) + 4, {}, 2
    begins = begins if 3 * begins <= width else 3
    for n, (word, identity) in enumerate(words):
        word = terminal.cut(word, width - begins - 2)
        size, start = terminal.cells(word) + 2, terminal.cells(line) + gap
        if start + size > width:
            lines.append(line.rstrip())
            line, start = "", begins
        # a cell either side, which its light covers, so none moves as it is lit
        face = (f"[{word}]" if n == on and not terminal.colour_depth() else
                f" {terminal.styled(word, 'muted')} ")
        line += " " * (start - terminal.cells(line)) + (
            terminal.selected(face, 1, size) if n == on else face)
        spots.setdefault(len(lines), []).append((start + 1, start + size, n, identity))
        gap = 1
    lines.append(line.rstrip())
    return lines, {n: (OPEN, [*spots.get(n, ()), (1, width, None)]) for n in range(len(lines))}
