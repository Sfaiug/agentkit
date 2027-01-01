"""`config · machines`: what each machine has left by the tick's last reading (machines.known),
opened asking no machine and no history."""

from itertools import takewhile
import json

from . import config, machines, motion, readings, standby, table, terminal

TITLE, ADD, ADDING = "config · machines", ("row", "add"), "  + add a machine"
# as wide where no machine has a bar, so what one says there has the same room
COLUMNS = ("", "processor".ljust(16), "memory".ljust(15), "storage free", "", "")
NARROWER = (5, 3, 2, 1)     # as the screen narrows, never a name or its marks


def idle(machine):
    """Why `machine` takes no work now, said where its bars stand, or "": the first that holds of
    not answering since its first check unanswered, never answered, on battery and lid closed."""
    said, here = machine.said, machine.name == machines.HERE
    silent = list(takewhile(lambda check: not check[1], reversed(machine.checks)))
    return (f"not answering since {machines._when(silent[-1][0])}" if silent
            else "never answered" if not said
            else "on battery" if not here and machines.on_battery(said)
            else "lid closed" if not here and machines.lid_closed(said) else "")


def cells(machine, work, stands):
    """`machine`'s cells past its name: why it takes no work, else the load per core and the memory
    in use of its last answer; the storage free then, its host's where that is less, warning under
    a tenth, dim unanswered; `work`; what it `stands` in as.  An answer its history cannot take
    (readings) gives none."""
    def meter(share, over, column):     # its percentage past `over` in the warning colour
        kind = "needs you" if (shown := round(100 * share)) > over else None
        return (terminal.share_line(float(min(1, share)), 10, kind or "working")
                + terminal.styled(f"{shown}%".rjust(len(COLUMNS[column]) - 10), kind or "muted"))
    said, why, stored = machine.said or {}, idle(machine), ""
    bars = why, ""
    if got := readings._usable(json.dumps({**said, "home": ""}).encode()):
        _, load, memory, _, share, free, host = got[1]
        bars = bars if why else (meter(load, 100, 1), meter(memory, 90, 2))
        if free is not None:
            free = free if host is None else min(free, host)
            kind = ("needs you" if share is not None and 10 * free < said["disk_mb"] else
                    "muted" if machine.checks and machine.checks[-1][1] else "dim")
            stored = terminal.styled(machines._gb(free).rjust(len(COLUMNS[3])), kind)
    full, empty = ("■", "□") if terminal.utf8() else ("#", "-")
    return (*bars, stored, "  ".join(
        terminal.styled(*((full, "accent") if word in work else (empty, "dim"))) + f" {shown}"
        for word, shown in (("turns", "builds"), ("tests", "tests"))),
            terminal.styled(stands, "muted"))


def stand_ins(known):
    """Each record here (standby.copies) as (machine, host, age, takes), `machine` the first
    of `known` but the home whose last reading names its host, else None; and why not."""
    try:
        found, why = standby.copies(), ""
    except config.Error as exc:
        found, why = [], str(exc)
    return [(next((machine.name for machine in known if machine.name != machines.HERE
                   and (machine.said or {}).get("name") == host), None), host, age, takes)
            for host, age, takes in found], why


def rows(cfg):
    """(identity, cells) a machine, then a stand-in no listed machine is; what stand_ins gives."""
    from . import menu
    known = machines.known(cfg)
    record = {machine.name: {"said": machine.said} for machine in known if machine.said}
    found, why = stand_ins(known)
    apart_hosts = [host for same, host, _, _ in found if not same]
    apart = [(("stand-in", host), (
        machines.label(host, apart_hosts, cfg=cfg, record=record, host=host),
        menu.stand_in_value(age, takes), "", "", "", ""))
             for same, host, age, takes in found if not same]
    joined = {same: menu.stand_in_value(age, takes, own=False)
              for same, _, age, takes in found if same}
    names = [machine.name for machine in known]
    taken = {row[0] for _, row in apart}
    made = [(("machine", machine.name), (
        machines.label(machine.name, names, taken, cfg=cfg, record=record),
        *cells(machine, machines.work(machine.name, cfg), joined.get(machine.name, ""))))
            for machine in known]
    # a file that will not load closes the page, saying why on `c`; read last, so one
    # breaking under the reads above does too
    config.load()
    return [*made, *apart], found, why


@terminal.clicks_its_own
def show(read, opens, add):
    """The page over `read()`'s config, until Esc: Enter or a click on a machine or a stand-in that
    takes over calls what `opens(identity, label)` gives, on `+ add a machine` `add`, each with a
    field's `draw` (config_page).  A row gone or come alone fades (menu.alone)."""
    from . import menu
    here, spot, top, said, was, placed, clock = None, 0, 0, "", None, {}, motion.Clock(page=True)

    def lay(made, lit):     # the table of `made`, row `lit` lit, then `+ add a machine`
        lines, places = table.laid(COLUMNS, NARROWER, made, terminal.layout_width(), lit, runs=True)
        places[len(lines) + 1] = ADD, []
        return [*lines, "", terminal.highlight(ADDING) if lit == ADD else ADDING], places
    while True:
        made, found, why = rows(read())
        ids, seen = [key for key, _ in made] + [ADD], [(key, *row) for key, row in made]
        here = here if here in ids else ids[min(spot, len(ids) - 1)]
        if was is not None and [row[0] for row in was] != ids[:-1]:
            if gone := menu.alone(seen, was):
                menu.fade_placed(clock, placed, gone[0])
            clock.forget()      # any other change lands at once
            if came := menu.alone(was, seen):
                clock.touch(("came", came[0]))
        over = {("stand-in", host) for _, host, _, takes in found if takes in standby.OVER}
        acts = {key: opens(key, label) for key, label, *_ in seen
                if key[0] == "machine" or key in over} | {ADD: add}
        terminal.rows_are({None: here})     # what the key line's keys act on
        lines, places = lay(made, None if terminal.away() else here)
        # a row Enter does nothing on takes no pointer or click (config_page)
        places = {line: (row, [(1, terminal.layout_width(), 0) if row in acts else (1, 0, None)])
                  for line, (row, _) in places.items()}
        act, here, _, top = menu.matrix_key(
            TITLE, lines, places, ids, here, top, "\n".join(filter(None, (said, why))),
            terminal.keys("esc back", enter="open" if here in acts else None),
            timeout=menu.STIR, marks=0, clock=clock, placed=placed,
            room_keys=terminal.keys("esc back", enter="open"), moves=[
                (line, ("came", row), None, motion.fading(lines[line]))
                for line, (row, _) in places.items()])
        menu.came_in_view(clock)
        spot, was, said = ids.index(here) if here in ids else spot, seen, "" if act else said
        if act == "back":
            return
        if act in ("enter", "click") and here in acts:
            keys = terminal.keys("esc back", enter="save", move=False)

            def draw(under):    # the page as it is now behind a field, its rows as seen
                nonlocal was
                now, _, why = rows(read())
                was, note = [(key, *row) for key, row in now], menu.note_lines(why)
                shown = [*lay(now, None)[0], *under]
                first, room = menu.matrix_page(shown, {len(shown) - len(under): ("lines", [])},
                                               "lines", top, note, keys)
                terminal.frame(TITLE, [*shown[first:first + room], *note], keys)
                return 3 + len(shown) - len(under) - first
            clock.forget()          # drawn off the clock: the page back is drawn as it is
            said = acts[here](draw) or ""
