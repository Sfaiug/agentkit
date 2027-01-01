"""`config · your runs`, each row lit and pressed whole, and what `ak models` prints: the team's
lines over a table a role (`own.lines`)."""

import copy

from . import kept_count, ledger, menu, money, own, terminal

TITLE = f"config · your runs, last {ledger.WINDOW // 86400} days"


def _team(team, amounts, width, together):
    """The team's lines, blank first: its tasks, the share merged, the hours and price of a merged
    task (`own.said`), and what each role took of that price, its bar the share."""
    bold, muted = (lambda text, kind=kind: terminal.styled(text, kind)
                   for kind in ("bold", "muted"))
    first, *rest = (" ".join(f"{bold(number)} {muted(word)}" for number, word in clause)
                    for clause in own.said(team, amounts))
    word = bold("Marked together" if together else "Your team")
    lines = menu.packed([f"{word}   {first}", *rest], "    ", width - 2)
    if rest:
        shares = amounts.shares(team)
        took = [(own.DOING[role], amounts.took(team, (role,)), shares.get(role))
                for role in own.ROLES]
        amount_w = max(9, *(terminal.cells(amount) + 2 for _, amount, _ in took))
        if shares and (bar := width // 3 - 17 - amount_w) >= 4:
            lines.append("".join(
                f"{muted(terminal.pad(doing, 15))}{_bar(share, bar)}"
                f"{terminal.pad(amount, amount_w, right=True)}  "
                for doing, amount, share in took).rstrip())
        elif any(amount != "-" for _, amount, _ in took):
            lines += menu.packed([f"{muted(doing)} {amount}" for doing, amount, _ in took], "   ",
                                 width - 2)
    return ["", *(f"  {line}" for line in lines)]


def _bar(share, size):
    full, rest = terminal.share_parts(share, size)
    return terminal.styled(full, "accent") + terminal.styled(rest, "border")


def laid(mine, cfg, paid, width, lit=None, together=False, tall=0):
    """(lines, `matrix_key`'s places) of `mine` (`own.by_role`) in `width`, row `lit`, ("row", role,
    model), lit: the team's lines, `tall` at least, `Marked together` where `together`, and the
    tables."""
    amounts = own.UsageAmounts(paid)
    team = _team(mine["team"], amounts, width, together) + amounts.note(width)
    team += [""] * (tall - len(team))
    at = lit and (lit[1], [own.mark_of(row) for row in mine[lit[1]]].index(lit[2]))
    lines, places = own.lines(mine, cfg, width, paid, None if terminal.away() else at)
    return team + lines, {
        len(team) + line: (("row", role, own.mark_of(mine[role][n])), [(1, width, None)])
        for line, (role, n) in places.items()}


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
        # as many lines for any team as everyone's tasks take: no mark moves a row
        tall = len(_team(every, own.UsageAmounts(paid), width, True))
        inert = {("row", role, own.mark_of(row)): own.same_orchestrator(role, row)
                 for role in own.ROLES for row in mine[role]}
        rows = list(inert)
        here = here if here in rows else rows[0] if rows else None
        # these lines count whoever planned, so another orchestrator changes no word either
        lines, places = laid(mine, cfg, paid, width, here,
                             any(marked[role] != opened[role] for role in own.PAIR), tall)
        # the owner, 10 Nov 2026, of the orchestrator in use: "when hoverign here, it looks and
        # feels like you can press it, but you cant"
        places = {line: (row, [(1, 0, None)] if inert[row] else cells)
                  for line, (row, cells) in places.items()}
        # ↑ to the first row, or on it, brings the team's lines with it, ↓ to the last what is said
        # under it, a resize either's again; the pointer turns no page from under itself
        if step or size != (size := (width, terminal.height())):
            top = (0 if step <= 0 and here in rows[:1] else
                   len(lines) if step >= 0 and here in rows[-1:] else top)
        # one size on every row, so no hover shrinks the page under the pointer: what Space does
        # takes the line menu.page_room leaves spare, and where it takes more, has it everywhere
        sized = bare if len(terminal.key_line(full)) <= len(terminal.key_line(bare)) + 1 else full
        act, here, _, top = menu.matrix_key(
            title, lines, places, rows, here, top, "", full if here and not inert[here] else bare,
            room_keys=sized, timeout=menu.STIR if hub.fd is None else None, wake=hub.fd,
            clock=clock, keyed=0)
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
