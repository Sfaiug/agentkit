"""`config · your runs`, each row lit and pressed whole, and what `ak models` prints: what the team
merged and took, then a table a role of its models by the tasks they did (`own.by_role`), the three
laid as one so a figure stands at the same place in each; on the page, under them, the lit row with
each of its partners (`own.partners`).  The owner, 25 Dec 2026: "it should be clear to the user what
is shown. If it's not clear, then we're doing something wrong"."""

import copy
from functools import cache

from . import config, kept_count, ledger, look, menu, money, own, terminal, usage

TITLE = f"config · your runs, last {ledger.WINDOW // 86400} days"
WORDS = {"orchestrator": "orchestrates", "executor": "builds", "reviewer": "reviews"}
OLDER = "older"     # in the place of a row's number: the line under its role's rows (`_foot`)
# Which of the three places between `merged` and `time` each of a role's own columns takes, and
# the page's layouts, the first that fits: the cells of `tasks`, of `merged` and its bar, where
# each place ends, and the least of `time` and the money.  Narrower, a role's own columns go from
# the left, then the bars, the tasks, the time and the money.  The first is as drawn on 120.
PLACES = {"orchestrator": (1,), "executor": (1, 2), "reviewer": (0, 1, 2)}
LAYOUTS = ((7, 16, 10, (13, 27, 41), 11, 9), (6, 15, 10, (6, 20, 33), 6, 6),
           (6, 15, 10, (0, 17, 30), 6, 6), (6, 15, 10, (0, 0, 11), 6, 6),
           (6, 15, 10, (0, 0, 0), 6, 6), (6, 6, 0, (0, 0, 0), 6, 6), (0, 6, 0, (0, 0, 0), 6, 6),
           (0, 6, 0, (0, 0, 0), 0, 5), (0, 6, 0, (0, 0, 0), 0, 0))
_right = lambda text, room: " " * (room - terminal.cells(text)) + text
_left = lambda text, room: text + " " * (room - terminal.cells(text))


def _team(team, amounts, width, together):
    """The team's lines: its tasks, the share merged, the hours and price of a merged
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
    return [f"  {line}" for line in lines]


def _split(rows, cfg, older):
    """Of a role's `rows` (`own.by_role`): (the numbers of those shown, the rows folded, those in
    use that did fewer than `own.FEW` tasks in all, the line that folds, "" where none does): of the
    models kept on `c`, then of the older ones those marked here, or all where `older`, so a mark
    moves no row."""
    kept = {own.model_of({"name": name}, cfg) for name in config.offered(cfg)}
    full = [n for n, row in enumerate(rows) if row["all"] >= own.FEW]
    old = [n for n in full if own.mark_of(rows[n])[:3] not in kept]
    folds = len({own.mark_of(rows[n])[:3] for n in old if not rows[n]["in_use"]})
    shown = [n for n in full if n not in old] + [n for n in old if older or rows[n]["in_use"]]
    line = f"{'−' if terminal.utf8() else '-'} older" if older else f"+ {folds} older"
    return (shown, [rows[n] for n in full if n not in shown],
            [row for row in rows if row["in_use"] and row["all"] < own.FEW], line * bool(folds))


@look.one_look()        # a row's name asks the harnesses' manifests: read once a draw
def laid(mine, cfg, paid, width, lit=None, together=False, every=None, older=False,
         pairs=None, about=None):
    """The team's lines and tables with their row positions (`_tables`), reserving enough
    room for everyone's tasks on the page so marking a model leaves the tables in place, and a
    muted line on what has no rate or no price; and the lines on `about`, the row lit last, (role,
    `own.mark_of`), with each of its partners in `pairs` (`own.partners`), as many whichever it
    is."""
    amounts, pairs = own.UsageAmounts(paid), pairs or {}
    team = _team(mine["team"], amounts, width, together)
    if every is not None:
        team += [""] * (len(_team(every, own.UsageAmounts(paid), width, True)) - len(team))
    lines, places, part = _tables(mine, cfg, width, amounts, lit, older, pairs, about)
    for said in amounts.notes(cfg):
        lines += ["", *(f"  {terminal.styled(line, 'muted')}"
                        for line in terminal.wrap(said, width - 2))]
    return team + lines, {len(team) + line: row for line, row in places.items()}, part


def _tables(mine, cfg, width, amounts, at, older, pairs, about):
    """`mine`'s three tables in `width`, row `at` lit, what row each of their lines is,
    {line: (role, its number in `mine[role]`, or OLDER)}, and the lines of row `about` with each of
    its partners in `pairs`: a row its mark as `c` draws it, its model, effort and `own.figures`,
    those merged with a bar of them, one line each, and under a role's or a row's its `_foot`."""
    parts = {role: _split(mine[role], cfg, older) for role in own.ROLES}
    named = cache(lambda one: _named(cfg, own.model_row(one)))      # partners are rows again
    sized = own.UsageAmounts(amounts.paid)      # no note says what an amount not drawn lacks
    said = {role: [(*named(own.mark_of(row)), *own.figures(role, row, sized))
                   for row in [mine[role][n] for n in shown] + folded]
            for role, (shown, folded, _, _) in parts.items()}
    marked = {role: {own.mark_of(row): row for row in mine[role] if row["in_use"]}
              for role in own.PAIR}
    beside = {held: {one: (*named(one), *_beside(held[0], row, sized))
                     for one, row in its.items()}
              for held, its in pairs.items()}
    feet = {}
    for held, its in pairs.items():
        team = marked[own.PARTNER[held[0]]]
        feet[held] = _foot(cfg, [team[one] for one in team if one not in its], "", width)
    currency = amounts.paid["currency"]
    sign = usage.SIGNS[currency] if terminal.utf8() else currency
    sizes, name_w, bar, ends = _sizes(
        [row for of in (*said.values(), *(its.values() for its in beside.values())) for row in of],
        sign, width)
    dim, muted = (lambda text, kind=kind: terminal.styled(text, kind) for kind in ("dim", "muted"))
    lines, places = [], {}

    def line(role, label, tasks, merged, own_figures, *last):
        """A line of `role`'s table: each column still there but the name's flush right, `role`'s
        own in its PLACES, the last of them in the last."""
        kept, between = [n for n in PLACES[role] if ends[n]] or [2], ""
        for place, text in zip(kept, [*own_figures][-len(kept):]):
            between += _right(text, ends[place] - terminal.cells(between))
        cells = _left(label, sizes[0]), tasks, merged, _left(between, sizes[3]), *last
        return "  " + "  ".join(_right(text, size) for text, size in zip(cells, sizes) if size)

    def head(role, word):
        return line(role, terminal.styled(word, "bold"), dim("tasks"),
                    dim(own.MERGED.ljust(bar and bar + 5)), map(dim, own.COLUMNS[role]),
                    dim("time"), dim(sign))

    def told(role, marked, on, row, name, effort, tasks, *rest):
        """`role`'s `row` beside `name` and `effort`, those of a row of `marked`, `on` or not."""
        kind, text = ("accent", str) if on else ("dim", muted)
        mark = menu.ROLE_MARKS[not terminal.utf8()][2 * (marked != "orchestrator") + (not on)]
        merged, *own_figures, took, price = rest or [""] * 3
        name = terminal.pad(name, name_w)
        share = merged and terminal.share_line(row["live"] / row["tasks"], bar, kind)
        if row.get("others"):       # none of the team's figures: said in the bar's place, all dim
            text, share = dim, dim(("with others" if len(merged) < 4 else "others") * bool(bar))
        return line(role, f"{terminal.styled(mark, kind)} {text(name)} {muted(effort)}",
                    muted(tasks), merged and share + text(
                        merged.rjust(bar + 5 - terminal.cells(share))),
                    map(text, own_figures), text(took), text(price)).rstrip()

    for role in own.ROLES:
        lines += ["", head(role, WORDS[role])]
        shown, _, few, fold = parts[role]
        for n, figures in zip(shown, said[role]):
            row = mine[role][n]
            drawn = told(role, role, row["in_use"], row, *figures)
            if sizes[5]:        # the notes speak of its partners' amounts too, lit or not
                if row["tasks"] >= own.FEW:
                    amounts.took(row, (role,))
                for one in pairs.get((role, own.mark_of(row)), {}).values():
                    if one["live"]:
                        amounts.took(one, (role,))
            places[len(lines)] = role, n
            lines.append(terminal.highlight(drawn) if at == (role, n) else drawn)
        for n, text in enumerate(_foot(cfg, few, fold, width)):
            places[len(lines)] = role, OLDER
            lines.append(terminal.highlight(text, not n) if at == (role, OLDER) else text)
    part = []
    if about:
        role, other = about[0], own.PARTNER[about[0]]
        its, rows = beside.get(about, {}), pairs.get(about, {})
        team = marked[other]
        noun = "builder" if other == "executor" else "reviewer"
        title = " ".join(filter(None, named(about[1]))) + f" with each {noun}"
        part = ["", terminal.rule_line(width), "  " + terminal.cut(title, width - 2),
                head(role, "") if its else f"  {dim(f'under {own.FEW} tasks with each')}",
                *(told(role, other, one in team, rows[one], *its[one]) for one in sorted(
                    its, key=lambda one: (one not in team, -rows[one]["tasks"]))),
                *feet.get(about, ())]
        most = max((len(pairs[held]) + len(foot) for held, foot in feet.items()), default=0)
        part += [""] * (4 + most - len(part))
    return lines, places, part


def _beside(role, row, amounts):
    """What `role`'s `row` says beside one partner: where none of their tasks merged no time nor
    price, as one in all is no neighbour of one a merged task."""
    said = own.figures(role, row, amounts)
    return said if row["live"] else [*said[:-2], own.dash(), own.dash()]


def _foot(cfg, few, fold, width):
    """The lines under a role's rows, or a row's partners: `fold`, and what is in use of the `few`
    tasks, model by model with its efforts."""
    models = {}
    for row in few:
        name, effort = _named(cfg, row)
        models.setdefault(own.mark_of(row)[:3], [name]).append(effort)
    said = [f"{name} {', '.join(effort or 'none' for effort in efforts)}" if any(efforts) else name
            for name, *efforts in models.values()]
    said[:1] = [f"under {own.FEW} tasks  {one}" for one in said[:1]]
    return [f"    {terminal.styled(line, 'dim')}" for line in menu.packed(
        [*[fold] * bool(fold), *said], "   ", width - 6)]


def _named(cfg, row):
    """`row`'s model and its effort, as `own.named` says the two."""
    model = own.named(cfg, {**row, "effort": None})
    return model, own.named(cfg, row)[len(model):].strip()


def _sizes(rows, sign, width):
    """The first of LAYOUTS that holds `rows`, (model, effort, *figures) each, in `width`: the
    cells of each column, of a model's name in the first, of the bar in `merged`, and where each
    place ends.  The time and the money share what is left, so every table ends where the page
    does; on a phone a model's name is cut, never its effort."""
    model_w, effort_w, task_w = (max((terminal.cells(row[n]) for row in rows), default=0)
                                 for n in (0, 1, 2))
    times, prices = (max(terminal.cells(text) for text in (
        head, *(row[n] for row in rows if row[3:]))) for head, n in (("time", -2), (sign, -1)))
    least = max(4 + effort_w, *map(len, WORDS.values()))    # a name cut as far as it goes
    for tasks, merged, bar, ends, time, price in LAYOUTS:
        sizes = [max(least, 3 + model_w + effort_w), tasks and max(tasks, task_w), merged, max(ends),
                 time and max(time, times), price and max(price, prices)]
        spare = width - 2 - sum(size + 2 for size in sizes if size)
        if spare >= (0 if time else min(0, least - sizes[0])):
            break
    sizes[0] = max(least, sizes[0] + min(spare + 2, 0))     # into the margin first
    half = max(spare, 0) // 2 if time else 0
    sizes[4] += half
    sizes[5 if price else 2] += max(spare, 0) - half
    return sizes, sizes[0] - 3 - effort_w, bar, ends


_value = None, None, None, ""   # `value`'s: the count's stamp, the count, the config, what it said


def value(cfg):
    """`Your runs`' values on `c`: what the page's first line says of the team new sessions get,
    but its tasks where they are enough to say more; "" before the first count, and where that
    cannot be read the last figures stay."""
    global _value
    stamp, count, held, said = _value
    newer, cur = kept_count.read(since=stamp)
    # unreadable: drop the cached count so a config change keeps `said` until a count reads again
    count = newer or (count if cur is not None and cur == stamp else None)
    if count and (newer or held != cfg):
        plans, teams, _ = count
        team = own.summed(own.teamed(teams, menu.team_over(cfg, cfg["defaults"])[1], cfg))
        clauses = own.said(team, own.UsageAmounts(money.month(cfg, plans)))
        held, said = copy.deepcopy(cfg), [[(" ".join(
            f"{number} {word}" for number, word in clause), "muted")]
            for clause in clauses[1:] or clauses]
    _value = cur, count, held, said
    return said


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
    terminal.keep_lit()
    try:
        with menu._HubWake() as hub:
            _show(menu.holding(cfg), hub)
    except menu.Back:
        return
    finally:
        menu._held = outer


def _show(cfg, hub):
    title, turned, mine, older = TITLE, {}, None, False
    here, about, top, size, step, prior = None, None, 0, None, 0, None
    clock = menu.motion.Clock(page=True)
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
            every, pairs = own.summed(got[1]), own.partners(got[1], marked, cfg)
        width = terminal.layout_width()
        parts = {role: _split(mine[role], cfg, older) for role in own.ROLES}
        spots = {(role, n): ("row", role, n if n == OLDER else own.mark_of(mine[role][n]))
                 for role, (shown, _, few, fold) in parts.items()
                 for n in shown + [OLDER] * bool(few or fold)}
        rows = list(spots.values())
        folds = [("row", role, OLDER) for role, (*_, fold) in parts.items() if fold]
        if here not in rows:        # a row that folds leaves the light on the line it went into
            here, top = next((at for at in (here and (*here[:2], OLDER), *rows) if at in rows), None), 0
        # on a line of no model the partners of the row lit before stay, else the first row's stand
        about = next((at for at in (here and here[1:], about, *(at[1:] for at in rows))
                      if at and at[1] != OLDER), None)
        lit = None if terminal.away() else next((at for at in spots if spots[at] == here), None)
        # These lines count whoever planned, so another orchestrator changes no word either.
        together = any(marked[role] != opened[role] for role in own.PAIR)
        lines, drawn, part = laid(mine, cfg, paid, width, lit, together, every, older, pairs,
                                  about)
        # the owner, 10 Nov 2026, of the orchestrator in use: "when hoverign here, it looks and
        # feels like you can press it, but you cant".  It lights, as its partners stand below it
        inert = [at for (role, n), at in spots.items() if (
            at not in folds if n == OLDER else own.same_orchestrator(role, mine[role][n]))]
        places = {line: (spots[at], [(1, 0 if at[1] == OLDER and spots[at] in inert else width, None)])
                  for line, at in drawn.items()}
        # one size on every row, so no hover shrinks the page under the pointer: what Space does
        # takes the line menu.page_room leaves spare, and where it takes more, has it everywhere
        space = "in the team or not" if here and here[2] != OLDER and here not in inert else None
        keys, bare, full = (terminal.keys(
            *["+ older models"] * bool(folds), "esc back", move=("move",), enter=None,
            space=does, lit=over) for does, over in (
                (space, None), (None, False), ("in the team or not", False)))
        sized = bare if len(terminal.key_line(full)) <= len(terminal.key_line(bare)) + 1 else full
        # under the tables while these keep 6 lines to scroll in, else after them, as one page
        if menu.page_room(part, sized) < 6:
            lines, part = lines + part, []
        # ↑ to the first row, or on it, brings the team's line with it, ↓ to the last what is said
        # under it, a resize either's again; the pointer turns no page from under itself, nor a
        # jump past lines of a row taller than the page
        fits = sum(spots[at] == here for at in drawn.values()) <= max(1, menu.page_room(part, sized))
        if size != (size := (width, terminal.height())) or step and (fits or (here, top) == prior):
            top = (0 if step <= 0 and here in rows[:1] else
                   len(lines) if step >= 0 and here in rows[-1:] else top)
        prior, over = (here, top), terminal.OVER.lit()
        act, here, _, top = menu.matrix_key(
            title, lines, places, rows, here, top, "", keys, room_keys=sized, under=part,
            timeout=menu.STIR if hub.fd is None else None, wake=hub.fd, clock=clock)
        if act == "back":
            return
        # off a tab or a meter matrix_key has the page where it belongs
        step = 0 if over else terminal.step(terminal.Key(act, act))
        if act == "+" and folds or act == "enter" and here in folds:
            older, top = not older, 0 if here and here[2] == OLDER else top
        elif act in ("space", "enter") and here and here[2] != OLDER:
            _, role, one = here
            after = own.flip(marked, role, one)
            if after != marked:
                turned.pop((role, *one), None)      # replayed after every other
                turned[role, *one] = one in after[role]
                mine = None
                menu.blink(menu.held_cells(places, here))   # as drawn, then the new figures
