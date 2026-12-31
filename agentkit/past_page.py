"""`past sessions` (`p` on main): one line per stopped session under its project."""

import re
import time
from contextlib import nullcontext, suppress
from datetime import date

from . import config, look, motion, orch, plan, sentences, table, terminal, warm

FRESH, REMOVE = "start fresh", "remove"     # the widest words a row ends in
LEAST = 24      # below this even a short sentence goes


def said(name):
    """Lines done, total and the first done line's first sentence, from one plan read."""
    from . import watch     # here, not at the top: the menu loads it once its rows are drawn
    lines = [line for line in watch.plan_text(name).splitlines() if plan.BOX.match(line)]
    done = plan._done(lines)
    ends = rf".*?[.!?]{sentences.CLOSERS}(?=\s|$)|.*"
    return len(done), len(lines), re.match(ends, terminal.plain(done[0]))[0] if done else ""


def past_body(past, groups, plans, lit, words, on):
    """(lines, places) of `past` under `groups`, row `lit` ending in `words`, number `on` lit; every
    row leaves the widest words their room, so none changes as it is lit."""
    from .menu import v5o_header      # here, not at the top: the menu imports this module
    width, num, rows = terminal.layout_width(), len(str(len(past))), []
    space = width - 1 - sum(terminal.cells(word) + 2 for word in (FRESH, REMOVE))
    size = max(len(f"{done} of {total}") if total else 7 for done, total, _ in plans.values())
    for number, session in past:
        (done, total, sentence), day = plans[session["name"]], date.fromtimestamp(session["closed"])
        days = (date.today() - day).days
        rows.append((("row", session["name"]), [
            terminal.styled(f"{number:>{num}}", "dim") + "  "
            + terminal.cut(session["name"], min(24, space - 4 - num)),
            terminal.styled((f"{done} of {total}" if total else "no plan").rjust(size),
                            "dim" if not total else "muted" if done == total else "amber"),
            terminal.styled("today" if days < 1 else f"{day:%a}" if days < 7
                            else f"{day.day} {day:%b}", "muted"), sentence, ""]))
    room = max(LEAST, space - 2 - sum(2 + max(terminal.cells(row[n]) for _, row in rows)
                                      for n in range(3)))
    for _, row in rows:
        if terminal.cells(row[3]) > room:
            row[3] = terminal.wrap(row[3], room - 1)[0] + ("…" if terminal.utf8() else ".")
        row[3] = terminal.styled(row[3], "muted")
    lines, places = table.laid(("", "", "", " " * LEAST, " " * (width - 2 - space)), (3, 2, 1),
                               rows, width, lit, {lit: words}, on)    # last column: the words' room
    shown, spots, rows = [], {}, zip(lines[1:], places.values())
    for group in groups:
        shown += [""] * bool(shown) + [v5o_header(group, width)]
        for _, (line, place) in zip(group["seats"], rows):
            spots[len(shown)] = place
            shown.append(line)
    return shown, spots


@terminal.clicks_its_own
def show_past(cfg, found, dry_run=False, keyboard=None):
    """Open or remove a past session, reading keys on a terminal or a line from a pipe."""
    from .menu import _HubWake      # here, not at the top: the menu imports this module
    with _HubWake() if terminal.taken() else nullcontext(_HubWake()) as hub:
        _past(cfg, found, dry_run, keyboard, hub)


def _past(cfg, found, dry_run, keyboard, hub):
    """show_past's screen, its seats read again on `hub`'s word, or no server each STIR no key is
    read: the server's read begun after the one drawn ended (`fresh_at`), else `orch.listing`."""
    from .menu import (CODE, STIR, _hub_wait, by_project, fade_placed, matrix_key, open_session,
                       page_room, pause, read, remove_seat, waited)
    here, index, on, asked, top, placed, plans = None, 0, 0, False, 0, {}, {}
    clock, sized = motion.Clock(page=True), terminal.keys("x remove", "esc back", enter=FRESH)
    fresh_at = time.monotonic()   # as with a removal or a listing here: no read begun before it
    while True:
        past = list(enumerate(sorted((session for session in found if session.get("closed")),
                                     key=lambda session: -session["closed"]), 1))
        if not past:
            return
        with look.one_look():         # the names each row's plan is read under, listed once
            groups = list(by_project([session for _, session in past], orch.listed()).values())
            past = list(enumerate((session for group in groups for session in group["seats"]), 1))
            names = [session["name"] for _, session in past]
            if here not in names:      # removing a project's newest can move the whole project
                here, on, asked = names[min(index, len(names) - 1)], 0, False
            index = names.index(here)
            if asked and page_room((), sized) < 0:     # it would scroll from under a click
                asked, on = False, 0
            if placed or plans.keys() != set(names):    # one read a draw: a pass may draw nothing
                plans, placed = {name: said(name) for name in names}, {}
            words = [("remove it?", None), ("yes", "yes"), ("no", "back")] if asked else [
                (FRESH if past[index][1].get("restart") else "open again", "enter"), (REMOVE, "x")]
            terminal.keep_lit(asked)      # the pointer leaving a question's row leaves it asked
            lit = ("row", here) if terminal.taken() and not terminal.away() else None
            lines, places = past_body(past, groups, plans, lit, words, on)
        if not terminal.taken():
            keys = "x remove   esc back"
            placed = terminal.frame("past sessions", lines, keys)
            if dry_run:
                return
            line = read("> ", "")
            if not line or terminal.is_esc(line):
                return
            if line.isdecimal() and line.isascii() and 1 <= int(line) <= len(past):
                open_session(cfg, past[int(line) - 1][1], dry_run)
                return
            elif line.lower() == "x":
                choice = terminal.ask("Remove", names[0], names, read=read,
                                      numbers=[number for number, _ in past])
                if choice:
                    remove_seat(choice, dry_run)
                    found = [session for session in found if session["name"] != choice]
            else:
                pause(f"not a key: {line!r}", keys)
            continue
        keys = terminal.keys(*() if asked else ("x remove",), "esc back", enter=words[on][0])
        act, row, clicked, top = matrix_key("past sessions", lines, places,
                                            [("row", name) for name in names], ("row", here),
                                            top, "", keys, clock=clock, marks=0, placed=placed,
                                            room_keys=sized,
                                            timeout=None if hub.fd is not None else STIR,
                                            wake=hub.fd, ticks=True)
        if row[1] != here or act == "enter" and not lit:    # another row lit, its first word
            if act not in (None, "enter"):  # the keys bring its heading, the pointer moves nothing
                top = min(top, list(places)[names.index(row[1])] - 1)
            here, on, asked, act = row[1], 0, False, None
        elif clicked is not None or act == "enter" and terminal.pointer():
            on = 2 * asked if clicked is None else clicked      # beside its words: the first, or no
        if act in (None, "tick"):   # a resize, the pointer, news or a tick: drawn again
            if hub.drain() or act:    # news, or with no server a STIR no key was read: read again
                got = warm.latest_stamped(CODE, wait=_hub_wait())
                if got is not None and got[1] > fresh_at:
                    (found, _), fresh_at = got
                else:
                    with suppress(config.Error, OSError):    # one that fails: as it was
                        found, fresh_at = orch.listing(), time.monotonic()
            continue
        act = words[on][1] if act in ("enter", "click") else act
        if act == "back" and not asked:
            return
        if act in ("left", "right"):
            on = min(max(on + (1 if act == "right" else -1), int(asked)), len(words) - 1)
        if act.isdecimal() and act.isascii() and 0 < int(act) * 10 <= len(past):
            more = terminal.read_key(0.5)      # 1 then 2 within half a second is row 12
            act += more.char if more and more.name == "char" and more.char.isdecimal() else ""
        if act == "enter" or act.isdecimal() and act.isascii() and 1 <= int(act) <= len(past):
            open_session(cfg, past[names.index(here) if act == "enter" else int(act) - 1][1],
                         dry_run, keyboard=keyboard,
                         starting=lambda: terminal.doing("past sessions · starting"))
            return
        if act == "x" and not terminal.unseen():     # unseen, it only brings the highlight back
            asked, on = True, 2
        elif act == "back":
            asked, on = False, 0
        elif act == "yes":
            fade_placed(clock, placed, ("row", here))
            clock.forget()        # another screen: the page back from it is drawn as it is
            waited(lambda: remove_seat(here, dry_run), "past sessions",
                   doing=f"removing {here}", back=False)
            found = [session for session in found if session["name"] != here]
            fresh_at = time.monotonic()
