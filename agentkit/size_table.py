"""The tables `config · limits` draws of what your tasks and own changes took (`ledger.counted`'s
rows), the owner's asks of 24 Nov 2026: under `executor_lines` tasks by size (`lines`), under
`orchestrator_lines` own changes by size (`own_lines`), under `rescope_findings` tasks by the
issues their first review found (`issues`), under `review_rounds` and `extra_rounds` tasks by the
review rounds and extra rounds they went through.  Each gives its rows, hour columns and marks
to `_drawn`, which writes each number once.  `usage` across all three roles gives the amount and
share of one login's week on its plan, the share alone where a plan has no price, `-` with no
points.  Rows use fixed columns where they fit, with the same `went live` bar as `your runs`
where that fits too.  Otherwise every row folds with its numbers named.
"""

from fractions import Fraction

from . import ledger, own, terminal

FEW = 20        # a row of fewer tasks or changes shows its count alone: a few say nothing yet
HOUR_COLUMNS = {"build": "building", "review": "reviewing", "checks": "own tests",
                "waiting": "waiting"}


def lines(sizes, limit, width, paid):
    """`sizes`, tasks, at `executor_lines` `limit` (`_by_size`)."""
    return _by_size("What your tasks of each size took", "tasks", ledger.SIZE, HOUR_COLUMNS, sizes,
                    limit, width, paid)


def own_lines(own_sizes, limit, width, paid):
    """`own_sizes`, a seat's own changes, at `orchestrator_lines` `limit` (`_by_size`)."""
    # A seat builds its own change, so the run's builder only fixes what a review found.
    return _by_size("What your own changes of each size took", "changes", ledger.OWN_SIZE,
                    {**HOUR_COLUMNS, "build": "fixing"}, own_sizes, limit, width, paid)


def _by_size(what, counted, step, hours, sizes, limit, width, paid):
    """`sizes`, rows of `step` lines each counting `counted`, at `limit` (`_drawn`): a row of each
    size, smallest first, its numbers for every 100 lines live, so a line reads the same in
    either table, marked `over` wholly above a limit on."""
    dash = "–" if terminal.utf8() else "-"
    rows = []
    for row in sorted(sizes, key=lambda row: row["upto"]):
        low = row["upto"] - step + 1
        rows.append((f"{low}{dash}{row['upto']}", row, Fraction(row["lines_live"], 100),
                     "over" if type(limit) is int and 0 < limit < low else ""))
    return _drawn(f"{what}, for every 100 lines that went live", "lines", counted, hours, rows,
                  width, paid)


def issues(first_issues, limit, width, paid):
    """`first_issues` at `rescope_findings` `limit` (`_drawn`): a row of each number of issues,
    fewest first, its numbers for every task live, marked `ends the run` at or above a limit
    on."""
    rows = [(str(row["issues"]), row, row["live"],
             "ends the run" if 0 < limit <= row["issues"] else "")
            for row in sorted(first_issues, key=lambda row: row["issues"])]
    return _drawn("What your tasks took, by the issues their first review found", "issues",
                  "tasks", HOUR_COLUMNS, rows, width, paid)


def rounds(went, limit, width, paid):
    """`went` at `review_rounds` `limit` (`_drawn`): a row of each number of review rounds, fewest
    first, its numbers for every task live, marked `over` above a limit on: its tasks went on
    through a relaunch or an extra round."""
    rows = [(str(row["rounds"]), row, row["live"], "over" if 0 < limit < row["rounds"] else "")
            for row in sorted(went, key=lambda row: row["rounds"])]
    return _drawn("What your tasks took, by the review rounds they went through", "rounds",
                  "tasks", HOUR_COLUMNS, rows, width, paid)


def extra_rounds(went, review_rounds, limit, width, paid):
    """The rows past `review_rounds`, numbered from one.  With review off there are no extra
    rounds.  With extra rounds off every row is over the limit."""
    rows = [(str(extra), row, row["live"], "over" if extra > limit else "")
            for row in sorted(went, key=lambda row: row["rounds"])
            if review_rounds and (extra := row["rounds"] - review_rounds) > 0]
    return _drawn("What your tasks took, by the extra review rounds they went through", "rounds",
                  "tasks", HOUR_COLUMNS, rows, width, paid)


def _drawn(heading, name, counted, hours, rows, width, paid):
    """The lines of `rows`, each `(label, row, per, mark)`, at `paid` (`money.month`'s) held on
    `width` cells: `heading`, ending `· none yet` with no row, then a row of each under its
    `name`, its `counted` (`tasks`, `changes`), its numbers for every `per` (`_shown`), as fixed
    columns with two-space gutters, `went live`'s bar after it, where every row fits with the
    bar, else without it, else each folded: its label, count and mark, then, indented, each
    number it shows after its column's name."""
    tail = "last 30 days" if rows else "none yet"
    head = ["", *(f"  {part}" for part in terminal.wrap(f"{heading} · {tail}", width - 2))]
    if not rows:
        return head
    columns = (name, counted, "went live", "", *hours.values(), "usage")    # "": the bar's
    amounts = own.UsageAmounts(paid)
    rows = [(label, row[counted], _shown(row, counted, per, hours, amounts), mark)
            for label, row, per, mark in rows]
    note = amounts.note(width, indent="  ")
    marked = any(mark for *_, mark in rows)
    # a short width drops the bar first (as `your runs` does), a table with none reserving none
    unbarred = [col for col in columns if col]
    for heads in [columns] * any("" in shown for _, _, shown, _ in rows) + [unbarred]:
        grid = [[*heads, *[""] * marked],
                *([label, str(count), *(shown.get(col, "") for col in heads[2:]),
                   *[mark] * marked] for label, count, shown, mark in rows)]
        wide = [max(map(terminal.cells, column)) for column in zip(*grid)]
        # a mark is one word in every row of its table, so flush right is flush left
        table = [f"  {terminal.pad(label, wide[0])}  {own.aligned(cells, wide[1:])}".rstrip()
                 for label, *cells in grid]
        if max(map(terminal.cells, table)) <= width:
            return [*head, "", terminal.styled(table[0], "muted"), *table[1:], *note]
    folded = []
    for label, count, shown, mark in rows:
        folded += [*_packed([label, f"{count} {counted[:-1]}{'s' * (count != 1)}",
                             *[mark] * bool(mark)], "  ", width),
                   *_packed([f"{col} {text}" for col, text in shown.items() if col], "    ",
                            width)]
    return [*head, "", *folded, *note]


def _shown(row, counted, per, hours, amounts):
    """The numbers `row` of its `counted` tasks or changes shows, by column, each written once:
    none for a few or an hour unknown or below zero (`ledger.total`); else the share that went
    live and its likely range as `your runs` says them (`own.likely`), under no name that range
    as its bar (`own.range_bar`), with `per` above zero each of `hours`' columns its part's
    hours for every `per`, the exact quotient rounded half to even to a tenth and in plain
    digits whatever its size, and what they took in all three roles together for every `per` as
    money and its share of one login's week on its plan (`own.UsageAmounts.took`), the share
    alone where a plan has no price, `-` with no points."""
    count = row[counted]
    if count < FEW or any(hour is None or hour < 0 for hour in row["hours"].values()):
        return {}
    shown = {"went live": own.likely("live", counted)(row, amounts),
             "": own.range_bar(row["live"], count)}
    if per > 0:
        for part, col in hours.items():
            tenths = round(row["hours"][part] * 10 / per)
            shown[col] = f"{tenths // 10}.{tenths % 10} h"
    if cell := amounts.took(row, ledger.ROLES, per=per):
        shown["usage"] = cell
    return shown


def _packed(items, lead, width):
    """`items` after `lead` on lines of `width` cells, two spaces apart and wrapping between two;
    one wider than its room cut as terminal.wrap cuts."""
    room, packed = max(1, width - len(lead)), []
    for item in items:
        if packed and terminal.cells(packed[-1]) + 2 + terminal.cells(item) <= room:
            packed[-1] += f"  {item}"
        else:
            packed += [item] if terminal.cells(item) <= room else terminal.wrap(item, room)
    return [f"{lead}{line}".rstrip() for line in packed]
