"""`config · your runs`, each row lit and pressed whole, and what `ak models` prints: the team's
lines over a table a role (`own.lines`), on a page too narrow for those a row's columns leaving in
turn."""

import copy

from . import kept_count, ledger, menu, money, own, terminal, usage

TITLE = f"config · your runs, last {ledger.WINDOW // 86400} days"
WORDS = {"orchestrator": "orchestrates", "executor": "builds", "reviewer": "reviews"}
# A narrower page's layouts, the first that fits: the cells of `tasks`, of `merged` and its bar, of
# the last of a role's own columns, and the least of `time` and the money.  The own column goes
# first, then the bars, the tasks, the time and the money.
LAYOUTS = ((6, 15, 10, 11, 6, 6), (6, 15, 10, 0, 6, 6), (6, 6, 0, 0, 6, 6), (0, 6, 0, 0, 6, 6),
           (0, 6, 0, 0, 0, 5), (0, 6, 0, 0, 0, 0))
_right = lambda text, room: " " * (room - terminal.cells(text)) + text
_left = lambda text, room: text + " " * (room - terminal.cells(text))


def _team(team, amounts, width, together):
    """The team's lines, blank first: its tasks, the share merged, the hours and price of a merged
    task (`own.said`), and what each role took of that price, its bar the share."""
    bold, muted = (lambda text, kind=kind: terminal.styled(text, kind)
                   for kind in ("bold", "muted"))
    first, *rest = (" ".join(f"{bold(number)} {muted(word)}" for number, word in clause)
                    for clause in own.said(team, amounts))
    word = bold("Marked together" if together else "Your team")
    lines = menu.packed([f"{word}   {first}", *rest], "    ", width - 2)
    if rest and any(used.points or used.unrated for used in team["usage"].values()):
        shares = amounts.shares(team)
        took = [(own.DOING[role], amounts.took(team, (role,)), shares.get(role))
                for role in own.ROLES]
        amount_w = max(9, *(terminal.cells(amount) + 2 for _, amount, _ in took))
        if shares and (bar := width // 3 - 17 - amount_w) >= 4:
            lines.append("".join(
                f"{muted(terminal.pad(doing, 15))}{terminal.share_line(share, bar, 'accent')}"
                f"{terminal.pad(amount, amount_w, right=True)}  "
                for doing, amount, share in took).rstrip())
        else:
            lines += menu.packed([f"{muted(doing)} {amount}" for doing, amount, _ in took], "   ",
                                 width - 2)
    return ["", *(f"  {line}" for line in lines)]


def laid(mine, cfg, paid, width, lit=None, together=False, every=None):
    """The team's lines and tables with their row positions (`own.lines`), reserving enough
    room for everyone's tasks on the page so marking a model leaves the tables in place, and a
    muted line on what has no rate or no price."""
    amounts = own.UsageAmounts(paid)
    team = _team(mine["team"], amounts, width, together)
    if every is not None:
        team += [""] * (len(_team(every, own.UsageAmounts(paid), width, True)) - len(team))
    drawn = mine, cfg, width, amounts, lit
    lines, places = own.lines(*drawn) or _tables(*drawn)
    for said in filter(None, (amounts.note(), own.unpriced(mine, cfg, paid))):
        lines += ["", *(f"  {terminal.styled(line, 'muted')}"
                        for line in terminal.wrap(said, width - 2))]
    return team + lines, {len(team) + line: row for line, row in places.items()}


def _tables(mine, cfg, width, amounts, at):
    """`mine`'s three tables in a `width` too narrow for `own.lines`, row `at` lit, and what row
    each of their lines is, {line: (role, its number in `mine[role]`)}: its mark as `c` draws it,
    its model and effort, and of its `own.figures` those the first of LAYOUTS that fits has."""
    said = {role: [(*_named(cfg, row), *own.figures(role, row, amounts)) for row in mine[role]]
            for role in own.ROLES}
    currency = amounts.paid["currency"]
    sign = usage.SIGNS[currency] if terminal.utf8() else currency
    sizes, name_w, bar = _sizes(sum(said.values(), []), sign, width)
    dim, muted = (lambda text, kind=kind: terminal.styled(text, kind) for kind in ("dim", "muted"))
    lines, places = [], {}

    def line(label, *cells):
        """A line of a table: each column still there, but the name's, flush right."""
        cells = _left(label, sizes[0]), *cells
        return "  " + "  ".join(_right(text, size) for text, size in zip(cells, sizes) if size)

    for role in own.ROLES:
        lines += ["", line(terminal.styled(WORDS[role], "bold"), dim("tasks"),
                           dim("merged".ljust(bar and bar + 5)), dim([*own.COLUMNS[role]][-1]),
                           dim("time"), dim(sign))]
        for n, (row, (name, effort, tasks, *rest)) in enumerate(zip(mine[role], said[role])):
            kind, text = ("accent", str) if row["in_use"] else ("dim", muted)
            mark = menu.ROLE_MARKS[not terminal.utf8()][
                2 * (role != "orchestrator") + (not row["in_use"])]
            merged, *_, last, took, price = rest or [""] * 4
            name = terminal.pad(terminal.cut(name, name_w), name_w)
            drawn = line(f"{terminal.styled(mark, kind)} {text(name)} {muted(effort)}",
                         muted(tasks), merged and terminal.share_line(
                             row["live"] / row["tasks"], bar, kind) + text(merged.rjust(5)),
                         text(last), text(took), text(price)).rstrip()
            places[len(lines)] = role, n
            lines.append(terminal.highlight(drawn) if at == (role, n) else drawn)
    return lines, places


def _named(cfg, row):
    """`row`'s model and its effort, as `own.named` says the two."""
    model = own.named(cfg, {**row, "effort": None})
    return model, own.named(cfg, row)[len(model):].strip()


def _sizes(rows, sign, width):
    """The first of LAYOUTS that holds `rows`, (model, effort, *figures) each, in `width`: the
    cells of each column, of a model's name in the first, and of the bar in `merged`.  The time
    and the money share what is left, so every table ends where the page does; on a phone a
    model's name is cut, never its effort."""
    model_w, effort_w = (max((terminal.cells(row[n]) for row in rows), default=0) for n in (0, 1))
    times, prices = (max(terminal.cells(text) for text in (
        head, *(row[n] for row in rows if row[3:]))) for head, n in (("time", -2), (sign, -1)))
    least = max(map(len, WORDS.values()))       # where no model has a row
    for tasks, merged, bar, last, time, price in LAYOUTS:
        sizes = [max(least, 3 + model_w + effort_w), tasks, merged, last,
                 time and max(time, times), price and max(price, prices)]
        spare = width - 2 - sum(size + 2 for size in sizes if size)
        if spare >= (0 if time else min(0, 14 - sizes[0])):
            break
    sizes[0] = max(least, 4 + effort_w, sizes[0] + min(spare, 0))
    half = max(spare, 0) // 2 if time else 0
    sizes[4] += half
    sizes[5] += max(spare, 0) - half if price else 0
    return sizes, sizes[0] - 3 - effort_w, bar


@terminal.clicks_its_own
def show(cfg):
    """`config · your runs` until Esc, off the hourly count (`kept_count`), counted here only
    where there is none, for the team the page's own marks make: Space, Enter or a click on a row
    turns its mark (`own.flip`), which blinks.  It opens on the marks of new sessions, and the
    warm server's word (`menu._HubWake`) has config.toml and the count read again, every mark
    turned here kept; nothing is written.  The owner, 8 Dec 2026: "I notice right now when I
    select models in the "your runs" page then the models in the config page change as well [...]
    dont let this be the case. The two should not be linked."; and of a row that opened a page of
    its own: "I also dont really like that the page is able to go multiple layers deep."."""
    outer, menu._held = menu._held, (cfg, menu.NOT_READ)
    try:
        with menu._HubWake() as hub:
            _show(menu.holding(cfg), hub)
    except menu.Back:
        return
    finally:
        menu._held = outer


def _show(cfg, hub):
    title, turned, mine = TITLE, {}, None
    here, top, size, step, clock = None, 0, None, 0, menu.motion.Clock(page=True)
    bare, full = (terminal.keys("esc back", move=("move",), enter=None, space=space)
                  for space in (None, "in the team or not"))
    got, stamp = kept_count.read()
    if got is None:
        snapshot = copy.deepcopy(cfg)   # Esc can hand cfg back to c before the reader starts
        got, stamp = menu.waited(lambda: kept_count.build(snapshot), title,
                                 doing=menu.RUNS_DID, handoff=True)
    while True:
        hub.drain()
        was, cfg = cfg, menu._reread(cfg)
        newer, stamp = kept_count.read(since=stamp)
        if newer or cfg is not was or mine is None:
            got = newer or got
            now, opened = menu.team_over(cfg, cfg["defaults"])
            marked = opened
            for (role, *one), on in turned.items():     # as last turned, in order: one orchestrator
                if role == "orchestrator" or (tuple(one) in marked[role]) != on:
                    marked = own.flip(marked, role, tuple(one))
            mine, paid = own.by_role(got[1], marked, got[2], cfg, now), money.month(cfg, got[0])
            every = own.summed(got[1])
        width = terminal.layout_width()
        spots = {(role, n): ("row", role, own.mark_of(row))
                 for role in own.ROLES for n, row in enumerate(mine[role])}
        rows = list(spots.values())
        here = here if here in rows else rows[0] if rows else None
        lit = None if terminal.away() else next((at for at in spots if spots[at] == here), None)
        # These lines count whoever planned, so another orchestrator changes no word either.
        together = any(marked[role] != opened[role] for role in own.PAIR)
        lines, drawn = laid(mine, cfg, paid, width, lit, together, every)
        # the owner, 10 Nov 2026, of the orchestrator in use: "when hoverign here, it looks and
        # feels like you can press it, but you cant"
        inert = [spots[role, n] for role, n in spots if own.same_orchestrator(role, mine[role][n])]
        places = {line: (spots[at], [(1, 0 if spots[at] in inert else width, None)])
                  for line, at in drawn.items()}
        # ↑ to the first row, or on it, brings the team's line with it, ↓ to the last what is said
        # under it, a resize either's again; the pointer turns no page from under itself
        if step or size != (size := (width, terminal.height())):
            top = (0 if step <= 0 and here in rows[:1] else
                   len(lines) if step >= 0 and here in rows[-1:] else top)
        # one size on every row, so no hover shrinks the page under the pointer: what Space does
        # takes the line menu.page_room leaves spare, and where it takes more, has it everywhere
        sized = bare if len(terminal.key_line(full)) <= len(terminal.key_line(bare)) + 1 else full
        act, here, _, top = menu.matrix_key(
            title, lines, places, rows, here, top, "", full if here and here not in inert else bare,
            room_keys=sized, timeout=menu.STIR if hub.fd is None else None, wake=hub.fd,
            clock=clock)
        if act == "back":
            return
        step = terminal.step(terminal.Key(act, act))
        if act in ("space", "enter") and here:
            _, role, one = here
            after = own.flip(marked, role, one)
            if after != marked:
                turned.pop((role, *one), None)      # replayed after every other
                turned[role, *one] = one in after[role]
                mine = None
                menu.blink(menu.held_cells(places, here))   # as drawn, then the new figures
