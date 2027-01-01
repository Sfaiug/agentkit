"""`config · your runs`: what `ak models` prints (`own.lines`), each row lit and pressed whole."""

import copy

from . import kept_count, menu, money, own, terminal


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
    title, turned, mine = "config · your runs", {}, None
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
        width = terminal.layout_width()
        spots = {(role, n): ("row", role, own.mark_of(row))
                 for role in own.ROLES for n, row in enumerate(mine[role])}
        rows = list(spots.values())
        here = here if here in rows else rows[0] if rows else None
        lit = None if terminal.away() else next((at for at in spots if spots[at] == here), None)
        lines, drawn = own.lines(mine, cfg, width, paid, lit, marked != opened)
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
