"""`config · your runs`: what `ak models` prints (`own.lines`), each row lit and pressed whole."""

import copy

from . import kept_count, menu, money, own, terminal


def laid(mine, cfg, paid, width, lit, together):
    """(lines, `matrix_key`'s places) of `mine` (`own.by_role`) in `width`, row `lit`, ("row",
    role, model), lit, its first line `Marked together` where `together`."""
    at = lit and (lit[1], [own.mark_of(row) for row in mine[lit[1]]].index(lit[2]))
    lines, places = own.lines(mine, cfg, width, paid, at, together)
    return lines, {line: (("row", role, own.mark_of(mine[role][n])), [(1, width, None)])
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
    terminal.keep_lit()
    try:
        with menu._HubWake() as hub:
            _show(menu.holding(cfg), hub)
    except menu.Back:
        return
    finally:
        menu._held = outer


def _show(cfg, hub):
    title, turned, memo = "config · your runs", {}, (None,) * 5
    here, top, drawn, clock = None, 0, None, menu.motion.Clock(page=True)
    got, stamp = kept_count.read()
    if got is None:
        snapshot = copy.deepcopy(cfg)   # Esc can hand cfg back to c before the reader starts
        got, stamp = menu.waited(lambda: kept_count.build(snapshot), title,
                                 doing=menu.RUNS_DID, handoff=True)
    while True:
        hub.drain()
        cfg = menu._reread(cfg)
        newer, stamp = kept_count.read(since=stamp)
        got = newer or got
        now, opened = menu.team_over(cfg, cfg["defaults"])
        marked = opened
        for (role, *one), on in turned.items():     # as last turned, in order: one orchestrator
            if role == "orchestrator" or (tuple(one) in marked[role]) != on:
                marked = own.flip(marked, role, tuple(one))
        if memo[0] is not got or memo[1:4] != (cfg, now, marked):
            memo = got, cfg, now, marked, own.by_role(got[1], marked, got[2], cfg, now)
        mine, paid, width = memo[4], money.month(cfg, got[0]), terminal.layout_width()
        inert = {("row", role, own.mark_of(row)): own.same_orchestrator(role, row)
                 for role in own.ROLES for row in mine[role]}
        rows = list(inert)
        here = here if here in rows else rows[0] if rows else None
        lines, places = laid(mine, cfg, paid, width, here, marked != opened)
        # the owner, 10 Nov 2026, of the orchestrator in use: "when hoverign here, it looks and
        # feels like you can press it, but you cant"
        places = {line: (row, [(1, width, None, None)] if inert[row] else cells)
                  for line, (row, cells) in places.items()}
        # a key to the first row, or ↑ on it, brings the team's line with it, to the last what is
        # said under it; the pointer turns no page from under itself
        if drawn != (drawn := (here, width, terminal.height())) and not terminal.pointer():
            top = 0 if here in rows[:1] else len(lines) if here in rows[-1:] else top
        act, here, _, top = menu.matrix_key(
            title, lines, places, rows, here, top, "", terminal.keys(
                "esc back", move=("move",), enter=None,
                space="in the team or not" if here and not inert[here] else None),
            timeout=menu.STIR if hub.fd is None else None, wake=hub.fd, clock=clock, keyed=0)
        if act == "back":
            return
        drawn = None if terminal.step(terminal.Key(act, act)) else drawn
        if act in ("space", "enter") and here:
            _, role, one = here
            after = own.flip(marked, role, one)
            if after != marked:
                turned.pop((role, *one), None)      # replayed after every other
                turned[role, *one] = one in after[role]
                menu.blink(menu.held_cells(places, here))   # as drawn, then the new figures
