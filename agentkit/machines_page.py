"""`config · machines`: what each machine has left by the tick's last reading (machines.known), how
long a test takes on it by the hourly count (kept_count.tests), and the readings over time of the
one the light last stayed on (machines.hours): opened asking no machine and not history.db."""

import copy
from itertools import takewhile
import json
import math
import time

from . import (config, history, kept_count, machines, motion, readings, standby, table, terminal,
               watch)

TITLE, ADD, ADDING, RANGE = "config · machines", ("row", "add"), "  + add a machine", ("range",)
ADDRESS = "type its address"    # of what that line opens on, the one that turns into a field
MOMENTS = ("moments",)      # the charts, a cell a column: each a moment of all three
RANGES = (("24 hours", 86400, "%a %H:%M"), ("7 days", 7 * 86400, "%a %H:%M"),
          ("30 days", 30 * 86400, "%-d %b"))        # each with how it says a moment of it
# as wide where no machine has a bar, so what one says there has the same room
COLUMNS = ("", "processor".ljust(16), "memory".ljust(15), "storage free", "a test takes",
           "", "", " " * 10)
MARKS = ("turns", "tests")  # columns 5 and 6; beside them is room for the widest word
NARROWER = (4, 3, 2, 1)     # as the screen narrows, never a name or its marks
STAYS = 0.25    # seconds the light is on a machine before its history stands under the table


def idle(machine):
    """Why `machine` takes no work now, said where its bars stand, or "": the first that holds of
    not answering since its first check unanswered, never answered, on battery and lid closed."""
    said, here = machine.said, machine.name == machines.HERE
    silent = list(takewhile(lambda check: not check[1], reversed(machine.checks)))
    return (f"not answering since {machines._when(silent[-1][0])}" if silent
            else "never answered" if not said
            else "on battery" if not here and machines.on_battery(said)
            else "lid closed" if not here and machines.lid_closed(said) else "")


def cells(machine, took, work):
    """`machine`'s cells past its name: why it takes no work, else the load per core and the memory
    in use of its last answer; the storage free then, its host's where that is less, warning under
    a tenth, dim unanswered; what a test `took`; `work`.  An answer its history cannot take
    (readings) gives none."""
    from . import menu
    def meter(share, over, column):     # its percentage past `over` in the warning colour
        kind = "needs you" if (shown := round(100 * share)) > over else None
        return (terminal.share_line(float(min(1, share)), 10, kind or "working")
                + terminal.styled(f" {shown}%".rjust(len(COLUMNS[column]) - 10), kind or "muted"))
    said, why, stored = machine.said or {}, idle(machine), ""
    bars = why, ""
    if got := readings._usable(json.dumps({**said, "home": ""}).encode()):
        _, load, memory, share, _, free, host = got[1]
        bars = bars if why else (meter(load, 100, 1), meter(memory, 90, 2))
        if free is not None:
            free = free if host is None else min(free, host)
            kind = ("needs you" if share is not None and 10 * free < said["disk_mb"] else
                    "muted" if machine.checks and machine.checks[-1][1] else "dim")
            stored = terminal.styled(machines._gb(free).rjust(len(COLUMNS[3])), kind)
    full, empty, none = ("■", "□", "–") if terminal.utf8() else ("#", "-", "-")
    took = (none if took is None else menu._typical(took)).rjust(len(COLUMNS[4]))
    return (*bars, stored, terminal.styled(took, "muted"), *(
        terminal.styled(*((full, "accent") if word in work else (empty, "dim"))) + f" {shown}"
        for word, shown in zip(MARKS, ("builds", "tests"))), "")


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
    """(identity, cells) a machine, then a stand-in no listed machine is; what stand_ins gives;
    and the machines themselves."""
    from . import menu
    known = machines.known(cfg)
    record = {machine.name: {"said": machine.said} for machine in known if machine.said}
    found, why = stand_ins(known)
    apart_hosts = [host for same, host, _, _ in found if not same]
    apart = [(("stand-in", host), (
        machines.label(host, apart_hosts, cfg=cfg, record=record, host=host),
        menu.stand_in_value(age, takes), *[""] * 6))
             for same, host, age, takes in found if not same]
    names, tests = [machine.name for machine in known], kept_count.tests()
    taken = {row[0] for _, row in apart}
    made = [(("machine", machine.name), (
        machines.label(machine.name, names, taken, cfg=cfg, record=record),
        *cells(machine, tests.get(history.machine_name(
            None if machine.name == machines.HERE else machine.name)),
               machines.work(machine.name, cfg)))) for machine in known]
    # a file that will not load closes the page, saying why on `c`; read last, so one
    # breaking under the reads above does too
    config.load()
    return [*made, *apart], found, why, known


def chart(word, shares, rows, last, picked):
    """The lines of `shares`, two rows to 100% and those past `full` in the warning colour, any
    reading at least `▁`, where there is none empty, and column `picked` bright, over `word`, with
    `last` at the right; then a blank one."""
    marks = "▁▂▃▄▅▆▇█" if terminal.utf8() else "_,-:=+*#"
    lines, high = [], [0 if share is None else max(1, round(16 * min(share, 2))) for share in shares]
    for row in reversed(range(rows)):       # the eighths of each past those of the rows under it
        text = "".join(marks[min(8, n - 8 * row) - 1] if n > 8 * row else " " for n in high)
        text, kind = ((text.rstrip(), "needs you" if row > 1 else "working") if row or any(high)
                      else (terminal.cut("no readings yet", len(shares)), "dim"))
        lead = f"  {word:<12}" if not row else f"{'full':>13} " if rows > 2 and row == 1 else ""
        at = len(text) if picked is None or kind != "working" else picked
        lines.append(terminal.styled(lead, "dim" if row else "muted") + " " * (14 - len(lead))
                     + terminal.styled(text[:at], kind) + terminal.styled(text[at:at + 1], "bold")
                     + terminal.styled(text[at + 1:], kind))
    if last:
        lines[-1] += terminal.styled(last.rjust(terminal.layout_width() - 14 - len(text)), "muted")
    return [*(line.rstrip() for line in lines), ""]


def charts(made, found, known, shown, at, lit, moment):
    """The lines under the table, (line, its row, its cells) each: what machine `shown` has and
    where its sessions go; RANGES, `at` chosen, below 80 cells under them; why it takes no work;
    its charts over that range, a column the mean of its time, each with what the table says of
    it; when they begin.  While row `lit` is MOMENTS each says what it was in column `moment`,
    `away` with no reading then, over when that began."""
    width, (_, span, said_as), rows = terminal.layout_width(), RANGES[at], dict(made)
    machine, row = next(one for one in known if one.name == shown), rows["machine", shown]
    said, why, picked = machine.said or {}, idle(machine), None
    # Checks are stamped at the start but recorded after the replies. Include the last check
    # (hours excludes its end) and let the clock advance only once watch calls the tick hung.
    now, tick = time.time(), config.WATCH_INTERVAL
    until = now // tick * tick
    if machine.checks and now - watch.TICK_HUNG < (checked := machine.checks[-1][0]) <= now:
        until = math.nextafter(checked, math.inf)
    tabs = [(terminal.selected(terminal.styled(f" {tab} ", "bold"), 1, len(tab) + 2)
             if terminal.colour_depth() else f"[{tab}]") if n == at
            else terminal.styled(f" {tab} ", "muted") for n, (tab, *_) in enumerate(RANGES)]
    begins = width - sum(map(terminal.cells, tabs)) - 2
    beside = (width if width < 80 else begins - 1) - 4  # the cells of its name and what follows
    name = terminal.pad(row[0], min(beside, max(12, terminal.cells(row[0]))))
    facts = [f"{said[key] if key == 'cores' else machines._gb(said[key])} {word}" for key, word
             in (("cores", "cores"), ("memory_mb", "memory"), ("disk_mb", "storage"))
             if type(said.get(key)) is int and 0 < said[key] < 1e15]
    where = ["home"] if shown == machines.HERE else next(([
        *[f"takes over when {rows['machine', machines.HERE][0]} stops"] * (takes in standby.OVER),
        f"copied {age[:-4]} ago" if age.endswith(" old") else f"copy {age}" if takes else age]
        for same, _, age, takes in found if same == shown), [])
    def shown_at(slot):
        if slot.processors is None:
            return ["away", "", ""]
        return [f"{round(100 * slot.processors)}%" if slot.processors < 1e15 else "",
                f"{round(100 * slot.memory)}%",
                "" if slot.storage_free_mb is None or not slot.storage_free_mb < 1e15
                else machines._gb(slot.storage_free_mb)]
    last = [*(terminal.plain(cell).split(" ")[-1] for cell in ([""] * 2 if why else row[1:3])),
            terminal.plain(row[3])]
    side = max(7, *map(terminal.cells, [*last, *(fact.rsplit(" ", 1)[0] for fact in facts)]))
    while terminal.cells(has := "  ".join(filter(None, [*facts, ", ".join(where)]))) > max(
            0, beside - terminal.cells(name)):
        (facts or where).pop()      # what it has gives way first
    head = [f"  {terminal.styled(name, 'bold')}  {terminal.styled(has, 'dim')}",
            *[""] * (width < 80)]
    head[-1] += " " * (begins - terminal.cells(head[-1])) + " ".join(tabs)
    # every moment's numbers fit beside the charts, so picking one never widens or shifts a line
    while True:
        room = max(1, width - 15 - side)
        slots = machines.hours(shown, until, room, span / room)
        need = max(side, *(len(text) for slot in slots for text in shown_at(slot)))
        if need <= side or room == 1:
            break
        side = need
    then = lambda at: time.strftime(said_as, time.localtime(at))
    begin, end, under = then(until - span), "now", room - 3
    if lit == MOMENTS:
        slot = slots[picked := min(moment, room - 1)]
        last = shown_at(slot)
        end = then(slot.start)      # under its column, where the charts are as wide as that
        under = max(0, min(picked, room - len(end)))
    begin = begin if len(begin) < under else ""
    head[-1] = terminal.highlight(head[-1], band=False) if lit == RANGE else head[-1]
    # the last line has no cell, and is in view with the ranges too
    return [*((line.rstrip(), RANGE, []) for line in head[:-1]), (head[-1], RANGE, [
        (begins + sum(terminal.cells(tab) + 1 for tab in tabs[:n]) + 1,
         begins + sum(terminal.cells(tab) + 1 for tab in tabs[:n + 1]) - 1, n) for n in range(3)]),
            (f"  {terminal.styled(why, 'dim')}".rstrip(), RANGE, []),
            *((line, MOMENTS, [(15 + n, 15 + n, n) for n in range(room)]) for line in [
                *chart("processor", [slot.processors for slot in slots], 4, last[0], picked),
                *chart("memory", [slot.memory for slot in slots], 2, last[1], picked),
                *chart("storage", [slot.storage for slot in slots], 2, last[2], picked)[:-1]]),
            (" " * 14 + terminal.styled(begin.ljust(under), "dim") + terminal.styled(
                end, "dim" if picked is None else "bold"), MOMENTS, [(1, 0, None, RANGE)])]


@terminal.clicks_its_own
def show(read, add):
    """←→ move along the lit row's marks and words or along RANGES; `remove` asks there first. Keep
    the selection by name so a disappearing word leaves nothing selected. `+ add a machine` opens
    on the machines found on the network (machines.found), looked for beside the page, and ADDRESS:
    `add(name, typed)` adds one, "" once it has, else why not, None called off."""
    from . import menu
    here, spot, top, said, was, placed, clock = None, 0, 0, "", None, {}, motion.Clock(page=True)
    # the machine whose history stands, its range, the charts' column picked, the lit row's lit
    # word, "" its first past its marks, `yes` or `no` while it asks, a row just renamed, the places
    shown, at, moment, on, flash, places = machines.HERE, 1, 0, "", None, {}
    # `+ add a machine` open: network fetch, its lead, what a new one runs, a failed address
    looked, lead, join, failed = None, "", "", ""

    def takers(found):
        return {("machine", same) if same else ("stand-in", host): host
                for same, host, _, takes in found if takes in standby.OVER}

    def page(lit, words):       # the table, then the history, or what `+ add a machine` opens on
        offers, width = [(text, what) for what, text in words.items()], terminal.layout_width()
        nth = [*words].index(on) if on in words else None
        lines, spots = table.laid(
            COLUMNS, NARROWER, made, width, lit, {lit: offers} if lit else None, nth, places,
            own=(5, 6) if MARKS[0] in words else (), runs=True)
        if here == table.OPEN:
            adding, cells = table.offered(lead, offers, width, nth if lit else None)
            spots.update({len(lines) + 1 + n: place for n, place in cells.items()})
            lines += ["", *adding, "", terminal.styled("  A new machine runs this first:", "dim"),
                      *terminal.unbroken(f"    {join}")]
            return lines, {**spots, len(lines) - 1: (here, [(1, 0, None)])}     # in view with it
        spots[len(lines) + 1] = ADD, []
        lines += ["", terminal.highlight(ADDING) if lit == ADD else ADDING,
                  "", terminal.rule_line()]
        for line, row, cells in charts(made, found, known, shown, at, lit, moment):
            spots[len(lines)] = row, cells or [(1, 0, None)]        # paged with it, never lit
            lines.append(line)
        return lines, spots

    def keyed(places):      # the line of the lit row to keep in view: its lit word's, or range's
        word = on if here == table.OPEN else at
        mine = [cells for row, cells in places.values() if row == here != MOMENTS]
        return next((n for n, cs in enumerate(mine) if any(c[-1] == word for c in cs)), None)

    def behind(lines, places, at_row):      # the page with a field on line `at_row`: its row
        note = menu.note_lines(under)       # a word said keeps its line
        at_top = (min(line for line, (row, _) in places.items() if row == here)
                  if here == table.OPEN else top)
        first, room = menu.matrix_page(lines, places, here, at_top, note,
                                       usual if here == table.OPEN else widest, keyed=keyed(places))
        note += [""] * (len(terminal.key_line(usual)) - len(terminal.key_line(keys)))  # as high
        terminal.frame(TITLE, [*lines[first:first + room], *note], keys)
        return terminal.top() + at_row - first

    def columns(line):      # one entry per screen column, so wide characters align with column indices
        return [part for ch in terminal.cell_texts(line)
                for part in (ch, *[""] * (terminal.cells(ch) - 1))]
    keys = terminal.keys("esc back", enter="save", move=False)      # over a field
    widest = terminal.keys("+ add", "esc back", enter="make home")
    while True:
        cfg = read()
        made, found, why, known = rows(cfg)
        ids = [key for key, _ in made] + [here if here == table.OPEN else ADD, RANGE, MOMENTS]
        seen = [(key, *row) for key, row in made]
        if here not in ids:     # gone: the row that takes its place
            if on in ("yes", "no"):
                said = machines.no_longer_listed(here[1], cfg)
            here, on = ids[min(spot, len(ids) - 1)], ""
        if was is not None and [row[0] for row in was] != ids[:-3]:
            if gone := menu.alone(seen, was):
                menu.fade_placed(clock, placed, gone[0])
            clock.forget()      # any other change lands at once
            if came := menu.alone(was, seen):
                clock.touch(("came", came[0]))
        over = takers(found)
        words = dict.fromkeys(MARKS, "") | {"rename": "rename"} if here[0] == "machine" else {}
        if here in over:
            words["home"] = "stay home" if cfg.get("home") == over[here] else "make home"
        if here[0] == "machine" and here[1] != machines.HERE:
            words["remove"] = "remove"
        asked = on in ("yes", "no")
        if asked and menu.page_room(menu.note_lines(why), widest) < 0:
            asked, on = False, "remove"     # it would scroll from under a click
        if asked:
            words = {None: "remove it?", "yes": "yes", "no": "no"}
        else:       # keep the machine the question was asked about through every redraw
            drawn = next((machine for machine in known if here == ("machine", machine.name)), None)
        looking = here == table.OPEN and looked.is_alive()
        if here == table.OPEN:
            names, lead = ([], "Looking on your network") if looking else looked.answer()
            listed = [machine.name for machine in known]
            words = {name: machines.label(name, listed + names, cfg=cfg)
                     for name in names if name not in listed}
            lead = lead or ("Found on your network" if words else machines.NO_ANSWER)
            words[ADDRESS], on = ADDRESS, on if on in words else ADDRESS
        terminal.keep_lit(asked)        # the pointer off every row leaves it asked
        on = on or next((what for what in words if what not in MARKS), None)
        terminal.rows_are({None: (here, on)})   # what the key line's keys act on
        shown = next(key[1] for key in (("machine", shown), here, ids[0]) if key in ids
                     and key[0] == "machine")
        lit = None if terminal.away() else here
        # passing other machines on its way down to the charts, the light leaves those as they are
        passes = lit and lit[0] == "machine" and lit[1] != shown
        lines, places = page(lit, words)
        if here == table.OPEN:      # at the top of a page too short for all it opens on
            top = min(line for line, (row, _) in places.items() if row == here)
        # a row with nothing to do takes no pointer or click (config_page)
        places = {line: (row, [(1, 0, None)] if row[0] == "stand-in" and row not in over else cells)
                  for line, (row, cells) in places.items()}
        under = "\n".join(filter(None, (said, why)))
        picks = [*ids[:len(made)], *words, RANGE, MOMENTS] if here == table.OPEN else None
        plus = here != table.OPEN and (here != ADD or bool(terminal.OVER.lit()))
        usual = terminal.keys(*["+ add"] * plus, "esc back", tab=here != table.OPEN,
                              space="mark" if on in MARKS else None,
                              enter={ADD: "open", table.OPEN: on in words and "add"}.get(
                                  here, words.get(on)),
                              move={RANGE: ("move", "range"), MOMENTS: ("move", "back in time")}.get(
                                  here, True))
        still = time.monotonic() - terminal.pointer_moved() if terminal.pointer() else STAYS
        wait = max(0.0, STAYS - still) if still < STAYS else STAYS
        act, moved, clicked, top = menu.matrix_key(
            TITLE, lines, places, picks or ids, on if picks else here, top, under, usual,
            timeout=wait if passes else menu.STIR, ticks=True, marks=0, clock=clock,
            placed=placed, flash=flash, keyed=keyed(places),
            room_keys=usual if here == table.OPEN else widest,
            going=looked.is_alive if looking else None, moves=[
                (line, ("came", row), None, motion.fading(lines[line]))
                for line, (row, _) in places.items()])
        if act == "tick":       # no key and no pointer move for as long: it stays
            stayed = passes and (not terminal.pointer()
                                 or time.monotonic() - terminal.pointer_moved() >= STAYS)
            act, shown = None, here[1] if stayed else shown
        menu.came_in_view(clock)
        if picks and moved in words:    # a choice, itself a row to the keys
            moved, on = table.OPEN, moved
        spot, was, said = ids.index(moved) if moved in ids else spot, seen, "" if act else said
        if moved == MOMENTS:    # the pointer's, else by ←→ the next, from the last on entering
            columns = max(len(cells) for row, cells in places.values() if row == MOMENTS)
            moment = clicked if clicked is not None else terminal.moved(
                min(moment, columns - 1) if here == MOMENTS else None, range(columns), (),
                (act == "right") - (act == "left"))
        if moved != here:       # ↑ and ↓ stay in the column of marks they are in
            stays = (on in MARKS and moved[0] == "machine"
                     and terminal.step(terminal.Key(act, act)))
            here, on, words = moved, on if stays else "", {}
        elif clicked is not None and words:
            on = [*words][clicked]
        flash, what = None, on if on in words and act in (
            "click", "space" if on in MARKS else "enter") else None
        if act == "back" and here == table.OPEN:
            here, on = ADD, ""
        elif act == "back" and not asked:
            return
        elif act == "back" or what in ("remove", "no"):
            on = "no" if what == "remove" else "remove"
        elif here == RANGE and act in ("left", "right", "click"):
            at = clicked if act == "click" else min(max(at + (act == "right") - (act == "left"),
                                                        0), len(RANGES) - 1)
        elif act in ("left", "right") and words and here != table.OPEN:
            on = terminal.moved(on, [*filter(None, words)], (), 1 if act == "right" else -1)
        elif act == "+" and here != table.OPEN or act == "enter" and here == ADD:
            join = machines.join_line()     # makes ak's key, by which the network is asked
            here, on, looked, failed = table.OPEN, ADDRESS, menu.Fetch(machines.found), ""
            terminal.OVER.at = None
        elif here == table.OPEN and what:
            def around(line, empty):    # the field in its place, 30 cells at least to type in
                nonlocal made, why, was
                made, _, why, _ = rows(read())      # the rows as they are now, and seen so
                was, width = [(key, *row) for key, row in made], terminal.layout_width()
                lines, places = page(None, {**words, ADDRESS: "x" * min(30, width - 7)})
                at_row, begins = next((line, cell[0]) for line, (_, cells) in places.items()
                                      for cell in cells if cell[-1] == ADDRESS)
                typed = terminal.cell_texts(line)
                while terminal.cells(text := "".join(typed)) >= max(1, width - begins):
                    typed.pop(0)        # too long for the line: its end
                lines[at_row] = "".join(columns(lines[at_row])[:begins]) + text
                return behind(lines, places, at_row), begins + 1 + (0 if empty else terminal.cells(text))
            name = what
            if what == ADDRESS:
                clock.forget()          # drawn off the clock: the page back is drawn as it is
                name = terminal.field("", ADDRESS, around=around, text=failed, most=120)
                name = "" if not name or terminal.is_esc(name) else name.strip()
            said = add(name, what == ADDRESS) if name else None
            failed = name if what == ADDRESS and said != "" else ""
            here, on = (("machine", name), "") if said == "" else (here, on)
            said = said or ""
        elif what == "rename":
            row = dict(made)[here]

            def around(line, _empty):       # the field over its name, and on as it grows
                lines, places = page(None, {})
                at_row = next(n for n, (key, _) in places.items() if key == here)
                # Two spaces inside the old name are no gap between columns.
                name = terminal.cells(row[0])
                if not lines[at_row].startswith(f"  {row[0]}"):
                    name = min(name, machines.MAX_NAME)
                end = 3 + max(terminal.cells(line), name)
                cells = columns(lines[at_row])
                rest = max(end, next((n for n in range(end - 2, len(cells)) if all(
                    terminal.plain(cell, spaced=True) == " " for cell in cells[n:n + 2])),
                    len(cells)))        # past a text it would cut in two
                wide = line + " " * (end - 2 - terminal.cells(line))    # two spaces typed are two
                lines[at_row] = terminal.highlight(terminal.selected(f"  {wide}", 2, end) + " " * (
                    rest - end) + "".join(cells[rest:]), band=False)
                return behind(lines, places, at_row), 3 + terminal.cells(line)
            clock.forget()
            typed = terminal.field("", around=around, text=row[0], most=machines.MAX_NAME)
            if typed not in (None, row[0]) and not terminal.is_esc(typed):
                said = machines.rename(here[1], typed.strip(), drawn)   # emptied, its own name
                flash = None if said else (here,)
        elif what:
            before = copy.deepcopy(cfg)
            if what in MARKS:       # in its table's `work`, the home's at the top
                work, mine = machines.work(here[1], cfg), cfg
                if here[1] != machines.HERE:
                    mine = cfg.setdefault("machines", {}).setdefault(here[1], {})
                mine["work"] = [word for word in MARKS if (word in work) != (word == what)]
            elif what == "yes":
                on = "remove"
                said = machines.no_longer_listed(here[1], read()) or machines.unlist(cfg, drawn)
            elif takers(stand_ins(machines.known(cfg))[0]).get(here) != over[here]:
                said = f"{dict(made)[here][0]} no longer takes over"
            elif cfg.pop("home", None) != over[here]:   # it named another, or none: now this one
                cfg["home"] = over[here]
            said = said or menu._saved(cfg, cfg, before)
            if not said:
                menu.blink(menu.held_cells(places, here, [*words].index(what)))
