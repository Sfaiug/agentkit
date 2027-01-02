"""A seat that holds `FLOOR` of a core is told.

ak weighed its runs' use and never a seat's own shell's: from 12 to 17 Nov 2026 a seat waited on
a log with `read -t 20 < /dev/zero`, which never sleeps, and held a core at normal priority
beside suites at nice 19, a core `gate.derived_heavy_limit` took from the suites' room.  Each
tick keeps what CPU time each seat's scope has used or waited for, and reads the difference at
the next: a thread that never sleeps on a busy host is given less than a core and waits for the
rest, so its use alone misses it exactly when the core it takes is most missed.  Two samples
inside one tick (`host._cpu_rates`) cannot tell a wait that spins from a moment's work.  Only a
difference over a known interval counts, so a scope new since the last tick is no offence, and
a late tick's is spread over the time it took.  The model's own program waits like that on any
busy host while it uses hundredths of a core: where it or what ak runs it in (`_own`) is the
busiest, its seat has nothing to end and hears nothing (the model's program was in 1,054 of the
1,231 lines of 9 Dec 2026 to 2 Jan 2027).
"""

import math
import os
from pathlib import Path
import time

from . import config, front, harness, host, orch, watch

# Of a core: a wait that polls hard, reading a long log every second or two between short
# sleeps, holds 0.5 to 0.8 for hours, while on 18 Nov 2026 the busiest of 19 seats at work used
# 0.07 over a tick's interval and waited for 0.02 more.  A seat's own shell needs no more beside
# more cores, so no host's size moves it.
FLOOR = 0.5
AGAIN = 3600    # seconds before a seat still holding FLOOR is told again
LINE = ("This seat has held {cores:.1f} CPU cores for {held}{busiest}. A wait belongs in `sleep` "
        "inside a script, or in `ak wait`.")


def _now():
    """The time this module reads: seconds since boot, which no change of the wall clock steps
    and on which each process's start is read.  An answer key names its clock in
    `AK_CORES_CLOCK`, a file of those seconds read anew each time; unset, the real clock."""
    clock = os.environ.get("AK_CORES_CLOCK")
    return float(Path(clock).read_text()) if clock else time.clock_gettime(time.CLOCK_BOOTTIME)


def tell(state, log):
    """Owe each seat whose scope used or waited for FLOOR of a core or more over each of the last
    two intervals a line saying so, once, and again each AGAIN while it goes on; an interval under
    starts the count over.  Each scope's reading is kept in `state` for the next tick, and on one
    whose last interval was over, `since` it was first held, what it had held by then
    (`since_held`: the line says what it held over that time) and each process's CPU time:
    its busiest is the one that spent most of the next interval, as a shell days old that has
    just begun to spin has spent little of its life.  One not read then counts from nothing only
    if it began since: one moved into the scope brings the time it spent before.  A loop is as busy
    as the commands it ran, each ended by the time a tick looks, so a job's ended children count
    too (`theirs`); the seat's own processes' do not, as what they ran is over."""
    now, before, state["seat_cores"] = _now(), state.get("seat_cores") or {}, {}
    for scope, launched in front.scopes().items():
        held = host.cpu_held_usec(scope)
        if held is None:
            continue
        # A reading under `usec` counted used time alone: against one with a lifetime's waiting
        # its interval would be over, so it is no reading.  A scope's waiting unread for one
        # tick and read at the next does the same once, and its seat may hear a line for
        # nothing: the owner accepted that (19 Nov 2026), three fixes having failed review on 21
        # points, each drawing more than the last, for a case only a review built.
        last = _counted(before.get(scope.name) or {})
        seen = state["seat_cores"][scope.name] = {"at": now, "held": held}
        if ("held" not in last or now <= last["at"]
                or held - last["held"] < FLOOR * 1e6 * (now - last["at"])):
            continue
        # A streak goes on from one reading's time and count together: one saved with a time
        # alone (before 18 Nov 2026) starts over, as a count read later would say less was held.
        going = "since_held" in last
        seen.update(since=last["since"] if going else last["at"],
                    since_held=last["since_held"] if going else last["held"],
                    told=last.get("told"), ticks={}, theirs={}, parents={})
        for process, read in host.cpu_ticks(scope).items():
            seen["ticks"][process], seen["theirs"][process], seen["parents"][process] = read
        if going and (seen["told"] is None or now - seen["told"] >= AGAIN):
            # a start is read in whole ticks, rounded down: one born in the reading's own tick
            # but after it reads as that tick
            spent = {process: ticks - last["ticks"].get(process, 0)
                     for process, ticks in seen["ticks"].items() if process in last["ticks"]
                     or int(process.split(" ")[1]) >= int(last["at"] * os.sysconf("SC_CLK_TCK"))}
            own = _own(seen["parents"])
            for process, ticks in _theirs(last, seen).items():
                if process in spent and process not in own:
                    spent[process] += ticks
            # level with a job, the seat's own: no job is the busiest
            busiest = max(spent, key=lambda process: (spent[process], process in own), default="")
            if busiest in own:
                continue
            seen["told"] = now
            command = busiest and host.command(busiest.split(" ")[0])
            _tell(front.seat_now(launched), command, held - seen["since_held"], now - seen["since"], log)


def _theirs(last, seen):
    """{process: ticks its ended children spent between those two readings}.  A child's whole life
    reaches its parent as it ends, so what one gone since had spent by the last reading comes off
    its nearest ancestor left.  A reading saved before 2 Jan 2027 says nothing of children."""
    if "parents" not in last:
        return {}
    before, pids = dict(last["theirs"]), {int(process.split(" ")[0]): process for process in last["ticks"]}
    for process, ticks in last["ticks"].items():
        heir = process
        while heir and heir not in seen["ticks"]:
            heir = pids.get(last["parents"][heir])
        if heir and heir != process:
            before[heir] += ticks + last["theirs"][process]
    return {process: max(0, ticks - before.get(process, 0)) for process, ticks in seen["theirs"].items()}


def _own(parents):
    """Of a scope's processes ({"pid start": its parent's pid}), those that are the seat itself: from
    the oldest that is a tool of ak's or a harness's client, all such a tool started, and the client
    a harness's script (npm's) starts as itself.  A harness that a job runs is a job."""
    programs, started, tools, clients, scripts = orch.agent_programs(), {}, set(), {}, set()
    for process, parent in parents.items():
        pid, start = map(int, process.split(" "))
        words = host.words(pid)
        started[pid] = start, parent, process
        running = orch.program(words)
        if (config.REPO / "tools" / running).is_file():
            tools.add(pid)
        elif client := orch.agent_program(words, programs) or next(
                (name for name in programs if harness.load(name).is_process(words)), None):
            clients[pid] = client
            if running != Path(words[0]).name:
                scripts.add(pid)
    found = tools | clients.keys()
    if not found:
        return set()
    top = min(found, key=started.get)
    while started[top][1] in found:     # a child can share its parent's tick, and have a lower pid
        top = started[top][1]
    own = [top]
    for pid in own:
        own += [child for child, (_, parent, _) in started.items() if parent == pid
                and (pid in tools or pid in scripts and clients.get(child) == clients[pid])]
    return {started[pid][2] for pid in own}


def _counted(saved):
    """What of a saved reading counts.  A watcher before 18 Dec 2026 saved nonfinite counts
    (`host.cpu_held_usec`), from which a difference measures nothing: a reading holding one
    counts for nothing, and a streak holding one is over, with the line it earned, while the
    interval its reading closes still counts."""
    def finite(*keys):
        return all(math.isfinite(saved[key]) for key in keys if key in saved)
    if not finite("at", "held"):
        return {}
    return saved if finite("since", "since_held") else {"at": saved["at"], "held": saved["held"]}


def holding(state):
    """[(seat, seconds)] of each seat whose scope the tick's last reading (`tell`) found holding
    FLOOR of a core, `since` when, and how long it had by then, longest first.  A respawn's new
    scope may sit beside its old one: a seat holding it in both is named once, with the longest."""
    launched = {}
    for scope, seen in (state.get("seat_cores") or {}).items():
        if "since" in seen:
            name = front.SEAT_SCOPE.fullmatch(scope)[1]
            launched[name] = max(launched.get(name, 0), seen["at"] - seen["since"])
    held = {}
    for name, seconds in launched.items():
        # asked once for a launch name: a rename between two askings named one seat twice.
        # Scopes of two launch names can still name one seat twice in one reading, renamed in
        # that instant: the owner accepted that (19 Nov 2026), four fixes (a lock twice, the
        # tick keeping names, seats told apart by their record) having failed review on 24 points.
        seat = front.seat_now(name)
        held[seat] = max(held.get(seat, 0), seconds)
    return sorted(held.items(), key=lambda seat: -seat[1])


def _tell(name, command, usec, seconds, log):
    """Owe that seat the line for the CPU time it held over those seconds, as the tick's log says
    it, unless the last is still owed: two lines would each open a turn."""
    line = LINE.format(cores=usec / 1e6 / seconds, held=orch.span(seconds),
                       busiest=command and f"; its busiest process: `{command[:160]}`")
    log(f"{name}: {line}")
    if not any(owed.get("cores") for owed in watch.seat_read(name).get("owed_lines") or ()):
        watch.owe_line(name, None, {"line": line, "cores": True})
