"""`config · settings`: ak's limits and safety pause as sentences whose cells are the settings, over
the table of the lit one, off the hourly count (`kept_count.same_work`): what 1,000 finished lines
took at each value, and how an orchestrator's own changes went beside a builder's.  The owner,
25 Dec 2026, of the safety pause: "I don't want an extra button for this"."""

import copy
import functools
import itertools
import math
from fractions import Fraction

from . import config, kept_count, menu, money, notifications_page, own, rates, same_work, terminal

PAGE = "Notifications"      # the row under any setting's table: where ak tells its owner
ITSELF, PAUSE = "orchestrator_lines", "continue_safety_pause"
ORDER = ("executor_lines", ITSELF, "review_rounds", "extra_rounds", "rescope_findings", PAUSE)
CHOICES = {True: "goes on by itself", False: "waits for me"}
ROWS = {"executor_lines": "tasks of {} lines", ITSELF: "{} lines",
        "review_rounds": "{} review", "extra_rounds": "{} more", "rescope_findings": "{} finding"}
STEPS = {"executor_lines": 50, ITSELF: same_work.LINES}      # of lines, else one
# a table's numbers: heading, width, colour
HEADS = ("tasks", 8, "muted"), ("go through", 11, None), ("held up", 9, "amber")
_rank = lambda value: math.inf if value == "no limit" else value
_up = lambda value, step: -(-value // step) * step
_percent = lambda share: f"{round(100 * share)}%"
_named = lambda on, name: terminal.styled(("●○", "*.")[not terminal.utf8()][not on], "accent" if on
                                          else "dim") + " " + (terminal.bright(name) if on else name)


def _counted(key, value):
    """A typed limit inside a ten can be chosen, but the count cannot split that ten."""
    return key not in STEPS or value == "no limit" or value % same_work.LINES == 0


def _label(key, value, under):
    """The name of `value`'s row under `key`'s sentence, `under` the preceding counted value."""
    if value == "no limit" or not value and key != "review_rounds":
        return {"extra_rounds": "none more", "rescope_findings": "never"}.get(key, value or "off")
    said = config.whole(value)
    if key in STEPS:
        said = f"{config.whole(under + 1)} to {said}" if under > 0 else f"up to {said}"
    return ROWS[key].format(said) + "s" * (
        value != 1 and key in ("review_rounds", "rescope_findings"))


def _rows(key, held, tried=()):
    """(value, name) of each row of `key`: the step in force, or a higher one `tried` up to the
    twentieth, the twenty under it and two over it; the value in force at its place where it is
    none (typed by hand, off, no limit)."""
    if key == PAUSE:
        return list(CHOICES.items())
    step, now = STEPS.get(key, 1), held[key]
    first = step * (key != "extra_rounds")
    # config.toml has no top, nor have these: the owner, 22 Nov 2026: "Let the page count on."
    top = max(first, _up(min(max(tried, default=0), 20 * step), step),
              20 * step if now == "no limit" else _up(now, step))
    values = sorted({*range(max(first, top - 20 * step), top + 2 * step + 1, step), now}, key=_rank)
    rows, under = [], values[0] - step
    for value in values:
        if _counted(key, value):
            rows.append((value, _label(key, value, under)))
            under = value
        else:
            rows.append((value, f"{config.whole(value)} line{'s' * (value != 1)}"))
    return rows


def _tables(cfg, held, kept):
    """{setting: (`_rows`, [(whose, each row's figures)])} over `kept_count.same_work`'s `kept`: what
    1,000 finished lines took or, the orchestrator's number, one change of its own and, beside it,
    one of a builder's; whose "" while nothing is counted yet, None for the safety pause."""
    teams, at_once = kept or ((), 1)
    # Over every task a table mixed reviewers whose tasks went live 84% and 50% of the time.  Asked
    # on 8 Dec 2026 whether it counts the tasks `your runs` counts, the owner: "Build it".
    marks = menu.team_over(cfg, cfg["defaults"])[1]
    mine, tables = own.teamed(teams, marks, cfg), {}
    itself = [team for team in teams if own.ours(team, "orchestrator", marks, cfg)]
    price = functools.cache(lambda *plan: money.price(cfg, *plan, money.currency(cfg)))
    sides = {PAUSE: (), ITSELF: (
        (ITSELF, itself, ("done by the orchestrator", "done by any orchestrator")),
        ("executor_lines", mine, ("done by a builder", "done by any builder")))}
    tried = lambda key: {value for team in teams for one, value in team["at"] if one == key}
    for key in ORDER:
        rows = _rows(key, held, tried(key))
        shown = [(*_groups(key, held, rows, tried(side[0])), *side) for side in sides.get(
            key, ((key, mine, ("by your team", "by every team"), at_once, 1000),))]
        # Both sides count today's marks, or both everyone's: today's builders beside any
        # orchestrator would set today's reviewers beside all those of 30 days.
        # "no limit" can put several sizes in one row. Compare adjacent recorded sizes.
        step = same_work.LINES
        ours = all(_enough(([at - step], [at], [at + step]) if key == ITSELF else groups.values(),
                           at, setting, some) for groups, at, setting, some, *_ in shown)
        tables[key] = rows, [
            (whose[not ours], _figures(price, rows, groups, setting, some if ours else teams, *of))
            if kept else ("", [""] * len(rows))
            for groups, _, setting, some, whose, *of in shown] or [(None, [""] * len(rows))]
    return tables


def _groups(key, held, rows, tried):
    """{a value: those `tried` over the value before it up to its own}, of limit `key`'s `rows` and
    of the last step tried at or below the limit (the first tried if none) with the two beside it,
    even outside the rows shown; and that last tried."""
    step, now = STEPS.get(key, 1), _rank(held[key])
    at = max((size for size in tried if size <= now), default=min(tried, default=0))
    edges = {rows[0][0] - step, *(_rank(value) for value, _ in rows if _counted(key, value))}
    if now != math.inf:
        end = _up(at, step)
        edges.update((end - 2 * step, end - step, end, end + step))
    return {hi: [size for size in tried if lo < size <= hi]
            for lo, hi in itertools.pairwise(sorted(edges))}, at


def _enough(groups, at, setting, mine):
    """Whether `mine` have FEW launches of `setting` in the one of `groups` that holds `at`, and in
    one beside it."""
    enough = lambda group: same_work.summed(mine, setting, group)["launches"] >= own.FEW
    return any((at in left or at in right) and enough(left) and enough(right)
               for left, right in itertools.pairwise(groups))


def _figures(price, rows, groups, setting, teams, *of):
    """What `same_work.done`, given `of`, says of `teams`' launches of `setting` at each of `rows`,
    or why it says nothing."""
    figures = []
    for value, _ in rows:
        if _rank(value) not in groups:
            figures.append("")
            continue
        sums = same_work.summed(teams, setting, groups[_rank(value)])
        got = sums["launches"] >= own.FEW and same_work.done(sums, *of)
        if got:
            launches, held_up, hours, lost, used = got
            prices = [(points, price(*plan)) for plan, points in used.items()]
            unrated = {key[0]: tokens for key, tokens in sums.items() if len(key) == 1 and tokens}
            lacks = rates.lacking(sum(unrated.values()), sums["rated"])
            paid = (own.fixed(own.cost(prices, 1), 2) + own.UsageAmounts.MARK * lacks
                    if prices and all(price is not None for _, price in prices) else "")
            got = (f"{round(launches)}", Fraction(sums["merged"], sums["launches"]),
                   f"{round(held_up)}", hours, lost, paid, {*unrated} if paid and lacks else set())
        figures.append(got or ("too few yet" if sums["launches"] else "not tried yet"))
    return figures


def _widths(sides, sign):
    """Space for hours and money across the given tables, including any price mark."""
    got = [row for _, table in sides for row in table if type(row) is tuple]
    return (max((len(own.fixed(row[3], 1)) for row in got), default=0) + 2,
            max(map(len, [sign, *(row[5] for row in got)])))


def _note(width, sides):
    """Explain only the marks beside prices that fit on the screen, and whose tokens those leave out."""
    models = {model for _, table in sides for row in table if type(row) is tuple for model in row[6]}
    return [terminal.styled("  " + line, "dim")
            for line in terminal.wrap(own.UsageAmounts.note(models), width - 2)] if models else []


def _table(key, tables, held, width, sign):
    """(heading, rows, note) as lines of `width`, columns aligned across limits. Narrower, the
    bars go, then `tasks of`, held up, tasks, go through and finally the money."""
    rows, sides = tables[key]
    (whose, table), = sides
    hours, price = _widths((side for _, every in tables.values() for side in every), sign)
    if hours + 2 + price > width - 4 - len("finished"):     # keep room for the first heading
        sign, price = "", 0
    # the last column holds hours and money, why there are none, or that none is counted yet
    least = max(hours + 2 + price, 13)
    kept, last = [0, 1, 2], max(least, (whose == "") * (16 + price))
    widest = "1,000 finished lines by every team"
    spare = lambda: width - 2 - gap - names - sum(HEADS[n][1] + 2 for n in kept) - last
    for going in ("", "tasks of "):         # narrower, the numbers alone tell the sizes apart
        said = {name: name.removeprefix(going) for every, _ in tables.values() for _, name in every}
        names = min(2 + max(map(terminal.cells, said.values())), len(widest), width - 4 - least)
        gap = 2 if names + least + 6 > width else 4
        if spare() >= 0:
            break
    for going in (2, 0, 1):
        if spare() < 0:
            kept.remove(going)
    first = len(widest) if len(widest) <= names + spare() else names
    room = names + spare() + last - first
    line = lambda name, numbers, text, end: (
        "  ".join(("", name, *(numbers[n] for n in kept))) + " " * gap + text
        + " " * (room - terminal.cells(text) - terminal.cells(end)) + end).rstrip()
    blank, heads = zip(*((" " * wide, head.rjust(wide)) for head, wide, _ in HEADS))
    heading = [] if whose is None else [terminal.styled(line(
        terminal.pad(name, first), blank if at else heads, text, sign * (not at)), "dim")
        for at, (name, text, _) in enumerate(itertools.zip_longest(
            terminal.wrap(f"1,000 finished lines {whose}", first), terminal.wrap(
                "all of it done after" if whose else "not counted yet", room - 1 - price),
            terminal.wrap(widest, first), fillvalue=""))]
    # the bars only beside the first line whole, so none comes back as the names wrap
    bar = room - hours - price - 7 if len(heading) == 1 and len(kept) == 3 else 0
    longest = max((figures[3] for figures in table if type(figures) is tuple), default=0)
    lines = []
    for (value, name), figures in zip(rows, table):
        numbers, text, end = blank, figures, ""
        if type(figures) is tuple:
            *numbers, took, lost, end, _ = figures
            numbers[1] = _percent(numbers[1])
            numbers = [terminal.styled(number.rjust(wide), kind) if kind else number.rjust(wide)
                       for number, (_, wide, kind) in zip(numbers, HEADS)]
            length = round(bar * took / longest) if bar >= 4 and longest else 0
            took = own.fixed(took, 1)
            fill, lost = ("━", "=")[not terminal.utf8()], round(length * lost)
            text = (terminal.styled(fill * (length - lost), "accent")
                    + terminal.styled(fill * lost, "amber")
                    + (f" {took} h" if length else f"{took.rjust(hours - 2)} h"))
        else:
            text = terminal.styled(figures, "dim")
        lines.append(line(_named(value == held[key], terminal.pad(said[name], first - 2)), numbers,
                          text, terminal.styled(end, "muted") if price else ""))
    return heading, lines, _note(width, sides) if price else []


def _beside(key, tables, held, width, sign):
    """`_table` of an orchestrator's changes beside a builder's: of each size the share merged, the
    hours a merged one took and its money, dim on the side that does not do them now.  Narrower,
    the bars go, then the money, the hours and the builder's side."""
    rows, sides = tables[key]
    names = min(2 + max(terminal.cells(name) for _, name in rows), width // 2)
    hours, price = _widths(sides, sign)
    hours, price = max(13, hours + 2), max(10, price + 2)
    for first, bar, count in ((26, 12, 3), (names, 12, 3), *((names, 0, n) for n in (3, 2, 1))):
        rooms = (bar + 5 if bar else 13, hours, price)[:count]
        if both := 10 + first + 2 * sum(rooms) <= width:
            break
    line = lambda name, texts: ("  " + name + "  " + "".join(
        text + " " * (sum(rooms) + 6 - terminal.cells(text)) for text in texts[:1 + both])).rstrip()
    heads = terminal.pad("go through", rooms[0], not bar) + "".join(
        head.rjust(room) for head, room in zip(("merged after", sign), rooms[1:]))
    said = itertools.zip_longest(*(terminal.wrap(whose or "not counted yet" * (not n), sum(rooms))
                                   for n, (whose, _) in enumerate(sides)), fillvalue="")
    heading = [terminal.styled(line(terminal.pad("changes of" * (not n), first), texts), "dim")
               for n, texts in enumerate((*said, (heads, heads)))]
    lines = []
    for (value, name), *figures in zip(rows, *(table for _, table in sides)):
        over, texts = _rank(value) > _rank(held[key]), []
        for n, got in enumerate(figures):
            idle = type(got) is str or over != bool(n)
            if type(got) is tuple:
                bars = terminal.share_parts(got[1], bar)
                if not idle:
                    bars = map(terminal.styled, bars, ("accent", "border"))
                got = "".join((*bars, _percent(got[1]).rjust(rooms[0] - bar), *(
                    f"{own.fixed(got[3], 1)} h".rjust(hours), got[5].rjust(price))[:count - 1]))
            texts.append(terminal.styled(got, "dim") if idle else got)
        name = terminal.pad(name, first - 2)
        lines.append(line(_named(value == held[key], terminal.styled(name, "muted") if over
                                 else name), texts))
    return heading, lines, _note(width, sides) if count == 3 else []


def _sentences(held):
    """The sentences over the settings `held`: words, and (setting, its cell's text)."""
    cell = lambda key, text=None: (key, text or config.whole(held[key]))
    most = lambda key, words: ([cell(key, words)] if held[key] == "no limit" else
                               ["at most", cell(key)])
    return (["A builder adds", *most("executor_lines", "any number of"),
             "lines in one task, an orchestrator",
             *most("orchestrator_lines", "any number of lines"), "itself."],
            ["A task gets", cell("review_rounds"), "review" + "s" * (held["review_rounds"] != 1)
             + ", and", cell("extra_rounds"), "more when only one or two findings are left."],
            ["It is stopped and split when a review finds", cell("rescope_findings"), "or more."]
            if held["rescope_findings"] else
            ["It is", cell("rescope_findings", "never"), "stopped and split for its findings."],
            ["After a safety pause a session", cell(PAUSE, CHOICES[held[PAUSE]])])


def _said(held, lit, width):
    """The sentences' lines, wrapped at words, a blank line between, and places; `lit`'s lit."""
    lines, places = [], {}
    for sentence in _sentences(held):
        lines += [""] * bool(lines) + ["  "]
        for text, key in [word[::-1] if type(word) is tuple else (word, None) for part in sentence
                          for word in ([part] if type(part) is tuple else part.split())]:
            text = terminal.cut(text, width - 4)        # a number typed longer than a line
            face = (f"[{text}]" if key == lit and not terminal.colour_depth() else f" {text} "
                    ) if key else text
            if lines[-1].strip() and terminal.cells(lines[-1]) + 1 + terminal.cells(face) > width:
                lines.append("  ")
            first = terminal.cells(lines[-1]) + 1 + bool(lines[-1].strip())
            lines[-1] += " " * bool(lines[-1].strip()) + (terminal.bright(
                face if key == lit else terminal.styled(face, "accent")) if key else face)
            if key:
                places.setdefault(len(lines) - 1, (None, []))[1].append(
                    (first, first + terminal.cells(face) - 1, None, ("row", key)))
                if key == lit:
                    lines[-1] = terminal.selected(lines[-1], first, first + len(face) - 1)
    return lines, places


@terminal.clicks_its_own
def show(cfg):
    """`c`'s tab Settings until Esc: the sentences (`_said`), a rule and the table (`_table`) of the
    setting a key or a press last went to.  Enter, Space, a click or ↓ off the last sentence lights
    the row in force; Enter and Space save a lit row at once, a click the row it is on, which
    blinks where the ● moved to it; Esc and ↑ go back to the setting's sentence.  Under any setting's
    table `PAGE`, which Enter or a click opens, and agentkit's build: `Version` alone until git, asked
    once a visit off this thread, answers."""
    terminal.keep_lit()       # one is always lit: the pointer off them all keeps it so
    here, top, note, flash, clock = ("row", ORDER[0]), 0, "", None, menu.motion.Clock(page=True)
    key, build = here[1], menu.Fetch(menu.update.agentkit_version)
    while True:
        cfg = menu._reread(cfg)
        held = {**config.host_policy(cfg), PAUSE: cfg.get(PAUSE) is True}     # mistyped is off
        width, page = terminal.layout_width(), ("row", key, PAGE)
        paid = money.currency(cfg)
        tables = _tables(cfg, held, kept_count.same_work())
        sign = menu.usage.SIGNS[paid] if terminal.utf8() else paid
        drawn = {one: (_beside if one == ITSELF else _table)(one, tables, held, width, sign)
                 for one in ORDER}
        heading, rows, notes = drawn[key]
        values = [value for value, *_ in tables[key][0]]
        if len(here) == 3 and here[2] not in (PAGE, *values):       # gone under a reread
            here = ("row", key, held[key])
        lit = None if terminal.away() else here
        body, places = _said(held, lit[1] if lit and len(lit) == 2 else None, width)
        body += ["", terminal.styled(terminal.share_parts(0, width)[1], "border"), *heading]
        for value, line in zip(values, rows):
            places[len(body)] = (row := ("row", key, value)), []
            body.append(terminal.highlight(line) if lit == row else line)
        body += notes
        told = [(notifications_page.value(), "muted")]
        line, spots = menu.page_body([(page, PAGE, told)], lit)
        going = build.is_alive if build.is_alive() else None
        # what a press says stands in the build's place until the next key, as on Models
        foot = menu.note_lines(note or ("Version" if going else f"Version {build.answer() or '?'}"))
        under = line if note else [*line, *foot]
        # on the same lines under every table, as far as a page no longer than its screen goes
        tall = max(sum(map(len, each)) for each in drawn.values()) - sum(map(len, drawn[key])) + 1
        sized = terminal.keys("esc back", space="choose", enter=None, tab=True, lit=False)
        spare = menu.page_room((), sized) - sum(map(len, (body, line, foot)))
        body += [""] * max(1, min(tall, spare))
        places.update((len(body) + at, spot) for at, spot in spots.items())
        body += under
        was, on_page = here, here == page
        if on_page and not terminal.pointer():
            top = len(body)     # the build in view with that row, where the page has room for both
        act, here, _, top = menu.matrix_key(
            "config · settings", body, places,
            [*(("row", one) for one in ORDER), *(("row", key, value) for value in values), page],
            here, top, note, terminal.keys("esc back", space=None if on_page else "choose",
                                           enter="open" if on_page else None, tab=True),
            room_keys=sized, timeout=menu.STIR, clock=clock, flash=flash, going=going)
        flash = None
        # the pointer on its way to a row passes other sentences: it brings no table, and leaves a
        # lit row of the one there lit
        if act is None:
            here = was if len(was) > len(here) and not on_page else here
            continue
        note, press = "", act in ("space", "enter")
        if act == "back" and (len(was) == 2 or on_page):
            return
        if here == page:
            if act == "enter":
                clock.forget()
                notifications_page.show()
            continue
        if press and menu._stale(cfg):
            raise menu.Changed
        if act == "back" or len(was) > len(here) and terminal.step(terminal.Key(act, act)) < 0:    # ↑ off them
            here = ("row", key)
        elif press and len(here) == 2 or not press and len(here) > len(was):    # ↓ onto the rows
            key = (here if press else was)[1]       # those of the setting lit, by the pointer too
            here = ("row", key, held[key])
        elif press:       # the one in force too: config.toml may hold none yet, or one mistyped
            before = copy.deepcopy(cfg)
            cfg[key] = here[2]
            note = menu._saved(cfg, cfg, before)
            flash = None if note or here[2] == held[key] else (here,)
        elif here != was:
            key = here[1]
