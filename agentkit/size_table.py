"""The tables `config · limits` draws of what your tasks and own changes took (`ledger.counted`'s
rows), the owner's asks of 24 Nov 2026: under `executor_lines` tasks by size (`lines`), under
`orchestrator_lines` own changes by size (`own_lines`), under `rescope_findings` tasks by the
issues their first review found (`issues`), under `review_rounds` and `extra_rounds` tasks by the
review rounds and extra rounds they went through.  Each gives its rows, hour columns and marks
to `_drawn`, which writes each number once; the rescoping table also the share merged in its
first run, as that limit decides whether a run goes on, and the rounds tables the share merged by
each round.  `usage` across all three roles gives
the amount and share of one login's week on its plan, the share alone where a plan has no
price, `-` with no points.  Rows use fixed columns where they fit, with the same `merged` bar as
`your runs` where that fits too.  Otherwise every row folds with its numbers named.
"""

from fractions import Fraction

from . import ledger, own, terminal

HOUR_COLUMNS = {"build": "building", "review": "reviewing", "checks": "own tests",
                "waiting": "waiting"}
PER_TASK = "Time and usage per merged task"


def lines(sizes, limit, width, paid):
    """`sizes`, tasks, at `executor_lines` `limit` (`_by_size`)."""
    return _by_size("merged tasks", "tasks", ledger.SIZE, HOUR_COLUMNS, sizes, limit, width, paid)


def own_lines(own_sizes, limit, width, paid):
    """`own_sizes`, a seat's own changes, at `orchestrator_lines` `limit` (`_by_size`)."""
    # A seat builds its own change, so the run's builder only fixes what a review found.
    return _by_size("your own merged changes", "changes", ledger.OWN_SIZE,
                    {**HOUR_COLUMNS, "build": "fixing"}, own_sizes, limit, width, paid)


def _by_size(what, counted, step, hours, sizes, limit, width, paid):
    """`sizes`, rows of `step` lines each counting `counted`, at `limit` (`_drawn`): a row of each
    size, smallest first, marked `over` wholly above a limit on. Both tables use the same
    unit of 100 lines in merged work."""
    dash = "–" if terminal.utf8() else "-"
    rows = []
    for row in sorted(sizes, key=lambda row: row["upto"]):
        low = row["upto"] - step + 1
        rows.append((f"{low}{dash}{row['upto']}", row, Fraction(row["lines_live"], 100),
                     "over" if type(limit) is int and 0 < limit < low else ""))
    return _drawn(f"Time and usage per 100 lines in {what}", "lines", counted, hours, rows,
                  width, paid)


def issues(first_issues, limit, width, paid):
    """`first_issues` at `rescope_findings` `limit` (`_drawn`): a row of each number of issues,
    fewest first, marked `at or over` a limit on.  The mark places the limit among past first
    reviews' raw counts and never says what a run will do, which such a count cannot tell."""
    # `usage` is what going on in the same run cost, near enough for no column of its own: over
    # 30 days to 17 Dec 2026 the first run was 94-98% of a task's work at up to five issues and
    # 86-96% from six on.
    rows = [(str(row["issues"]), row, row["live"],
             "at or over" if 0 < limit <= row["issues"] else "")
            for row in sorted(first_issues, key=lambda row: row["issues"])]
    return _drawn(f"{PER_TASK}, by first-review issues", "issues",
                  "tasks", HOUR_COLUMNS, rows, width, paid,
                  (("in first run", own.share("first_run", "tasks")),))


def rounds(went, limit, width, paid):
    """Total rounds across runs. With review off no row is over the limit."""
    return _by_rounds("review rounds", went, limit or None, width, paid)


def extra_rounds(went, limit, width, paid):
    """Most extra rounds in one run. With extra rounds off every row is over the limit."""
    return _by_rounds("extra review rounds", went, limit, width, paid)


def _by_rounds(what, went, limit, width, paid):
    # Asked on 16 Dec 2026 which of the 24 Nov 2026 screen's two missing numbers the rounds tables
    # should get, the owner: 'Add "merged by then"'.
    total = sum(row["tasks"] for row in went)
    merged, rows = 0, []
    for row in sorted(went, key=lambda row: row["rounds"]):
        merged += row["live"]
        rows.append((str(row["rounds"]), {**row, "merged_by_then": merged, "all_tasks": total},
                     row["live"], "over" if limit is not None and row["rounds"] > limit else ""))
    return _drawn(f"{PER_TASK}, by {what}", "rounds", "tasks", HOUR_COLUMNS, rows, width, paid,
                  (("merged by then", own.share("merged_by_then", "all_tasks")),))


def _drawn(heading, name, counted, hours, rows, width, paid, shares=()):
    """The lines of `rows`, each `(label, row, per, mark)`, at `paid` (`money.month`'s) held on
    `width` cells: `heading`, ending `· none yet` with no row, then a row of each under its
    `name`, its `counted` (`tasks`, `changes`), its numbers for every `per` (`_shown`), as fixed
    columns with two-space gutters, `merged`'s bar after it, then each of `shares`, `(column,
    share)` pairs (`own.share`), where every row fits with the bar, else without it, else each
    folded: its label, count and mark, then, indented, each number it shows after its column's
    name."""
    tail = "last 30 days" if rows else "none yet"
    head = ["", *(f"  {part}" for part in terminal.wrap(f"{heading} · {tail}", width - 2))]
    if not rows:
        return head
    columns = (name, counted, own.MERGED, "",    # "": the bar's
               *dict(shares), *hours.values(), "usage")
    amounts = own.UsageAmounts(paid)
    rows = [_shown(entry, counted, shares, hours, amounts) for entry in rows]
    note = amounts.note(width, indent="  ")
    # a short width drops the bar first (as `your runs` does), a table with none reserving none
    unbarred = [col for col in columns if col]
    for heads in [columns] * any("" in shown for _, _, shown, _ in rows) + [unbarred]:
        grid = [[*heads, ""],
                *([label, str(count), *(shown.get(col, "") for col in heads[2:]), mark]
                  for label, count, shown, mark in rows)]
        wide = [max(map(terminal.cells, column)) for column in zip(*grid)]
        wide[-1] = 0  # marks start together, however long each one is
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


def _shown(entry, counted, shares, hours, amounts):
    """Label, count, numbers by column and mark for one row of `_drawn`, however few it counts:
    `merged`'s likely range says how little a few tell (the owner, 1 Dec 2026). With merges,
    a missing or negative hour hides the figures but `shares`, which read no hour. With no
    merges, show each known total."""
    label, row, per, mark = entry
    count = row[counted]
    if not row["live"]:
        per = 1
        mark = f"{mark}  in all".lstrip()
    shown = {own.MERGED: own.likely("live", counted)(row, amounts),
             "": own.range_bar(row["live"], count),
             **{col: share(row, amounts) for col, share in shares}}
    for part, col in hours.items():
        hour = row["hours"][part]
        if hour is None or hour < 0:
            if row["live"]:
                return label, count, {col: shown[col] for col, _ in shares}, mark
            shown[col] = "-"
        elif per > 0:
            shown[col] = f"{own.fixed(hour / per, 1)} h"
    if cell := amounts.took(row, ledger.ROLES, per=per):
        shown["usage"] = cell
    return label, count, shown, mark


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
